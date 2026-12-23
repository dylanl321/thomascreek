"""What the home network is doing, in plain words: Firewalla's flows read once, summed, and explained.

The hub asks the Firewalla (Thomas Creek box only) for its flows grouped by device, by device and category,
and by device and domain, plus the blocked ones. It sums them into one picture for a period, keeps a short
daily history per device so it can tell what is unusual, and lets the model write a few sentences about it
and answer questions about it. Every step has a plain fallback: with AI off, capped or failing, the same
facts are shown with sentences built by rules.

Who sees what (the household's default for browsing activity):
  - An admin sees the whole house, except the detail of another grown-up's own devices: those show only how
    much they used, never which sites or categories.
  - A grown-up (admin or adult) sees their own devices in full, and each child's.
  - Children, guests, shared screens and TVs see nothing here.
The model only ever gets the slice the asker may see, with names in place of addresses: no IPs, no MACs.

Device names and owners come from hub/netdevices.py (the device clean-up work) when it is there, else from
what presence learned about phones and the children's linked devices.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import statistics
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import aiusage

log = logging.getLogger("hub.netsense")

SUMMARY = aiusage.register("network_summary", "Network in plain words",
                           "Explains what is using the home network and anything unusual, on the admin page and "
                           "in the app.", area="house")
ASK = aiusage.register("network_ask", "Questions about the network",
                       "Answers questions like \"what used the internet last night?\" from Firewalla's flows.",
                       area="house")

PERIODS = {"1h": 3600, "24h": 86400, "7d": 7 * 86400}
FRESH_S = 600          # a picture younger than this is served as is
KEEP_S = 3600          # older than FRESH_S but younger than this: served, refreshed behind
DAILY_KV = "netsense.daily"
DAILY_KEEP = 15
SUMMARY_KV = "netsense.summary"
SUMMARY_KEEP_S = 3600
ASKS_PER_HOUR = 30

CATEGORIES = {
    "av": "Video and streaming", "social": "Social media", "games": "Games", "shopping": "Shopping",
    "porn": "Adult sites", "gamble": "Gambling", "vpn": "VPN apps", "p2p": "File sharing",
    "ad": "Ads and trackers", "intel": "Sites on the threat list", "edu": "School and learning",
    "": "Everything else",
}
KID_RISKY = ("porn", "gamble", "vpn", "p2p")
GB = 1024 ** 3
MB = 1024 ** 2


def label(cat: str | None) -> str:
    return CATEGORIES.get(cat or "", (cat or "Other").capitalize())


def size(n: float) -> str:
    """1536 -> '1.5 KB', in the units people read."""
    n = float(n or 0)
    for unit, step in (("GB", GB), ("MB", MB), ("KB", 1024)):
        if n >= step:
            v = n / step
            return f"{v:.1f} {unit}" if v < 100 else f"{v:.0f} {unit}"
    return f"{int(n)} B"


# -- who owns what -------------------------------------------------------------
def _owners(hub: Any) -> dict[str, str]:
    """{MAC: person_id}. The device clean-up module decides when it exists."""
    try:
        from . import netdevices  # type: ignore[attr-defined]

        return {str(k).upper(): v for k, v in (netdevices.owners(hub) or {}).items() if v}
    except Exception:  # noqa: BLE001 - not there yet, or failed: use what presence knows
        pass
    out: dict[str, str] = {}
    try:
        state = hub.db.kv_get("netdev.state") or {}
        out.update({str(m).upper(): r["owner"] for m, r in state.items() if isinstance(r, dict) and r.get("owner")})
    except Exception:  # noqa: BLE001
        pass
    try:
        for pid, devs in (hub.db.kv_get("presence.wifi_devices") or {}).items():
            for v in (devs or {}).values():
                if v.get("mac"):
                    out.setdefault(str(v["mac"]).upper(), pid)
    except Exception:  # noqa: BLE001
        pass
    try:
        for r in hub.db.all("SELECT mac, person_id FROM network_rules"):
            if r.get("mac"):
                out.setdefault(str(r["mac"]).upper(), r["person_id"])
        wifi = getattr(getattr(hub, "household", None), "wifi", None)
        for pid, macs in (getattr(wifi, "kid_macs", None) or {}).items():
            for m in macs:
                out.setdefault(str(m).upper(), pid)
    except Exception:  # noqa: BLE001
        pass
    return out


def _info(hub: Any, mac: str, fw_name: str | None) -> tuple[str, bool]:
    """(name to show, hidden) for one device."""
    try:
        from . import netdevices  # type: ignore[attr-defined]

        info = netdevices.device_info(hub, mac) or {}
        return netdevices.display_name(hub, mac, fw_name or mac), bool(info.get("hidden"))
    except Exception:  # noqa: BLE001
        pass
    try:
        row = (hub.db.kv_get("netdev.state") or {}).get(mac) or {}
        if row.get("name"):
            return str(row["name"]), bool(row.get("hidden"))
        return fw_name or "Unnamed device", bool(row.get("hidden"))
    except Exception:  # noqa: BLE001
        return fw_name or "Unnamed device", False


def _unnamed(name: str) -> bool:
    n = (name or "").strip().lower()
    return not n or n.startswith("unknown") or n == "unnamed device" or n.count(":") >= 5


# -- reading Firewalla -----------------------------------------------------------
@dataclass
class Picture:
    period: str
    start: float
    end: float
    at: float
    devices: dict[str, dict[str, Any]] = field(default_factory=dict)   # mac -> device row
    inbound_blocked: int = 0
    partial: list[str] = field(default_factory=list)


def _dev_row(d: dict[str, Any]) -> dict[str, Any]:
    return {"fw_name": d.get("name"), "type": d.get("device_type") or "", "vendor": d.get("mac_vendor"),
            "down": 0, "up": 0, "flows": 0, "cats": {}, "domains": {}, "blocked": 0, "blocked_domains": {}}


async def read(hub: Any, period: str) -> Picture:
    """One fresh picture from Firewalla: four grouped reads, in parallel."""
    fw = hub.firewalla
    end = time.time()
    start = end - PERIODS[period]
    pic = Picture(period=period, start=start, end=end, at=end)
    asks = {
        "device": fw.flows_grouped("device", start=start, end=end, query="status:ok", limit=200),
        "category": fw.flows_grouped("device,category", start=start, end=end, query="status:ok", limit=500),
        "domain": fw.flows_grouped("device,domain", start=start, end=end, query="status:ok", limit=500),
        "blocked": fw.flows_grouped("device,domain", start=start, end=end, query="status:blocked",
                                    sort_by="count:desc", limit=200),
    }
    got = await asyncio.gather(*asks.values(), return_exceptions=True)
    res = dict(zip(asks, got, strict=True))
    if isinstance(res["device"], BaseException):
        raise res["device"]
    devs = pic.devices

    def dev(g: dict[str, Any]) -> dict[str, Any] | None:
        d = g.get("device") or {}
        mac = str(d.get("id") or "").upper()
        if not mac or mac.startswith("IF:"):
            return None  # traffic from outside, counted as inbound
        row = devs.get(mac)
        if row is None:
            row = devs[mac] = _dev_row(d)
        if d.get("name") and not row.get("fw_name"):
            row["fw_name"] = d.get("name")
        return row

    for g in res["device"]:
        row = dev(g)
        if row is not None:
            row["down"], row["up"], row["flows"] = g["download"], g["upload"], g["count"]
    for name in ("category", "domain", "blocked"):
        rows = res[name]
        if isinstance(rows, BaseException):
            pic.partial.append(name)
            log.info("netsense: %s read failed (%s)", name, type(rows).__name__)
            continue
        for g in rows:
            d = g.get("device") or {}
            if str(d.get("id") or "").upper().startswith("IF:"):
                if name == "blocked":
                    pic.inbound_blocked += g["count"]
                continue
            row = dev(g)
            if row is None:
                continue
            if name == "category":
                row["cats"][g.get("category") or ""] = row["cats"].get(g.get("category") or "", 0) + g["total"]
            elif name == "domain":
                if g.get("domain"):
                    row["domains"][g["domain"]] = row["domains"].get(g["domain"], 0) + g["total"]
            else:
                row["blocked"] += g["count"]
                if g.get("domain"):
                    row["blocked_domains"][g["domain"]] = row["blocked_domains"].get(g["domain"], 0) + g["count"]
    return pic


class Sense:
    """The cached pictures and summaries. One per hub (`sense(hub)`)."""

    def __init__(self, hub: Any):
        self.hub = hub
        self.pictures: dict[str, Picture] = {}
        self._reading: dict[str, asyncio.Task[Picture]] = {}
        self._asks: dict[str, list[float]] = {}
        self.last_error: str | None = None

    async def picture(self, period: str) -> Picture:
        pic = self.pictures.get(period)
        age = time.time() - pic.at if pic else None
        if pic is not None and age is not None and age < FRESH_S:
            return pic
        task = self._reading.get(period)
        if task is None or task.done():
            task = self._reading[period] = asyncio.create_task(self._read(period))
        if pic is not None and age is not None and age < KEEP_S:
            return pic  # refreshed behind; the next call gets the new one
        return await task

    async def _read(self, period: str) -> Picture:
        try:
            pic = await read(self.hub, period)
        except Exception as exc:
            self.last_error = str(exc) or type(exc).__name__
            raise
        self.last_error = None
        self.pictures[period] = pic
        if period == "24h" and not pic.partial:
            try:
                remember_day(self.hub, pic)
            except Exception:  # noqa: BLE001 - history is a nicety
                log.exception("netsense: daily history not saved")
        return pic

    def may_ask(self, person_id: str) -> bool:
        now = time.time()
        recent = [t for t in self._asks.get(person_id, []) if now - t < 3600]
        if len(recent) >= ASKS_PER_HOUR:
            self._asks[person_id] = recent
            return False
        self._asks[person_id] = recent + [now]
        return True


def sense(hub: Any) -> Sense:
    s = getattr(hub, "_netsense", None)
    if s is None:
        s = Sense(hub)
        hub._netsense = s
    return s


# -- daily history and what is unusual -------------------------------------------
def _today(hub: Any) -> str:
    try:
        return hub.policy.now().date().isoformat()
    except Exception:  # noqa: BLE001
        return datetime.now().date().isoformat()


def remember_day(hub: Any, pic: Picture) -> None:
    """Keep the last 24 h per device under today's date (the latest read of the day wins)."""
    days = hub.db.kv_get(DAILY_KV) or {}
    days[_today(hub)] = {m: [d["down"] + d["up"], d["up"]] for m, d in pic.devices.items()
                         if d["down"] + d["up"] > MB}
    for k in sorted(days)[:-DAILY_KEEP]:
        del days[k]
    hub.db.kv_set(DAILY_KV, days)


