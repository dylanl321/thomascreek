"""The Network area's overview: the internet, the devices, the kids' internet, security and rules on one page.

One snapshot, read from the 140Thomas Firewalla in parallel (the box, its alarms and its rules) plus the device list
the hub already keeps (hub/netdevices.py), cached for five minutes so the page opens in well under a second.

Kids only for anything about what someone does online (Dylan, Dec 23 2026: "Just kids for now. No adults anything"):
 - Video, gaming and adult-site alarms are kept only for a child's device. Every other device's are dropped.
 - A grown-up's device never appears by name in a security alarm: it is counted as "a grown-up's device", without
   the message or the far end.
 - Other devices (shared, the house's, nobody's) show their name and the kind of alarm, never the far address.
Nothing here changes a rule: the page reads and links; pausing a child stays where it is today.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime
from typing import Any

from .adapters.base import AdapterError

log = logging.getLogger("hub.netview")

TTL_S = 300.0
RETRY_S = 30.0              # a snapshot with a part missing is read again this soon
KEEP_PART_S = 12 * 3600.0   # a part that fails shows its last answer, this old at most
STALE_S = 1800.0
ALARM_LIMIT = 500
WARM_FIRST_S = 45.0
CALL_S = 4.0
DAY = 86400
NEW_S = 3 * DAY
OLD_DAYS = 30
GROWN = ("admin", "adult")
_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b|\b[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){3,7}\b", re.I)

# Firewalla alarm types (MSP API): id -> (kind, words, group)
ALARMS: dict[int, tuple[str, str, str]] = {
    1: ("security", "Security activity", "security"), 2: ("upload", "Unusual upload", "security"),
    3: ("bandwidth", "Large data use", "data"), 4: ("plan", "Monthly data plan", "data"),
    5: ("new_device", "New device joined", "devices"), 6: ("back_online", "Device back online", "devices"),
    7: ("offline", "Device went offline", "devices"), 8: ("video", "Video", "kids"), 9: ("gaming", "Gaming", "kids"),
    10: ("porn", "Adult site", "kids"), 11: ("vpn", "VPN use", "security"),
    12: ("vpn_ok", "VPN connection restored", "internet"), 13: ("vpn_err", "VPN connection error", "internet"),
    14: ("open_port", "Open port", "security"), 15: ("internet", "Internet connection changed", "internet"),
    16: ("large_upload", "Large upload", "security"),
}
ACTIVITY = {8, 9, 10}           # what someone does: children only
GROWN_OK = {1, 2, 14, 16}       # on a grown-up's device only these show, without its name: security, not use
GROUPS = {"security": "Security", "internet": "Internet", "devices": "Devices", "data": "Data use",
          "kids": "Kids"}
INTEL = {"malware": "a known malware address", "phishing": "a phishing site", "spam": "a spam source",
         "botnet": "a botnet", "tor": "the Tor network", "intel": "a flagged address"}


def _ts(v: Any) -> float:
    """Firewalla gives seconds (sometimes as a string, sometimes milliseconds) or an ISO time."""
    if v is None or v == "":
        return 0.0
    if isinstance(v, (int, float)) or (isinstance(v, str) and v.replace(".", "", 1).isdigit()):
        t = float(v)
        return t / 1000 if t > 1e11 else t
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _mac(dev: Any) -> str:
    if not isinstance(dev, dict):
        return ""
    return str(dev.get("id") or dev.get("mac") or "").upper()


def _people(hub: Any) -> dict[str, dict[str, Any]]:
    return {p["id"]: p for p in hub.db.people()}


def _owners(hub: Any) -> dict[str, str]:
    from . import netdevices

    try:
        return netdevices.owners(hub)
    except Exception:  # noqa: BLE001 - no owners known yet
        return {}


def alarm_rows(hub: Any, raw: list[dict[str, Any]], now: float | None = None) -> list[dict[str, Any]]:
    """Firewalla's alarms in plain words, cut to what this page may show (see the module note)."""
    from . import netdevices

    now = now or time.time()
    people, owners = _people(hub), _owners(hub)
    out = []
    for a in raw:
        try:
            t = int(a.get("type") or 0)
        except (TypeError, ValueError):
            continue
        if t not in ALARMS:
            continue
        kind, words, group = ALARMS[t]
        dev: dict[str, Any] = a["device"] if isinstance(a.get("device"), dict) else {}
        mac = _mac(dev)
        owner = people.get(owners.get(mac, "")) if mac else None
        role = (owner or {}).get("role")
        if t in ACTIVITY and role != "child":
            continue                     # what a grown-up, a guest or an unknown device does is not shown
        row: dict[str, Any] = {"id": str(a.get("aid") or ""), "type": t, "kind": kind, "words": words,
                               "group": group, "at": _ts(a.get("ts")), "device": None, "device_id": None,
                               "owner": None, "child": role == "child", "detail": None}
        if role in GROWN:
            row["device"] = "A grown-up's device"
        elif mac and not mac.startswith("IF:"):
            row["device"] = netdevices.display_name(hub, mac, dev.get("name")) if mac else None
            row["device_id"] = mac
            row["owner"] = (owner or {}).get("name")
            remote: dict[str, Any] = a["remote"] if isinstance(a.get("remote"), dict) else {}
            if t == 1:
                what = INTEL.get(str(remote.get("intel_category") or remote.get("category") or ""), "a flagged address")
                region = str(remote.get("region") or remote.get("country") or "")
                row["detail"] = f"reached {what}" + (f" ({region})" if region else "")
            elif t == 14:
                port = (dev.get("port_info") or {}).get("port") if isinstance(dev.get("port_info"), dict) else None
                row["detail"] = f"port {port} open to the internet" if port else "a port open to the internet"
            elif role == "child" and t in ACTIVITY:
                row["detail"] = str(remote.get("domain") or remote.get("name") or "") or None
        if t in (12, 13, 15) and role not in GROWN:
            # About the house's line, not a person. Addresses are taken out.
            row["detail"] = _IP.sub("an address", str(a.get("message") or ""))[:160] or None
        if role in GROWN and t not in GROWN_OK:
            continue                     # a grown-up's data use, comings and goings: not shown
        out.append(row)
    out.sort(key=lambda r: -r["at"])
    return out


