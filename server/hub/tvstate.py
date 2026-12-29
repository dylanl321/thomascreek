"""One plain answer per TV for the admin pages: is it working, and if not, why and what to do.

A TV reaches the hub three ways, and today's trouble was that the page mixed them up:

- **App**: the Thomas Creek TV app's heartbeat (every 30 s while open) and token refresh.
- **Device report**: the app's background report with CPU, memory and its app list (every 15 min, Android only).
- **Network debugging**: the hub's own adb link to the box, which sets the home screen and installs builds
  (Android only, and only for boxes the hub was given). On an Apple TV this row is Home Assistant's Apple TV remote
  instead (power, apps, keys); tvOS has no background reports and installs builds itself from TestFlight.

A TV is "off" only when the app and the device report are both quiet. The home screen (launcher) is compared
with what the TV last said it can open, so "you asked for six apps, the TV shows one" comes with the reason.
Everything here reads hub state only; nothing is sent to a TV.
"""

from __future__ import annotations

import re
import time
from typing import Any

from . import tvlauncher, tvupdate
from .tvapp_common import KV_LINKS
from .tvfleet import ONLINE_S, REPORT_ONLINE_S, _devices as fleet_rows, _health as fleet_health
from .tvonnow import on_now

# How each state reads on the page, worst first.
RANK = {"bad": 0, "warn": 1, "off": 2, "ok": 3}

# Friendly names for apps a TV hasn't listed (it lists only what is installed).
APP_NAMES = {
    "com.netflix.ninja": "Netflix",
    "com.google.android.youtube.tv": "YouTube",
    "com.google.android.youtube.tvkids": "YouTube Kids",
    "com.disney.disneyplus": "Disney+",
    "com.plexapp.android": "Plex",
    "com.amazon.amazonvideo.livingroom": "Prime Video",
    "com.hulu.livingroomplus": "Hulu",
    "com.pbs.kids.pbskidsvideo": "PBS Kids",
    "com.spotify.tv.android": "Spotify",
    "com.espn.score_center": "ESPN",
    "com.wbd.stream": "Max",
    "com.peacocktv.peacockandroid": "Peacock",
    "com.cbs.ott": "Paramount+",
    "com.apple.atve.androidtv.appletv": "Apple TV",
    "com.google.android.youtube.tvunplugged": "YouTube TV",
}


def ago(ts: float | None, now: float) -> str:
    if not ts:
        return "never"
    s = int(now - ts)
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    return f"{s // 86400} d ago"


def is_apple(tv: dict[str, Any], report: dict[str, Any]) -> bool:
    if str(tv.get("platform") or "").lower() in ("appletv", "tvos"):
        return True
    raw = tv.get("health")
    health = raw if isinstance(raw, dict) else {}
    if str(health.get("platform") or "").lower() in ("appletv", "tvos"):
        return True
    model = str(tv.get("model") or report.get("model") or "").lower().replace(" ", "")
    return model.startswith("appletv") or is_mac(tv, report)


MAC_WORDS = ("macbook", "imac", "macmini", "macpro", "macstudio", "macos", "mac15", "mac14", "mac16")


def is_mac(tv: dict[str, Any], report: dict[str, Any]) -> bool:
    """A Mac running the Apple TV app (the simulator, or the iPad app on a Mac). It has no adb link to check, so it
    is never "limited control" (Dec 23 2026: "Dylan's MacBook Pro" listed as a TV with limited control)."""
    raw = tv.get("health")
    health = raw if isinstance(raw, dict) else {}
    words = " ".join(str(x or "") for x in (tv.get("model"), report.get("model"), tv.get("platform"),
                                              health.get("platform"), tv.get("name"))).lower().replace(" ", "")
    return any(w in words for w in MAC_WORDS)


def app_name(pkg: str, installed: dict[str, str]) -> str:
    return installed.get(pkg) or APP_NAMES.get(pkg) or pkg