def _history(hub: Any) -> dict[str, dict[str, list[int]]]:
    days = dict(hub.db.kv_get(DAILY_KV) or {})
    days.pop(_today(hub), None)
    return days


@dataclass
class World:
    """A picture plus who everyone is, ready to cut into views."""

    pic: Picture
    people: dict[str, dict[str, Any]]
    owners: dict[str, str]
    names: dict[str, str]
    hidden: set[str]


def world(hub: Any, pic: Picture) -> World:
    people = {p["id"]: p for p in hub.db.people()}
    owners = _owners(hub)
    names, hidden = {}, set()
    for mac, d in pic.devices.items():
        names[mac], h = _info(hub, mac, d.get("fw_name"))
        if h:
            hidden.add(mac)
    return World(pic=pic, people=people, owners=owners, names=names, hidden=hidden)


def _first(name: str | None) -> str:
    return (name or "").split(" ")[0] or "Someone"


def flags(hub: Any, w: World) -> list[dict[str, Any]]:
    """What stands out, by plain rules. Each: {level bad|warn|note, kind, mac, person, text}."""
    out: list[dict[str, Any]] = []
    hist = _history(hub)
    days = sorted(hist)
    per = PERIODS[w.pic.period] / 86400
    for mac, d in w.pic.devices.items():
        if mac in w.hidden:
            continue
        name = w.names.get(mac) or "A device"
        owner = w.people.get(w.owners.get(mac, ""))
        whose = f"{_first(owner['name'])}'s {name}" if owner and _first(owner["name"]).lower() not in name.lower() \
            else name
        total, up = d["down"] + d["up"], d["up"]
        base = {"mac": mac, "person": owner["id"] if owner else None}
        if owner and owner.get("role") == "child":
            for cat in KID_RISKY:
                used = d["cats"].get(cat, 0)
                if used > 256 * 1024:
                    out.append({**base, "level": "bad", "kind": f"kid_{cat}",
                                "text": f"{whose} used {label(cat).lower()} ({size(used)})."})
        if d["cats"].get("intel", 0) > 0:
            out.append({**base, "level": "warn", "kind": "intel",
                        "text": f"{whose} talked to a site on Firewalla's threat list."})
        if w.pic.period == "1h":
            continue
        past = [hist[k][mac] for k in days if mac in hist[k]]
        if len(days) >= 3:
            med_total = statistics.median([p[0] for p in past] + [0] * (len(days) - len(past))) * per
            med_up = statistics.median([p[1] for p in past] + [0] * (len(days) - len(past))) * per
            if up > 2 * GB and up > 4 * max(med_up, 256 * MB):
                out.append({**base, "level": "warn", "kind": "upload",
                            "text": f"{whose} sent out {size(up)}, about {up / max(med_up, 1):.0f} times its usual."
                            if med_up > MB else f"{whose} sent out {size(up)}, far more than usual."})
            elif total > 3 * GB and total > 4 * max(med_total, 256 * MB):
                out.append({**base, "level": "note", "kind": "busy",
                            "text": f"{whose} used {size(total)}, much more than its usual {size(med_total)}."})
            if not past and total > 200 * MB:
                out.append({**base, "level": "note", "kind": "new",
                            "text": f"{whose} is new on the network this period and used {size(total)}."})
        elif up > 10 * GB:
            out.append({**base, "level": "note", "kind": "upload",
                        "text": f"{whose} sent out {size(up)}."})
    busiest = sorted(w.pic.devices.items(), key=lambda kv: -(kv[1]["down"] + kv[1]["up"]))[:10]
    for mac, d in busiest:
        name = w.names.get(mac) or ""
        if mac not in w.hidden and _unnamed(name) and not w.owners.get(mac) and d["down"] + d["up"] > GB:
            out.append({"mac": mac, "person": None, "level": "note", "kind": "unnamed",
                        "text": f"A device with no name ({name or 'unnamed'}) used {size(d['down'] + d['up'])}. "
                                "Naming it makes these summaries clearer."})
    order = {"bad": 0, "warn": 1, "note": 2}
    return sorted(out, key=lambda f: order[f["level"]])


