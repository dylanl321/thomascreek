"""One model of the things the hub knows and how they connect, for every admin page.

The admin pages each grew their own list: TVs on one page, the Wi-Fi's devices on another, people, rooms and IPTV
logins on more. This module joins them once, so any page can say "this TV is that Wi-Fi device, in this room,
holding that login, with this person watching" and open the same card for any of them.

A thing is named by a ref, "<kind>:<id>":

    tv:<install id>         an approved Thomas Creek TV            page /admin/devices/<id>
    net:<MAC>               a device on the home network           page /admin/links?ref=...
    person:<person id>      someone in the household               page /admin/people
    phone:<device id>       a phone or iPad signed in to the hub   page /admin/people
    tablet:<device id>      a wall tablet: the house and a room, never a person  page /admin/links?ref=...
    house:home              the house itself (every room and wall tablet joins it)
    screen:<screen id>      a wall tablet screen (hub/wallscreens.py)   page /admin/links?ref=...
    room:<area id>          a Home Assistant area                  page /admin/links?ref=...
    provider:<id>           an IPTV provider                       page /admin/playlists
    login:<provider>/<id>   one login of a provider                page /admin/playlists

`house(h)` builds the whole graph from what the hub already holds in memory or SQLite (no outside calls), cached
for a few seconds. `node(h, ref)` gives one thing with its links; `loose_ends(h)` lists the joins that look wrong.

Privacy (Dylan, Dec 23 2026 "Just kids for now. No adults anything"): nothing here reads what anyone does online.
A network device is its name, owner, room and whether it's on, never its traffic. A phone's lease never names a
title. No login name, password or provider address is ever put in a node.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any
from urllib.parse import quote

log = logging.getLogger("hub.links")

TTL_S = 8.0
KINDS = {"tv": "TV", "net": "Network device", "person": "Person", "phone": "Phone or iPad", "tablet": "Wall tablet",
         "screen": "Wall screen", "room": "Room", "house": "House",
         "provider": "IPTV provider", "login": "IPTV login"}
# The order a card lists what a thing is connected to.
ORDER = ("house", "person", "room", "tv", "tablet", "screen", "net", "phone", "login", "provider")
_lock = threading.Lock()


# A page that owns a kind sets its address here ("{key}" is the id, URL-quoted).
PAGES: dict[str, str] = {"tv": "/admin/devices/{key}", "person": "/admin/people", "phone": "/admin/people",
                         "provider": "/admin/playlists", "login": "/admin/playlists"}


def page_of(ref: str) -> str:
    kind, _, key = ref.partition(":")
    if kind in PAGES:
        return PAGES[kind].replace("{key}", quote(key, safe=""))
    if kind == "tv":
        return f"/admin/devices/{quote(key, safe='')}"
    if kind in ("person", "phone"):
        return "/admin/people"
    if kind in ("provider", "login"):
        return "/admin/playlists"
    return f"/admin/links?ref={quote(ref, safe='')}"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_") or "room"


class Graph:
    def __init__(self) -> None:
        self.nodes: dict[str, dict[str, Any]] = {}

    def add(self, ref: str, name: str, *, sub: str = "", state: str = "na", facts: list[tuple[str, str]] | None = None,
            **extra: Any) -> dict[str, Any]:
        n = self.nodes.get(ref)
        if n is None:
            n = {"ref": ref, "kind": ref.split(":", 1)[0], "name": name or ref, "sub": sub, "state": state,
                 "facts": list(facts or []), "links": {}, "page": page_of(ref), **extra}
            self.nodes[ref] = n
        return n

    def link(self, a: str, b: str, why: str) -> None:
        """Join two things both ways. `why` is a few words read from a's side ("holds", "in")."""
        if a in self.nodes and b in self.nodes and a != b:
            self.nodes[a]["links"].setdefault(b, why)
            self.nodes[b]["links"].setdefault(a, why)


def _rooms(h: Any, g: Graph) -> dict[str, str]:
    """Area id and lower-case name -> room ref."""
    out: dict[str, str] = {}
    for aid, a in (getattr(getattr(h, "home", None), "areas", None) or {}).items():
        name = str((a or {}).get("name") or aid)
        ref = f"room:{aid}"
        g.add(ref, name)
        out[str(aid)] = out[name.lower()] = ref
    return out


