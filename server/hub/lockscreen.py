"""One thing owns the Lock Screen (Dylan's idea 13, Dec 23 2026).

At most one Thomas Creek Live Activity per person at a time, chosen here. The hub looks at everything that could
want the Lock Screen right now (a leak, the doorbell, a weather warning, an oven left on or its timer, the laundry
finishing, a package at the door, a child's bedtime, what's on the TVs), ranks it with the screen editor's
urgency order (safety > act > soon > fyi > ambient, then score) and gives the Lock Screen to the winner:

- The doorbell keeps its own card (household.doorbell_live) and starts at once, never held. While it rings, the
  other cards on those phones end.
- Now playing keeps its own card (nowplaying_live). It is the quietest thing ("ambient"): it shows only when
  nothing else wants the Lock Screen, and yields while something does.
- Everything else is one generic card, HouseMomentAttributes, started by push and then updated in place: when the
  winner changes, the same card changes, so the phone never holds a stack of them.

Pushes are not touched here. A leak, smoke or the doorbell still rings every phone that should hear it, whatever
owns the Lock Screen; a safety item also takes the Lock Screen at once and lights it up.

Each person can switch the card off ("lock_screen" in their alert settings); Now playing keeps its own switch.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger("hub.lockscreen")

URGENCY = ("safety", "act", "soon", "fyi", "ambient")
RANK = {u: i for i, u in enumerate(URGENCY)}
KV_START = "la_lock_start."  # + device id: {"token", "env"}
KV_LIVE = "la_lock."         # + device id: {"tokens": [{"id", "token", "env"}], "key", "sig", "started_at"}
GROWN = ("admin", "adult")
# A start push shows an alert. The same moment is never started twice; a different one waits this long after the
# last start unless it is urgent (safety, act), so a quiet card can't buzz the phone every minute.
RESTART_S = 10 * 60
PICK_TTL_S = 120          # a pick older than this no longer holds Now playing back (the loop runs every 30 s)
PACKAGE_S = 3600          # a package at the door owns the Lock Screen for an hour at most
LAUNDRY_SOON_S = 15 * 60  # "done in 12 min" from this close
LAUNDRY_DONE_S = 30 * 60  # "the washer is done" for this long
BEDTIME_LEAD_M = 30
# Inside one urgency, which kind wins a tie (higher first).
KIND_SCORE = {"hazard": 1.0, "doorbell": 0.95, "weather": 0.9, "oven_on": 0.85, "oven_timer": 0.8,
              "laundry": 0.6, "bedtime": 0.55, "package": 0.5, "now_playing": 0.1}
REMAINING = re.compile(r"remaining|time.?left|time.?to.?end|finish", re.I)


# -- items --------------------------------------------------------------------------------------------
def item(kind: str, subject: str, urgency: str, title: str, *, detail: str | None = None, symbol: str,
         tint: str = "info", ends_at: float | None = None, until: float | None = None, ref: str | None = None,
         why: str = "", score: float | None = None, alert: str | None = None) -> dict[str, Any]:
    """A candidate in the screen editor's item shape (/mnt/project-files/api/screen-editor-contract.md)."""
    return {
        "id": f"lock:{subject}", "source": "lock", "subject": subject, "use_key": f"lock:{kind}",
        "urgency": urgency, "why": why, "until": until, "score": KIND_SCORE.get(kind, 0.3) if score is None else score,
        "where": ["lock"], "held": None, "merged": [], "kind": kind,
        "payload": {"kind": kind, "title": title[:80], "detail": (detail or "")[:120] or None, "symbol": symbol,
                    "tint": tint, "urgency": urgency, "endsAtUnix": ends_at, "ref": ref, "alert": alert or title},
    }


def _first(name: str) -> str:
    return (name or "").split(" ")[0] or "Someone"


def _clock(ts: float, tz: Any) -> str:
    d = datetime.fromtimestamp(ts, tz)
    h = d.hour % 12 or 12
    return f"{h}:{d.minute:02d} {'am' if d.hour < 12 else 'pm'}".replace(":00 ", " ")


def _iso(v: Any) -> float | None:
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


