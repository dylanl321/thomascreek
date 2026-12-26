"""The hub's Python code in one file, so a restart doesn't open thousands of small ones.

The container image lives on the NAS's hard-disk pool. Starting the hub loads about 4,800 modules (3,800 of them the
Claude SDK), and Python looks up, opens and reads a file for each. When they weren't in the NAS's memory, that was
thousands of seeks on a busy disk: 4.5 minutes from the container's start to the hub's first log line (Dec 26 2026).

The image build writes the modules' compiled code one after another into a bundle (`python startbundle.py libs|hub
FILE`), which the disk reads in one go. `install` puts a finder before Python's own path search. Everything else about
a module stays as it was: its `__file__`, its data files, its source for tracebacks. A module that isn't in a bundle
(C extensions, for one), or that changed after the bundle was written, loads the usual way, and so does everything
when there is no bundle (tests, a checkout).

Changed after: a library whose version is no longer the installed one (its `.dist-info` folder), or a file of the hub
whose size or time differ from the bundled one (the NAS app mounts its own file over one of them).

Only the standard library is imported here: the image build runs this file by its path, before the hub is installed.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import marshal
import os
import struct
import sys
import sysconfig
from pathlib import Path
from typing import Any, Iterator

ENV = "HUB_START_BUNDLES"  # the folder with the bundles, set in the Dockerfile
SUFFIX = ".bundle"
HEAD = struct.Struct("<8sI")  # Python's bytecode magic, the index's length
SKIP_DIRS = {"__pycache__", "test", "tests", "idlelib", "lib2to3", "tkinter", "turtledemo", "ensurepip",
             "site-packages", "dist-packages"}
SKIP_LIBS = {"pip", "setuptools", "wheel", "pkg_resources", "yt_dlp", "yt_dlp_ejs"}  # not used by the hub's process

STATE: dict[str, int] = {"modules": 0, "served": 0}  # read by hub/startlog.py


def _magic() -> bytes:
    return importlib.util.MAGIC_NUMBER.ljust(8, b"\0")


# -- writing, in the image build ----------------------------------------------------------------------------------
def _code(path: Path) -> bytes | None:
    """The module's code, marshalled: from its .pyc when that is current, else compiled."""
    st = path.stat()
    try:
        raw = Path(importlib.util.cache_from_source(str(path))).read_bytes()
        flags, mtime, size = struct.unpack("<III", raw[4:16])
        if raw[:4] == importlib.util.MAGIC_NUMBER and (flags, mtime, size) == (0, int(st.st_mtime) & 0xFFFFFFFF,
                                                                               st.st_size & 0xFFFFFFFF):
            return raw[16:]
    except (OSError, struct.error):
        pass
    try:
        return marshal.dumps(compile(path.read_bytes(), str(path), "exec", dont_inherit=True))
    except (SyntaxError, ValueError):  # a template or a file for another Python: the usual way says so if it's used
        return None


def _modules(root: Path, base: Path) -> Iterator[tuple[str, Path, bool]]:
    """Every (name, file, is a package) under `root`, named from `base`. Only real packages below the top."""
    for entry in sorted(root.iterdir()):
        if entry.is_dir():
            if entry.name not in SKIP_DIRS and (entry / "__init__.py").exists():
                yield from _modules(entry, base)
        elif entry.suffix == ".py":
            package = entry.name == "__init__.py"
            parts = (entry.parent if package else entry.with_suffix("")).relative_to(base).parts
            if parts and all(p.isidentifier() for p in parts):
                yield ".".join(parts), entry, package


def _owners(site: Path) -> dict[str, str]:
    """Top-level module -> the `.dist-info` folder of the library it came with."""
    out: dict[str, str] = {}
    for info in site.glob("*.dist-info"):
        try:
            lines = (info / "RECORD").read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            top = line.split(",", 1)[0].split("/", 1)[0]
            if top and top != info.name and top != "..":
                out[top.removesuffix(".py")] = info.name
    return out


