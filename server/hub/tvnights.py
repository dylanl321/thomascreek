"""The hub installs the newest Thomas Creek TV build on Android TVs at night, over network debugging.

The app's own overnight update (hub/tvupdate.py) needs the app running between 1 and 6, and before Android 12 Android
asks on the screen every time, so nothing happened: on Dec 28 2026 five TVs were up to a dozen builds behind.

Every 15 minutes in the window the hub looks at each approved Android TV that is behind. It only knocks where network
debugging has worked before (`tvapp.links`, kept by Adb.connect): a TV that never allowed the hub would put its Allow
question on the screen. The build goes on while the TV is asleep or another app is in front; nothing is woken or
opened. A refused install is not tried again that night. One that went on but left the TV reporting its old build is
tried again the next night. An admin switches it off for one TV on its page.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from . import tvfleet, tvstate, tvupdate
from .tvapp_common import KV_LINKS

log = logging.getLogger("hub.tvnights")
KV = "tvapp.nights"
EVERY_S = 900
SETTLED_S = 600  # a report this long after an install comes from the build that is on the TV
RETRY_S = 12 * 3600
OFF = "Updates are off for this TV."
NO_LINK = "The hub has no way in. Turn on network debugging on the TV and press Allow once."
ABOUT = "Or open Settings, About on the TV and press Install."
ABOUT_FROM = 52  # the first build (tc.N) with that button


def tried(h: Any) -> dict[str, dict[str, Any]]:
    raw = h.db.kv_get(KV)
    return dict(raw) if isinstance(raw, dict) else {}


def _links(h: Any) -> dict[str, Any]:
    raw = h.db.kv_get(KV_LINKS)
    return raw if isinstance(raw, dict) else {}


def _off(h: Any, tv: dict[str, Any]) -> bool:
    """Switched off on the TV's page, or its box was told not to update by itself."""
    box = h.tv_app.boxes().get(tv.get("ip") or "")
    return bool(tv.get("updates_off")) or (box is not None and not box.get("auto"))


def _way_in(h: Any, tv: dict[str, Any]) -> bool:
    ip = tv.get("ip") or ""
    return ip in _links(h) or (h.tv_app.boxes().get(ip) or {}).get("state") == "ok"


def _wanted(h: Any, install_id: str) -> int:
    """The build this TV should run: the newest, or an older one while a rollout holds it back. 0 for none."""
    offered = tvfleet.offered_version(h, install_id)
    return int((h.tv_app.latest() or {}).get("versionCode") or 0) if offered is None else offered


def unopened(h: Any, install_id: str, tv: dict[str, Any], report: dict[str, Any]) -> bool:
    """The build this TV should run is on it, but its app hasn't been heard from since, so the old one still shows.
    False once the TV named a build well after the install: [tvstate.behind] then says whether it took."""
    row = tried(h).get(install_id) or {}
    if row.get("state") != "installed" or row.get("code") != _wanted(h, install_id):
        return False
    return tvstate.version(tv, report)[1] < float(row.get("at") or 0) + SETTLED_S


def _no_way_in(tv: dict[str, Any]) -> str:
    return f"{NO_LINK} {ABOUT}" if (tvstate._tc(tv.get("app_version")) or 0) >= ABOUT_FROM else NO_LINK


def note(h: Any, install_id: str, tv: dict[str, Any]) -> str:
    """Why a TV that is behind hasn't been updated, for the TVs pages. Empty when it simply waits for tonight."""
    if _off(h, tv):
        return OFF
    code = _wanted(h, install_id)
    row = tried(h).get(install_id) or {}
    if row.get("code") == code and row["state"] == "installed" and not unopened(
            h, install_id, tv, tvfleet._devices(h).get(install_id) or {}):
        return (f"The hub put the new build on it ({tvstate.ago(row.get('at'), time.time())}), but the TV still "
                "reports the old one. It tries again tonight.")
    if row.get("code") == code and (row["state"] != "offline" or _way_in(h, tv)):
        return f"{row['message']} ({tvstate.ago(row.get('at'), time.time())})"
    if _way_in(h, tv):
        return ""
    said = tvupdate.blocked(h.tv_app).get(install_id) or {}
    if said.get("version_code") == code:
        return f"{tvupdate.BLOCKED[said['blocked']]} {_no_way_in(tv)}"
    return _no_way_in(tv)


