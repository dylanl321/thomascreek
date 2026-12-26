"""The admin Overview in one body: is the house OK, what needs someone, what the hub fixed by itself, what changed.

Every number here comes from the list the apps already read, so the web page never disagrees with the phone:
Needs you is `NeedsYou.current` (the Home card), chores and fixes are `SelfFix.body` (House upkeep, GET /v1/upkeep),
and the media steps are the pipeline map (hub/mediapipe.py). Nothing here writes to a service. A part that can't be
read is left out with a plain line; it never breaks the page.

Automatic restarts are the fix log's restart actions (Frigate, a stopped NAS app) plus the hub's own restarts: each
start is remembered in kv `overview.boots`, and a start that follows a hang note from hub/watchdog.py says so.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.overview")

KV_BOOTS = "overview.boots"
KEEP_BOOTS = 40
DAYS = 7                      # the self-fix chart
CHANGES_S = 2 * 86400.0       # "What changed" looks back two days
RESTART_ACTIONS = {"frigate_restart": "Frigate", "nas_start": "NAS app"}

# Activity that changes how the house is set up, in plain words. Everyday use (lights, shopping, plays) is left out.
CHANGE_WORDS: dict[str, str] = {
    "admin.secret_set": "Saved a key",
    "admin.secret_delete": "Removed a key",
    "admin.upload": "Uploaded files",
    "admin.vpn_add": "Added VPN clients",
    "admin.iptv_login": "Changed an IPTV login",
    "admin.app_update": "Changed app update settings",
    "admin.ai_key_create": "Made an AI key",
    "admin.ai_key_revoke": "Revoked an AI key",
    "admin.test_key_create": "Made a test key",
    "admin.test_key_revoke": "Revoked a test key",
    "admin.bambu_sign_in": "Signed in to Bambu",
    "admin.bambu_sign_out": "Signed out of Bambu",
    "admin.asset_set": "Changed the house model",
    "device.enroll": "A device joined",
    "device.assign": "Moved a device to someone",
    "device.revoke": "Removed a device",
    "people.create": "Added a person",
    "people.edit": "Changed a person",
    "kids.ratings": "Changed a child's ratings",
    "settings.edit": "Changed settings",
    "tvapp.set_tv": "Changed a TV",
    "app.release": "Released an iPhone build",
    "phoneapp.update": "Updated the phone app",
    "wallapp.update": "Updated a wall tablet",
    "wall.map": "Moved something on the wall tablets' floor plan",
    "wall.kids": "Changed who a room's wall tablet is for",
    "grownup.call": "Called a grown-up from a kids' tablet",
    "wall.edit": "Asked to change a wall tablet's screen",
    "timer.start": "Started a kitchen timer",
    "wall.sleep": "Changed when a wall tablet's screen is off",
    "shopping.recipe": "Put a recipe on the shopping list",
    "wall.note": "Left a note on the wall",
    "steam.ask": "Asked for the steam shower at a wall tablet",
    "steam.start": "Started the steam shower",
    "steam.stop": "Stopped the steam shower",
    "steam.auto_off": "Steam shower switched off on time",
    "ai.feature": "Changed an AI feature",
    "ai.cap": "Changed the AI monthly limit",
    "agent.login_create": "Made an agent login",
    "network.setup": "Set up kids' internet rules",
    "vpn.exits": "Changed VPN exits",
    "vpn.pool_add": "Added a VPN client",
    "cloud.join": "Cloud worker join",
    "mcp.approval": "Outside AI app approval",
}
QUIET_OUTCOMES = {"waiting", "pending", "dry_run"}


# -- small helpers ----------------------------------------------------------------------------------------------------
def _tz(h: "Hub") -> ZoneInfo:
    try:
        return ZoneInfo(h.config.hub.timezone)
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def when(h: "Hub", ts: float, now: float | None = None) -> str:
    """"14:05" today, "Yesterday 14:05", else "Mon 14:05", in the hub's time zone."""
    tz = _tz(h)
    now = time.time() if now is None else now
    d, today = datetime.fromtimestamp(ts, tz), datetime.fromtimestamp(now, tz).date()
    if d.date() == today:
        return d.strftime("%H:%M")
    if d.date() == today - timedelta(days=1):
        return "Yesterday " + d.strftime("%H:%M")
    if (today - d.date()).days < 7:
        return d.strftime("%a %H:%M")
    return d.strftime("%b %-d %H:%M")


def _safe(name: str, fn: Any, default: Any) -> Any:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - one part never breaks the page
        log.info("overview %s: %s", name, type(exc).__name__)
        return default


# -- hub restarts -----------------------------------------------------------------------------------------------------
def _hangs_dir(h: "Hub") -> Path | None:
    try:
        return Path(h.tv_catalog.path).parents[1] / "hangs"
    except Exception:  # noqa: BLE001
        return None


