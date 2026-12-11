"""Ambiance as an Android TV's own screen saver (Dylan, Dec 11 2026: "Allow ambiance videos to play as the screen
saver for the tv").

Thomas Creek TV carries a screen saver (`com.ipvio.stream.TcDream`, a DreamService) that loops the TV's idle scene
from `/v1/ambient` behind a clock. Android TV lists it under Screen saver; Google TV hides third-party screen savers
from its settings, so the hub sets it over network debugging when the TV is on its box list:

    settings put secure screensaver_components <package>/com.ipvio.stream.TcDream
    settings put secure screensaver_enabled 1

The TV's idle settings decide (`idle.screensaver`, on by default, per TV or house-wide, `PUT /v1/ambient/idle`). The
screen saver the TV had before is kept on the TV record (`screensaver_state.previous`) and put back when it is turned
off. Nothing is set before the TV runs a build that has the screen saver: the hub asks the TV's package manager first.

Runs when the idle settings change and when a TV reports a new app build. Never raises.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

log = logging.getLogger(__name__)

DREAM = "com.ipvio.stream.TcDream"
DREAM_ACTION = "android.service.dreams.DreamService"
_jobs: set[asyncio.Task[Any]] = set()


def wanted(h: Any, install_id: str) -> bool:
    settings = h.ambient.scenes.idle(install_id)
    return bool(settings.get("enabled")) and bool(settings.get("screensaver", True))


def start(h: Any, install_id: str) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(apply(h, install_id))
    _jobs.add(task)
    task.add_done_callback(_jobs.discard)


def start_all(h: Any) -> None:
    """House-wide idle settings changed: every Android TV the hub can reach."""
    for install_id, tv in (h.tv_app.tvs() or {}).items():
        if _box(h, tv):
            start(h, install_id)


def after_install(h: Any, install_id: str, version_before: object) -> bool:
    """A TV that now runs another build may have the screen saver for the first time."""
    tv = h.tv_app.tvs().get(install_id) or {}
    now = tv.get("app_version")
    if not now or now == version_before or not _box(h, tv):
        return False
    start(h, install_id)
    return True


async def apply(h: Any, install_id: str) -> dict[str, Any]:
    try:
        return await _apply(h, install_id)
    except Exception as exc:  # noqa: BLE001 - background work reports, it doesn't crash the hub
        log.warning("tvscreensaver: %s: %s", install_id, exc)
        return _note(h, install_id, on=None, note="The hub couldn't reach this TV over network debugging.")


async def _apply(h: Any, install_id: str) -> dict[str, Any]:
    tv = h.tv_app.tvs().get(install_id) or {}
    ip = _box(h, tv)
    if ip is None:
        return _note(h, install_id, on=None, note="Pick Thomas Creek under Screen saver in the TV's settings.")
    refreshed = await h.tv_app.refresh_box(ip)
    if refreshed.get("state") != "ok":
        return _note(h, install_id, on=None, note="The TV didn't answer over network debugging.")
    adb = h.tv_app.adb
    serial = h.tv_app._serial(ip)
    component = f"{h.tv_app.cfg.package}/{DREAM}"
    get = ["-s", serial, "shell", "settings", "get", "secure", "screensaver_components"]
    current = (await adb.run(get, 15)).out.strip()
    current = "" if current == "null" else current
    previous = (tv.get("screensaver_state") or {}).get("previous")
    if wanted(h, install_id):
        query = ["-s", serial, "shell", "cmd", "package", "query-services", "--brief", "-a", DREAM_ACTION]
        listed = await adb.run(query, 15)
        if component not in listed.out:
            return _note(h, install_id, on=False, note="This TV's app build has no ambiance screen saver yet.",
                         previous=previous)
        if current != component:
            if current:
                previous = current
            await adb.run(["-s", serial, "shell", "settings", "put", "secure", "screensaver_components", component], 15)
        await adb.run(["-s", serial, "shell", "settings", "put", "secure", "screensaver_enabled", "1"], 15)
        check = (await adb.run(get, 15)).out
        on = component in check
        return _note(h, install_id, on=on, previous=previous,
                     note="Ambiance is the TV's screen saver." if on else "The TV didn't take the screen saver.")
    if current == component:
        if previous:
            await adb.run(["-s", serial, "shell", "settings", "put", "secure", "screensaver_components", previous], 15)
        else:
            await adb.run(["-s", serial, "shell", "settings", "delete", "secure", "screensaver_components"], 15)
    return _note(h, install_id, on=False, previous=previous, note="The TV's own screen saver is back.")


def _box(h: Any, tv: dict[str, Any]) -> str | None:
    ip = tv.get("ip")
    if ip and ip in h.tv_app.boxes():
        return str(ip)
    return None


def _note(h: Any, install_id: str, *, on: bool | None, note: str, previous: str | None = None) -> dict[str, Any]:
    tvs = h.tv_app.tvs()
    tv = tvs.get(install_id)
    state: dict[str, Any] = {"on": on, "note": note, "at": time.time()}
    keep = previous or ((tv or {}).get("screensaver_state") or {}).get("previous")
    if keep:
        state["previous"] = keep
    if tv is not None:
        tv["screensaver_state"] = state
        tvs[install_id] = tv
        h.tv_app._save_tvs(tvs)
    return state