class Nights:
    def __init__(self, h: Any):
        self.h = h
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self.h.tv_app.cfg.enabled and self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(EVERY_S)
            try:
                if self.h.tv_app.in_update_window():
                    await self.run()
            except Exception as exc:  # noqa: BLE001
                log.warning("tv nights: %s", type(exc).__name__)

    def due(self, now: float) -> list[tuple[str, int]]:
        """(TV, build) for each TV to try now."""
        h, out = self.h, []
        before = tried(h)
        reports = tvfleet._devices(h)
        for install_id, tv in h.tv_app.tvs().items():
            report = reports.get(install_id) or {}
            if tv.get("status") != "approved" or not tv.get("ip") or tvstate.is_test(tv, report):
                continue
            if not tvstate.behind(h, tv, tvstate.is_apple(tv, report), report) or _off(h, tv) or not _way_in(h, tv):
                continue
            code = _wanted(h, install_id)
            if code <= 0 or not h.tv_app.apk_path(code).is_file():
                continue
            row = before.get(install_id) or {}
            if row.get("code") == code and (unopened(h, install_id, tv, report) or (
                    row["state"] in ("installed", "failed", "needs_allow")
                    and now - float(row.get("at") or 0) < RETRY_S)):
                continue
            out.append((install_id, code))
        return out

    async def run(self, now: float | None = None) -> None:
        if not self.h.tv_app.adb.available:
            return
        for install_id, code in self.due(time.time() if now is None else now):
            try:
                state, message = await self._one(install_id, code)
            except Exception as exc:  # noqa: BLE001 - one TV never stops the others
                log.warning("tv nights: %s", type(exc).__name__)
                state, message = "failed", "The overnight update hit an error on the hub."
            rows = {k: v for k, v in tried(self.h).items() if k in self.h.tv_app.tvs()}
            rows[install_id] = {"code": code, "state": state, "message": message, "at": time.time()}
            self.h.db.kv_set(KV, rows)

    async def _one(self, install_id: str, code: int) -> tuple[str, str]:
        app = self.h.tv_app
        ip, package = app.tvs()[install_id]["ip"], app.cfg.package
        serial, state = await app.reach(ip)
        if state == "needs_allow":
            # Its question is on the screen now, or was. Don't knock again until someone pressed Allow.
            links = dict(_links(self.h))
            links.pop(ip, None)
            self.h.db.kv_set(KV_LINKS, links)
            return state, "The TV asks to allow debugging again. Press Allow on it, with Always allow ticked."
        if serial is None:
            return "offline", "The TV didn't answer last night. It may be unplugged, or network debugging is off."
        have = await app.adb.installed_version(serial, package)
        if have is None:
            return "failed", "Thomas Creek TV isn't installed at the address the hub knows for this TV."
        if have >= code:
            return "installed", "The new build is on it. It counts here once the app is opened."
        if await app.adb.awake(serial) and await app.adb.in_foreground(serial, package):
            return "on_screen", "The app was on screen when the hub tried last night. It tries again tonight."
        result = await app.adb.install(serial, app.apk_path(code))
        ok = result.code == 0 and "Success" in result.out
        self.h.db.log("tvapp.install", "ok" if ok else "error", target=install_id,
                      params={"code": code, "why": "night"}, detail=None if ok else result.out[-200:], source="hub")
        if ok:
            return "installed", "Updated overnight. It counts here once the app is opened."
        found = re.search(r"INSTALL_[A-Z_]+", result.out)
        return "failed", f"The TV refused the update{f' ({found.group(0)})' if found else ''}."