def _room_ref(g: Graph, rooms: dict[str, str], value: Any) -> str | None:
    if not value:
        return None
    text = str(value)
    ref = rooms.get(text) or rooms.get(text.lower())
    if ref is None:
        ref = f"room:{_slug(text)}"
        g.add(ref, text.replace("_", " ").capitalize() if "_" in text else text)
        g.link(ref, "house:home", "part of")
        rooms[text] = rooms[text.lower()] = ref
    return ref


def _ago(ts: float, now: float) -> str:
    s = max(0, int(now - ts))
    if s < 90:
        return "just now"
    if s < 5400:
        return f"{s // 60} min ago"
    if s < 172800:
        return f"{s // 3600} h ago"
    return f"{s // 86400} days ago"


TEST_WORDS = ("claude", "simulator", "test", "emulator")


def _test_tv(tv: dict[str, Any]) -> bool:
    """A Mac simulator, an emulator or a TV an agent let in for testing: never on the network list as a TV, so it
    stays out of the loose ends (Dec 23 2026: five of eight loose ends were test TVs)."""
    try:
        from . import tvstate

        if tvstate.is_mac(tv, {}):
            return True
    except Exception:  # noqa: BLE001
        pass
    if str(tv.get("approved_by") or "").startswith("agent:"):
        return True
    words = " ".join(str(tv.get(k) or "") for k in ("name", "model")).lower()
    return any(w in words for w in TEST_WORDS)