# -- views -----------------------------------------------------------------------
@dataclass
class Scope:
    kind: str                 # "house" or "person"
    viewer: dict[str, Any]
    person: dict[str, Any] | None = None

    @property
    def title(self) -> str:
        if self.kind == "house":
            return "The whole house"
        assert self.person is not None
        return "Your devices" if self.person["id"] == self.viewer["id"] else f"{_first(self.person['name'])}'s devices"


def scopes_for(hub: Any, viewer: dict[str, Any]) -> list[dict[str, Any]]:
    """The views this person may open, for the picker."""
    if viewer.get("role") not in ("admin", "adult"):
        return []
    out = []
    if viewer["role"] == "admin":
        out.append({"id": "house", "title": "Whole house"})
    out.append({"id": viewer["id"], "title": "My devices"})
    for kid in hub.db.people_with_role("child"):
        out.append({"id": kid["id"], "title": _first(kid["name"])})
    return out


def _private(w: World, scope: Scope, mac: str) -> bool:
    """Is this device another grown-up's own, whose detail this viewer doesn't get?"""
    owner = w.people.get(w.owners.get(mac, ""))
    return bool(owner and owner.get("role") in ("admin", "adult") and owner["id"] != scope.viewer["id"])


def _in_scope(w: World, scope: Scope, mac: str) -> bool:
    if mac in w.hidden:
        return False
    if scope.kind == "house":
        return True
    assert scope.person is not None
    return w.owners.get(mac) == scope.person["id"]