# -- what the house has going on (once per sync, for everyone) ----------------------------------------
def house_facts(h: Any, now: float) -> dict[str, Any]:
    facts: dict[str, Any] = {"hazards": [], "ring": None, "weather": [], "ovens": [], "laundry": []}
    for name, fn in (("hazards", _hazards), ("ring", _ring), ("weather", _weather), ("ovens", _ovens),
                     ("laundry", _laundry)):
        try:
            facts[name] = fn(h, now)
        except Exception as exc:  # noqa: BLE001 - one broken source never takes the Lock Screen down
            log.info("lock screen %s failed: %s", name, type(exc).__name__)
    return facts


def _hazards(h: Any, now: float) -> list[dict[str, Any]]:
    alerts = getattr(h, "alerts", None)
    out = []
    for eid, info in dict(getattr(alerts, "_hazard_open", None) or {}).items():
        st = h.home.states.get(eid) or {}
        name = (st.get("attributes") or {}).get("friendly_name") or eid.split(".", 1)[-1].replace("_", " ")
        out.append({"eid": eid, "what": info.get("what") or "Alarm", "name": name,
                    "people": list(info.get("people") or []), "at": info.get("at") or now})
    return out


def _ring(h: Any, now: float) -> dict[str, Any] | None:
    from .household import DOORBELL_LIVE_S

    ring = getattr(h.household, "ring", None)
    if not ring or now - float(ring.get("at") or 0) >= DOORBELL_LIVE_S:
        return None
    return ring


def _weather(h: Any, now: float) -> list[dict[str, Any]]:
    fc = getattr(h, "forecasts", None)
    if fc is None:
        return []
    return [a for a in fc.cached_home_alerts() if a.get("level") in ("warning", "watch")]


def _ovens(h: Any, now: float) -> list[dict[str, Any]]:
    from .kitchen import oven_state
    from .smart import hm

    k = h.kitchen
    out = []
    lockup = hm(getattr(h.config.smart, "lockup_time", None), 1290)
    local = datetime.fromtimestamp(now, h.policy.tz)
    m = local.hour * 60 + local.minute
    late = m >= lockup or m < 180
    for eid in k.ovens():
        o = oven_state(h.home.states.get(eid, {}))
        if not o.get("on"):
            continue
        sess = k.sessions.get(eid)
        since = k._on_since.get(eid, now)
        out.append({"eid": eid, "label": k.label(eid), "temp": o.get("target_temp"),
                    "timer_ends": sess.timer_ends if sess else None,
                    "what": (sess.title if sess else None), "person": (sess.person_id if sess else None),
                    "hours": (now - since) / 3600, "late": late})
    return out


def _laundry(h: Any, now: float) -> list[dict[str, Any]]:
    """Washers and dryers that are running (with the time left, when the machine says) or just finished."""
    seen: dict[str, dict[str, Any]] = h.__dict__.setdefault("_lock_laundry", {})
    states = h.home.states
    out = []
    for card in h.home.appliances():
        if card.get("type") not in ("washer", "dryer") or not card.get("available"):
            continue
        key = str(card["id"])
        rec = seen.setdefault(key, {"running": False, "done_at": None})
        ends = None
        for e in card.get("entity_ids") or []:
            st = states.get(e) or {}
            nm = f"{e} {(st.get('attributes') or {}).get('friendly_name') or ''}"
            if not e.startswith("sensor.") or not REMAINING.search(nm):
                continue
            v = str(st.get("state") or "")
            unit = str((st.get("attributes") or {}).get("unit_of_measurement") or "min")
            if re.fullmatch(r"\d+(\.\d+)?", v):
                n = float(v)
                ends = now + n * (3600 if unit.startswith("h") else 1 if unit.startswith("s") else 60)
            elif (ts := _iso(v)) is not None:
                ends = ts
            if ends:
                break
        if card.get("running"):
            rec.update(running=True, done_at=None)
            out.append({"id": key, "name": card["name"], "type": card["type"], "running": True, "ends": ends})
        else:
            if rec.get("running"):
                rec.update(running=False, done_at=now)
            if rec.get("done_at") and now - rec["done_at"] < LAUNDRY_DONE_S:
                out.append({"id": key, "name": card["name"], "type": card["type"], "running": False,
                            "done_at": rec["done_at"]})
    return out