def build(h: Any, now: float | None = None) -> Graph:
    now = time.time() if now is None else now
    g = Graph()
    g.add("house:home", "The house", state="ok")
    rooms = _rooms(h, g)
    for room_ref in set(rooms.values()):
        g.link(room_ref, "house:home", "part of")
    people = {p["id"]: p for p in (h.db.people() or [])}
    for pid, p in people.items():
        role = str(p.get("role") or "")
        if role == "tablet":
            continue  # a wall tablet's sign-in, drawn as the tablet below
        n = g.add(f"person:{pid}", str(p.get("name") or "Someone"), sub=role.capitalize(), state="ok", role=role)
        for aid in list(p.get("areas") or []):
            r = _room_ref(g, rooms, aid)
            if r:
                g.link(n["ref"], r, "sleeps in")

    # Wall screens (hub/wallscreens.py), each tied to a room when it has one.
    wall = getattr(h, "wall", None)
    screens: dict[str, dict[str, Any]] = {}
    assign: dict[str, str] = {}
    if wall is not None:
        try:
            screens, assign = wall.screens() or {}, wall.assignments() or {}
        except Exception:  # noqa: BLE001
            log.debug("wall screens unavailable", exc_info=True)
    for sid, sc in screens.items():
        n = g.add(f"screen:{sid}", str(sc.get("name") or sid), state="ok")
        r = _room_ref(g, rooms, sc.get("room"))
        if r:
            g.link(n["ref"], r, "for")

    # Phones, iPads and wall tablets signed in to the hub. A wall tablet signs in as a "person" with role tablet;
    # it is shown as a tablet in that person's rooms, with the screen it shows.
    device_ip: dict[str, str] = {}
    for d in h.db.devices() or []:
        if d.get("status") not in ("active", "approved"):
            continue
        owner = people.get(str(d.get("person_id") or "")) or {}
        tablet = owner.get("role") == "tablet"
        ref = f"{'tablet' if tablet else 'phone'}:{d['id']}"
        seen = d.get("last_seen_at")
        facts = [("Model", str(d.get("model") or "")), ("App", str(d.get("app_version") or ""))]
        if seen:
            facts.append(("Last heard", _ago(float(seen), now)))
        g.add(ref, str(d.get("name") or ("A wall tablet" if tablet else "A phone")),
              sub=str(d.get("platform") or d.get("model") or ""), facts=facts,
              state=("ok" if seen and now - float(seen) < 3600 else "off") if tablet else "ok")
        if d.get("enrolled_ip"):
            device_ip[str(d["enrolled_ip"])] = ref
        if tablet:
            # Dylan, Dec 23 2026: a tablet is not a person but the house and a room. Its sign-in (role "tablet")
            # is never drawn as a person; the tablet joins the house and its rooms.
            g.link(ref, "house:home", "part of")
            for aid in list(owner.get("areas") or []) + list(owner.get("shared_areas") or []):
                r = _room_ref(g, rooms, aid)
                if r:
                    g.link(ref, r, "in")
            pick: str | None = assign.get(str(d["id"]))
            if pick is None:  # the room's own screen, the rule the tablet itself follows
                mine = {_slug(str(a)) for a in list(owner.get("areas") or []) + list(owner.get("shared_areas") or [])}
                pick = next((k for k, sc in screens.items() if sc.get("room") and _slug(str(sc["room"])) in mine),
                           "default" if "default" in screens else None)
            if pick and f"screen:{pick}" in g.nodes:
                g.link(ref, f"screen:{pick}", "shows")
        elif d.get("person_id"):
            g.link(f"person:{d['person_id']}", ref, "signs in with")
    wifi: dict[str, str] = {}  # MAC -> phone/tablet ref, learned by presence
    for _pid, devs in (h.db.kv_get("presence.wifi_devices") or {}).items():
        for did, v in (devs or {}).items():
            if isinstance(v, dict) and v.get("mac"):
                for kind in ("phone", "tablet"):
                    if f"{kind}:{did}" in g.nodes:
                        wifi[str(v["mac"]).upper()] = f"{kind}:{did}"

    # TVs, with their state from the TVs page's own rule.
    tvs = {}
    try:
        tvs = {i: tv for i, tv in (h.tv_app.tvs() or {}).items() if tv.get("status") == "approved"}
    except Exception:  # noqa: BLE001 - a hub without the TV app still links the rest
        tvs = {}
    states: dict[str, dict[str, Any]] = {}
    try:
        from . import tvstate

        states = {r["id"]: r for r in tvstate.rows(h, now)}
    except Exception:  # noqa: BLE001
        log.debug("tv states unavailable", exc_info=True)
    who: dict[str, dict[str, Any]] = {}
    try:
        from . import tvwho

        household = tvwho.people(h)
        who = {i: tvwho.current(h, i, now, household) for i in tvs}
    except Exception:  # noqa: BLE001
        log.debug("who's watching unavailable", exc_info=True)
    by_ip: dict[str, str] = {}
    for i, tv in tvs.items():
        st = states.get(i) or {}
        state = st.get("state") or "na"
        facts = [("State", str(st.get("label") or "Unknown"))]
        if st.get("why"):
            facts.append(("Why", str(st["why"])))
        facts.append(("Kind", f"{st.get('platform') or 'TV'}, {tv.get('profile') or 'adult'} profile"))
        if st.get("version"):
            facts.append(("App", str(st["version"])))
        if st.get("playing"):
            facts.append(("Playing", str(st["playing"])))
        if st.get("last_text"):
            facts.append(("Last heard", str(st["last_text"])))
        test = _test_tv(tv)
        if test:
            facts.append(("Test", "A simulator or an agent's test TV; left out of loose ends"))
        n = g.add(f"tv:{i}", str(tv.get("name") or "TV"), sub=str(st.get("label") or ""), state=state, facts=facts,
                  profile=str(tv.get("profile") or "adult"), playing=st.get("playing"), on=state != "off",
                  ip=str(tv.get("ip") or ""), test=test)
        r = _room_ref(g, rooms, tv.get("room"))
        if r:
            g.link(n["ref"], r, "in")
        w = who.get(i) or {}
        if w.get("person_id"):
            g.link(n["ref"], f"person:{w['person_id']}", "watching")
            n["facts"].append(("Watching", str(w.get("line") or w.get("name") or "")))
        if tv.get("ip"):
            by_ip[str(tv["ip"])] = n["ref"]

    # The network's devices (Firewalla, tidied by hub/netdevices.py): name, owner, room, on or off. Never traffic.
    nd = getattr(h, "netdevices", None)
    rows = list(getattr(nd, "rows", None) or [])
    state_of: dict[str, dict[str, Any]] = {}
    owners: dict[str, str] = {}
    if nd is not None:
        try:
            from . import netdevices

            state_of = {k.upper(): v for k, v in (netdevices._state(h) or {}).items()}
            owners = netdevices.owners(h)
        except Exception:  # noqa: BLE001
            log.debug("network names unavailable", exc_info=True)
    for r in rows:
        mac = str(r.get("mac") or "").upper()
        if not mac:
            continue
        s = state_of.get(mac) or {}
        if s.get("hidden"):
            continue
        online = bool(r.get("online"))
        kind = str(s.get("type") or r.get("type") or "")
        facts = [("On the network", "Yes" if online else "No")]
        if r.get("network"):
            facts.append(("Network", str(r["network"])))
        if r.get("vendor"):
            facts.append(("Maker", str(r["vendor"])))
        n = g.add(f"net:{mac}", str(s.get("name") or r.get("name") or mac), sub=kind.capitalize(),
                  state="ok" if online else "off", facts=facts, online=online, type=kind)
        ip = str(r.get("ip") or "")
        tv_ref = by_ip.get(ip) if ip else None
        if tv_ref:
            g.link(tv_ref, n["ref"], "is")
        dev_ref = wifi.get(mac) or (device_ip.get(ip) if ip and online else None)
        if dev_ref:
            g.link(dev_ref, n["ref"], "is")
        owner = s.get("owner") or owners.get(mac)
        if owner and f"person:{owner}" in g.nodes:
            g.link(f"person:{owner}", n["ref"], "owns")
        room = _room_ref(g, rooms, s.get("room"))
        if room:
            g.link(n["ref"], room, "in")

    # IPTV providers and logins, and who holds each one now. Never the login name, password or address.
    try:
        from . import iptvplay

        names = iptvplay.provider_names(h)
        usage = iptvplay._usage(h)
        sessions = iptvplay._sessions(h)
        held: dict[tuple[str, str], int] = {}
        for s in sessions:
            k = (str(s.get("provider")), str(s.get("login")))
            held[k] = held.get(k, 0) + 1
        for lg in iptvplay.logins(h):
            pid, lid = str(lg["provider"]), str(lg["login"])
            pref = f"provider:{pid}"
            g.add(pref, names.get(pid) or str(lg.get("name") or pid), state="bad" if lg.get("down") else "ok",
                  facts=[("Reachable", "No, every address is down" if lg.get("down") else "Yes")])
            view = iptvplay._view(lg, usage.get(iptvplay._key(lg)) or {}, held.get((pid, lid), 0), now)
            status = str(view.get("status") or "ok")
            facts = [("Status", status.capitalize()),
                     ("In use", f"{view['active']} of {view['max_connections']}")]
            if view.get("expires"):
                facts.append(("Expires", str(view["expires"])))
            n = g.add(f"login:{pid}/{lid}", f"Login {lid}" if lid != "main" else "Main login",
                      sub=names.get(pid) or str(lg.get("name") or pid),
                      state={"ok": "ok", "full": "warn"}.get(status, "bad"), facts=facts, held_by=[])
            g.link(n["ref"], pref, "of")
        for s in sessions:
            lref = f"login:{s.get('provider')}/{s.get('login')}"
            holder = str(s.get("tv") or "")
            if lref not in g.nodes:
                continue
            if holder.startswith("phone:"):
                g.link(f"phone:{holder[6:]}", lref, "holds")  # no title: a phone is one person's own
            elif holder.startswith("hub:") or holder.startswith("threadfin:"):
                label = ("Plex Live TV" if holder.startswith("threadfin:")
                         else iptvplay.HUB_HOLDERS.get(holder, "The hub"))
                g.nodes[lref]["held_by"].append(label)
            else:
                g.link(f"tv:{holder}", lref, "holds")
    except Exception:  # noqa: BLE001
        log.debug("iptv logins unavailable", exc_info=True)
    return g