def view(hub: Any, w: World, scope: Scope, *, all_flags: list[dict[str, Any]] | None = None,
         top: int = 25) -> dict[str, Any]:
    """The facts this viewer may see, shaped for the app, the admin page and the model."""
    devices: list[dict[str, Any]] = []
    cats: dict[str, int] = {}
    domains: dict[str, int] = {}
    down = up = flows = 0
    private_total = 0
    for mac, d in w.pic.devices.items():
        if not _in_scope(w, scope, mac):
            continue
        total = d["down"] + d["up"]
        down, up, flows = down + d["down"], up + d["up"], flows + d["flows"]
        owner = w.people.get(w.owners.get(mac, ""))
        row: dict[str, Any] = {"id": mac, "name": w.names.get(mac) or "Unnamed device", "type": d.get("type") or None,
                               "owner": _first(owner["name"]) if owner else None,
                               "owner_id": owner["id"] if owner else None,
                               "total": total, "down": d["down"], "up": d["up"], "size": size(total)}
        if _private(w, scope, mac):
            private_total += total
            row["private"] = True
        else:
            for c, n in d["cats"].items():
                cats[c] = cats.get(c, 0) + n
            for dom, n in d["domains"].items():
                domains[dom] = domains.get(dom, 0) + n
            top_cats = sorted(((c, n) for c, n in d["cats"].items() if c), key=lambda x: -x[1])[:3]
            row["categories"] = [{"id": c, "label": label(c), "total": n, "size": size(n)} for c, n in top_cats]
            row["sites"] = [{"domain": k, "total": n, "size": size(n)}
                            for k, n in sorted(d["domains"].items(), key=lambda x: -x[1])[:5]]
            row["blocked"] = d["blocked"]
        devices.append(row)
    devices.sort(key=lambda r: -r["total"])
    known_cats = sum(cats.values())
    # Categories cover what Firewalla could sort; the rest of the in-scope, non-private traffic is "Everything else".
    other = max(0, down + up - private_total - known_cats + cats.get("", 0))
    cats[""] = other
    if private_total:
        cats["_private"] = private_total
    cat_rows = [{"id": c, "label": "Other grown-ups' devices" if c == "_private" else label(c), "total": n,
                 "size": size(n), "share": round(n / max(1, down + up), 3)}
                for c, n in sorted(cats.items(), key=lambda x: -x[1]) if n > 0]
    macs = {r["id"] for r in devices}
    fl = []
    for f in all_flags if all_flags is not None else flags(hub, w):
        if f["mac"] not in macs:
            continue
        if f["mac"] and _private(w, scope, f["mac"]) and f["kind"] != "intel":
            continue
        fl.append({k: f[k] for k in ("level", "kind", "text")} | {"device": f["mac"]})
    blocked_out = sum(d["blocked"] for m, d in w.pic.devices.items() if m in macs and not _private(w, scope, m))
    return {
        "period": w.pic.period, "since": w.pic.start, "until": w.pic.end, "read_at": w.pic.at,
        "scope": {"kind": scope.kind, "title": scope.title,
                  "id": "house" if scope.kind == "house" else scope.person["id"]},  # type: ignore[index]
        "totals": {"total": down + up, "down": down, "up": up, "flows": flows, "size": size(down + up),
                   "devices": len(devices), "blocked": blocked_out,
                   "inbound_blocked": w.pic.inbound_blocked if scope.kind == "house" else None},
        "categories": cat_rows,
        "devices": devices[:top] if top else devices,
        "sites": [{"domain": k, "total": n, "size": size(n)}
                  for k, n in sorted(domains.items(), key=lambda x: -x[1])[:15]],
        "flags": fl,
        "partial": bool(w.pic.partial),
    }