def _hang_times(h: "Hub") -> list[float]:
    d = _hangs_dir(h)
    if d is None or not d.is_dir():
        return []
    out = []
    for p in d.glob("hang-*.txt"):
        try:
            out.append(datetime.strptime(p.stem[5:], "%Y%m%dT%H%M%SZ").replace(tzinfo=ZoneInfo("UTC")).timestamp())
        except ValueError:
            continue
    return sorted(out)


def boots(h: "Hub") -> list[dict[str, Any]]:
    """Every hub start we know of, oldest first, the current one included. Remembers this start once."""
    build = (os.environ.get("HUB_BUILD") or "")[:7] or None
    started = float(getattr(h, "started_at", 0) or 0)
    raw = h.db.kv_get(KV_BOOTS)
    rows: list[dict[str, Any]] = [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []
    if started and not any(abs(float(r.get("at") or 0) - started) < 1 for r in rows):
        rows.append({"at": started, "build": build})
        rows = rows[-KEEP_BOOTS:]
        h.db.kv_set(KV_BOOTS, rows)
    hangs = _hang_times(h)
    out = []
    prev: dict[str, Any] | None = None
    for r in rows:
        at = float(r.get("at") or 0)
        lo = float(prev["at"]) if prev else at - 3600
        hung = next((t for t in hangs if lo <= t <= at), None)
        out.append({"at": at, "build": r.get("build"), "hung_at": hung,
                    "updated": bool(prev and r.get("build") and prev.get("build") and r["build"] != prev["build"]),
                    "from_build": prev.get("build") if prev else None})
        prev = r
    return out


# -- the parts --------------------------------------------------------------------------------------------------------
def _fixes(h: "Hub", fixed_week: list[dict[str, Any]], restarts: list[dict[str, Any]],
           now: float) -> dict[str, Any]:
    tz = _tz(h)
    today = datetime.fromtimestamp(now, tz).date()
    days = []
    for back in range(DAYS - 1, -1, -1):
        d = today - timedelta(days=back)
        mine = [r for r in fixed_week if r["by"] == "hub" and datetime.fromtimestamp(r["at"], tz).date() == d]
        ups = [r for r in restarts if datetime.fromtimestamp(r["at"], tz).date() == d]
        days.append({"day": d.strftime("%a"), "date": d.isoformat(), "fixed": sum(1 for r in mine if r["ok"]),
                     "tried": sum(1 for r in mine if not r["ok"]), "restarts": len(ups)})
    by_itself = [r for r in fixed_week if r["by"] == "hub"]
    return {"days": days, "fixed": sum(1 for r in by_itself if r["ok"]),
            "tried": sum(1 for r in by_itself if not r["ok"]),
            "by_admin": sum(1 for r in fixed_week if r["by"] != "hub"),
            "recent": [{**r, "when": when(h, r["at"], now), "restart": r["action"] in RESTART_ACTIONS}
                       for r in fixed_week[:12]]}


def _restarts(h: "Hub", fixed_week: list[dict[str, Any]], boot_rows: list[dict[str, Any]],
              now: float) -> list[dict[str, Any]]:
    out = []
    for r in fixed_week:
        if r["action"] in RESTART_ACTIONS and r["by"] == "hub":
            what = r["title"] or RESTART_ACTIONS[r["action"]]
            out.append({"at": r["at"], "what": what, "ok": r["ok"], "words": r["words"], "kind": r["action"]})
    for b in boot_rows[1:]:  # the first start we know of has nothing before it to compare with
        if now - b["at"] > DAYS * 86400:
            continue
        if b["hung_at"]:
            out.append({"at": b["at"], "what": "The hub", "ok": True, "kind": "hub_hang",
                        "words": "It stopped answering, so its watchdog restarted it."})
        elif b["updated"]:
            out.append({"at": b["at"], "what": "The hub", "ok": True, "kind": "hub_update",
                        "words": f"Restarted for the update to {b['build']}."})
        else:
            out.append({"at": b["at"], "what": "The hub", "ok": True, "kind": "hub_start",
                        "words": "Started again (a restart or the NAS)."})
    out.sort(key=lambda r: -r["at"])
    return [{**r, "when": when(h, r["at"], now)} for r in out]


def _names(h: "Hub") -> dict[str, str]:
    names: dict[str, str] = {}
    for p in _safe("people", h.db.people, []) or []:
        names[str(p.get("id"))] = str(p.get("name") or "")
    for d in _safe("devices", lambda: h.db.all("SELECT id, name FROM devices"), []) or []:
        names[str(d["id"])] = str(d["name"] or "a device")
    for i, tv in (_safe("tvs", h.tv_app.tvs, {}) or {}).items():
        names[str(i)] = str(tv.get("name") or "a TV")
    return names


def _changes(h: "Hub", boot_rows: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    since = now - CHANGES_S
    rows = _safe("activity", lambda: h.db.all(
        "SELECT ts, person_id, action, target, outcome, source FROM activity WHERE ts>=? ORDER BY ts DESC LIMIT 400",
        [since]), []) or []
    names = _names(h)
    out = []
    for r in rows:
        words = CHANGE_WORDS.get(r["action"])
        if words is None or r["outcome"] in QUIET_OUTCOMES:
            continue
        who = names.get(str(r["person_id"] or "")) or ("the hub" if r["source"] in ("hub", "config") else "")
        target = str(r["target"] or "")
        if r["action"].startswith("admin.secret"):
            what = target.replace(",", ", ")[:120]  # key names, never values
        else:
            what = names.get(target, "")
        out.append({"at": r["ts"], "words": words, "what": what, "who": who,
                    "ok": r["outcome"] in ("ok", "approved"), "area": r["action"].split(".")[0]})
    for b in boot_rows:
        if b["updated"] and b["at"] >= since:
            out.append({"at": b["at"], "words": "The hub was updated", "what": f"{b['from_build']} → {b['build']}",
                        "who": "", "ok": True, "area": "hub"})
    out.sort(key=lambda r: -r["at"])
    # Fold runs of the same change by the same person ("Saved a key" five times in a minute) into one line.
    folded: list[dict[str, Any]] = []
    for r in out:
        last = folded[-1] if folded else None
        if last and last["words"] == r["words"] and last["who"] == r["who"] and last["at"] - r["at"] < 600:
            last["n"] = last.get("n", 1) + 1
            if r["what"] and r["what"] not in last["what"]:
                last["what"] = (last["what"] + ", " + r["what"]).strip(", ")[:160]
            continue
        folded.append(dict(r))
    return [{**r, "when": when(h, r["at"], now)} for r in folded[:14]]


def _tvs(h: "Hub") -> dict[str, Any]:
    from . import tvstate

    rows = tvstate.rows(h)
    playing = [{"name": r["name"], "what": r["playing"]} for r in rows if r.get("playing")]
    return {"dots": [{"id": r["id"], "name": r["name"], "state": r["state"], "label": r["label"]} for r in rows],
            "counts": {k: sum(1 for r in rows if r["state"] == k) for k in ("ok", "warn", "bad", "off")},
            "playing": playing[:3]}


CARD_LEVEL = {"bad": "bad", "wanted": "warn", "warn": "warn", "ok": "ok", "saved": "ok", "optional": "off"}


def _services(h: "Hub") -> dict[str, Any]:
    """One segment per card on the Connections page, in that page's own states, so the counts always match it."""
    from .routes import connections_web

    rows = connections_web.cards(h)
    bars = [{"id": c.id, "name": c.title, "level": CARD_LEVEL.get(st["state"], "off"),
             "pill": str(st.get("pill") or ""), "why": str(st.get("why") or "")} for c, st in rows]
    sm = connections_web.summary(h)
    return {"bars": bars, "total": sm["total"], "ok": sum(1 for b in bars if b["level"] == "ok"),
            "needs_you": sm["needs_you"], "bad": [b["name"] for b in bars if b["level"] == "bad"],
            "warn": [b["name"] for b in bars if b["level"] == "warn"]}


def _pipeline(h: "Hub") -> dict[str, Any] | None:
    mp = getattr(h, "mediapipe", None)
    m = mp.map() if mp is not None and hasattr(mp, "map") else None
    if not m:
        return None
    return {"status": m.get("status") or "ok", "headline": m.get("headline") or "",
            "steps": [{"id": s.get("id"), "name": s.get("name"), "status": s.get("status") or "ok",
                       "headline": s.get("headline") or ""} for s in m.get("steps") or []],
            "counts": m.get("counts") or {}, "checked_at": m.get("checked_at")}


def _people(h: "Hub") -> dict[str, Any]:
    devs = {r["status"]: r["n"] for r in h.db.all("SELECT status, COUNT(*) AS n FROM devices GROUP BY status")}
    return {"people": len(h.db.people()), "devices": int(devs.get("active", 0)),
            "waiting": int(devs.get("pending", 0))}


def _ai(h: "Hub") -> dict[str, Any]:
    from . import aiusage

    b = h.brain.summary()
    # The same sum the AI page and the monthly limit use (every feature), not the house brain's own share.
    return {"status": b["status"], "spent": aiusage.month_spend(h), "cap": b.get("cap_usd"),
            "month": b.get("month")}


def _speed(h: "Hub") -> dict[str, Any] | None:
    t = getattr(h, "timings", None)
    if t is None:
        return None
    rows = t.summary(window_s=3600)
    if not rows:
        return {"calls": 0, "over_1s": 0, "slowest": None}
    calls = sum(r["n"] for r in rows)
    slowest = max(rows, key=lambda r: r["p95_ms"])
    return {"calls": calls, "over_1s": sum(r["over_1s"] for r in rows),
            "p50_ms": round(sorted(r["p50_ms"] for r in rows)[len(rows) // 2]),
            "slowest": {"route": f"{slowest['method']} {slowest['route']}", "p95_ms": round(slowest["p95_ms"])}}


def _updates(h: "Hub") -> dict[str, Any]:
    info = h.app_update.info()
    tv = (h.tv_app.latest() or {}).get("versionName")
    return {"iphone": info.get("latest_build"), "tv": tv}


def _loose(h: "Hub") -> dict[str, Any] | None:
    """Joins that look wrong across pages (hub/links.py, when that module is there): a count and the worst three."""
    import importlib

    try:
        links = importlib.import_module("hub.links")
    except ImportError:
        return None
    fn = getattr(links, "loose_ends", None)
    if fn is None:
        return None
    # Every loose end, as How it connects counts them; the worst come first (links.loose_ends sorts them).
    rows = [r for r in fn(h) or [] if isinstance(r, dict)]
    return {"n": len(rows), "bad": sum(1 for r in rows if r.get("level") == "bad"),
            "top": [{"level": r.get("level"), "text": str(r.get("text") or ""), "next": str(r.get("next") or ""),
                     "page": str(r.get("page") or "") if not r.get("ref") else ""}
                    for r in rows[:3]]}


# -- the whole body ---------------------------------------------------------------------------------------------------
def build(h: "Hub", now: float | None = None) -> dict[str, Any]:
    from . import needsyou

    now = time.time() if now is None else now
    found = _safe("needs you", lambda: needsyou.items(h, now), [])
    needs = _safe("current", lambda: h.needs_you.current(found), found)
    up = _safe("upkeep", lambda: h.self_fix.body(found, now),
               {"jobs": [], "notes": [], "fixing": [], "fixed": [], "summary": ""})
    week = [r for r in up.get("fixed") or [] if r["at"] >= now - DAYS * 86400]
    boot_rows = _safe("boots", lambda: boots(h), [])
    restarts = _restarts(h, week, boot_rows, now)
    bad = sum(1 for i in needs if i.get("level") == "bad")
    look = len(needs) - bad
    fixing = up.get("fixing") or []
    if bad:
        level = "bad"
    elif look:
        level = "warn"
    else:
        level = "ok"
    if needs:
        parts = []
        if bad:
            parts.append(f"{bad} thing{'s are' if bad != 1 else ' is'} broken")
        if look:
            parts.append(f"{look} need{'s' if look == 1 else ''} a look")
        sentence = " and ".join(parts)
        sentence = sentence[:1].upper() + sentence[1:] + "."
    elif fixing:
        sentence = f"The hub is fixing {len(fixing)} thing{'s' if len(fixing) != 1 else ''} by itself."
    else:
        sentence = "Everything in the house is working."
    jobs = up.get("jobs") or []
    fixed_n = sum(1 for r in week if r["ok"] and r["by"] == "hub")
    return {
        "at": now,
        "checked": when(h, now, now),
        "level": level,
        "sentence": sentence,
        "counts": {"needs": len(needs), "bad": bad, "fixing": len(fixing), "upkeep": len(jobs), "fixed": fixed_n},
        "needs": needs,
        "fixing": [{**f, "when": when(h, f["since"], now)} for f in fixing],
        "upkeep": jobs[:6],
        "upkeep_summary": up.get("summary") or "",
        "fixes": _fixes(h, week, restarts, now),
        "restarts": restarts[:10],
        "changes": _safe("changes", lambda: _changes(h, boot_rows, now), []),
        "areas": {
            "tvs": _safe("tvs", lambda: _tvs(h), None),
            "services": _safe("services", lambda: _services(h), None),
            "pipeline": _safe("pipeline", lambda: _pipeline(h), None),
            "people": _safe("people", lambda: _people(h), None),
            "ai": _safe("ai", lambda: _ai(h), None),
            "updates": _safe("updates", lambda: _updates(h), None),
        },
        "loose": _safe("loose ends", lambda: _loose(h), None),
        "speed": _safe("speed", lambda: _speed(h), None),
        "uptime_s": max(0, int(now - float(getattr(h, "started_at", now) or now))),
        "last_start": boot_rows[-1] if boot_rows else None,
    }