def house(h: Any, now: float | None = None) -> Graph:
    """The graph, built at most every few seconds per hub (every admin page and card shares it)."""
    t = time.time()
    with _lock:
        cached = getattr(h, "_links_graph", None)
        if cached and t - cached[0] < TTL_S and now is None:
            return cached[1]  # type: ignore[no-any-return]
    g = build(h, now)
    with _lock:
        try:
            h._links_graph = (t, g)
        except Exception:  # noqa: BLE001 - a hub object that takes no attributes just rebuilds
            pass
    return g


def forget(h: Any) -> None:
    """Drop the cached graph after a change a page made (a rename, a new owner)."""
    try:
        h._links_graph = None
    except Exception:  # noqa: BLE001
        pass


def node(h: Any, ref: str) -> dict[str, Any] | None:
    return house(h).nodes.get(ref)


def linked(g: Graph, ref: str, kind: str | None = None) -> list[dict[str, Any]]:
    n = g.nodes.get(ref)
    if not n:
        return []
    out = [g.nodes[r] for r in n["links"] if r in g.nodes and (kind is None or g.nodes[r]["kind"] == kind)]
    return sorted(out, key=lambda x: (ORDER.index(x["kind"]) if x["kind"] in ORDER else 9, str(x["name"]).lower()))