# -- words -----------------------------------------------------------------------
PERIOD_WORDS = {"1h": "the last hour", "24h": "the last day", "7d": "the last week"}


def facts_for_model(v: dict[str, Any]) -> dict[str, Any]:
    """The smallest useful slice for the model: names and sizes, no addresses or ids."""
    return {
        "period": PERIOD_WORDS.get(v["period"], v["period"]),
        "whose": v["scope"]["title"],
        "total": v["totals"]["size"], "devices_seen": v["totals"]["devices"],
        "blocked_connections": v["totals"]["blocked"],
        "blocked_from_outside": v["totals"].get("inbound_blocked"),
        "categories": [{"name": c["label"], "used": c["size"], "share": f"{c['share'] * 100:.0f}%"}
                       for c in v["categories"][:8]],
        "busiest_devices": [{"name": d["name"], "owner": d.get("owner") or "shared or unknown", "used": d["size"],
                             "sent_out": size(d["up"]),
                             **({"detail": "private (another grown-up's)"} if d.get("private") else
                                {"top": [c["label"] for c in d.get("categories") or []],
                                 "sites": [s["domain"] for s in (d.get("sites") or [])[:3]]})}
                            for d in v["devices"][:10]],
        "top_sites": [{"site": s["domain"], "used": s["size"]} for s in v["sites"][:10]],
        "stands_out": [f["text"] for f in v["flags"][:8]],
    }