def home_screen(tv: dict[str, Any]) -> dict[str, Any]:
    """The launcher as asked, next to what the TV can actually show, with the reason when they differ."""
    block = tvlauncher.view(tv)
    listed = tvlauncher.installed(tv)
    installed = {a["package"]: a["label"] for a in listed}
    known = bool(listed)
    mode = "tv_own" if not block["on"] else "only" if block["guard"] else "all"
    asked = list(block["apps"])
    shows = [p for p in asked if p in installed] if known else list(asked)
    missing = [p for p in asked if p not in installed] if known else []
    applied = tvlauncher.status(tv)
    out: dict[str, Any] = {
        "mode": mode, "person_id": block["person_id"], "asked": asked, "shows": shows, "missing": missing,
        "installed": listed, "known": known, "applied": applied,
        "listed_at": tv.get("launchable_at"),
    }
    names = [app_name(p, installed) for p in missing]
    setup = tvlauncher.setup(tv)
    out["setup"] = setup
    if mode == "tv_own":
        out.update(state="ok", line="The TV's own home screen", why=None if setup["possible"] else setup["line"])
    elif missing:
        joined = ", ".join(names)
        verb = "isn't" if len(missing) == 1 else "aren't"
        if mode == "only":
            why = (f"{joined} {verb} installed on this TV, so the home row "
                   f"leaves {'it' if len(missing) == 1 else 'them'} out, "
                   f"and \"Only these apps\" stops the TV opening anything else.")
            if not shows:
                why += " Right now the TV can open nothing but Thomas Creek."
        else:
            why = (f"{joined} {verb} installed on this TV, so the home row "
                   f"leaves {'it' if len(missing) == 1 else 'them'} out.")
        out.update(state="bad" if mode == "only" else "warn",
                   line=f"Shows {len(shows)} of {len(asked)} picked apps", why=why)
    elif applied and applied.get("ok") is False and applied.get("adb"):
        out.update(state="warn", line="Not set on the TV yet",
                   why=str(applied.get("note") or "The TV hasn't taken it yet."))
    elif not known:
        out.update(state="ok", line=f"{len(asked)} apps" if asked else "Every app",
                   why="The TV hasn't listed its apps yet, so the hub can't check them. Open Thomas Creek TV on it "
                       "once.")
    else:
        out.update(state="ok", line=f"{len(shows)} apps" if asked else "Every app", why=None)
    if mode != "tv_own" and out["state"] == "ok" and setup["line"]:
        # The apps match, but the Home button doesn't hold yet: that is what someone at the TV notices.
        out.update(state=setup["state"], line="Home button needs a step" if setup["state"] != "ok" else out["line"],
                   why=setup["line"])
    return out


def _signal(state: str, text: str) -> dict[str, str]:
    return {"state": state, "text": text}


def signals(h: Any, tv: dict[str, Any], report: dict[str, Any], apple: bool, now: float) -> dict[str, dict[str, str]]:
    last_app = max(float(tv.get("state_at") or 0), float(tv.get("last_seen_at") or 0))
    if last_app and now - last_app < ONLINE_S:
        app = _signal("ok", "Open now" if tv.get("foreground", True) else "Running in the background")
    elif last_app and now - last_app < REPORT_ONLINE_S:
        app = _signal("ok", f"Checked in {ago(last_app, now)}")
    else:
        app = _signal("off", f"Quiet since {ago(last_app, now)}" if last_app else "Never checked in")
    if apple:
        return {"app": app, "report": _signal("na", "Apple TV doesn't let apps report while closed"),
                "link": _ha_link(h, tv)}
    seen = float(report.get("seen") or 0)
    if seen and now - seen < REPORT_ONLINE_S:
        rep = _signal("ok", f"Reported {ago(seen, now)}")
    elif seen:
        rep = _signal("off", f"Last report {ago(seen, now)}")
    else:
        rep = _signal("warn", "Never reported. This app build may be too old to send device reports.")
    ip = tv.get("ip")
    box = (h.tv_app.boxes() or {}).get(ip) if ip else None
    known = (h.db.kv_get(KV_LINKS) or {}).get(ip) if ip else None
    if box is None and known:
        link = _signal("ok", f"Allowed, last used {ago(known.get('at'), now)}")
    elif box is None:
        link = _signal("warn", "Not added. The hub can't set the home screen or install updates by itself.")
    else:
        st = str(box.get("state") or "")
        link = {
            "ok": _signal("ok", f"Connected, checked {ago(box.get('checked_at'), now)}"),
            "needs_allow": _signal("warn", "Waiting for someone to press Allow on the TV"),
            "no_adb": _signal("off", "This hub has no adb, so it can't reach any TV this way"),
        }.get(st, _signal("warn", "Network debugging is off or the TV is asleep"))
    return {"app": app, "report": rep, "link": link}


