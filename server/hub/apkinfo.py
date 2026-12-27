"""What an APK says about itself: package, version, lowest Android version, permissions.

The hub image has no `aapt`, so this reads the compiled AndroidManifest.xml directly (Android binary XML: a string pool,
a table of attribute ids, then one chunk per tag). Only the few attributes the hub needs are read. Anything odd raises
ValueError, never another error, because the file comes from outside.
"""

from __future__ import annotations

import io
import re
import struct
import zipfile
from dataclasses import dataclass

MAX_MANIFEST = 4 * 1024 * 1024
PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+")

_XML, _STRINGS, _IDS, _START = 0x0003, 0x0001, 0x0180, 0x0102
_NONE = 0xFFFFFFFF
# Attribute resource ids (android.R.attr); a shrunk manifest may have empty attribute names, the ids always stay.
_ATTRS = {0x01010003: "name", 0x0101021B: "versionCode", 0x0101021C: "versionName", 0x0101020C: "minSdkVersion",
          0x01010576: "versionCodeMajor"}
_TYPE_STRING, _TYPE_INTS = 0x03, (0x10, 0x11)


@dataclass(frozen=True)
class ApkInfo:
    package: str
    version_code: int
    version_name: str
    min_sdk: int
    permissions: tuple[str, ...]


def read(apk: bytes) -> ApkInfo:
    try:
        with zipfile.ZipFile(io.BytesIO(apk)) as z:
            entry = z.getinfo("AndroidManifest.xml")
            if entry.file_size > MAX_MANIFEST:
                raise ValueError("its manifest is too large")
            with z.open(entry) as f:
                raw = f.read(MAX_MANIFEST + 1)
        if len(raw) > MAX_MANIFEST:
            raise ValueError("its manifest is too large")
        return _manifest(raw)
    except KeyError:
        raise ValueError("it has no AndroidManifest.xml") from None
    except (zipfile.BadZipFile, struct.error, IndexError, EOFError, NotImplementedError, RuntimeError, OSError) as exc:
        raise ValueError(f"it can't be read ({type(exc).__name__})") from None
    except Exception as exc:  # zlib.error and friends
        if isinstance(exc, ValueError):
            raise
        raise ValueError(f"it can't be read ({type(exc).__name__})") from None


def _manifest(b: bytes) -> ApkInfo:
    kind, head, total = struct.unpack_from("<HHI", b, 0)
    if kind != _XML:
        raise ValueError("its manifest isn't compiled Android XML")
    strings: list[str] = []
    ids: tuple[int, ...] = ()
    root: dict[str, str | int] = {}
    min_sdk = 1
    permissions: list[str] = []
    at, end = head, min(total, len(b))
    while at + 8 <= end:
        kind, head, size = struct.unpack_from("<HHI", b, at)
        if size < 8 or at + size > end:
            raise ValueError("its manifest is damaged")
        if kind == _STRINGS:
            strings = _strings(b, at)
        elif kind == _IDS:
            ids = struct.unpack_from(f"<{(size - head) // 4}I", b, at + head)
        elif kind == _START:
            tag, attrs = _tag(b, at + head, strings, ids)
            if tag == "manifest" and not root:
                root = attrs
            elif tag == "uses-sdk" and isinstance(attrs.get("minSdkVersion"), int):
                min_sdk = int(attrs["minSdkVersion"])
            elif tag.startswith("uses-permission") and attrs.get("name"):
                permissions.append(str(attrs["name"])[:200])
        at += size
    package, code = root.get("package"), root.get("versionCode")
    if not isinstance(package, str) or len(package) > 200 or not PACKAGE.fullmatch(package):
        raise ValueError("its manifest has no usable package name")
    if not isinstance(code, int) or code < 1:
        raise ValueError("its manifest has no versionCode")
    major = root.get("versionCodeMajor")
    if isinstance(major, int) and major:
        raise ValueError("it uses versionCodeMajor, which the hub doesn't read")
    name = root.get("versionName")
    return ApkInfo(package, code, (name if isinstance(name, str) else str(code))[:80], min_sdk,
                   tuple(dict.fromkeys(permissions)))


def _tag(b: bytes, at: int, strings: list[str], ids: tuple[int, ...]) -> tuple[str, dict[str, str | int]]:
    _ns, name, start, size, count = struct.unpack_from("<IIHHH", b, at)
    attrs: dict[str, str | int] = {}
    for i in range(count):
        _ans, key, raw, _sz, _zero, kind, value = struct.unpack_from("<IIIHBBI", b, at + start + i * size)
        label = _ATTRS.get(ids[key]) if key < len(ids) else strings[key]
        if label is None or (key >= len(ids) and label != "package"):
            continue
        if kind == _TYPE_STRING or raw != _NONE:
            attrs[label] = strings[value if kind == _TYPE_STRING else raw]
        elif kind in _TYPE_INTS:
            attrs[label] = value
    return strings[name], attrs


def _strings(b: bytes, at: int) -> list[str]:
    _kind, head, _size, count, _styles, flags, start, _s = struct.unpack_from("<HHIIIIII", b, at)
    utf8 = bool(flags & 0x100)
    if count > len(b) // 4:
        raise ValueError("its manifest is damaged")
    out = []
    for off in struct.unpack_from(f"<{count}I", b, at + head):
        o = at + start + off
        if utf8:
            o += 2 if b[o] & 0x80 else 1  # length in characters, not needed
            n = b[o]
            o += 1
            if n & 0x80:
                n = ((n & 0x7F) << 8) | b[o]
                o += 1
            out.append(b[o:o + n].decode("utf-8", "replace"))
        else:
            n = struct.unpack_from("<H", b, o)[0]
            o += 2
            if n & 0x8000:
                n = ((n & 0x7FFF) << 16) | struct.unpack_from("<H", b, o)[0]
                o += 2
            out.append(b[o:o + 2 * n].decode("utf-16-le", "replace"))
    return out
