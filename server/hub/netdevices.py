"""The home network's device list, tidied: clear names, what each thing is, whose it is, and old entries put away.

Dylan (Dec 23 2026): "try and attach devices to people automatically ... clean up the device list names and more".
The Firewalla lists about 170 devices for the house, many called "iPhone", "espressif", "HS220 (Smart Switch)" or
"Unknown (10.0.2.122)", with nothing saying whose phone is whose.

Where the hub's answers come from, surest first:

- **Sure** (applied by the hub itself, logged, undoable):
  - a grown-up's phone the hub learned from Wi-Fi (`presence.wifi_devices`: their app called the hub from that
    device), named after the hub device ("Avery's iPhone");
  - a device already linked to a child for internet time (`network_rules`);
  - a hub TV at the same address (its name and room);
  - a Home Assistant device with the same MAC (the name it was given there and its area);
  - a grown-up's first name in the name of a personal device ("Dylan's MacBook Pro").
  A sure *name* only replaces a name that says nothing (a model, a hostname, "iPhone"). A name a person typed, in the
  Firewalla app or here, is kept.
- **Suggestions** (shown on the admin page, accepted one by one or in bulk):
  - anything about a child: a child's name in a device name, a Firewalla group named after them, a phone their app
    used. Accepting gives the device the child's internet pause (the paused rule from routes/network.py);
  - devices that come and go with a person's phone (a watch, a second phone), from 15-minute on/off slots kept for a
    week;
  - entries not seen for a month, and older copies of a device that came back under a new private address;
  - names, types, rooms and owners from the AI (Claude), for the devices nothing above explains. The AI only ever
    suggests; without a key the rules above still run.

Every change keeps what it replaced (`netdev.history`), so one change or everything the hub did can be undone. Names
are written back to the Firewalla too (when `firewalla.write_names` and the hub is live), so the Firewalla app and
its flow logs read the same. The MSP API can't delete a device, so "put away" hides it in the hub's lists only.

Other modules read three plain functions: `owners`, `display_name` and `device_info`. Addresses never leave the hub
and are never logged; the AI sees names, makers and kinds, never an address.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from typing import Any

from . import aiusage

log = logging.getLogger("hub.netdevices")

FEATURE = aiusage.register(
    "network_names", "Network device names",
    "Suggests clear names, types, rooms and owners for devices on the home network. Only suggests; an admin accepts.",
    area="house")

KV_STATE = "netdev.state"        # MAC -> applied {name, type, owner, room, hidden, fw_name, set_by, at}
KV_SUGGEST = "netdev.suggest"    # MAC -> {fields..., why, by, at}
KV_DISMISS = "netdev.dismissed"  # MAC -> {field: value} suggestions an admin turned down (never offered again)
KV_HISTORY = "netdev.history"    # [{id, at, mac, by, before, after}] newest last
KV_SEEN = "netdev.seen"          # {"slot": int, "macs": {MAC: "01.10"}} on/off per 15 minutes, last week
KV_AI = "netdev.ai"              # {"at": ts, "answers": {MAC: {sig, ...}}}
KV_KNOWN = "netdev.known"        # MAC -> first seen; a MAC not in it is new on the Wi-Fi
KV_LAST = "netdev.last"          # {"at", "devices", "applied", "suggested", "ai": {...}}

SWEEP_S = 30 * 60
FIRST_S = 90
AI_EVERY_S = 24 * 3600
AI_BATCH = 70
SLOT_S = 15 * 60
SLOTS = 7 * 96
OLD_DAYS = 30
COPY_DAYS = 7
HISTORY_MAX = 600
NAME_MAX = 32  # the Firewalla's limit
NEW_SHOW_S = 3 * 86400  # a new device is marked new on the page this long

TYPES = {
    "phone": "Phone", "tablet": "Tablet", "computer": "Computer", "watch": "Watch", "tv": "TV",
    "streamer": "Streaming box", "speaker": "Speaker", "camera": "Camera", "console": "Game console",
    "printer": "Printer", "network": "Network gear", "smart_home": "Smart home", "appliance": "Appliance",
    "server": "Server", "vpn": "VPN client", "other": "Other",
}
PERSONAL = {"phone", "tablet", "computer", "watch", "console"}
FIELDS = ("name", "type", "owner", "room", "hidden")

FW_TYPES = {
    "phone": "phone", "tablet": "tablet", "desktop": "computer", "laptop": "computer", "computer": "computer",
    "wearable": "watch", "watch": "watch", "tv": "tv", "tv&projector": "tv", "smart speaker": "speaker",
    "speaker": "speaker", "camera": "camera", "console": "console", "printer": "printer", "ap": "network",
    "router": "network", "switch": "network", "goldpro": "network", "gold": "network", "gse": "network",
    "purple": "network", "sensor&automation": "smart_home", "automation": "smart_home", "security": "smart_home",
    "iot_default": "smart_home", "appliance&car": "appliance", "appliance": "appliance", "nas&server": "server",
    "server": "server",
}
# What the maker or the name says beats the Firewalla's guess (it calls Sonos "smart speaker" but a Reolink
# doorbell "sensor", and every Espressif chip something different).
TYPE_HINTS: tuple[tuple[str, str], ...] = (
    (r"\bsonos\b", "speaker"), (r"\b(amcrest|reolink|hikvision|dahua|wyze)\b", "camera"),
    (r"\b(shield|onn\.|chromecast|fire ?tv|roku|apple tv|streaming box)\b", "streamer"),
    (r"\bipad\b", "tablet"), (r"\b(iphone|pixel|galaxy s\d)\b", "phone"), (r"^watch$|\bapple watch\b", "watch"),
    (r"\b(macbook|imac|mac mini|desktop-|laptop-|thinkpad)\b", "computer"),
    (r"\b(playstation|ps[45]|xbox|nintendo|switch oled|quest|meta platforms)\b", "console"),
    (r"\b(ecobee|thermostat|wled|espressif|tp-?link|kasa|hs2\d\d|konnected|rachio|bhyve|tempest|weatherflow"
     r"|brilliant|homey|homeassistant|nabu casa|zigbee|slzb)\b", "smart_home"),
    (r"\b(ge appliances|gemodule|samsung-(washer|dryer)|roborock|whirlpool|lg (washer|dryer))\b", "appliance"),
    (r"\b(firewalla|ubiquiti|aruba|hewlett packard enterprise|access point|mesh|gl\.inet|gl-)\b", "network"),
    (r"\b(proxmox|truenas|netapp|idrac|synology|nas)\b", "server"),
    (r"\b(printer|brother|zebra|epson|canon|bambu)\b", "printer"),
)
_GENERIC = re.compile(
    r"^(unknown|private|localhost|espressif|esp32[-_]?[0-9a-f]*|iphone|ipad|watch|android|apple device|"
    r"macbook pro|macbook air|imac|galaxy|pixel|mobile|phone|tablet|tv|smart tv|amazon echo/fire|device|"
    r"desktop-[a-z0-9]+|laptop-[a-z0-9]+|wled-[0-9a-f]{6}|gemodule[0-9a-f]+|hs\d{3}( \(smart switch\))?|"
    r"amazon-[0-9a-f]+|adb[0-9a-f]+|ps5-[0-9a-f]+|gax[0-9a-z]+|tlepr\d*|comma-[0-9a-f]+|client \d+|"
    r"[a-z]+[-_][0-9a-f]{6,}|[a-z]+-[a-z0-9]{2,}-[0-9a-f]{6})"
    r"( ?\(\d+\))?( ?[-(]?\d+\)?)?$")
_ADDR_IN_NAME = re.compile(r"\(?\b\d{1,3}(\.\d{1,3}){3}\b\)?")
_COMPANY = re.compile(r"\b(inc|llc|ltd|limited|co|corp|corporation|technologies|technology|electronics|gmbh)\b\.?",
                      re.I)
_MAC = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$")

HA_DEVICES_TEMPLATE = """
{%- set ns = namespace(out=[], seen=[]) -%}
{%- for s in states -%}
  {%- set did = device_id(s.entity_id) -%}
  {%- if did and did not in ns.seen -%}
    {%- set ns.seen = ns.seen + [did] -%}
    {%- set m = namespace(macs=[]) -%}
    {%- for c in (device_attr(did, 'connections') or []) -%}
      {%- if c[0] == 'mac' -%}{%- set m.macs = m.macs + [c[1] | lower] -%}{%- endif -%}
    {%- endfor -%}
    {%- if m.macs -%}
      {%- set ns.out = ns.out + [{'macs': m.macs, 'by_user': device_attr(did, 'name_by_user'),
                                  'name': device_attr(did, 'name'), 'area': area_name(did)}] -%}
    {%- endif -%}
  {%- endif -%}
{%- endfor -%}
{{ ns.out | tojson }}
"""


# -- small rules ---------------------------------------------------------------------------------------------------

def is_mac(key: str | None) -> bool:
    return bool(key and _MAC.match(str(key).upper()))


def _norm(s: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower().replace("’", "'"))


def generic_name(name: str | None, vendor: str | None = None) -> bool:
    """True for a name nobody chose: a model, a hostname, a maker, an address, "iPhone"."""
    n = " ".join(str(name or "").replace("’", "'").split()).lower()
    if not n or _ADDR_IN_NAME.search(n):
        return True
    if _GENERIC.match(n) or re.fullmatch(r"(apple|android|google|fire|smart|roku|shield)( android)? tv( \(\d+\))?"
                                         r"|chromecast|roku|shield", n):
        return True
    # A model number, serial or hostname in it: "SLZB-06P7", "Tempest_HB-00185893", "[LG] webOS TV UN8570PUC".
    if "_" in n or "[" in n or n.startswith("wled-") or any(
            len(t) >= 5 and re.search(r"[a-z]", t) and re.search(r"\d", t) and not re.fullmatch(r"\(\d+\)", t)
            for t in re.split(r"[\s()]+", n)):
        return True
    if vendor and (_norm(n) == _norm(vendor) or (_COMPANY.search(n) and _norm(vendor).startswith(_norm(n)[:6]))):
        return True
    return bool(_COMPANY.search(n)) and len(n.split()) >= 2 and _norm(n) == _norm(vendor or n)


def kind_of(row: dict[str, Any]) -> str:
    """What the device is, from the Firewalla's guess corrected by its maker and name."""
    if not is_mac(row.get("mac")):
        return "vpn"
    text = f"{row.get('name') or ''} {row.get('vendor') or ''}".lower().replace("’", "'")
    for pattern, kind in TYPE_HINTS:
        if re.search(pattern, text):
            return kind
    fw = FW_TYPES.get(str(row.get("type") or "").lower())
    return fw or "other"