# -- what one person would see -------------------------------------------------------------------------
def candidates(h: Any, person: dict[str, Any], facts: dict[str, Any], now: float) -> list[dict[str, Any]]:
    pid, role = person["id"], person["role"]
    grown = role in GROWN
    tz = h.policy.tz
    out: list[dict[str, Any]] = []

    for hz in facts["hazards"]:
        if pid in hz["people"]:
            out.append(item("hazard", f"device:{hz['eid']}", "safety", f"{hz['what']}: {hz['name']}",
                            detail=f"Since {_clock(hz['at'], tz)}", symbol="exclamationmark.triangle.fill",
                            tint="bad", ref="thomascreek://alerts", why="A hazard sensor is going off"))

    ring = facts["ring"]
    if ring and pid in (ring.get("people") or []):
        out.append(item("doorbell", "doorbell", "safety", "Someone's at the front door", symbol="bell.fill",
                        tint="bad", until=float(ring["at"]) + 180, why="The doorbell rang"))

    if grown and facts["weather"]:
        away = _away(h, person)
        for a in facts["weather"][:2]:
            warn = a["level"] == "warning"
            onset = _iso(a.get("onset"))
            on_now = onset is None or onset <= now
            urg = ("safety" if on_now else "act") if warn else ("act" if away else "soon")
            ends = _iso(a.get("ends"))
            when = f"Until {_clock(ends, tz)}" if ends and on_now else (f"From {_clock(onset, tz)}" if onset else None)
            parts = [x for x in (when, "You're out" if away and not warn else None) if x]
            detail = " · ".join(parts) or None
            out.append(item("weather", f"weather:{a.get('event')}", urg, str(a.get("event") or "Weather alert"),
                            detail=detail, symbol="cloud.bolt.rain.fill", tint="bad" if warn else "warn",
                            until=ends, ref=f"thomascreek://weather/alert/{a.get('id')}",
                            why="An official weather " + ("warning" if warn else "watch") + " covers the house"))

    if grown:
        away = _away(h, person)
        for o in facts["ovens"]:
            if o["person"] and o["person"] != pid and o["timer_ends"]:
                continue  # someone else's timer is theirs; a forgotten oven is everyone's
            if o["timer_ends"]:
                left = o["timer_ends"] - now
                what = o["what"] or o["label"]
                out.append(item("oven_timer", f"device:{o['eid']}", "act" if left <= 300 else "soon", what,
                                detail=o["label"] + (f" at {int(o['temp'])}°" if o.get("temp") else ""),
                                symbol="timer", tint="warn", ends_at=o["timer_ends"], until=o["timer_ends"] + 600,
                                ref=f"thomascreek://kitchen/{o['eid']}", why="An oven timer is running",
                                score=KIND_SCORE["oven_timer"] + max(0.0, 0.1 - left / 36000)))
            elif o["hours"] >= 2 or o["late"] or away:
                why = "Nobody's home" if away else ("It's late" if o["late"] else f"On {int(o['hours'])} h, no timer")
                out.append(item("oven_on", f"device:{o['eid']}", "safety", f"The {o['label'].lower()} is still on",
                                detail=why, symbol="flame.fill", tint="bad",
                                ref=f"thomascreek://kitchen/{o['eid']}", why=why))

        for ld in facts["laundry"]:
            noun = ld["name"] if ld["name"] not in ("Washer", "Dryer") else f"The {ld['type']}"
            if ld["running"] and ld.get("ends") and 0 < ld["ends"] - now <= LAUNDRY_SOON_S:
                out.append(item("laundry", f"device:{ld['id']}", "soon", f"{noun} is almost done",
                                symbol=f"{ld['type']}.fill", tint="info", ends_at=ld["ends"],
                                until=ld["ends"] + LAUNDRY_DONE_S, ref="thomascreek://home",
                                why="The cycle ends soon"))
            elif not ld["running"] and ld.get("done_at"):
                out.append(item("laundry", f"device:{ld['id']}", "fyi", f"{noun} is done",
                                detail=f"Finished {_clock(ld['done_at'], tz)}", symbol=f"{ld['type']}.fill",
                                tint="good", until=ld["done_at"] + LAUNDRY_DONE_S, ref="thomascreek://home",
                                why="The cycle just finished"))

    try:
        rows = h.alerts.history(pid, kind="package", limit=1) if role != "guest" else []
    except Exception:  # noqa: BLE001
        rows = []
    for r in rows:
        if now - float(r["ts"]) < PACKAGE_S:
            out.append(item("package", "package", "fyi", r.get("title") or "A package at the door",
                            detail=f"{r.get('body') or 'Camera'} · {_clock(float(r['ts']), tz)}",
                            symbol="shippingbox.fill", tint="warn", until=float(r["ts"]) + PACKAGE_S,
                            ref=r.get("ref") or "thomascreek://cameras", why="A camera saw a package"))

    out.extend(_bedtimes(h, person, now))

    from . import nowplaying_live

    if nowplaying_live.wants(h, pid):
        try:
            tvs = nowplaying_live.tvs_for(h, person)
        except Exception:  # noqa: BLE001
            tvs = []
        if tvs:
            out.append(item("now_playing", "now_playing", "ambient", tvs[0]["title"], detail=tvs[0]["name"],
                            symbol="tv.fill", why="A TV is playing for you"))
    return out


