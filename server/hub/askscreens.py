"""Ask Thomas Creek on every screen: what the person is looking at, and what to offer there.

The iPhone sends where it is as a short key, `tab/kind:id` (for example `house/room:living_room`,
`media/camera:front_door`, `family/recipe:tacos`, `home/`). This module, with no model call:

- `describe` turns that key into words for the assistant ("Room Living room (room id living_room)"),
  so "turn this off" or "is this ok for the kids" means the thing on screen;
- `chips` picks a few things worth asking or doing on that screen, for this person, from live state.

A chip is one of three kinds, so the panel stays useful when the AI is off:

- `ask`: a question for the assistant (shown only when the assistant is ready);
- `do`: one hub request the app sends itself, through the same Face ID and confirm rules as a button
  (`{"method", "path", "body", "summary"}`);
- `open`: a thomascreek:// link to the screen that answers it.
"""

from __future__ import annotations

import re
from typing import Any

from .policy import Subject

KEY = re.compile(r"^(?P<tab>[a-zA-Z]{0,20})/?(?P<kind>[a-zA-Z]{0,30})(?::(?P<id>.{1,160}))?$")
MAX_CHIPS = 5
LIGHTISH = ("light", "switch", "fan")


def parse(place: str | None) -> tuple[str, str, str | None]:
    """`house/room:abc` -> ("house", "room", "abc"). Anything unreadable is the Home tab."""
    m = KEY.match((place or "").strip())
    if not m:
        return "home", "", None
    return (m["tab"] or "home").lower(), m["kind"] or "", m["id"]


def _ask(text: str) -> dict[str, Any]:
    return {"kind": "ask", "text": text}


def _open(text: str, url: str) -> dict[str, Any]:
    return {"kind": "open", "text": text, "url": url}


def _do(text: str, action: str, target: str | None = None, params: dict[str, Any] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"action": action, "params": params or {}}
    if target:
        body["target"] = target
    return {"kind": "do", "text": text,
            "request": {"method": "POST", "path": "/v1/actions", "body": body, "summary": text}}