def _first(name: str) -> str:
    return (name or "").split()[0].lower() if name else ""


def name_owner(name: str | None, people: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The person a device name starts with: "Theo's iPad", "Theo-Phone", "Theo (Tablet)", "Dylan’s MacBook Pro"."""
    n = str(name or "").lower().replace("’", "'")
    for p in people:
        first = _first(p.get("name") or "")
        if len(first) >= 3 and re.match(rf"^{re.escape(first)}('s|s)?([\s\-_(]|$)", n):
            return p
    return None


def tidy_owner_name(person: dict[str, Any], what: str) -> str:
    first = (person.get("name") or "").split()[0] if person.get("name") else ""
    return f"{first}'s {what}"[:NAME_MAX] if first else what[:NAME_MAX]


def _days(ts: Any, now: float) -> float | None:
    from .presence import _ts

    t = _ts(ts)
    return (now - t) / 86400 if t else None


# -- who goes with whom ---------------------------------------------------------------------------------------------

def together(seen: dict[str, str], person_macs: dict[str, set[str]], candidates: list[str]
             ) -> dict[str, tuple[str, float]]:
    """Candidate MAC -> (person id, score) for devices that leave and come back with one person's phone.

    `seen` holds a string per MAC, one character per 15 minutes: "1" on the network, "0" off it, "." not known.
    A device away from home when the person's phone is, and home when it is home, belongs with that person.
    """
    def away(s: str, i: int) -> bool | None:
        c = s[i] if i < len(s) else "."
        return None if c == "." else c == "0"

    people: dict[str, str] = {}
    for pid, macs in person_macs.items():
        strings = [seen[m] for m in macs if m in seen]
        if not strings:
            continue
        width = max(len(s) for s in strings)
        merged = []
        for i in range(width):
            vals = [s[i - (width - len(s))] for s in strings if i - (width - len(s)) >= 0]
            merged.append("1" if "1" in vals else "0" if "0" in vals else ".")
        people[pid] = "".join(merged)
    out: dict[str, tuple[str, float]] = {}
    for mac in candidates:
        d = seen.get(mac)
        if not d:
            continue
        scores = []
        for pid, p in people.items():
            n = min(len(p), len(d))
            pp, dd = p[-n:], d[-n:]
            both = sum(1 for i in range(n) if away(pp, i) is True and away(dd, i) is True)
            only = sum(1 for i in range(n) if (away(pp, i) is None or away(dd, i) is None) is False
                       and away(pp, i) != away(dd, i))
            p_away = sum(1 for i in range(n) if away(pp, i) is True)
            if p_away < 8 or both < 6:
                continue
            scores.append((both / (both + only), pid))
        scores.sort(reverse=True)
        if scores and scores[0][0] >= 0.75 and (len(scores) == 1 or scores[1][0] < scores[0][0] - 0.2):
            out[mac] = (scores[0][1], round(scores[0][0], 2))
    return out


# -- the plan ------------------------------------------------------------------------------------------------------

def plan(rows: list[dict[str, Any]], people: list[dict[str, Any]], *, state: dict[str, dict[str, Any]],
         learned: dict[str, tuple[str, str | None]], kid_links: dict[str, str], tvs_by_ip: dict[str, dict[str, Any]],
         ha: dict[str, dict[str, Any]], dismissed: dict[str, dict[str, Any]], paired: dict[str, tuple[str, float]],
         now: float) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """(sure, suggest): MAC -> fields to apply now, MAC -> fields to offer. Pure, so tests feed it the network."""
    by_id = {p["id"]: p for p in people}
    kids = [p for p in people if p.get("role") == "child"]
    sure: dict[str, dict[str, Any]] = {}
    sugg: dict[str, dict[str, Any]] = {}

    def offer(mac: str, field: str, value: Any, why: str, by: str = "rules") -> None:
        cur = state.get(mac) or {}
        if cur.get(field) == value or (dismissed.get(mac) or {}).get(field) == value:
            return
        if field != "hidden" and cur.get("set_by", {}).get(field) == "person":
            return  # a person decided this one
        s = sugg.setdefault(mac, {"why": [], "by": by})
        s[field] = value
        s["why"].append(why)
        if by != "rules":
            s["by"] = by

    def take(mac: str, field: str, value: Any, why: str) -> None:
        cur = state.get(mac) or {}
        if cur.get(field) == value or cur.get("set_by", {}).get(field) == "person" \
                or (dismissed.get(mac) or {}).get(field) == value:
            return  # already so, a person's choice, or undone by an admin
        if field == "name" and cur.get("name") and cur.get("set_by", {}).get("name") == "accepted":
            return  # an admin accepted a name: a new sure guess doesn't undo it
        s = sure.setdefault(mac, {"why": []})
        s[field] = value
        s["why"].append(why)

    names: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        mac = str(r.get("mac") or "")
        if not mac:
            continue
        names.setdefault(_norm(re.sub(r"\s*\(\d+\)$", "", str(r.get("name") or ""))), []).append(r)

    for r in rows:
        mac = str(r.get("mac") or "")
        if not mac:
            continue
        cur = state.get(mac) or {}
        fw_name = str(r.get("name") or "")
        shown = cur.get("name") or fw_name
        vendor = r.get("vendor")
        kind = cur.get("type") or kind_of(r)
        plain = generic_name(fw_name, vendor) and not cur.get("name")
        seen_days = None if r.get("online") else _days(r.get("last_seen"), now)

        # Owner
        if mac in kid_links:
            p = by_id.get(kid_links[mac])
            if p:
                take(mac, "owner", p["id"], f"linked to {p['name']} for internet time")
        elif mac in learned:
            pid, dev_name = learned[mac]
            p = by_id.get(pid)
            if p and p.get("role") == "child":
                offer(mac, "owner", pid, f"{p['name']}'s Thomas Creek app used this device on home Wi-Fi")
            elif p:
                take(mac, "owner", pid, f"{p['name']}'s Thomas Creek app uses this device on home Wi-Fi")
                if plain and dev_name and not generic_name(dev_name):
                    take(mac, "name", dev_name[:NAME_MAX], "the name of the hub device that uses it")
        if not cur.get("owner") and "owner" not in (sure.get(mac) or {}):
            p = name_owner(shown, people) if kind in PERSONAL or kind == "vpn" else None
            if p and p.get("role") in ("admin", "adult"):
                take(mac, "owner", p["id"], f"the name starts with {p['name'].split()[0]}")
            elif p and p.get("role") == "child":
                offer(mac, "owner", p["id"], f"the name starts with {p['name'].split()[0]}")
            elif r.get("group"):
                g = _norm(r["group"])
                k = next((k for k in kids if _norm(_first(k["name"])) == g), None)
                if k:
                    offer(mac, "owner", k["id"], f"it is in the Firewalla group {r['group']}")
            if mac in paired and "owner" not in (sugg.get(mac) or {}):
                pid, score = paired[mac]
                p = by_id.get(pid)
                if p:
                    offer(mac, "owner", pid, f"it leaves and comes home with {p['name']}'s phone "
                                             f"({int(score * 100)}% of the time this week)")

        # Name and room
        tv = tvs_by_ip.get(str(r.get("ip") or "")) if r.get("online") and r.get("ip") else None
        if tv:
            if plain and tv.get("name") and not generic_name(tv["name"]):
                take(mac, "name", str(tv["name"])[:NAME_MAX], "the name of the hub TV at this address")
            if tv.get("room") and not cur.get("room"):
                take(mac, "room", tv["room"], "the room of the hub TV at this address")
        h = ha.get(mac)
        if h:
            ha_name = h.get("by_user") or h.get("name")
            if plain and ha_name and (h.get("by_user") or not generic_name(ha_name, vendor)) \
                    and "name" not in (sure.get(mac) or {}):
                take(mac, "name", str(ha_name)[:NAME_MAX], "its name in Home Assistant")
            if h.get("area") and not cur.get("room"):
                take(mac, "room", h["area"], "its area in Home Assistant")

        # Old entries and older copies
        if not cur.get("hidden") and is_mac(mac) and seen_days is not None:
            if seen_days >= OLD_DAYS:
                offer(mac, "hidden", True, f"not seen for {int(seen_days)} days")
            elif seen_days >= COPY_DAYS:
                twins = [t for t in names.get(_norm(re.sub(r"\s*\(\d+\)$", "", fw_name)), [])
                         if t is not r and t.get("online") and (t.get("vendor") or "") == (vendor or "")]
                if twins:
                    offer(mac, "hidden", True, f"an older copy of {twins[0].get('name')}, which is on the network now")
    for v in list(sure.values()) + list(sugg.values()):
        v["why"] = "; ".join(dict.fromkeys(v["why"]))
    return sure, sugg


# -- other modules read these ------------------------------------------------------------------------------------

def _state(hub: Any) -> dict[str, dict[str, Any]]:
    return hub.db.kv_get(KV_STATE) or {}


def owners(hub: Any) -> dict[str, str]:
    """MAC (upper case) -> person id, for every device the hub knows the owner of."""
    out: dict[str, str] = {}
    for pid, devs in (hub.db.kv_get("presence.wifi_devices") or {}).items():
        for v in (devs or {}).values():
            if v.get("mac"):
                out[str(v["mac"]).upper()] = pid
    for r in hub.db.all("SELECT mac, person_id FROM network_rules WHERE mac IS NOT NULL"):
        if r.get("mac"):
            out[str(r["mac"]).upper()] = r["person_id"]
    for mac, s in _state(hub).items():
        if s.get("owner"):
            out[mac.upper()] = s["owner"]
    return out


def display_name(hub: Any, mac: str, firewalla_name: str | None = None) -> str:
    s = _state(hub).get(str(mac).upper()) or _state(hub).get(str(mac)) or {}
    return str(s.get("name") or firewalla_name or mac)


def device_info(hub: Any, mac: str) -> dict[str, Any] | None:
    s = _state(hub).get(str(mac).upper()) or _state(hub).get(str(mac))
    if not s:
        return None
    return {k: s.get(k) for k in FIELDS}


def owned(hub: Any, person_id: str, kinds: tuple[str, ...] = ("phone",)) -> set[str]:
    """The MACs a person owns, by the hub's list, of these kinds (presence reads phones)."""
    return {mac.upper() for mac, s in _state(hub).items()
            if s.get("owner") == person_id and (s.get("type") or s.get("kind")) in kinds}


# -- the worker ----------------------------------------------------------------------------------------------------

SYSTEM = """You tidy a family's home network device list. For each device you get the name the router shows, the
maker of its network chip, the router's guess of what it is, which network it is on, and names other systems use.

Give each device:
- name: what the family would call it, at most 32 characters, plain words, like "Kitchen lights switch",
  "Basement thermostat", "Living room Sonos", "Workshop TV", "Front yard camera", "Dylan's MacBook Pro". Keep a name
  that already reads like a person chose it (a room, a person's name, a nickname): return it unchanged. Never put an
  address in a name. When you can't tell anything more than the maker, say what it is plainly ("Espressif smart
  plug" is a guess, "Smart home device" is honest); never invent a room.
- type: one of {types}.
- room: one of the house's rooms below, only when the names say so; else null.
- owner: a person id below, only when a name says so (a first name in the device name); else null. Never guess an
  owner from the maker alone.
- why: a few words on what you went by.
Return every device you were given, by its k."""


def _schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"devices": {"type": "array", "items": {
            "type": "object",
            "properties": {"k": {"type": "integer"}, "name": {"type": "string"},
                           "type": {"type": "string", "enum": list(TYPES)},
                           "room": {"type": ["string", "null"]}, "owner": {"type": ["string", "null"]},
                           "why": {"type": "string"}},
            # Structured output refuses an object schema without additionalProperties: false (BadRequestError).
            "required": ["k", "name", "type", "why"], "additionalProperties": False}}},
        "required": ["devices"], "additionalProperties": False,
    }