def plain_summary(v: dict[str, Any]) -> dict[str, Any]:
    """The summary without a model."""
    t = v["totals"]
    when = PERIOD_WORDS.get(v["period"], v["period"])
    if not t["total"]:
        return {"headline": "Quiet", "text": f"Nothing used the network in {when}.", "points": [], "by": "rules"}
    cats = [c for c in v["categories"] if c["id"] not in ("", "_private")]
    parts = [f"{v['scope']['title']} used {t['size']} in {when} across {t['devices']} device"
             f"{'' if t['devices'] == 1 else 's'}."]
    if cats:
        parts.append("The biggest named kind was " + cats[0]["label"].lower() + f" ({cats[0]['size']})"
                     + (f", then {cats[1]['label'].lower()} ({cats[1]['size']})." if len(cats) > 1 else "."))
    if v["devices"]:
        d = v["devices"][0]
        parts.append(f"The busiest device was {d['name']} ({d['size']}).")
    bad = [f for f in v["flags"] if f["level"] in ("bad", "warn")]
    head = "Worth a look" if bad else "All normal" if not v["flags"] else "Mostly normal"
    return {"headline": head, "text": " ".join(parts), "points": [f["text"] for f in v["flags"][:4]], "by": "rules"}


SYSTEM = (
    "You explain a family's home network to them in plain, friendly words. You get a summary of what Firewalla "
    "saw (devices, kinds of traffic, busiest sites, and things the hub's rules flagged).\n\n"
    "Write:\n"
    "- headline: 2 to 5 words, e.g. \"Quiet evening\", \"Big upload from the dashcam\", \"Worth a look\".\n"
    "- summary: 2 or 3 short sentences a busy parent can skim: how busy the network was, what used it most, and "
    "whether anything needs attention. Use device and people names as given. Say what a site is when it helps "
    "(\"oculus.com is the Quest headset's game downloads\").\n"
    "- points: up to 4 short lines, only for things worth knowing or doing (most important first). Use the "
    "flagged items; never invent new problems. Empty if nothing stands out.\n\n"
    "Rules: sizes as given (GB, MB). No IP or MAC addresses. Don't moralise or guess at intent; for a child's "
    "device that reached adult or gambling sites, say what happened plainly and suggest checking the Firewalla "
    "rules for that device. Devices marked private belong to another grown-up: mention only how much they used, "
    "never what they did. Set unsure true if the facts are too thin to say anything useful."
)

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["headline", "summary", "points", "unsure"],
          "properties": {"headline": {"type": "string"}, "summary": {"type": "string"},
                         "points": {"type": "array", "items": {"type": "string"}}, "unsure": {"type": "boolean"}}}