class Screens:
    def __init__(self, hub: Any):
        self.hub = hub

    # -- what is on screen -------------------------------------------------
    def describe(self, s: Subject, place: str | None) -> str | None:
        tab, kind, ref = parse(place)
        if not kind:
            return f"the {tab.capitalize()} tab" if place else None
        home = self.hub.home
        if kind in ("room", "dollhouse", "roomEdit") and ref:
            name = self._room_name(s, ref)
            return f"Room {name} (room id {ref})" if name else f"a room (id {ref})"
        if kind == "device" and ref:
            d = home.device(ref, s)
            if d:
                return f"Device {d['name']} ({d['kind']}, id {d['id']}, state {_state_words(d)})"
        if kind in ("camera", "cameraEvent") and ref:
            return f"{'Camera event' if kind == 'cameraEvent' else 'Camera'} {ref}"
        if kind in ("tvDetail", "remote", "houseRemote") and ref:
            d = home.device(ref, s)
            return f"TV {d['name']} (id {ref})" if d else f"TV {ref}"
        if kind == "person" and ref:
            name = self._person_name(ref)
            return f"Person {name} (person id {ref})" if name else f"a person (id {ref})"
        if ref:
            return f"{_words(kind)} {ref}"
        return f"{_words(kind)} in the {tab.capitalize()} tab"

    # -- what to offer -----------------------------------------------------
    def chips(self, s: Subject, place: str | None, now_hour: int | None = None) -> list[dict[str, Any]]:
        tab, kind, ref = parse(place)
        kid = s.role == "child"
        has = self.hub.policy.has
        hour = self.hub.policy.now().hour if now_hour is None else now_hour
        out: list[dict[str, Any]] = []

        if kind in ("room", "dollhouse") and ref:
            out += self._room(s, ref, kid)
        elif kind == "device" and ref:
            out += self._device(s, ref)
        elif kind in ("camera", "cameraEvent") and has(s, "cameras"):
            out += [_ask("What's happening on this camera right now?"), _ask("Anything on this camera today?")]
        elif kind == "cameras" and has(s, "cameras"):
            out += [_ask("Was anyone at the front door today?"), _ask("Is there a car in the driveway?"),
                    _ask("Summarize what the cameras saw overnight")]
        elif kind in ("climate", "climateHistory"):
            out += [_ask("Make it 2 degrees warmer"), _ask("Why is it colder upstairs?"),
                    _ask("What was the temperature overnight?")]
        elif kind == "doors" and has(s, "doors"):
            out += [_ask("Is anything open or unlocked?"), _ask("Lock up for the night")]
        elif kind in ("recipe",) and ref:
            if has(s, "shopping.add"):
                out.append(_ask("Add what I need for this recipe to the shopping list"))
            if has(s, "family.edit"):
                out.append(_ask("Put this on the dinner plan for Friday"))
            out.append(_ask("What can I swap if I'm missing something?"))
        elif kind in ("meals", "dinners", "kitchen", "recipes", "feasts", "feast"):
            out += [_ask("What's for dinner this week?")]
            if has(s, "family.edit"):
                out += [_ask("Plan dinners for next week with what we usually like")]
            out += [_ask("Something quick I can make tonight?")]
        elif kind in ("shopping", "shopBuilder") and has(s, "shopping.add"):
            out += [_ask("Add milk and eggs to the shopping list"), _ask("What's on the list?")]
        elif kind in ("calendar", "today", "leaving"):
            out += [_ask("What's on tomorrow?"), _ask("Anything I should know about today?")]
            if has(s, "family.edit"):
                out.append(_ask("Add the dentist on Tuesday at 3pm"))
        elif kind == "chores" or tab == "chores":
            out += ([_ask("What chores do I have left?"), _ask("How many points do I have?")] if kid
                    else [_ask("Who still has chores today?"), _ask("Add a chore to empty the dishwasher every night")])
        elif kind in ("trips", "trip", "tripDay") and has(s, "trips.view"):
            out += [_ask("What's the weather on this trip?"), _ask("What's next on the plan?")]
            if has(s, "trips.plan"):
                out.append(_ask("Add a dinner spot to the second day"))
        elif kind.startswith("weather"):
            out += [_ask("Will it rain tomorrow?"), _ask("Do I need a jacket tonight?"), _open("Radar", "thomascreek://weather")]
        elif kind in ("mediaTitle", "tvMovie", "tvSeries") and ref:
            out += [_ask("Play this on the living room TV"), _ask("Is this okay for the kids?"),
                    _ask("Find something like this")]
        elif kind in ("tvDetail", "remote", "houseRemote") and ref:
            out += self._tv(s, ref)
        elif kind in ("watch", "tvGuide", "music", "kidsIPads") or tab in ("media", "watch"):
            if kid:
                out += [_ask("Put on something for me to watch"), _ask("What's my show called?")]
            else:
                out += [_ask("What's on TV the kids can watch?"), _ask("Find a family movie for tonight"),
                        _open("TV guide", "thomascreek://guide"), _open("My teams", "thomascreek://teams")]
                if has(s, "media.request"):
                    out.append(_open("Requests", "thomascreek://requests"))
        elif kind in ("requests", "pipeline", "askMedia", "mediaRequest"):
            out += [_ask("Has my request finished downloading?"), _ask("Request the new season of our show")]
        elif kind == "outdoor":
            out += [_ask("Water the front lawn for 10 minutes"), _ask("Did it rain enough to skip watering?")]
        elif kind in ("workshop", "printLibrary"):
            out += [_ask("How long is left on the print?"), _ask("Is the printer done?")]
        elif kind in ("holiday", "tree", "holidayControllers"):
            out += [_ask("Turn the tree lights on"), _ask("Turn the Christmas lights off at 11")]
        elif kind in ("systems", "storage", "nasApps", "nasUpdates", "houseBrain") and has(s, "systems"):
            out += [_ask("Is anything broken right now?"), _ask("Which apps need an update?"),
                    _ask("How much has the AI cost this month?")]
        elif kind in ("nasApp", "nasLogs") and ref and has(s, "systems"):
            out += [_ask(f"Why did {ref} stop working?"), _ask(f"Restart {ref}")]
        elif kind in ("person", "people") and ref:
            name = self._person_name(ref) or "them"
            out += [_ask(f"Is {name} home?"), _ask(f"What's on {name}'s calendar today?")]
        elif kind == "kidNet" and has(s, "network.manage"):
            out += [_ask("Give the kids 30 more minutes"), _ask("Pause the kids' internet until dinner")]
        elif kid and kind in ("", "myRoom") and tab in ("myroom", "home"):
            out += [_ask("Make my room lights purple"), _ask("What chores do I have left?"),
                    _ask("Can I have more iPad time?")]
        elif not kind and tab == "house" and not kid:
            if has(s, "doors"):
                out.append(_open("Doors", "thomascreek://doors"))
            if has(s, "cameras"):
                out.append(_open("Cameras", "thomascreek://camera"))
            if has(s, "climate.all"):
                out.append(_open("Climate", "thomascreek://climate"))
            out.append(_open("All apps", "thomascreek://apps"))
        elif not kind and tab == "family" and not kid:
            if has(s, "family.view"):
                out.append(_open("Recipes", "thomascreek://recipes"))
            if has(s, "shopping.add"):
                out.append(_open("Shopping list", "thomascreek://shopping"))
            if has(s, "network.manage"):
                out.append(_open("Kids' devices", "thomascreek://kids"))
            out.append(_open("All apps", "thomascreek://apps"))
        elif not kind and tab == "apps" and not kid:
            if has(s, "family.view"):
                out.append(_open("Recipes", "thomascreek://recipes"))
            if has(s, "network.manage"):
                out.append(_open("Kids' devices", "thomascreek://kids"))
            if has(s, "cameras"):
                out.append(_open("Cameras", "thomascreek://camera"))
            if has(s, "systems"):
                out.append(_open("Systems", "thomascreek://systems"))
        elif not kind and tab == "home" and not kid:
            out += self._general(s, kid, hour)[:3]
            out.append(_open("All apps", "thomascreek://apps"))

        # Every screen gets something: the time of day picks the general ones.
        if len(out) < 3:
            out += self._general(s, kid, hour)
        seen: set[str] = set()
        uniq = []
        for c in out:
            if c["text"] not in seen:
                seen.add(c["text"])
                uniq.append(c)
        return uniq[:MAX_CHIPS]

    # -- per screen ----------------------------------------------------------
    def _room(self, s: Subject, room: str, kid: bool) -> list[dict[str, Any]]:
        home = self.hub.home
        name = self._room_name(s, room)
        if not name:
            return []
        devs = [d for d in (home.device(eid, s) for eid, a in list(home.entity_area.items()) if a == room) if d]
        on = [d for d in devs if d["kind"] in LIGHTISH and (d.get("state") or {}).get("on")
              and f"{d['kind']}.set" in d.get("actions", [])]
        out: list[dict[str, Any]] = []
        if on:
            out.append(_do(f"Turn off {len(on)} on in {name}" if len(on) > 1 else f"Turn off {on[0]['name']}",
                           "steps.run", None, {"label": f"{name} off",
                                               "steps": [{"action": f"{d['kind']}.set", "target": d["id"],
                                                          "params": {"on": False}} for d in on[:40]]}))
        if any(d["kind"] == "light" for d in devs):
            out.append(_ask(f"Make {name} lights purple" if kid else f"Set {name} up for movie night"))
        out.append(_ask(f"What's on in {name}?"))
        if any(d["kind"] == "climate" for d in devs):
            out.append(_ask(f"How warm is {name}?"))
        return out

    def _device(self, s: Subject, eid: str) -> list[dict[str, Any]]:
        d = self.hub.home.device(eid, s)
        if not d:
            return []
        st, acts, name, kind = d.get("state") or {}, d.get("actions", []), d["name"], d["kind"]
        out: list[dict[str, Any]] = []
        if kind in LIGHTISH and f"{kind}.set" in acts:
            on = bool(st.get("on"))
            out.append(_do(f"Turn {name} {'off' if on else 'on'}", f"{kind}.set", eid, {"on": not on}))
        elif kind == "lock" and "lock.set" in acts and st.get("locked") is False:
            out.append(_do(f"Lock {name}", "lock.set", eid, {"locked": True}))
        elif kind == "garage" and "garage.set" in acts and st.get("open"):
            out.append(_do(f"Close {name}", "garage.set", eid, {"open": False}))
        if not d.get("available", True):
            out.append(_ask(f"Why is {name} offline?"))
        out.append(_ask(f"How long has {name} been {'on' if st.get('on') or st.get('open') else 'like this'}?"))
        if kind == "light":
            out.append(_ask(f"Dim {name} to 30%"))
        return out

    def _tv(self, s: Subject, eid: str) -> list[dict[str, Any]]:
        d = self.hub.home.device(eid, s)
        name = d["name"] if d else "this TV"
        out: list[dict[str, Any]] = []
        if d and "media.command" in d.get("actions", []):
            out.append(_do(f"Pause {name}", "media.command", eid, {"command": "pause"}))
        out += [_ask(f"What's playing on {name}?"), _ask(f"Put on YouTube on {name}")]
        return out

    def _general(self, s: Subject, kid: bool, hour: int) -> list[dict[str, Any]]:
        has = self.hub.policy.has
        if kid:
            return [_ask("What chores do I have left?"), _ask("Make my room lights purple"),
                    _ask("Can I have more iPad time?")]
        out: list[dict[str, Any]] = []
        if hour >= 20 or hour < 4:
            out += [_ask("Turn off the downstairs lights")]
            if has(s, "doors"):
                out.append(_ask("Is everything locked for the night?"))
        elif hour < 11:
            out += [_ask("What's on today?"), _ask("Do I need a jacket?")]
        else:
            out += [_ask("What's for dinner?")]
        if has(s, "shopping.add"):
            out.append(_ask("Add milk to the shopping list"))
        if has(s, "cameras"):
            out.append(_ask("Was anyone at the front door today?"))
        return out

    # -- names ---------------------------------------------------------------
    def _room_name(self, s: Subject, room: str) -> str | None:
        home = self.hub.home
        vis = home.visible_areas(s)
        if vis is not None and room not in vis:
            return None
        a = home.areas.get(room)
        return str(a.get("name") or room) if a else None

    def _person_name(self, pid: str) -> str | None:
        try:
            row = self.hub.db.one("SELECT name FROM people WHERE id=?", [pid])
        except Exception:  # noqa: BLE001
            return None
        return str(row["name"]) if row and row.get("name") else None


def _words(kind: str) -> str:
    """`tvGuide` -> "TV guide", `nasApps` -> "Nas apps"."""
    w = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", kind).lower()
    return (w[:1].upper() + w[1:]).replace("Tv ", "TV ").replace("tv ", "TV ")


def _state_words(d: dict[str, Any]) -> str:
    st = d.get("state") or {}
    bits = [k if v is True else f"{k} {v}" for k, v in st.items()
            if v not in (None, "", [], {}, False) and not isinstance(v, (dict, list))][:5]
    return ", ".join(bits) or ("offline" if not d.get("available", True) else "idle")