class NetDevices:
    def __init__(self, hub: Any):
        self.hub = hub
        self._task: asyncio.Task[Any] | None = None
        self._lock = asyncio.Lock()
        self._slot: int | None = None
        self._cur: dict[str, bool] = {}
        self.rows: list[dict[str, Any]] = []
        self.rows_at = 0.0

    # -- reading --------------------------------------------------------
    @property
    def enabled(self) -> bool:
        fw = getattr(self.hub, "firewalla", None)
        return bool(fw and fw.enabled)

    def state(self) -> dict[str, dict[str, Any]]:
        return _state(self.hub)

    def suggestions(self) -> dict[str, dict[str, Any]]:
        return self.hub.db.kv_get(KV_SUGGEST) or {}

    def history(self) -> list[dict[str, Any]]:
        return self.hub.db.kv_get(KV_HISTORY) or []

    async def _ha(self) -> dict[str, dict[str, Any]]:
        ha = getattr(self.hub, "ha", None)
        if ha is None or not getattr(ha, "enabled", False):
            return {}
        import json

        try:
            data = json.loads(await ha.render(HA_DEVICES_TEMPLATE))
        except Exception as exc:  # noqa: BLE001 - names still come from the other sources
            log.info("network names: Home Assistant devices not read (%s)", type(exc).__name__)
            return {}
        out: dict[str, dict[str, Any]] = {}
        for d in data or []:
            for m in d.get("macs") or []:
                out[str(m).upper()] = {"name": d.get("name"), "by_user": d.get("by_user"), "area": d.get("area")}
        return out

    def _learned(self) -> dict[str, tuple[str, str | None]]:
        out: dict[str, tuple[str, str | None]] = {}
        for pid, devs in (self.hub.db.kv_get("presence.wifi_devices") or {}).items():
            for did, v in (devs or {}).items():
                if v.get("mac"):
                    dev = self.hub.db.device(did) or {}
                    out[str(v["mac"]).upper()] = (pid, dev.get("name"))
        return out

    def _tvs_by_ip(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        try:
            tvs = self.hub.tv_app.tvs() or {}
        except Exception:  # noqa: BLE001
            return out
        rooms = getattr(self.hub.home, "areas", {}) or {}
        for tv in tvs.values():
            if tv.get("status") == "revoked" or not tv.get("ip"):
                continue
            room = tv.get("room")
            room = (rooms.get(room) or {}).get("name") or room
            out[str(tv["ip"])] = {"name": tv.get("name"), "room": room}
        return out

    # -- on/off slots ---------------------------------------------------
    def observe(self, rows: list[dict[str, Any]], now: float) -> None:
        """Called on every Wi-Fi poll (presence): note who is on the network this 15 minutes."""
        slot = int(now // SLOT_S)
        if self._slot is not None and slot != self._slot:
            self._flush(slot)
        self._slot = slot
        for r in rows:
            mac = str(r.get("mac") or "").upper()
            if is_mac(mac):
                self._cur[mac] = self._cur.get(mac, False) or bool(r.get("online"))

    def _flush(self, new_slot: int) -> None:
        data = self.hub.db.kv_get(KV_SEEN) or {"slot": self._slot, "macs": {}}
        macs: dict[str, str] = data.get("macs") or {}
        last = int(data.get("slot") or self._slot or new_slot)
        gap = max(0, (self._slot or last) - last)
        for mac in set(macs) | set(self._cur):
            s = macs.get(mac, "")
            s += "." * gap + ("1" if self._cur.get(mac) else "0" if mac in self._cur else ".")
            s = s[-SLOTS:]
            if s.strip("."):
                macs[mac] = s
            else:
                macs.pop(mac, None)
        self.hub.db.kv_set(KV_SEEN, {"slot": (self._slot or last) + 1, "macs": macs})
        self._cur = {}

    # -- the sweep ------------------------------------------------------
    async def sweep(self, *, ai: bool | None = None, now: float | None = None) -> dict[str, Any]:
        """Read the Firewalla, apply sure answers, refresh suggestions. `ai`: None = once a day."""
        now = now or time.time()
        async with self._lock:
            rows = await self.hub.firewalla.devices()
            self.rows, self.rows_at = rows, now
            people = [p for p in self.hub.db.people() if p.get("role") in ("admin", "adult", "child")]
            kid_links = {str(r["mac"]).upper(): r["person_id"]
                         for r in self.hub.db.all("SELECT mac, person_id FROM network_rules WHERE mac IS NOT NULL")
                         if r.get("mac")}
            learned = self._learned()
            seen = (self.hub.db.kv_get(KV_SEEN) or {}).get("macs") or {}
            phones: dict[str, set[str]] = {}
            state = self.state()
            for mac, (pid, _) in learned.items():
                phones.setdefault(pid, set()).add(mac)
            for mac, s in state.items():
                if s.get("owner") and (s.get("type") or s.get("kind")) == "phone":
                    phones.setdefault(s["owner"], set()).add(mac)
            owned_now = set(owners(self.hub))
            cands = [str(r["mac"]) for r in rows if is_mac(r.get("mac")) and str(r["mac"]) not in owned_now
                     and kind_of(r) in PERSONAL]
            paired = together(seen, phones, cands)
            sure, sugg = plan(rows, people, state=state, learned=learned, kid_links=kid_links,
                              tvs_by_ip=self._tvs_by_ip(), ha=await self._ha(),
                              dismissed=self.hub.db.kv_get(KV_DISMISS) or {}, paired=paired, now=now)
            applied = 0
            for mac, fields in sure.items():
                why = fields.pop("why", "")
                if await self._apply(mac, fields, by="hub", why=why, set_by="hub"):
                    applied += 1
            known = self.hub.db.kv_get(KV_KNOWN) or {}
            first_run = not known
            fresh = [r for r in rows if is_mac(r.get("mac")) and str(r["mac"]) not in known]
            for r in fresh:
                known[str(r["mac"])] = 0 if first_run else now  # 0: was here when the hub first looked
            self.hub.db.kv_set(KV_KNOWN, known)
            last_ai = (self.hub.db.kv_get(KV_AI) or {}).get("at") or 0
            if fresh and not first_run and not ai:
                try:
                    await self._ai(fresh, people, sugg, now, keep_clock=True)  # guess the new ones now
                except Exception as exc:  # noqa: BLE001
                    log.info("network names: AI step for new devices failed (%s)", type(exc).__name__)
            if ai or (ai is None and now - last_ai >= AI_EVERY_S):
                try:
                    await self._ai(rows, people, sugg, now)
                except Exception as exc:  # noqa: BLE001 - the rules' suggestions stand
                    log.info("network names: AI step failed (%s)", type(exc).__name__)
            else:
                self._merge_cached_ai(rows, sugg)
            for v in sugg.values():
                v["at"] = now
            self.hub.db.kv_set(KV_SUGGEST, sugg)
            out = {"at": now, "devices": len(rows), "applied": applied, "suggested": len(sugg),
                   "ai": (self.hub.db.kv_get(KV_AI) or {}).get("result")}
            self.hub.db.kv_set(KV_LAST, out)
        if fresh and not first_run:
            await self._tell_new(fresh, sugg, people)
        return out

    async def _tell_new(self, fresh: list[dict[str, Any]], sugg: dict[str, dict[str, Any]],
                        people: list[dict[str, Any]]) -> None:
        """One push to admins for devices new on the Wi-Fi, with the hub's guess and the kids' offer."""
        notify = getattr(self.hub, "notify", None)
        if notify is None:
            return
        by_id = {p["id"]: p for p in people}
        kids = [p for p in people if p.get("role") == "child"]
        state = self.state()
        lines = []
        for r in fresh[:5]:
            mac = str(r["mac"])
            s, cur = sugg.get(mac) or {}, state.get(mac) or {}
            name = cur.get("name") or s.get("name") or r.get("name") or "A device"
            kind = cur.get("type") or s.get("type") or kind_of(r)
            owner = by_id.get(cur.get("owner") or s.get("owner") or "")
            if owner:
                lines.append(f"{name}: looks like {owner['name'].split()[0]}'s {TYPES.get(kind, 'device').lower()}")
            else:
                lines.append(f"{name} ({TYPES.get(kind, 'device').lower()})")
        more = f" and {len(fresh) - 5} more" if len(fresh) > 5 else ""
        offer = ""
        if kids and any(kind_of(r) in PERSONAL for r in fresh):
            offer = " If it's " + " or ".join(k["name"].split()[0] for k in kids) + \
                "'s, give it to them on the device list and it gets their internet pause."
        title = "New on the Wi-Fi" if len(fresh) == 1 else f"{len(fresh)} new devices on the Wi-Fi"
        try:
            await notify.send(title=title, body="; ".join(lines) + more + "." + offer, cat="systems",
                              level="maintenance", roles=["admin"],
                              ref="thomascreek://hubweb?next=/admin/network/devices%23new", group_key="netdev_new",
                              sort=False)
        except Exception as exc:  # noqa: BLE001 - the page still marks them new
            log.info("network names: new-device push failed (%s)", type(exc).__name__)

    def _row_sig(self, r: dict[str, Any]) -> str:
        return "|".join(str(r.get(k) or "") for k in ("name", "vendor", "type", "network"))

    def _ai_rows(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        state = self.state()
        out = []
        for r in rows:
            mac = str(r.get("mac") or "")
            s = state.get(mac) or {}
            if not is_mac(mac) or s.get("hidden") or s.get("set_by", {}).get("name") in ("person", "accepted"):
                continue
            if s.get("name") and not generic_name(s.get("name")):
                continue
            if generic_name(r.get("name"), r.get("vendor")) or kind_of(r) == "other":
                out.append(r)
        return out

    def _merge_cached_ai(self, rows: list[dict[str, Any]], sugg: dict[str, dict[str, Any]]) -> None:
        answers = (self.hub.db.kv_get(KV_AI) or {}).get("answers") or {}
        for r in self._ai_rows(rows):
            a = answers.get(str(r["mac"]))
            if a and a.get("sig") == self._row_sig(r):
                self._offer_ai(str(r["mac"]), r, a, sugg)

    def _offer_ai(self, mac: str, r: dict[str, Any], a: dict[str, Any], sugg: dict[str, dict[str, Any]]) -> None:
        state = self.state().get(mac) or {}
        dismissed = (self.hub.db.kv_get(KV_DISMISS) or {}).get(mac) or {}
        s = sugg.get(mac) or {"why": "", "by": "ai"}
        added = False
        name = " ".join(str(a.get("name") or "").split())[:NAME_MAX]
        if name and name != (state.get("name") or r.get("name")) and dismissed.get("name") != name \
                and not _ADDR_IN_NAME.search(name):
            s["name"], added = name, True
        t = a.get("type")
        if t in TYPES and t != (state.get("type") or kind_of(r)) and dismissed.get("type") != t:
            s["type"], added = t, True
        if a.get("room") and not state.get("room") and dismissed.get("room") != a["room"] and "room" not in s:
            s["room"], added = a["room"], True
        people = {p["id"] for p in self.hub.db.people()}
        if a.get("owner") in people and not state.get("owner") and "owner" not in s \
                and dismissed.get("owner") != a["owner"] and mac not in owners(self.hub):
            s["owner"], added = a["owner"], True
        if added:
            why = str(a.get("why") or "")[:160]
            s["why"] = "; ".join(x for x in (s.get("why"), f"AI: {why}" if why else "AI") if x)
            s["by"] = "ai" if s.get("by") in (None, "ai") else "rules+ai"
            sugg[mac] = s

    async def _ai(self, rows: list[dict[str, Any]], people: list[dict[str, Any]], sugg: dict[str, dict[str, Any]],
                  now: float, keep_clock: bool = False) -> None:
        brain = getattr(self.hub, "brain", None)
        store = self.hub.db.kv_get(KV_AI) or {}
        answers: dict[str, dict[str, Any]] = store.get("answers") or {}
        todo = [r for r in self._ai_rows(rows) if (answers.get(str(r["mac"])) or {}).get("sig") != self._row_sig(r)]
        result: dict[str, Any] = {"asked": 0, "answered": 0, "error": None, "at": now}
        if todo and brain is not None:
            rooms = sorted({str(a.get("name")) for a in (getattr(self.hub.home, "areas", {}) or {}).values()
                            if a.get("name")})
            ha = await self._ha()
            folks = [{"id": p["id"], "first": (p.get("name") or "").split()[0], "role": p.get("role")}
                     for p in people]
            for i in range(0, len(todo), AI_BATCH):
                batch = todo[i:i + AI_BATCH]
                items = []
                for k, r in enumerate(batch):
                    h = ha.get(str(r["mac"])) or {}
                    items.append({"k": k, "name": r.get("name"), "maker": r.get("vendor"),
                                  "router_guess": r.get("type"), "network": r.get("network"),
                                  "online": bool(r.get("online")),
                                  "home_assistant_name": h.get("by_user") or h.get("name")})
                result["asked"] += len(items)
                t = await brain.router.think(
                    system=SYSTEM.format(types=", ".join(TYPES)),
                    payload={"rooms": rooms, "people": folks, "devices": items}, schema=_schema(), tier="cheap",
                    escalate=False, max_tokens=8000, feature=FEATURE.id, trigger="sweep")
                if t.error or not t.data:
                    result["error"] = t.error or "no answer"
                    break
                for a in t.data.get("devices") or []:
                    k = a.get("k")
                    if not isinstance(k, int) or not 0 <= k < len(batch):
                        continue
                    r = batch[k]
                    a = {key: a.get(key) for key in ("name", "type", "room", "owner", "why")}
                    if a.get("room") not in rooms:
                        a["room"] = None
                    a["sig"] = self._row_sig(r)
                    answers[str(r["mac"])] = a
                    result["answered"] += 1
        at = store.get("at", 0) if (result["error"] or keep_clock) else now
        store = {"at": at, "answers": answers, "result": result}
        self.hub.db.kv_set(KV_AI, store)
        self._merge_cached_ai(rows, sugg)

    # -- changing -------------------------------------------------------
    def _record(self, mac: str, before: dict[str, Any], after: dict[str, Any], by: str, why: str) -> str:
        hid = uuid.uuid4().hex[:10]
        hist = self.history()
        hist.append({"id": hid, "at": time.time(), "mac": mac, "by": by, "why": why[:200],
                     "before": before, "after": after})
        self.hub.db.kv_set(KV_HISTORY, hist[-HISTORY_MAX:])
        return hid

    def _live(self) -> bool:
        return bool(self.hub.actions.is_live("network.names"))

    async def _write_name(self, mac: str, name: str) -> str | None:
        """Rename on the Firewalla too. Returns a reason when it didn't."""
        if not is_mac(mac):
            return "not a network card"
        if not getattr(self.hub.config.firewalla, "write_names", True):
            return "writing names to the Firewalla is off"
        if not self._live():
            return "practice mode"
        try:
            await self.hub.firewalla.rename_device(mac, name[:NAME_MAX])
        except Exception as exc:  # noqa: BLE001 - the hub's own list still has the name
            log.info("network names: Firewalla rename failed (%s)", type(exc).__name__)
            return "the Firewalla didn't take it"
        return None

    def _fw_row(self, mac: str) -> dict[str, Any]:
        return next((r for r in self.rows if str(r.get("mac")) == mac), {})

    async def _apply(self, mac: str, fields: dict[str, Any], *, by: str, why: str = "", set_by: str) -> bool:
        fields = {k: v for k, v in fields.items() if k in FIELDS}
        if not fields:
            return False
        state = self.state()
        cur = dict(state.get(mac) or {})
        row = self._fw_row(mac)
        before = {k: cur.get(k) for k in fields}
        changed = {k: v for k, v in fields.items() if cur.get(k) != v}
        if not changed:
            return False
        if "name" in changed:
            cur.setdefault("fw_name", row.get("name") or before.get("name"))
            before["fw_name"] = row.get("name") or cur.get("fw_name")
            note = await self._write_name(mac, str(changed["name"] or cur.get("fw_name") or ""))
            if note:
                before["_note"] = note
        if row:
            cur["kind"] = kind_of(row)
        cur.update(changed)
        sb = dict(cur.get("set_by") or {})
        for k in changed:
            sb[k] = set_by
        cur["set_by"], cur["at"] = sb, time.time()
        state = self.state()  # read again: another call may have changed it during the rename
        state[mac] = cur
        self.hub.db.kv_set(KV_STATE, state)
        self._record(mac, before, changed, by, why)
        self.hub.db.log("network.device", "ok", target=mac[-5:], params={"fields": sorted(changed), "by": by},
                        source="hub" if by == "hub" else "web")
        return True

    async def accept(self, macs: list[str], *, by: str, fields: list[str] | None = None) -> dict[str, Any]:
        """Apply suggestions. A child owner also gets that child's internet pause (a paused rule)."""
        sugg = self.suggestions()
        done, linked, notes = [], [], []
        for mac in macs:
            s = sugg.get(mac)
            if not s:
                continue
            take = {k: v for k, v in s.items() if k in FIELDS and (fields is None or k in fields)}
            if not take:
                continue
            owner = take.get("owner")
            if owner:
                p = self.hub.db.person(owner)
                if p and p.get("role") == "child":
                    note = await self.link_child(p, mac, by=by)
                    if note:
                        notes.append(f"{p['name']}: {note}")
                    else:
                        linked.append(mac)
            if await self._apply(mac, take, by=by, why=str(s.get("why") or ""), set_by="accepted"):
                done.append(mac)
            rest = {k: v for k, v in s.items() if k not in take}
            if any(k in FIELDS for k in rest):
                sugg[mac] = rest
            else:
                sugg.pop(mac, None)
        self.hub.db.kv_set(KV_SUGGEST, sugg)
        return {"accepted": done, "internet_linked": linked, "notes": notes}

    def dismiss(self, macs: list[str], *, by: str) -> int:
        sugg = self.suggestions()
        dis = self.hub.db.kv_get(KV_DISMISS) or {}
        n = 0
        for mac in macs:
            s = sugg.pop(mac, None)
            if not s:
                continue
            d = dis.setdefault(mac, {})
            d.update({k: v for k, v in s.items() if k in FIELDS})
            n += 1
        self.hub.db.kv_set(KV_SUGGEST, sugg)
        self.hub.db.kv_set(KV_DISMISS, dis)
        self.hub.db.log("network.device_dismiss", "ok", params={"n": n, "by": by}, source="web")
        return n

    async def edit(self, mac: str, fields: dict[str, Any], *, by: str) -> bool:
        """A person's own change: kept over anything the hub or the AI thinks later."""
        clean: dict[str, Any] = {}
        if "name" in fields:
            n = " ".join(str(fields["name"] or "").split())[:NAME_MAX]
            clean["name"] = n or None
        if "type" in fields and (fields["type"] in TYPES or fields["type"] in (None, "")):
            clean["type"] = fields["type"] or None
        if "owner" in fields:
            o = fields["owner"] or None
            if o and not self.hub.db.person(o):
                raise ValueError("No such person")
            clean["owner"] = o
            p = self.hub.db.person(o) if o else None
            if p and p.get("role") == "child":
                await self.link_child(p, mac, by=by)
        if "room" in fields:
            clean["room"] = (str(fields["room"] or "").strip()[:60]) or None
        if "hidden" in fields:
            clean["hidden"] = bool(fields["hidden"])
        ok = await self._apply(mac, clean, by=by, why="changed by hand", set_by="person")
        sugg = self.suggestions()
        if mac in sugg:
            for k in clean:
                sugg[mac].pop(k, None)
            if not any(k in FIELDS for k in sugg[mac]):
                sugg.pop(mac)
            self.hub.db.kv_set(KV_SUGGEST, sugg)
        return ok

    async def undo(self, change_id: str, *, by: str) -> bool:
        hist = self.history()
        ch = next((c for c in hist if c["id"] == change_id), None)
        if ch is None or ch.get("undone"):
            return False
        mac = ch["mac"]
        state = self.state()
        cur = dict(state.get(mac) or {})
        for k, v in ch["after"].items():
            if cur.get(k) != v:
                continue  # changed again since; leave the newer value
            if k == "name":
                await self._write_name(mac, str(ch["before"].get("name") or ch["before"].get("fw_name")
                                                or cur.get("fw_name") or ""))
            if k == "owner" and v:
                await self.unlink_child(v, mac)
            cur[k] = ch["before"].get(k)
            cur.setdefault("set_by", {}).pop(k, None)
        state[mac] = cur
        self.hub.db.kv_set(KV_STATE, state)
        # Don't offer the same thing again straight away.
        dis = self.hub.db.kv_get(KV_DISMISS) or {}
        dis.setdefault(mac, {}).update(ch["after"])
        self.hub.db.kv_set(KV_DISMISS, dis)
        ch["undone"] = time.time()
        self.hub.db.kv_set(KV_HISTORY, hist)
        self.hub.db.log("network.device_undo", "ok", target=mac[-5:], params={"by": by}, source="web")
        return True

    async def undo_all_hub(self, *, by: str) -> int:
        n = 0
        for ch in reversed(self.history()):
            if ch.get("by") == "hub" and not ch.get("undone") and await self.undo(ch["id"], by=by):
                n += 1
        return n

    # -- a child's internet pause -----------------------------------------
    async def link_child(self, person: dict[str, Any], mac: str, *, by: str) -> str | None:
        """Give a child's device the paused "block internet" rule, as routes/network.py does. None when done."""
        if self.hub.db.one("SELECT rule_id FROM network_rules WHERE upper(mac)=?", [mac.upper()]):
            return None
        if not is_mac(mac):
            return "this entry has no network card to pause"
        if not self.hub.actions.is_live("network.setup"):
            self.hub.db.log("network.setup", "dry_run", target=person["id"], params={"n": 1, "by": by})
            return "practice mode: no internet pause made"
        fw = self.hub.firewalla
        row = self._fw_row(mac)
        name = self.state().get(mac, {}).get("name") or row.get("name") or mac
        try:
            gid = row.get("gid") or await fw.gid()
            rule_id = await fw.create_block_rule(
                mac, gid, f"Thomas Creek hub: {person['name']} internet ({name}). Paused = internet on.")
            await fw.pause_rule(rule_id)
        except Exception as exc:  # noqa: BLE001
            log.info("network names: internet pause not made (%s)", type(exc).__name__)
            return "the Firewalla didn't make the internet pause"
        self.hub.db.insert("network_rules", {"rule_id": rule_id, "person_id": person["id"], "mac": mac,
                                             "device_name": name, "gid": gid, "created_at": time.time()})
        self.hub.db.log("network.setup", "ok", target=person["id"], params={"created": [rule_id], "by": by})
        return None

    async def unlink_child(self, person_id: str, mac: str) -> None:
        row = self.hub.db.one("SELECT * FROM network_rules WHERE person_id=? AND upper(mac)=?",
                              [person_id, mac.upper()])
        if row is None:
            return
        if self.hub.actions.is_live("network.setup"):
            try:
                await self.hub.firewalla.pause_rule(row["rule_id"])
            except Exception:  # noqa: BLE001
                return
        self.hub.db.execute("DELETE FROM network_rules WHERE rule_id=?", [row["rule_id"]])

    # -- the list the page and the apps draw ---------------------------------
    def listing(self) -> dict[str, Any]:
        state, sugg = self.state(), self.suggestions()
        people = {p["id"]: p for p in self.hub.db.people()}
        own = owners(self.hub)
        now = time.time()
        known = self.hub.db.kv_get(KV_KNOWN) or {}
        devices = []
        for r in self.rows:
            mac = str(r.get("mac") or "")
            s = state.get(mac) or {}
            kind = s.get("type") or kind_of(r)
            owner = s.get("owner") or own.get(mac.upper())
            sg = sugg.get(mac)
            devices.append({
                "id": mac, "name": s.get("name") or r.get("name") or mac, "firewalla_name": r.get("name"),
                "was": s.get("fw_name") if s.get("name") and s.get("fw_name") != s.get("name") else None,
                "type": kind, "type_title": TYPES.get(kind, "Other"), "owner": owner,
                "owner_name": (people.get(owner) or {}).get("name") if owner else None,
                "room": s.get("room"), "hidden": bool(s.get("hidden")), "online": bool(r.get("online")),
                "seen_days": None if r.get("online") else _days(r.get("last_seen"), now),
                "maker": r.get("vendor"), "network": r.get("network"),
                "new": bool(known.get(mac) and now - known[mac] < NEW_SHOW_S),
                "suggestion": None if not sg else {
                    **{k: sg[k] for k in FIELDS if k in sg},
                    "owner_name": (people.get(sg.get("owner")) or {}).get("name") if sg.get("owner") else None,
                    "type_title": TYPES.get(sg["type"]) if sg.get("type") else None,
                    "child": (people.get(sg.get("owner")) or {}).get("role") == "child" if sg.get("owner") else False,
                    "why": sg.get("why"), "by": sg.get("by")},
            })
        devices.sort(key=lambda d: (d["hidden"], d["type_title"], str(d["name"]).lower()))
        return {"devices": devices, "last": self.hub.db.kv_get(KV_LAST), "read_at": self.rows_at or None,
                "types": TYPES}

    # -- loop -----------------------------------------------------------
    def start(self) -> None:
        if self._task is None and self.enabled:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(FIRST_S)
        while True:
            try:
                await self.sweep()
            except Exception as exc:  # noqa: BLE001 - try again next time
                log.warning("network names: sweep failed (%s)", type(exc).__name__)
            await asyncio.sleep(SWEEP_S)