def _rule_kids(hub: Any, rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each child: their devices and whether their internet is paused right now (from the rules just read)."""
    fw = hub.firewalla
    status = {str(r.get("id")): r.get("status") for r in rules}
    owners = _owners(hub)
    from . import netdevices

    devices = {d["id"].upper(): d for d in hub.netdevices.listing()["devices"]} if hub.netdevices.rows else {}
    out = []
    for p in hub.db.people_with_role("child"):
        ids = [i for i in fw.rules_for(p["id"])]
        known = [i for i in ids if i in status]
        paused = any(status.get(i) != "paused" for i in known) if known else None
        macs = sorted({m for m, pid in owners.items() if pid == p["id"]})
        devs = []
        for m in macs:
            d = devices.get(m)
            devs.append({"id": m, "name": (d or {}).get("name") or netdevices.display_name(hub, m),
                         "online": bool((d or {}).get("online")), "type": (d or {}).get("type_title")})
        out.append({"id": p["id"], "name": p["name"], "managed": bool(ids), "paused": paused if rules else None,
                    "rules": len(ids), "devices": devs, "online": sum(1 for d in devs if d["online"])})
    return out


def _rules_summary(rules: list[dict[str, Any]], kid_rules: int) -> dict[str, Any]:
    by_action: dict[str, int] = {}
    by_target: dict[str, int] = {}
    active = paused = 0
    for r in rules:
        if r.get("status") == "paused":
            paused += 1
            continue
        active += 1
        a = str(r.get("action") or "other")
        by_action[a] = by_action.get(a, 0) + 1
        tgt: dict[str, Any] = r["target"] if isinstance(r.get("target"), dict) else {}
        k = str(tgt.get("type") or r.get("target_type") or "other")
        by_target[k] = by_target.get(k, 0) + 1
    return {"total": len(rules), "active": active, "paused": paused, "kids": kid_rules,
            "by_action": sorted(by_action.items(), key=lambda x: -x[1]),
            "by_target": sorted(by_target.items(), key=lambda x: -x[1])}


TARGET_WORDS = {"internet": "Whole internet", "domain": "Sites", "category": "Kinds of sites", "app": "Apps",
                "region": "Countries", "ip": "Addresses", "net": "Address ranges", "remotePort": "Ports",
                "targetList": "Lists", "device": "Devices", "other": "Other"}
ACTION_WORDS = {"block": "Block", "allow": "Allow", "timelimit": "Time limit", "route": "Route", "qos": "Speed"}


def _devices(hub: Any, now: float) -> dict[str, Any]:
    nd = hub.netdevices
    listing = nd.listing() if nd.rows else {"devices": [], "read_at": None}
    devs = [d for d in listing["devices"] if not d["hidden"]]
    people = _people(hub)
    kinds: dict[str, list[int]] = {}
    nets: dict[str, list[int]] = {}
    per: dict[str, int] = {}
    for d in devs:
        k = kinds.setdefault(d["type_title"], [0, 0])
        k[0] += 1
        k[1] += 1 if d["online"] else 0
        n = nets.setdefault(str(d.get("network") or "Other"), [0, 0])
        n[0] += 1
        n[1] += 1 if d["online"] else 0
        if d.get("owner") and d["owner"] in people:
            per[d["owner"]] = per.get(d["owner"], 0) + 1
    personal = {"Phone", "Tablet", "Computer", "Watch", "Game console"}
    return {
        "total": len(devs), "online": sum(1 for d in devs if d["online"]),
        "new": [{"id": d["id"], "name": d["name"], "type": d["type_title"], "owner": d.get("owner_name")}
                for d in devs if d.get("new")],
        "unowned_personal": sum(1 for d in devs if not d.get("owner") and d["type_title"] in personal),
        "old": sum(1 for d in devs if (d.get("seen_days") or 0) >= OLD_DAYS),
        "suggestions": sum(1 for d in listing["devices"] if d.get("suggestion")),
        "put_away": sum(1 for d in listing["devices"] if d["hidden"]),
        "kinds": sorted(([k, v[0], v[1]] for k, v in kinds.items()), key=lambda x: -x[1]),
        "networks": sorted(([k, v[0], v[1]] for k, v in nets.items()), key=lambda x: -x[1]),
        "people": sorted(([people[p]["name"], n, people[p].get("role")] for p, n in per.items()),
                         key=lambda x: (-x[1], x[0])),
        "read_at": listing.get("read_at"),
    }


def _days(alarms: list[dict[str, Any]], now: float, n: int = 14, tz: Any = None) -> list[dict[str, Any]]:
    """Alarms per day for the last n days, by group, oldest first: the overview's bar chart."""
    today = datetime.fromtimestamp(now, tz).date()
    days: list[dict[str, Any]] = [{"day": (datetime.fromordinal(today.toordinal() - i)).date().isoformat(),
             "label": datetime.fromordinal(today.toordinal() - i).strftime("%a %-d"),
             **{g: 0 for g in GROUPS}} for i in range(n - 1, -1, -1)]
    index = {d["day"]: d for d in days}
    for a in alarms:
        if not a["at"]:
            continue
        key = datetime.fromtimestamp(a["at"], tz).date().isoformat()
        if key in index:
            index[key][a["group"]] += 1
    return days


def needs(snap: dict[str, Any]) -> list[dict[str, Any]]:
    """What wants a person on the network, most urgent first: {level, text, href}."""
    out: list[dict[str, Any]] = []
    if snap.get("limited"):
        kept = snap.get("kept_at")
        out.append({"level": "warn", "text": "Firewalla is limiting how often the hub may ask it, until about "
                    f"{snap['limited']}. That is about this page, not the house's internet. "
                    + (f"Some of what's shown is from {kept}." if kept else "This page fills itself in after that."),
                    "href": "/admin/network"})
    elif snap.get("errors"):
        out.append({"level": "bad", "text": "The Firewalla didn't answer part of this: "
                    + ", ".join(sorted(snap["errors"])) + ". What's shown may be out of date.",
                    "href": "/admin/network?fresh=1"})
    net = snap.get("internet") or {}
    if net.get("online") is False:
        out.append({"level": "bad", "text": "The Firewalla box is offline.", "href": "/admin/network/security"})
    day = [a for a in snap.get("alarms") or [] if a["group"] == "security" and a["at"] > snap["at"] - DAY]
    if day:
        devs = {a["device"] or "Unknown" for a in day}
        out.append({"level": "bad" if any(a["type"] == 1 for a in day) else "warn",
                    "text": f"{len(day)} security alarm{'s' if len(day) != 1 else ''} in the last day "
                    f"({', '.join(sorted(devs)[:3])}{'…' if len(devs) > 3 else ''}).",
                    "href": "/admin/network/security"})
    kids_flag = [a for a in snap.get("alarms") or [] if a["type"] == 10 and a["at"] > snap["at"] - DAY]
    if kids_flag:
        out.append({"level": "bad", "text": f"Adult site alarm on {kids_flag[0]['device']} in the last day.",
                    "href": "/admin/network/kids"})
    d = snap.get("devices") or {}
    if d.get("new"):
        nobody = [x for x in d["new"] if not x.get("owner")]
        if nobody:
            out.append({"level": "warn", "text": f"{len(nobody)} new device{'s' if len(nobody) != 1 else ''} on the "
                        f"Wi-Fi without an owner: {', '.join(x['name'] for x in nobody[:3])}"
                        f"{'…' if len(nobody) > 3 else ''}.", "href": "/admin/network/devices?f=new"})
    if d.get("suggestions"):
        many = "s" if d["suggestions"] != 1 else ""
        out.append({"level": "note", "text": f"{d['suggestions']} device suggestion{many}"
                    " waiting for you (names, owners, put away).", "href": "/admin/network/devices#sugg"})
    ports = {a["device"] for a in snap.get("alarms") or [] if a["type"] == 14}
    if ports:
        out.append({"level": "warn", "text": f"{len(ports)} device{'s' if len(ports) != 1 else ''} with a port open "
                    "to the internet.", "href": "/admin/network/security#ports"})
    for k in snap.get("kids") or []:
        if k["devices"] and not k["managed"]:
            out.append({"level": "note", "text": f"{k['name']} has devices but no internet pause rule yet.",
                        "href": "/admin/network/devices?f=" + k["id"]})
    return out


async def _call(name: str, coro: Any, errors: dict[str, str]) -> Any:
    try:
        return await asyncio.wait_for(coro, CALL_S)
    except asyncio.TimeoutError:
        errors[name] = "too slow"
    except AdapterError as exc:
        errors[name] = str(exc)
    except Exception as exc:  # noqa: BLE001 - one part missing never breaks the page
        log.warning("netview: %s failed (%s)", name, type(exc).__name__)
        errors[name] = type(exc).__name__
    return None


async def snapshot(hub: Any, *, fresh: bool = False) -> dict[str, Any]:
    """The overview's facts. Fresh for five minutes; up to half an hour old it is shown at once while a new read
    runs behind it, so the page never waits on the Firewalla except the very first time (or on Read again)."""
    if not fresh:
        snap = peek(hub)
        if snap is not None:
            return snap
        task = getattr(hub, "_netview_task", None)
        if task is not None and not task.done():
            return await asyncio.shield(task)   # a read is already on its way: wait for that one
    return await _read(hub)


def peek(hub: Any) -> dict[str, Any] | None:
    """The last snapshot if it is under half an hour old, at once. Older than five minutes, a new read starts behind
    it. None when there is nothing to show yet (the page then shows a placeholder that fills itself)."""
    hub._netview_seen = time.time()
    cache = getattr(hub, "_netview_cache", None)
    if not cache:
        return None
    age = time.time() - cache["at"]
    if age >= STALE_S:
        return None
    if age >= (RETRY_S if cache.get("errors") else TTL_S):
        refresh(hub)
    return cache


def refresh(hub: Any, *, drop: bool = False) -> asyncio.Task[dict[str, Any]]:
    """Start a read behind the page unless one is already running. drop=True forgets the old snapshot first."""
    if drop:
        hub._netview_cache = None
        forget = getattr(hub.firewalla, "forget", None)
        if forget:
            forget()
    task = getattr(hub, "_netview_task", None)
    if task is None or task.done():
        task = asyncio.create_task(_read(hub))
        hub._netview_task = task
    return task


async def warm_loop(hub: Any) -> None:
    """Keep the snapshot warm: every five minutes while someone looked in the last half hour, else every half hour, so
    the first look after a quiet spell is still instant."""
    await asyncio.sleep(WARM_FIRST_S)
    while True:
        try:
            await refresh(hub)
        except Exception as exc:  # noqa: BLE001 - try again next time
            log.warning("netview: warm read failed (%s)", type(exc).__name__)
        seen = getattr(hub, "_netview_seen", 0.0) or 0.0
        await asyncio.sleep(TTL_S if time.time() - seen < STALE_S else STALE_S)


def start(hub: Any) -> None:
    if getattr(hub, "_netview_warm", None) is None and hub.firewalla.enabled:
        hub._netview_warm = asyncio.create_task(warm_loop(hub))


async def _read(hub: Any) -> dict[str, Any]:
    now = time.time()
    fw = hub.firewalla
    errors: dict[str, str] = {}
    started = time.monotonic()
    box, alarms, rules = await asyncio.gather(
        _call("box", fw.box(), errors), _call("alarms", fw.alarms(limit=ALARM_LIMIT), errors),
        _call("rules", fw.rules(), errors))
    if not hub.netdevices.rows and not errors:
        # The device list's own sweep runs every half hour: after a refusal it would stay empty that long.
        try:
            await asyncio.wait_for(hub.netdevices.sweep(ai=False), CALL_S)
        except Exception as exc:  # noqa: BLE001 - the tiles say the list isn't read yet
            log.info("netview: device list not read (%s)", type(exc).__name__)
    took = time.monotonic() - started
    # A part Firewalla didn't answer keeps its last answer, so a refusal never empties the page.
    kept: dict[str, tuple[float, Any]] = hub.__dict__.setdefault("_netview_parts", {})
    old: list[float] = []
    parts = {"box": box, "alarms": alarms, "rules": rules}
    for name, value in parts.items():
        if value is not None:
            kept[name] = (now, value)
        elif name in kept and now - kept[name][0] < KEEP_PART_S:
            old.append(kept[name][0])
            parts[name] = kept[name][1]
    box, alarms, rules = parts["box"], parts["alarms"], parts["rules"]
    tz = getattr(getattr(hub, "policy", None), "tz", None)
    until = getattr(fw, "limited_says", None)

    def clock(ts: float) -> str:
        at = datetime.fromtimestamp(ts, tz)
        return at.strftime("%-I:%M %p" if at.date() == datetime.fromtimestamp(now, tz).date() else "%A %-I:%M %p")

    rules = rules or []
    kids = _rule_kids(hub, rules)
    rows = alarm_rows(hub, alarms or [], now)
    stamps = [_ts(a.get("ts")) for a in alarms or []]
    # Only the newest ALARM_LIMIT arrive: when that many came, they reach back only to the oldest one.
    since = min((t for t in stamps if t), default=None) if len(alarms or []) >= ALARM_LIMIT else None
    month = [a for a in rows if a["at"] > now - 30 * DAY]
    groups: dict[str, int] = {}
    for a in month:
        groups[a["words"]] = groups.get(a["words"], 0) + 1
    ports: dict[str, dict[str, Any]] = {}
    for a in rows:
        if a["type"] == 14 and a["device"]:
            ports.setdefault(a["device"], {"device": a["device"], "detail": a["detail"], "at": a["at"]})
    line = [a for a in rows if a["group"] == "internet"][:8]
    snap = {
        "at": now, "took": round(took, 2), "errors": errors,
        "limited": clock(until) if errors and until else None, "kept_at": clock(min(old)) if old else None,
        "used": fw.used_today() if hasattr(fw, "used_today") else None,
        "alarms_read": alarms is not None,
        "internet": {
            "online": None if not box else bool(box.get("online", True)),
            "box": (box or {}).get("name"), "model": (box or {}).get("model"), "version": (box or {}).get("version"),
            "changes": line, "last_change": line[0]["at"] if line else None,
            "answered_ms": int(took * 1000) if not errors else None,
        },
        "devices": _devices(hub, now),
        "kids": kids,
        "alarms": rows,
        "alarm_kinds": sorted(groups.items(), key=lambda x: -x[1]),
        "alarms_since": since,
        "days": _days(rows, now, tz=tz),
        "ports": sorted(ports.values(), key=lambda p: -p["at"]),
        "rules": _rules_summary(rules, sum(k["rules"] for k in kids)) if rules else None,
    }
    snap["needs"] = needs(snap)
    hub._netview_cache = snap
    return snap


def badge(hub: Any) -> tuple[int, str] | None:
    """For the menu: how many network things want someone, from the last snapshot only (never calls out)."""
    snap = getattr(hub, "_netview_cache", None)
    if not snap:
        return None
    items = [n for n in snap.get("needs") or [] if n["level"] in ("bad", "warn")]
    if not items:
        return None
    return len(items), "bad" if any(n["level"] == "bad" for n in items) else "warn"


__all__ = ["snapshot", "peek", "refresh", "start", "badge", "alarm_rows", "needs", "ALARMS", "TARGET_WORDS",
           "ACTION_WORDS"]