def _child_suggestions(h: Any) -> dict[str, str]:
    """MAC -> child's name, for network devices the tidy-up suggests belong to a child (not yet accepted)."""
    nd = getattr(h, "netdevices", None)
    if nd is None:
        return {}
    try:
        people = {p["id"]: p for p in (h.db.people() or []) if p.get("role") == "child"}
        out = {}
        for mac, sg in (nd.suggestions() or {}).items():
            owner = (sg or {}).get("owner")
            if owner in people:
                out[str(mac)] = str(people[owner].get("name") or "a child")
        return out
    except Exception:  # noqa: BLE001
        return {}


def loose_ends(h: Any) -> list[dict[str, str]]:
    """Joins that look wrong across pages, each with the ref to open and a plain next step."""
    g = house(h)
    out: list[dict[str, str]] = []
    for n in g.nodes.values():
        k, ref = n["kind"], n["ref"]
        if k == "tv" and n.get("test"):
            continue
        if k == "tv":
            nets = linked(g, ref, "net")
            logins = linked(g, ref, "login")
            if not linked(g, ref, "room"):
                out.append({"ref": ref, "level": "warn", "text": f"{n['name']} has no room",
                            "next": "Pick its room on the TV's page so room screens and alerts find it."})
            if not nets:
                out.append({"ref": ref, "level": "na", "text": f"{n['name']} isn't matched to a network device",
                            "next": "The hub hasn't seen its address on the network list yet; it joins once the TV "
                                    "checks in while the list is read."})
            elif n.get("on") and all(not x.get("online") for x in nets):
                out.append({"ref": ref, "level": "warn",
                            "text": f"{n['name']} says it's on but the network has it offline",
                            "next": "It may have moved to another address; open it and check its network device."})
            if logins and not n.get("on"):
                out.append({"ref": ref, "level": "warn",
                            "text": f"{n['name']} is off but still holds {', '.join(x['name'] for x in logins)}",
                            "next": "The hub frees a login a few minutes after a TV stops; if this stays, a stream "
                                    "elsewhere will say every login is busy."})
        elif k == "net" and n.get("type") == "tv" and not linked(g, ref, "tv") and n.get("online"):
            out.append({"ref": ref, "level": "na", "text": f"{n['name']} looks like a TV without Thomas Creek",
                        "next": "If it's an Android TV, install the app from the TVs page."})
        elif k == "tablet" and not linked(g, ref, "room"):
            out.append({"ref": ref, "level": "warn", "text": f"{n['name']} has no room",
                        "next": "Give the tablet's sign-in a room on the People page so it shows that room's screen."})
        elif k == "tablet" and n["state"] == "off":
            out.append({"ref": ref, "level": "warn", "text": f"{n['name']} hasn't checked in for over an hour",
                        "next": "It may be asleep, unplugged or off the Wi-Fi."})
        elif k == "phone" and not linked(g, ref, "person"):
            out.append({"ref": ref, "level": "warn", "text": f"{n['name']} belongs to nobody",
                        "next": "Assign it on the People page so its person's rows and alerts follow it."})
        elif k == "login" and n["state"] == "bad":
            out.append({"ref": ref, "level": "bad", "text": f"{n['sub']}: {n['name']} can't play",
                        "next": "Open Playlists to see why (expired, refused or every address down)."})
    kids = _child_suggestions(h)
    if kids:
        names = sorted({str(x) for x in kids.values()})
        out.append({"ref": "", "page": "/admin/network/devices", "level": "warn",
                    "text": f"{len(kids)} device{'s' if len(kids) != 1 else ''} look like "
                            f"{', '.join(names)}'s but aren't assigned",
                    "next": "Accept them on Network devices. Until then Kids online has nothing to show for them "
                            "and their internet rules don't follow them."})
    rank = {"bad": 0, "warn": 1, "na": 2}
    out.sort(key=lambda e: (rank.get(e["level"], 3), e["text"]))
    return out


__all__ = ["KINDS", "Graph", "build", "forget", "house", "linked", "loose_ends", "node", "page_of"]