def _ha_link(h: Any, tv: dict[str, Any]) -> dict[str, str]:
    """An Apple TV's way in without the app: Home Assistant's Apple TV remote (power, apps, keys)."""
    eid = tv.get("media_entity")
    if not eid:
        return _signal("warn", "Not in Home Assistant yet. Add it on the iPhone under TVs and boxes (type the code the "
                               "Apple TV shows) so the hub can turn it on and off and open apps.")
    st = (getattr(getattr(h, "home", None), "states", None) or {}).get(eid)
    if not isinstance(st, dict) or st.get("state") in (None, "unavailable"):
        return _signal("warn", "Home Assistant can't reach it right now. It may be unplugged or off the network.")
    return _signal("ok", "Home Assistant: on and off, apps and remote keys")


def _playing(tv: dict[str, Any]) -> str | None:
    p = tv.get("playing")
    if not isinstance(p, dict):
        return None
    return str(p.get("title") or p.get("name") or p.get("channel_name") or p.get("channel_key") or "Something") or None


KIND_WORDS = {"live": "Live TV", "catchup": "Catch-up", "movie": "Film", "episode": "Episode"}


def now_playing(tv: dict[str, Any], names: dict[str, str]) -> dict[str, Any] | None:
    """What the TV last said it was playing, as the page shows it: title, kind, channel number and how far in."""
    title = _playing(tv)
    p = tv.get("playing")
    if not title or not isinstance(p, dict):
        return None
    kind = str(p.get("kind") or ("live" if p.get("channel_key") and not p.get("movie_id") else ""))
    out: dict[str, Any] = {"title": title, "kind": KIND_WORDS.get(kind, ""), "number": p.get("number"),
                           "progress": None, "left": None, "watcher": names.get(str(tv.get("watcher") or "")) or None}
    pos, dur = p.get("position_s"), p.get("duration_s")
    if isinstance(pos, (int, float)) and isinstance(dur, (int, float)) and dur > 0 and kind != "live":
        out["progress"] = max(0, min(100, int(pos / dur * 100)))
        left = int((dur - pos) // 60)
        out["left"] = f"{left} min left" if left > 0 else "Ending"
    return out


# What tvOS reports as the model, said the way people know the box (Apple's own model identifiers).
APPLE_MODELS = {"appletv5,3": "Apple TV HD", "appletv6,2": "Apple TV 4K (1st gen)",
                "appletv11,1": "Apple TV 4K (2nd gen)", "appletv14,1": "Apple TV 4K (3rd gen)"}
CONTROL_WORDS = {"basic": "Basic: the app only", "owner": "Device owner: installs, home screen and lock-down",
                 "root": "Full (rooted): also shell commands"}


def model_name(model: Any) -> str | None:
    if not model:
        return None
    return APPLE_MODELS.get(str(model).lower().replace(" ", ""), str(model))


def room_name(h: Any, room: Any) -> str | None:
    if not room:
        return None
    areas = getattr(getattr(h, "home", None), "areas", None) or {}
    area = areas.get(room) if isinstance(areas, dict) else None
    name = (area or {}).get("name") if isinstance(area, dict) else None
    return str(name or str(room).replace("_", " ").capitalize())


def _people_names(h: Any) -> dict[str, str]:
    try:
        return {str(p.get("id")): str(p.get("name") or "") for p in tvlauncher._people(h)}
    except Exception:  # noqa: BLE001
        return {}


def device_facts(report: dict[str, Any]) -> dict[str, Any]:
    """The device report's numbers, ready to draw. Missing values stay None; nothing is guessed."""
    def pct(block: Any) -> int | None:
        if not isinstance(block, dict):
            return None
        used, total = block.get("used_mb"), block.get("total_mb")
        if not isinstance(used, (int, float)) or not isinstance(total, (int, float)) or total <= 0:
            return None
        return max(0, min(100, round(used / total * 100)))

    raw_net = report.get("network")
    net: dict[str, Any] = raw_net if isinstance(raw_net, dict) else {}
    rssi = net.get("rssi_dbm")
    bars = None
    if isinstance(rssi, (int, float)):
        bars = 4 if rssi >= -55 else 3 if rssi >= -65 else 2 if rssi >= -75 else 1
    raw_storage = report.get("storage")
    storage: dict[str, Any] = raw_storage if isinstance(raw_storage, dict) else {}
    free_mb = None
    if isinstance(storage.get("used_mb"), (int, float)) and isinstance(storage.get("total_mb"), (int, float)):
        free_mb = max(0, int(storage["total_mb"] - storage["used_mb"]))
    return {"cpu": report.get("cpu_pct"), "ram": pct(report.get("ram")), "storage": pct(storage), "free_mb": free_mb,
            "temperature": report.get("temperature_c"), "ping": report.get("ping_ms"), "android": report.get("android"),
            "uptime_s": report.get("uptime_s"), "remote_battery": report.get("remote_battery_pct"),
            "net_kind": net.get("kind"), "ssid": net.get("ssid"), "rssi": rssi, "bars": bars}


def _tc(value: Any) -> int | None:
    m = re.search(r"tc\.(\d+)", str(value or ""))
    return int(m.group(1)) if m else None


def version(tv: dict[str, Any], report: dict[str, Any]) -> tuple[str | None, float]:
    """The build the TV said it runs last, and when: from its app's check-in, or from the device report the app sends
    every 15 minutes, also from the background. Only the check-in counted, so a TV updated overnight looked old until
    someone opened the app (Dec 29 2026)."""
    said = (tv.get("app_version"), float(tv.get("version_at") or tv.get("state_at") or 0))
    told = (report.get("app_version"), float(report.get("seen") or 0))
    if not said[0] or (told[0] and told[1] > said[1]):
        return told
    return said


def behind(h: Any, tv: dict[str, Any], apple: bool, report: dict[str, Any] | None = None) -> int:
    """How many Thomas Creek builds (tc.N) this TV is behind the newest one on the hub; 0 when unknown."""
    if apple:
        return 0
    latest = h.tv_app.latest() or {}
    newest = _tc(latest.get("versionName"))
    runs = version(tv, report or {})[0]
    have = _tc(runs)
    if newest is None or have is None:
        newest, have = tvupdate._number(str(latest.get("versionCode") or "")), tvupdate._number(runs)
    if not newest or have is None or have >= newest:
        return 0
    return newest - have


def row(h: Any, install_id: str, tv: dict[str, Any], report: dict[str, Any], now: float,
        names: dict[str, str] | None = None) -> dict[str, Any]:
    apple = is_apple(tv, report)
    sig = signals(h, tv, report, apple, now)
    home = None if apple else home_screen(tv)
    from . import tvnights  # it reads this module

    late = behind(h, tv, apple, report)
    updated = bool(late) and tvnights.unopened(h, install_id, tv, report)
    names = _people_names(h) if names is None else names
    # A TV only plays while its app checks in. Once the app is quiet, what it said last is history, not "on screen"
    # (Dec 23 2026: an off TV still listed ESPN as on screen).
    live = sig["app"]["state"] == "ok" and on_now(h, tv, now) is not None
    shown = now_playing(tv, names)
    playing = shown["title"] if shown and live else None
    last = max(float(tv.get("state_at") or 0), float(tv.get("last_seen_at") or 0), float(report.get("seen") or 0))
    health = fleet_health(h, report, last, now) if report else "ok"
    on = sig["app"]["state"] == "ok" or sig["report"]["state"] == "ok"
    if not on:
        state, label = "off", "Off or asleep"
        why = f"Nothing from this TV since {ago(last, now)}." if last else "This TV has never checked in."
    elif home and home["state"] == "bad":
        state, label, why = "bad", "Home screen differs", home["why"]
    elif home and home["state"] == "warn":
        state, label, why = "warn", "Home screen differs", home["why"]
    elif health in ("hot", "storage", "battery"):
        state, label = "warn", {"hot": "Running hot", "storage": "Storage nearly full",
                                "battery": "Remote battery low"}[health]
        why = {"hot": "The box is warmer than the limit set on the hub.",
               "storage": "Less than a tenth of its storage is free.",
               "battery": "The remote's battery is low."}[health]
    elif not apple and sig["link"]["state"] == "warn":
        state, label, why = "warn", "Limited control", sig["link"]["text"]
    elif late:
        # Updated: nothing is wrong and nobody is needed
        state, label = ("ok", "Updated, not opened yet") if updated else ("warn", "Update waiting")
        why = "" if updated else f"{late} build{'s' if late != 1 else ''} behind the newest one on the hub."
        why = f"{why} {tvnights.note(h, install_id, tv)}".strip()
    else:
        state, label, why = "ok", "Working", None
    model = tv.get("model") or report.get("model")
    return {
        "id": install_id, "name": tv.get("name") or "TV", "room": tv.get("room"), "model": model,
        "platform": "Apple TV" if apple else "Android TV", "apple": apple, "profile": tv.get("profile") or "adult",
        "version": version(tv, report)[0], "behind": late,
        "updated": updated,  # the newest build is on it and counts once its app is opened
        "state": state, "label": label, "why": why, "signals": sig, "home": home,
        "playing": playing, "foreground": bool(tv.get("foreground", True)), "last": last, "last_text": ago(last, now),
        "capability": report.get("capability") or "basic",
        # Additive fields for the TVs pages (Dec 23 2026 redesign).
        "now": shown if live else None, "last_played": None if live or not shown else shown["title"],
        "room_name": room_name(h, tv.get("room")), "model_name": model_name(model),
        "control": "Apple TV app" if apple else CONTROL_WORDS.get(str(report.get("capability") or "basic"), "Basic"),
        "device": device_facts(report) if report else {}, "health": health, "kids": tv.get("profile") == "kids",
        "picked": names.get(str(tv.get("picked") or "")) or None,
    }


# Words in a model or name that only a test entry carries ("Walk test Apple TV sim", model "Mac script").
_TEST_WORDS = re.compile(r"\b(sim|simulator|emulator|script|walk test)\b", re.I)
DUPLICATE_GAP_S = 86400


def is_test(tv: dict[str, Any], report: dict[str, Any]) -> bool:
    """A test TV: one a Claude agent login let in, an emulator, a Mac running the Apple TV app, or a simulator.
    They stay on the hub for agents' checks but are not part of the house (Dec 23 2026: 6 of 13 TVs were tests)."""
    from .tvapp_enrol import emulator

    if str(tv.get("approved_by") or "").startswith("agent:"):
        return True
    model = tv.get("model") or report.get("model")
    words = f"{model or ''} {tv.get('name') or ''}"
    return emulator(model) or is_mac(tv, report) or bool(_TEST_WORDS.search(words))


def rows(h: Any, now: float | None = None, include_test: bool = False) -> list[dict[str, Any]]:
    """Every approved house TV, worst state first, then by name. Test TVs and stale copies of a TV (the same name,
    quiet a day longer than the live one, left by a reinstall) are left out unless [include_test]; then they carry
    `test` or `copy_of`."""
    now = time.time() if now is None else now
    reports = fleet_rows(h)
    names = _people_names(h)
    out = []
    for i, tv in (h.tv_app.tvs() or {}).items():
        if tv.get("status") != "approved":
            continue
        report = reports.get(i) or {}
        r = row(h, i, tv, report, now, names)
        r["test"] = is_test(tv, report)
        r["agent"] = str(tv.get("approved_by") or "").startswith("agent:")
        r["copy_of"] = None
        out.append(r)
    newest: dict[str, dict[str, Any]] = {}
    for r in out:
        key = str(r["name"]).strip().lower()
        if not r["test"] and (key not in newest or r["last"] > newest[key]["last"]):
            newest[key] = r
    for r in out:
        live = newest.get(str(r["name"]).strip().lower())
        if live is not None and live is not r and not r["test"] and live["last"] - r["last"] > DUPLICATE_GAP_S:
            r["copy_of"] = live["id"]
    if not include_test:
        out = [r for r in out if not r["test"] and not r["copy_of"]]
    out.sort(key=lambda r: (RANK.get(r["state"], 9), str(r["name"]).lower()))
    return out


def one(h: Any, install_id: str, now: float | None = None) -> dict[str, Any] | None:
    now = time.time() if now is None else now
    tv = (h.tv_app.tvs() or {}).get(install_id)
    if not tv or tv.get("status") != "approved":
        return None
    return row(h, install_id, tv, fleet_rows(h).get(install_id) or {}, now)


def attention(h: Any, now: float | None = None) -> list[dict[str, str]]:
    """TVs that need someone, for the Overview's "Needs you" list."""
    out = []
    # An agent's own test TV still shows (hub/needsyou.py keeps it to the card, never a push); simulators, emulators
    # and older copies of a TV don't.
    for r in rows(h, now, include_test=True):
        if r["copy_of"] or (r["test"] and not r["agent"]):
            continue
        if r["state"] in ("bad", "warn"):
            tab = "home" if r["label"] == "Home screen differs" else "status"
            out.append({"level": r["state"], "title": f"{r['name']}: {r['label'].lower()}", "why": r["why"] or "",
                        "link": f"/admin/devices/{r['id']}?tab={tab}",
                        "action": "Fix the home screen" if tab == "home" else "See why"})
    return out