def _digest(facts: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(facts, sort_keys=True, default=str).encode()).hexdigest()[:20]


async def summary(hub: Any, v: dict[str, Any], *, fresh: bool = False) -> dict[str, Any]:
    """AI words for a view, cached per scope for an hour (or until the facts change); rules when AI can't."""
    facts = facts_for_model(v)
    key = f"{v['scope']['id']}:{v['period']}"
    store = hub.db.kv_get(SUMMARY_KV) or {}
    old = store.get(key)
    if not fresh and old and (old.get("digest") == _digest(facts) or time.time() - old.get("at", 0) < SUMMARY_KEEP_S):
        return old["words"]
    fallback = plain_summary(v)
    if not v["totals"]["total"]:
        return fallback
    brain = getattr(hub, "brain", None)
    if brain is None:
        return fallback
    t = await brain.router.think(system=SYSTEM, payload=facts, schema=SCHEMA, tier="cheap", escalate=False,
                                 max_tokens=500, feature=SUMMARY.id, trigger=f"network:{v['scope']['kind']}")
    data = t.data if isinstance(t.data, dict) else None
    if not data or data.get("unsure") or not str(data.get("summary") or "").strip():
        out = dict(fallback)
        if t.error in ("off", "capped"):
            out["note"] = "AI is " + ("switched off" if t.error == "off" else "at this month's limit") + \
                          ", so these are the hub's plain rules."
        return out
    words = {"headline": " ".join(str(data.get("headline") or "").split())[:60] or fallback["headline"],
             "text": " ".join(str(data["summary"]).split())[:600],
             "points": [" ".join(str(p).split())[:200] for p in (data.get("points") or [])][:4],
             "by": "ai"}
    store = {k: s for k, s in store.items() if time.time() - s.get("at", 0) < 7 * 86400}
    store[key] = {"digest": _digest(facts), "at": time.time(), "words": words}
    hub.db.kv_set(SUMMARY_KV, store)
    return words


ASK_SYSTEM = (
    "You answer a family member's question about their home network, using only the facts given (what Firewalla "
    "saw in the period, for the devices this person may see). Answer in 1 to 4 short plain sentences. Use device "
    "and people names as given, sizes as given. If the facts can't answer it (a time of day, a device or site "
    "that isn't listed, a longer period), say so plainly and say what you can tell instead. Never give IP or MAC "
    "addresses. Devices marked private belong to another grown-up: say only how much they used. Don't moralise."
)

ASK_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["answer"],
              "properties": {"answer": {"type": "string"}}}


async def answer(hub: Any, v: dict[str, Any], question: str) -> dict[str, Any]:
    facts = facts_for_model(v)
    facts["all_devices"] = [{"name": d["name"], "owner": d.get("owner") or "shared or unknown", "used": d["size"]}
                            for d in v["devices"]]
    brain = getattr(hub, "brain", None)
    if brain is None:
        return {"answer": plain_summary(v)["text"], "by": "rules"}
    t = await brain.router.think(system=ASK_SYSTEM, payload={"question": question[:500], "facts": facts},
                                 schema=ASK_SCHEMA, tier="cheap", escalate=False, max_tokens=400,
                                 feature=ASK.id, trigger=f"network.ask:{v['scope']['kind']}")
    data = t.data if isinstance(t.data, dict) else None
    if not data or not str(data.get("answer") or "").strip():
        why = {"off": "AI questions are switched off", "capped": "AI is at this month's limit"}.get(
            t.error or "", "The AI couldn't answer just now")
        return {"answer": f"{why}. Here is what the hub can tell: {plain_summary(v)['text']}", "by": "rules"}
    return {"answer": " ".join(str(data["answer"]).split())[:900], "by": "ai"}