def write(target: Path, modules: Iterator[tuple[str, Path, bool]], owners: dict[str, str] | None = None,
          check: bool = False) -> int:
    """Write a bundle. `owners`: leave out modules no library owns, and note whose each one is. `check`: note each
    source's size and time, compared again at import."""
    index: dict[str, list[Any]] = {}
    blobs: list[bytes] = []
    at = 0
    for name, path, package in modules:
        owner = None
        if owners is not None:
            owner = owners.get(name.split(".", 1)[0])
            if owner is None:
                continue
        blob = _code(path)
        if blob is None:
            continue
        st = path.stat()
        index[name] = [str(path), package, at, len(blob), owner, [st.st_size, int(st.st_mtime)] if check else None]
        blobs.append(blob)
        at += len(blob)
    head = json.dumps(index, separators=(",", ":")).encode()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as fh:
        fh.write(HEAD.pack(_magic(), len(head)))
        fh.write(head)
        fh.writelines(blobs)
    return len(index)


def write_libs(folder: Path) -> int:
    """The standard library and the installed libraries. Run in the image layer that is kept between builds."""
    std, site = Path(sysconfig.get_path("stdlib")), Path(sysconfig.get_path("purelib"))
    libs = (m for m in _modules(site, site) if m[0].split(".", 1)[0] not in SKIP_LIBS | {"hub"})
    return write(folder / f"std{SUFFIX}", _modules(std, std)) + write(folder / f"libs{SUFFIX}", libs, _owners(site))


def write_hub(folder: Path) -> int:
    """The hub itself, as installed."""
    site = Path(sysconfig.get_path("purelib"))
    return write(folder / f"hub{SUFFIX}", _modules(site / "hub", site), check=True)


# -- reading, in the hub ------------------------------------------------------------------------------------------
class _Loader(importlib.machinery.SourceFileLoader):
    """Python's own loader for a source file, with the code taken from the bundle."""

    def __init__(self, name: str, path: str, fd: int, at: int, size: int):
        super().__init__(name, path)
        self._where = (fd, at, size)

    def get_code(self, fullname: str) -> Any:
        fd, at, size = self._where
        try:
            code = marshal.loads(os.pread(fd, size, at))
        except (OSError, ValueError, EOFError, TypeError):
            return super().get_code(fullname)
        STATE["served"] += 1
        return code


class Finder:
    def __init__(self, path: Path):
        self._fd = os.open(path, os.O_RDONLY)
        try:
            magic, length = HEAD.unpack(os.pread(self._fd, HEAD.size, 0))
            if magic != _magic():
                raise ValueError("written by another Python")
            index: dict[str, list[Any]] = json.loads(os.pread(self._fd, length, HEAD.size))
            self._base = HEAD.size + length
            owned = {row[4] for row in index.values() if row[4]}
            if owned:  # one look at the folder, rather than one at each file
                gone = owned - set(os.listdir(sysconfig.get_path("purelib")))
                index = {name: row for name, row in index.items() if row[4] not in gone}
        except Exception:
            os.close(self._fd)
            raise
        self.index = index

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> importlib.machinery.ModuleSpec | None:
        row = self.index.get(name)
        if row is None:
            return None
        file, package, at, size, _owner, stamp = row
        if stamp is not None:
            try:
                st = os.stat(file)
            except OSError:
                return None
            if [st.st_size, int(st.st_mtime)] != stamp:
                return None
        loader = _Loader(name, file, self._fd, self._base + at, size)
        return importlib.util.spec_from_file_location(
            name, file, loader=loader, submodule_search_locations=[os.path.dirname(file)] if package else None)


def install(folder: str | None = None) -> int:
    """Use the bundles in `folder`, if there are any. How many modules they hold. Never raises: without them the hub
    starts as it always did, only slower."""
    folder = folder or os.environ.get(ENV)
    if not folder or any(isinstance(f, Finder) for f in sys.meta_path):
        return 0
    found = 0
    for path in sorted(Path(folder).glob(f"*{SUFFIX}")):
        try:
            finder = Finder(path)
        except Exception as exc:  # noqa: BLE001 - logging isn't set up yet, and stderr is the container's log
            print(f"start bundle {path.name} not used ({type(exc).__name__}: {exc})", file=sys.stderr)
            continue
        # Before the path search, after the modules built into Python.
        place = next((i for i, f in enumerate(sys.meta_path) if f is importlib.machinery.PathFinder),
                     len(sys.meta_path))
        sys.meta_path.insert(place, finder)  # type: ignore[arg-type]
        found += len(finder.index)
    STATE["modules"] = found
    return found


if __name__ == "__main__":
    print(f"{ {'libs': write_libs, 'hub': write_hub}[sys.argv[1]](Path(sys.argv[2])) } modules")
