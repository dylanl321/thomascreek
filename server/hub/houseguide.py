"""The house guide in the family app, also with no internet (Dec 2026).

The guide is a small web site of its own (photos, breakers, "what is broken?" steps). It lives outside the house, so
when the internet is down nobody can open it, which is when it is needed most. The hub keeps a copy: it reads the
site's `files.json` (every page file with its SHA-256), stores each file under its hash, and hands phones the same
list. A phone then keeps its own copy. What people typed on the site (breaker names, answers) is read through here
too, and the last copy is served while the site can't be reached.

The site's address is a hub setting (`house_guide.url`), never in the repository or a log line.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

from .adapters.base import Adapter, AdapterError
from .config import ServiceConfig

log = logging.getLogger("hub.houseguide")

FILE = re.compile(r"(?:[a-z]+/)?[A-Za-z0-9_-]+\.(?:html|js|css|json|jpg|png|webp)")
SHA = re.compile(r"[0-9a-f]{64}")
ITEM = re.compile(r"(answers|links|edits)/[A-Za-z0-9-]{1,64}")
LIST_TTL_S = 300.0
RETRY_S = 30.0          # after a failure, saved copies are served this long before the site is asked again
MIRROR_EVERY_S = 1800.0
MAX_FILE = 20 << 20
MAX_FILES = 600
MAX_ITEM = 20_000
# Addresses and sign-in pages of the house's devices, cameras included. Only grown-ups get this file.
GROWN_UPS_ONLY = frozenset({"addresses.json"})


class GuideError(Exception):
    def __init__(self, status: int, error: str, message: str):
        super().__init__(message)
        self.status, self.error, self.message = status, error, message


def clean_list(body: Any) -> dict[str, tuple[str, int]]:
    """The site's file list with only names, hashes and sizes the hub accepts. Empty when it isn't a file list."""
    files = body.get("files") if isinstance(body, dict) else None
    out: dict[str, tuple[str, int]] = {}
    for name, v in (files.items() if isinstance(files, dict) else ()):
        if not (isinstance(v, list) and len(v) == 2 and isinstance(v[0], str) and isinstance(v[1], int)):
            return {}
        if not FILE.fullmatch(name) or not SHA.fullmatch(v[0]) or not 0 < v[1] <= MAX_FILE:
            return {}
        out[name] = (v[0], v[1])
    return out if "index.html" in out and len(out) <= MAX_FILES else {}


class HouseGuide(Adapter):
    name = "house_guide"
    title = "House guide"

    def __init__(self, cfg: ServiceConfig, vault: Any, folder: Path):
        super().__init__(cfg, vault)
        self.folder = folder
        self._files: dict[str, tuple[str, int]] = {}
        self._listed = float("-inf")
        self._down_until = 0.0
        self._lock = asyncio.Lock()
        self._fetching: dict[str, asyncio.Lock] = {}
        self._fetching_refs: dict[str, int] = {}

    # -- the saved copy -------------------------------------------------------------------------------------
    def _write(self, name: str, data: bytes) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.folder / f"{name}.new"
        tmp.write_bytes(data)
        os.replace(tmp, self.folder / name)

    def _read(self, name: str) -> bytes | None:
        try:
            return (self.folder / name).read_bytes()
        except OSError:
            return None

    def _saved_list(self) -> dict[str, tuple[str, int]]:
        try:
            return clean_list(json.loads(self._read("files.json") or b"{}"))
        except ValueError:
            return {}

    async def _site(self, path: str) -> bytes:
        """One read from the site, skipped for a moment after it failed so an outage never slows a phone down."""
        if time.monotonic() < self._down_until:
            raise GuideError(503, "guide_away", "The house guide can't be reached right now")
        try:
            return (await self.request("GET", path)).content
        except AdapterError:
            self._down_until = time.monotonic() + RETRY_S
            raise GuideError(503, "guide_away", "The house guide can't be reached right now") from None

    # -- what a phone asks for ------------------------------------------------------------------------------
    async def listing(self, grown_up: bool = True) -> dict[str, Any]:
        """Every file this person may have, with its hash. `version` changes when any of them does."""
        async with self._lock:
            if not self._files or time.monotonic() - self._listed > LIST_TTL_S:
                try:
                    raw = await self._site("/files.json")
                    files = clean_list(json.loads(raw))
                    if not files:
                        raise ValueError("not a file list")
                    if files != self._files:
                        await asyncio.to_thread(self._write, "files.json", raw)
                    self._files, self._listed = files, time.monotonic()
                except (GuideError, ValueError) as exc:
                    log.info("house guide list: %s", type(exc).__name__)
                    self._files = self._files or await asyncio.to_thread(self._saved_list)
            if not self._files:
                raise GuideError(503, "guide_away", "The house guide can't be reached right now")
            files = self._files
        items = [{"path": n, "sha": sha, "bytes": size} for n, (sha, size) in sorted(files.items())
                 if grown_up or n not in GROWN_UPS_ONLY]
        version = hashlib.sha256(json.dumps(items).encode()).hexdigest()[:16]
        return {"title": self.title, "version": version, "bytes": sum(i["bytes"] for i in items), "files": items}

    async def file(self, sha: str, grown_up: bool = True) -> tuple[bytes, str]:
        """One listed file by its hash, and its name. Checked against the hash before it is kept or handed out."""
        if not self._files:
            await self.listing()
        name = next((n for n, (h, _) in self._files.items()
                     if h == sha and (grown_up or n not in GROWN_UPS_ONLY)), None)
        if name is None:
            raise GuideError(404, "not_found", "That page is not in the house guide any more")
        lock = self._fetching.setdefault(sha, asyncio.Lock())
        self._fetching_refs[sha] = self._fetching_refs.get(sha, 0) + 1
        try:
            async with lock:
                data = await asyncio.to_thread(self._read, sha)
                if data is None or hashlib.sha256(data).hexdigest() != sha:
                    data = await self._site("/" + name)
                    if hashlib.sha256(data).hexdigest() != sha:
                        self._listed = float("-inf")  # the site changed since the list was read
                        raise GuideError(409, "changed", "The house guide was just updated. Try again.")
                    await asyncio.to_thread(self._write, sha, data)
        finally:
            left = self._fetching_refs.get(sha, 1) - 1
            if left <= 0:
                self._fetching_refs.pop(sha, None)
                self._fetching.pop(sha, None)
            else:
                self._fetching_refs[sha] = left
        return data, name

    async def mirror(self) -> None:
        """Every file on the hub's own disk, so a phone can fetch the guide while the internet is down."""
        if not self.enabled:
            return
        for i in (await self.listing())["files"]:
            await self.file(i["sha"])
        await asyncio.to_thread(self._tidy, {h for h, _ in self._files.values()})

    def _tidy(self, keep: set[str]) -> None:
        for f in self.folder.iterdir():
            if SHA.fullmatch(f.name) and f.name not in keep:
                f.unlink(missing_ok=True)

    async def notes(self) -> dict[str, Any]:
        """What people typed on the site: questions, answers, wires drawn, breaker names."""
        try:
            raw = await self._site("/api/db")
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError("not notes")
            await asyncio.to_thread(self._write, "notes.json", raw)
            return {"live": True, "notes": body}
        except (GuideError, ValueError):
            saved = await asyncio.to_thread(self._read, "notes.json")
            if saved is None:
                raise GuideError(503, "guide_away", "The house guide can't be reached right now") from None
            return {"live": False, "notes": json.loads(saved)}

    async def change(self, item: str, value: dict[str, Any] | None) -> None:
        """Save one answer, wire or breaker name on the site, or take it away (`value` None)."""
        if not ITEM.fullmatch(item):
            raise GuideError(404, "not_found", "The house guide has no such place to save to")
        if value is not None and len(json.dumps(value)) > MAX_ITEM:
            raise GuideError(400, "too_long", "That is too long to save")
        try:
            if value is None:
                await self.request("DELETE", "/api/db/" + item)
            else:
                await self.request("PUT", "/api/db/" + item, json=value)
        except AdapterError:
            raise GuideError(503, "not_saved", "Not saved. The house guide can't be reached right now") from None


async def loop(guide: HouseGuide) -> None:
    """Keeps the hub's copy current. A site that can't be reached is simply tried again next time."""
    while guide.enabled:
        try:
            await guide.mirror()
        except (GuideError, OSError) as exc:
            log.info("house guide copy: %s", type(exc).__name__)
        await asyncio.sleep(MIRROR_EVERY_S)
