"""Launcher: a TV that starts in Thomas Creek TV as its home screen, optionally signed in as one person, with the
apps the hub lists as tiles. Any TV can use it; a child's TV usually also turns on the guard.

Per TV, stored on the TV record under `launcher`:
    {"on": bool, "person_id": str | None, "apps": [package, ...], "guard": bool}

`apps` is the ordered tile row (empty: every app on the TV). With `guard` on, they are also the only other
apps that TV may open: anything else that comes to the front sends the TV home. The guard needs a list.

What the hub does over network debugging when a box at the TV's address is on its list:
  on:  allow Usage access, display over other apps (so the Usage-access fallback may open the app from the
       background) and WRITE_SECURE_SETTINGS (so the app puts its own guard back after an update, a force stop
       or a restart, without waiting for the hub), then
       wait for the app to enable its own HOME alias (Android 10+ refuses `pm enable` of one component
       from the shell, so only the app can, once it has the new config), make it the home screen
       (remembering the previous one), allow Usage access and turn on the app's accessibility guard
       (window changes only, no screen content). The guard sends the TV's own launcher back to Thomas
       Creek TV on TVs whose Home button ignores the default, and with `guard` it allows only `apps`.
  off: put the previous home screen back and turn the guard off. The app disables its alias itself.
Without network debugging the TV asks once on screen to become the home app, and the guard falls
back to Usage access when someone allowed it.

The TV reports the apps it can open (`POST /v1/tv/apps/installed`) so the admin page can offer them by name.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

log = logging.getLogger(__name__)

ALIAS = "com.ipvio.stream.Home"
GUARD = "com.thomascreek.tv.device.GuardService"
MAX_APPS = 40
MAX_INSTALLED = 200
_PKG = re.compile(r"[a-zA-Z][\w]*(\.[\w]+)+")
_jobs: set[asyncio.Task[Any]] = set()
# How long the hub waits for the TV to pick up the new config and enable its HOME alias.
ALIAS_WAIT_S = 60.0
ALIAS_POLL_S = 3.0
# Off, a pause, on again: Android marks a force-stopped accessibility service as crashed and does not start it
# just for being listed. It forgets that when it sees the service leave the list.
REBIND_PAUSE_S = 1.0
_rebind: set[str] = set()
REPAIR = "android.permission.WRITE_SECURE_SETTINGS"
# Home presses that ended on the TV's own home screen before the admin page mentions it.
MISSED_WARN = 3
SETUP_FLAGS = ("home", "guard", "usage", "overlay", "repair", "restricted", "fire_tv")
FIRE_TV = "Fire TV keeps its own home screen and lets no other app replace it. Thomas Creek TV stays one of its apps."


class LauncherError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def view(tv: dict[str, Any]) -> dict[str, Any]:
    """The launcher block for a TV record, filled with defaults."""
    raw = tv.get("launcher") or {}
    return {
        "on": bool(raw.get("on")),
        "person_id": raw.get("person_id") or None,
        "apps": [p for p in (raw.get("apps") or []) if isinstance(p, str) and _PKG.fullmatch(p)][:MAX_APPS],
        "guard": bool(raw.get("guard")),
    }


def config_block(tv: dict[str, Any]) -> dict[str, Any]:
    """What the TV gets in its config. Off is sent too, so a TV that was a launcher lets go."""
    block = view(tv)
    if not block["on"]:
        return {"on": False}
    return block


def allowed(tv: dict[str, Any]) -> list[str] | None:
    """The app list for `/v1/tv/apps` when the launcher is on, else None (the profile's usual list)."""
    block = view(tv)
    return block["apps"] if block["on"] and block["apps"] else None


def status(tv: dict[str, Any]) -> dict[str, Any]:
    """What the hub last managed to do on the box."""
    return dict(tv.get("launcher_state") or {})


def installed(tv: dict[str, Any]) -> list[dict[str, str]]:
    return list(tv.get("launchable") or [])


def clean_setup(raw: object) -> dict[str, Any]:
    """What a TV says about its own launcher set-up (`health.launcher_setup`): yes or no per part, and its Android
    level. Anything else is dropped."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {k: raw[k] for k in SETUP_FLAGS if isinstance(raw.get(k), bool)}
    sdk = raw.get("sdk")
    if isinstance(sdk, int) and not isinstance(sdk, bool) and 1 <= sdk <= 200:
        out["sdk"] = sdk
    return out


def reported(tv: dict[str, Any]) -> dict[str, Any]:
    health = tv.get("health")
    return clean_setup(health.get("launcher_setup")) if isinstance(health, dict) else {}


def fire_tv(tv: dict[str, Any]) -> bool:
    return reported(tv).get("fire_tv") is True


def setup(tv: dict[str, Any]) -> dict[str, Any]:
    """Whether this TV can be a launcher, and the one thing still missing, as a sentence every screen shows.

    `possible` is False on a Fire TV. `state` is ok, warn or bad; `line` is None when nothing needs saying."""
    report = reported(tv)
    if report.get("fire_tv"):
        return {"possible": False, "state": "warn", "line": FIRE_TV, "report": report}
    block = view(tv)
    if not block["on"]:
        return {"possible": True, "state": "ok", "line": None, "report": report}
    raw = tv.get("health")
    health: dict[str, Any] = raw if isinstance(raw, dict) else {}
    missed = health.get("launcher_home_missed")
    missed = missed if isinstance(missed, int) and not isinstance(missed, bool) else 0
    reach = bool(status(tv).get("adb"))
    line: str | None = None
    state = "ok"
    if report.get("guard") is False:
        state = "bad" if block["guard"] else "warn"
        if reach:
            line = "The Home-button helper is off on this TV. The hub is switching it back on."
        elif report.get("restricted"):
            line = ("The Home-button helper is off, and Android is holding its switch back. On the TV open Settings, "
                    "Apps, Thomas Creek TV, choose Allow restricted settings, then follow the steps the TV shows.")
        else:
            line = ("The Home-button helper is off, so Home opens the TV's own screen. The TV shows the steps to "
                    "switch it on under Accessibility.")
    elif missed >= MISSED_WARN:
        state = "warn"
        line = (f"Home reached the TV's own home screen {missed} times since the app last started. "
                "If it keeps happening after an update of the TV, tell the hub's owner.")
    elif report.get("guard") and report.get("repair") is False and not reach:
        state = "warn"
        line = ("The Home button works. After an app update the helper may need switching on again, because the "
                "hub can't reach this TV over network debugging to let the app repair it.")
    return {"possible": True, "state": state, "line": line, "report": report, "missed": missed}


def clean(body: dict[str, Any], people: list[dict[str, Any]]) -> dict[str, Any]:
    on = bool(body.get("on"))
    person_id = body.get("person_id") or None
    if person_id is not None:
        person_id = str(person_id)
        if not any(str(p.get("id")) == person_id for p in people):
            raise LauncherError(400, "That person isn't in the household.")
    apps: list[str] = []
    for name in body.get("apps") or []:
        text = str(name or "").strip()
        if not text:
            continue
        if not _PKG.fullmatch(text) or len(text) > 200:
            raise LauncherError(400, "That doesn't look like an app.")
        if text not in apps:
            apps.append(text)
    if len(apps) > MAX_APPS:
        raise LauncherError(400, f"A launcher shows up to {MAX_APPS} apps.")
    guard = bool(body.get("guard"))
    if on and guard and not apps:
        raise LauncherError(400, "Pick the apps this TV may open before turning on Only these apps.")
    return {"on": on, "person_id": person_id, "apps": apps, "guard": guard}


def set_launcher(h: Any, install_id: str, body: dict[str, Any], *, apply: bool = True) -> dict[str, Any]:
    """Save the launcher for one TV, tell the TV, and set the box's home screen in the background."""
    tvs = h.tv_app.tvs()
    tv = tvs.get(install_id)
    if tv is None or tv.get("status") != "approved":
        raise LauncherError(404, "That TV isn't in the house.")
    people = _people(h)
    block = clean(body, people)
    if block["on"] and fire_tv(tv):
        raise LauncherError(400, FIRE_TV)
    package = h.tv_app.cfg.package
    if block["apps"] and package in block["apps"]:
        block["apps"].remove(package)
    tv["launcher"] = block
    person = next((p for p in people if str(p.get("id")) == block["person_id"]), None)
    if block["on"] and person is not None:
        # A TV signed in as a child is a kids' TV everywhere on the hub: bedtime, rights, lists.
        tv["profile"] = "kids" if person.get("role") == "child" else tv.get("profile") or "adult"
    tvs[install_id] = tv
    h.tv_app._save_tvs(tvs)
    h.tv_app.bump_config(install_id)
    if apply:
        start_apply(h, install_id)
    return {**view(tv), "status": status(tv)}


def save_installed(h: Any, install_id: str, apps: Any) -> dict[str, Any]:
    """The apps a TV can open, as it reported them ({package, label})."""
    if not isinstance(apps, list):
        raise LauncherError(400, "Send the apps as a list.")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in apps[:MAX_INSTALLED]:
        if not isinstance(item, dict):
            continue
        pkg = str(item.get("package") or "").strip()
        if not _PKG.fullmatch(pkg) or pkg in seen or len(pkg) > 200:
            continue
        seen.add(pkg)
        label = str(item.get("label") or pkg).strip()[:60] or pkg
        out.append({"package": pkg, "label": label})
    out.sort(key=lambda a: a["label"].lower())
    tvs = h.tv_app.tvs()
    tv = tvs.get(install_id)
    if tv is None:
        raise LauncherError(404, "That TV isn't in the house.")
    tv["launchable"] = out
    tv["launchable_at"] = time.time()
    tvs[install_id] = tv
    h.tv_app._save_tvs(tvs)
    return {"ok": True, "count": len(out)}


# When the hub last set a box up again because the TV said its guard was off (install id -> monotonic seconds).
_guard_fix: dict[str, float] = {}
GUARD_RETRY_S = 600.0


def guard_off(h: Any, install_id: str, guard: object) -> bool:
    """A launcher TV that says its Home-button guard is off gets home and guard set again, at most every 10 minutes.

    Reinstalling the same build turns the accessibility guard off without a version change, so the TV's Home button
    opened Google TV again (office Hisense, tc.35 walkthrough 3, Nov 22 2026). The TV reports `launcher_guard`."""
    if guard is not False:
        return False
    tv = h.tv_app.tvs().get(install_id) or {}
    if not view(tv)["on"]:
        return False
    now = time.monotonic()
    if now - _guard_fix.get(install_id, -GUARD_RETRY_S) < GUARD_RETRY_S:
        return False
    _guard_fix[install_id] = now
    _rebind.add(install_id)
    log.info("tvlauncher: %s says its guard is off, setting home and guard again", install_id)
    start_apply(h, install_id)
    return True


def after_install(h: Any, install_id: str, version_before: object) -> bool:
    """A launcher TV that now runs another app build sets its home screen and guard again.

    Installing a build (an update, or a test build put back by hand) can leave the accessibility guard off, and the
    TV's own Home button then opens Google TV (office Hisense, Nov 22 2026, thomascreek-tv#180). The hub set the box
    up only when the launcher was saved, so it stayed that way. Returns whether a re-apply started."""
    tv = h.tv_app.tvs().get(install_id) or {}
    now = tv.get("app_version")
    if not now or not version_before or now == version_before or not view(tv)["on"]:
        return False
    log.info("tvlauncher: %s now runs %s, setting home and guard again", install_id, now)
    start_apply(h, install_id)
    return True


def start_apply(h: Any, install_id: str) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(apply_box(h, install_id))
    _jobs.add(task)
    task.add_done_callback(_jobs.discard)


def box_for(h: Any, tv: dict[str, Any]) -> str | None:
    ip = tv.get("ip")
    if ip and ip in h.tv_app.boxes():
        return str(ip)
    return None


async def apply_box(h: Any, install_id: str) -> dict[str, Any]:
    """Make the box match the launcher setting over network debugging. Never raises."""
    try:
        return await _apply_box(h, install_id)
    except Exception as exc:  # noqa: BLE001 - background work reports, it doesn't crash the hub
        log.warning("tvlauncher: %s: %s", install_id, exc)
        return _note(h, install_id, ok=False, note="The hub couldn't reach this TV over network debugging.")


async def _apply_box(h: Any, install_id: str) -> dict[str, Any]:
    tv = h.tv_app.tvs().get(install_id) or {}
    block = view(tv)
    ip = box_for(h, tv)
    if ip is None:
        note = ("The TV asks once to become the home app. For the Home button and the guard without asking, "
                "add this TV under Thomas Creek TVs so the hub can reach it.") if block["on"] else "Off."
        return _note(h, install_id, ok=block["on"] is False, note=note, adb=False)
    refreshed = await h.tv_app.refresh_box(ip)
    if refreshed.get("state") != "ok":
        return _note(h, install_id, ok=False, adb=True,
                     note="The TV didn't answer over network debugging. It will be set the next time it does.")
    adb = h.tv_app.adb
    serial = h.tv_app._serial(ip)
    package = h.tv_app.cfg.package
    alias = f"{package}/{ALIAS}"
    guard = f"{package}/{GUARD}"
    previous_state = status(tv)
    if block["on"]:
        current = await adb.current_home(serial)
        previous = previous_state.get("previous")
        if current and current != alias and not current.startswith(package + "/"):
            previous = current
        # The guard first: it is what brings the TV home on TVs that keep their own Home button.
        changes: list[dict[str, str]] = []
        await adb.run(["-s", serial, "shell", "appops", "set", package, "GET_USAGE_STATS", "allow"], 15)
        changes.append({"what": "Allowed Usage access", "undo": f"appops set {package} GET_USAGE_STATS default"})
        # Android 10 and later let a background app open a screen only with this; the Usage-access fallback needs it.
        overlay = await adb.grant_overlay(serial, package)
        if _went(overlay):
            changes.append({"what": "Allowed display over other apps",
                            "undo": f"appops set {package} SYSTEM_ALERT_WINDOW default"})
        # The app then puts its own guard back after an update, a force stop or a restart.
        repair = _went(await adb.grant(serial, package, REPAIR))
        if repair:
            changes.append({"what": "Allowed the app to switch its Home-button helper back on",
                            "undo": f"pm revoke {package} {REPAIR}"})
        before = await _listed(adb, serial)
        guard_ok = await _guard(adb, serial, guard, True, rebind=install_id in _rebind)
        _rebind.discard(install_id)
        if guard_ok and guard not in before:
            back = ":".join(before)
            changes.append({"what": "Switched on the Home-button helper",
                            "undo": (f"settings put secure enabled_accessibility_services {back}" if back
                                     else "settings delete secure enabled_accessibility_services")})
        home_ok = current == alias
        if not home_ok and await _alias_ready(adb, serial, alias):
            result = await adb.set_home(serial, alias)
            home_now = await adb.current_home(serial)
            home_ok = home_now == alias or (result.code == 0 and "error" not in result.out.lower() and home_now is None)
            if not home_ok:
                await adb.run(["-s", serial, "shell", "cmd", "role", "add-role-holder", "--user", "0",
                               "android.app.role.HOME", package], 15)
                home_ok = await adb.current_home(serial) == alias
            if home_ok and previous:
                changes.append({"what": "Made Thomas Creek TV the home app",
                                "undo": f"cmd package set-home-activity {previous}"})
        note = "Home screen and guard are set." if home_ok and guard_ok else (
            "The guard is on. This TV keeps its own Home button, so the guard brings it back." if guard_ok
            else "Home screen is set; the guard didn't turn on." if home_ok
            else "The TV didn't take the home screen. The app asks on screen instead.")
        return _note(h, install_id, ok=home_ok or guard_ok, adb=True, home=home_ok, guard=guard_ok, previous=previous,
                     note=note, repair=repair, changes=changes)
    previous = previous_state.get("previous")
    if previous:
        await adb.set_home(serial, previous)
    await _guard(adb, serial, guard, False)
    return _note(h, install_id, ok=True, adb=True, home=False, guard=False, previous=previous,
                 note="The previous home screen is back.", changes=[])


async def _alias_ready(adb: Any, serial: str, alias: str) -> bool:
    """Wait until the TV lists the alias as a HOME activity (the app enables it when its config says on)."""
    waited = 0.0
    while True:
        got = await adb.run(["-s", serial, "shell", "cmd", "package", "query-activities", "--brief",
                             "-a", "android.intent.action.MAIN", "-c", "android.intent.category.HOME"], 15)
        if alias in got.out:
            return True
        if waited >= ALIAS_WAIT_S:
            return False
        await asyncio.sleep(ALIAS_POLL_S)
        waited += ALIAS_POLL_S


def _went(result: Any) -> bool:
    out = (result.out or "").lower()
    return result.code == 0 and "exception" not in out and "error" not in out


async def _listed(adb: Any, serial: str) -> list[str]:
    got = await adb.run(["-s", serial, "shell", "settings", "get", "secure", "enabled_accessibility_services"], 15)
    raw = got.out.strip()
    return [] if raw in ("", "null") else [s for s in raw.split(":") if s]


async def _put_listed(adb: Any, serial: str, wanted: list[str]) -> None:
    if wanted:
        await adb.run(["-s", serial, "shell", "settings", "put", "secure", "enabled_accessibility_services",
                       ":".join(wanted)], 15)
    else:
        await adb.run(["-s", serial, "shell", "settings", "delete", "secure", "enabled_accessibility_services"], 15)


async def _guard(adb: Any, serial: str, component: str, on: bool, *, rebind: bool = False) -> bool:
    """Put the guard on or off the TV's accessibility list, leaving every other service where it was.

    `rebind`: the guard is listed but the TV says it isn't running (a force stop, a reinstall). Listing it again
    changes nothing, so it comes off, and goes back on a moment later."""
    listed = await _listed(adb, serial)
    others = [s for s in listed if s != component]
    wanted = others + [component] if on else others
    if on and rebind and component in listed:
        await _put_listed(adb, serial, others)
        await asyncio.sleep(REBIND_PAUSE_S)
        await _put_listed(adb, serial, wanted)
    elif wanted != listed:
        await _put_listed(adb, serial, wanted)
    if on:
        await adb.run(["-s", serial, "shell", "settings", "put", "secure", "accessibility_enabled", "1"], 15)
        check = await adb.run(["-s", serial, "shell", "settings", "get", "secure", "enabled_accessibility_services"], 15)
        return component in check.out
    return True


def _note(h: Any, install_id: str, *, ok: bool, note: str, adb: bool = False, home: bool | None = None,
          guard: bool | None = None, previous: str | None = None, repair: bool | None = None,
          changes: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """`changes`: what the hub changed on the box this time, each with the shell line that undoes it. None keeps
    the list from before (the hub didn't get as far as changing anything)."""
    tvs = h.tv_app.tvs()
    tv = tvs.get(install_id)
    state: dict[str, Any] = {"ok": ok, "note": note, "adb": adb, "home": home, "guard": guard, "at": time.time()}
    if repair is not None:
        state["repair"] = repair
    old = (tv.get("launcher_state") or {}) if tv else {}
    if changes is None:
        kept = old.get("changes")
    else:
        # A second run finds most things already set; what an earlier run changed still needs its undo.
        seen = {c.get("what") for c in changes}
        kept = (changes + [c for c in old.get("changes") or [] if c.get("what") not in seen]) if changes else []
    if kept:
        state["changes"] = kept[:12]
    if previous:
        state["previous"] = previous
    elif tv and (tv.get("launcher_state") or {}).get("previous"):
        state["previous"] = tv["launcher_state"]["previous"]
    if tv is not None:
        tv["launcher_state"] = state
        tvs[install_id] = tv
        h.tv_app._save_tvs(tvs)
    return state


def _people(h: Any) -> list[dict[str, Any]]:
    from .tvapp import _household

    return _household(h.db)


async def open_store(h: Any, install_id: str, package: str) -> str:
    """Open one app's Play Store page on the TV over network debugging, so someone there can press Install.
    Returns a sentence for the admin page; never raises."""
    package = str(package or "").strip()
    if not _PKG.fullmatch(package) or len(package) > 200:
        return "That doesn't look like an app."
    tv = h.tv_app.tvs().get(install_id) or {}
    ip = box_for(h, tv)
    if ip is None:
        return ("The hub can't reach this TV over network debugging. Install the app from the Play Store on the TV, "
                "then open Thomas Creek TV once so it lists it.")
    try:
        refreshed = await h.tv_app.refresh_box(ip)
        if refreshed.get("state") != "ok":
            return "The TV didn't answer over network debugging. Wake it and try again."
        serial = h.tv_app._serial(ip)
        got = await h.tv_app.adb.run(["-s", serial, "shell", "am", "start", "-a", "android.intent.action.VIEW",
                                      "-d", f"market://details?id={package}"], 15)
    except Exception as exc:  # noqa: BLE001 - the page says what happened
        log.warning("tvlauncher: store %s: %s", install_id, type(exc).__name__)
        return "The hub couldn't reach this TV over network debugging."
    if got.code != 0 or "error" in (got.out or "").lower():
        return "The TV has no Play Store page for that app. Install it another way, then open Thomas Creek TV once."
    return "The Play Store page is open on the TV. Press Install there; the home row picks it up once the TV lists it."