def _away(h: Any, person: dict[str, Any]) -> bool:
    try:
        return h.household.presence(person).get("home") is False
    except Exception:  # noqa: BLE001
        return False


def _bedtimes(h: Any, person: dict[str, Any], now: float) -> list[dict[str, Any]]:
    """A child's bedtime counting down: on the child's own phone, and on the grown-ups' phones."""
    from .smart import _bedtime

    if person["role"] not in (*GROWN, "child"):
        return []
    tz = h.policy.tz
    local = datetime.fromtimestamp(now, tz)
    m = local.hour * 60 + local.minute
    kids = [person] if person["role"] == "child" else h.db.people_with_role("child")
    out = []
    for k in kids:
        try:
            bt = _bedtime(h.smart, k)
        except Exception:  # noqa: BLE001
            continue
        if not (bt - BEDTIME_LEAD_M <= m < bt):
            continue
        at = local.replace(hour=bt // 60, minute=bt % 60, second=0, microsecond=0).timestamp()
        own = k["id"] == person["id"]
        title = "Bedtime" if own else f"{_first(k['name'])}'s bedtime"
        out.append(item("bedtime", f"person:{k['id']}:bedtime", "soon", title, detail=f"At {_clock(at, tz)}",
                        symbol="moon.zzz.fill", tint="night", ends_at=at, until=at,
                        ref="thomascreek://kids" if not own else "thomascreek://home",
                        why="Bedtime is close", score=KIND_SCORE["bedtime"] + (0.05 if own else 0.0)))
    return out


# -- choosing ------------------------------------------------------------------------------------------
def choose(items: list[dict[str, Any]], current: str | None = None, now: float | None = None) -> dict[str, Any] | None:
    """The one item that gets the Lock Screen. Urgency first, then score. The card already up stays up against an
    equal newcomer, so two moments of the same weight don't take turns."""
    now = time.time() if now is None else now
    live = [i for i in items if not i.get("held") and (i.get("until") is None or i["until"] > now)]
    if not live:
        return None
    live.sort(key=lambda i: (RANK.get(i["urgency"], 9), -float(i.get("score") or 0)))
    top = live[0]
    if current:
        keep = next((i for i in live if i["subject"] == current), None)
        if keep is not None and RANK.get(keep["urgency"], 9) <= RANK.get(top["urgency"], 9):
            return keep
    return top


def _edit(h: Any, person: dict[str, Any], items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Through the screen editor (hub/editor.py) when it is there: dead devices, house mode and learning can hold an
    item. A safety item always comes back, whatever a step did."""
    ed = getattr(h, "editor", None)
    if ed is None or not items:
        return items
    try:
        subject = h.subject_for_person(person, not _away(h, person))
        shown = ed.edit(items, ed.ctx(subject, "lock", owner=f"person:{person['id']}"))
    except Exception as exc:  # noqa: BLE001
        log.info("lock screen editor step failed: %s", type(exc).__name__)
        return items
    shown = list(shown or [])
    ids = {i["id"] for i in shown}
    shown += [i for i in items if i["urgency"] == "safety" and i["id"] not in ids]
    return shown


def _picks(h: Any) -> dict[str, dict[str, Any]]:
    return h.__dict__.setdefault("_lock_picks", {})


def blocks(h: Any, person_id: str, kind: str, now: float | None = None) -> bool:
    """Something else owns this person's Lock Screen (Now playing asks before it starts or stays)."""
    now = time.time() if now is None else now
    p = _picks(h).get(person_id)
    return bool(p and now - p["at"] < PICK_TTL_S and p["kind"] != kind)


OWN_CARDS = ("doorbell", "now_playing")  # kinds with their own Live Activity, not the House moment card


def _can_show(h: Any, person_id: str) -> bool:
    """One of this person's active phones has handed over a House moment token (start or running)."""
    for d in h.db.devices(person_id):
        if d.get("status") != "active":
            continue
        start = h.db.kv_get(KV_START + d["id"])
        if (isinstance(start, dict) and start.get("token")) or _live(h, d["id"]).get("tokens"):
            return True
    return False


def wants(h: Any, person_id: str) -> bool:
    try:
        return bool(h.alerts.prefs(person_id).get("lock_screen", True))
    except Exception:  # noqa: BLE001
        return True


def owner(h: Any, person_id: str) -> dict[str, Any] | None:
    """What owns this person's Lock Screen now, for the app and the admin page."""
    p = _picks(h).get(person_id)
    if not p or time.time() - p["at"] >= PICK_TTL_S:
        return None
    return {"kind": p["kind"], "subject": p["subject"], "urgency": p["urgency"], "title": p.get("title")}


# -- the card ----------------------------------------------------------------------------------------
def set_start_token(h: Any, device_id: str, token: str | None, env: str) -> None:
    h.db.kv_set(KV_START + device_id, {"token": token, "env": env} if token else None)


def add_activity(h: Any, device_id: str, activity_id: str, token: str, env: str) -> None:
    st = _live(h, device_id)
    rows = [r for r in st.get("tokens") or [] if r.get("id") != activity_id and r.get("token") != token]
    rows.append({"id": activity_id, "token": token, "env": env})
    st["tokens"] = rows[-3:]
    h.db.kv_set(KV_LIVE + device_id, st)


def _live(h: Any, device_id: str) -> dict[str, Any]:
    st = h.db.kv_get(KV_LIVE + device_id)
    return dict(st) if isinstance(st, dict) else {}


def state(it: dict[str, Any], now: float) -> dict[str, Any]:
    """HouseMomentAttributes.ContentState (ios/Shared/HouseMomentAttributes.swift)."""
    p = it["payload"]
    return {"kind": p["kind"], "title": p["title"], "detail": p["detail"], "symbol": p["symbol"], "tint": p["tint"],
            "urgency": p["urgency"], "endsAtUnix": p["endsAtUnix"], "ref": p["ref"], "sinceUnix": int(now)}


def _sig(content: dict[str, Any]) -> str:
    c = {k: v for k, v in content.items() if k != "sinceUnix"}
    return hashlib.sha256(json.dumps(c, sort_keys=True, default=str).encode()).hexdigest()[:16]


async def _send(h: Any, token: str, env: str | None, payload: dict[str, Any]) -> Any:
    return await h.apns.send(token, payload, env=env or "production", push_type="liveactivity",
                             topic_suffix=".push-type.liveactivity", priority=10)


async def _drive(h: Any, device: dict[str, Any], it: dict[str, Any] | None, now: float,
                 counts: dict[str, int]) -> None:
    """Bring one phone's House moment card in line with the pick: start, update in place, or end."""
    did = device["id"]
    st = _live(h, did)
    tokens = st.get("tokens") or []
    stamp = int(now)
    if it is None or it["kind"] in OWN_CARDS:
        if tokens:
            for t in tokens:
                await _send(h, t["token"], t.get("env"), {"aps": {
                    "timestamp": stamp, "event": "end", "dismissal-date": stamp,
                    "content-state": {**(st.get("content") or {}), "sinceUnix": stamp}}})
                counts["ended"] += 1
            st.update(tokens=[], key=None, sig=None, content=None)
            if it is not None:
                st["started_at"] = None  # it stepped aside (a ring, the TVs): the next moment may start at once
            h.db.kv_set(KV_LIVE + did, st)
        return
    content = state(it, now)
    sig = _sig(content)
    urgent = RANK[it["urgency"]] <= RANK["act"]
    stale = int(it["until"]) if it.get("until") else None
    if tokens:
        if st.get("sig") == sig:
            return
        new_owner = st.get("key") != it["subject"]
        aps: dict[str, Any] = {"timestamp": stamp, "event": "update", "content-state": content}
        if stale:
            aps["stale-date"] = stale
        if new_owner and urgent:
            aps["alert"] = {"title": it["payload"]["alert"], "body": it["payload"]["detail"] or ""}
        for t in list(tokens):
            res = await _send(h, t["token"], t.get("env"), {"aps": aps})
            if getattr(res, "token_dead", False):
                st["tokens"] = [x for x in st.get("tokens") or [] if x is not t]
            counts["updated"] += 1
        st.update(key=it["subject"], sig=sig, content=content)
        h.db.kv_set(KV_LIVE + did, st)
        return
    # No card on this phone yet: start one by push (the phone answers with the card's own token). The same moment is
    # never started twice; another waits RESTART_S after the last start unless it is urgent.
    if st.get("started_at"):
        if st.get("key") == it["subject"]:
            return
        if not urgent and now - float(st["started_at"]) < RESTART_S:
            return
    start = h.db.kv_get(KV_START + did)
    if not isinstance(start, dict) or not start.get("token"):
        return
    aps = {"timestamp": stamp, "event": "start", "content-state": content,
           "attributes-type": "HouseMomentAttributes", "attributes": {"house": "Thomas Creek"},
           "alert": {"title": it["payload"]["alert"], "body": it["payload"]["detail"] or ""}}
    if stale:
        aps["stale-date"] = stale
    res = await _send(h, start["token"], start.get("env"), {"aps": aps})
    if getattr(res, "token_dead", False):
        set_start_token(h, did, None, "production")
        return
    if getattr(res, "ok", False):
        counts["started"] += 1
        h.db.kv_set(KV_LIVE + did, {"tokens": [], "key": it["subject"], "sig": sig, "content": content,
                                    "started_at": now})


async def sync(h: Any, now: float | None = None) -> dict[str, int]:
    """Choose each person's one Lock Screen item, drive the House moment card to it, then let Now playing follow."""
    counts = {"started": 0, "updated": 0, "ended": 0}
    now = time.time() if now is None else now
    facts = house_facts(h, now)
    picks = _picks(h)
    for person in h.db.people_with_role(*GROWN, "child", "guest"):
        pid = person["id"]
        try:
            items = candidates(h, person, facts, now)
        except Exception as exc:  # noqa: BLE001
            log.info("lock screen candidates failed: %s", type(exc).__name__)
            items = []
        if not (wants(h, pid) and _can_show(h, pid)):
            # No phone of theirs can show the House moment card (switched off, or no app build with it yet): those
            # items can't own the Lock Screen, so Now playing isn't taken away for a card that never appears.
            items = [i for i in items if i["kind"] in OWN_CARDS]
        cur = picks.get(pid)
        it = choose(_edit(h, person, items), cur["subject"] if cur else None, now)
        if it is None:
            picks.pop(pid, None)
        else:
            picks[pid] = {"kind": it["kind"], "subject": it["subject"], "urgency": it["urgency"],
                          "title": it["payload"]["title"], "at": now}
        show = it
        apns = getattr(h, "apns", None)
        if apns is None or not apns.enabled:
            continue
        for device in h.db.devices(pid):
            if device.get("status") == "active":
                try:
                    await _drive(h, device, show, now, counts)
                except Exception as exc:  # noqa: BLE001
                    log.info("lock screen push failed: %s", type(exc).__name__)
    from . import nowplaying_live

    await nowplaying_live.sync(h, now)
    return counts


def kick(h: Any) -> None:
    """Something changed (a ring, a leak, an oven timer): sync soon, once, off the caller."""
    if getattr(h, "_lock_pending", False):
        return

    async def run() -> None:
        try:
            await asyncio.sleep(1)
            await sync(h)
        except Exception as exc:  # noqa: BLE001
            log.info("lock screen sync failed: %s", type(exc).__name__)
        finally:
            h._lock_pending = False

    try:
        asyncio.get_running_loop().create_task(run())
        h._lock_pending = True
    except RuntimeError:
        pass
