"""The family's own pictures for the wall tablets' backgrounds, photo frames and screensaver (Dec 2026).

Uploaded on the Wall tablets page and kept as files in the hub's data folder, named by their content, so the same
picture twice is one file. Only the household's own devices read them (`GET /v1/wall/photos/{id}`); nothing is sent
anywhere else. The page makes a picture tablet-sized before it sends it, which also drops where it was taken.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

MAX_BYTES = 15 * 1024 * 1024
MAX_PHOTOS = 200
ID_RE = re.compile(r"^[0-9a-f]{16}$")
TYPES = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


class PhotoError(Exception):
    pass


def folder(h: Any) -> Path:
    path = h.db._path
    return (Path(path).parent if path != ":memory:" else Path("/tmp")) / "wall_photos"


def kind(raw: bytes) -> str | None:
    if raw[:3] == b"\xff\xd8\xff":
        return "jpg"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    return None


def files(h: Any) -> dict[str, Path]:
    """{id: file}, newest first."""
    d = folder(h)
    if not d.is_dir():
        return {}
    rows = [p for p in d.iterdir() if ID_RE.match(p.stem) and p.suffix[1:] in TYPES]
    return {p.stem: p for p in sorted(rows, key=lambda p: (-p.stat().st_mtime, p.stem))}


def add(h: Any, raw: bytes) -> str:
    ext = kind(raw)
    if ext is None:
        raise PhotoError("That isn't a JPEG, PNG or WebP picture")
    if len(raw) > MAX_BYTES:
        raise PhotoError("That picture is over 15 MB")
    pid = hashlib.sha256(raw).hexdigest()[:16]
    have = files(h)
    if pid in have:
        return pid
    if len(have) >= MAX_PHOTOS:
        raise PhotoError(f"The hub keeps {MAX_PHOTOS} wall photos. Remove a few first.")
    d = folder(h)
    d.mkdir(parents=True, exist_ok=True)
    part = d / f"{pid}.part"
    part.write_bytes(raw)
    part.rename(d / f"{pid}.{ext}")
    return pid


def remove(h: Any, pid: str) -> bool:
    path = files(h).get(pid)
    if path is None:
        return False
    path.unlink(missing_ok=True)
    return True


def paths(h: Any, want: Any = None) -> list[str]:
    """Where a tablet reads the chosen pictures, in the order chosen; every picture when none are chosen."""
    have = files(h)
    ids = [i for i in want if i in have] if isinstance(want, list) and want else list(have)
    return [f"/v1/wall/photos/{i}" for i in ids]
