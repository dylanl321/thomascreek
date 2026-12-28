"""The house as a floor plan on the wall tablets: rooms where they are, and what is going on in them.

Two reads, because one hardly ever changes: `plan` is the drawing (rooms, walls, where each device sits) and `now` is
what is lit, open, playing, warm or moving. The tablet draws; which room is on which floor, what counts as a sketch,
what a tap does and every word are decided here.

A room the Room Scanner measured (hub/scans.py) is drawn as it is. A room nobody scanned is a plain box of a likely
size, `drawn: "sketch"`, and the floor's note says so by name: a guess is never passed off as a plan. Someone can move
and size those boxes, and put devices where they hang, on the hub's web page (hub/routes/wallmap.py); that is a
drawing only, it moves no device to another room.

For grown-ups and shared wall tablets at home. A child, a child's tablet, a guest and a TV don't get it: it shows
every room. Doors and cameras keep their own rights within it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter
from statistics import median
from typing import Any

from . import scans, wallmodel
from . import wallmapplan as shapes
from .actions import can_dim
from .places import room_line
from .policy import Subject

log = logging.getLogger("hub.wallmap")

KV = "wall.map"     # {"rooms": {area: {floor?, x?, z?, w?, d?}}, "pins": {entity: {fx, fz}},
#                      "cameras": {camera: {x, z}}, "links": {scanned room: area or ""}, "updated_at"}
PARTS = ("rooms", "pins", "cameras", "links")
MAX_PINS = 14       # a room's page shows the rest
EVERY_S = 5         # how often a tablet with the map open asks what is going on
KEPT = 8            # drawings remembered: one per kind of caller
KEPT_MESHES = 400   # rooms raised into 3D: a house's worth for each of those
FAR = 200.0         # metres; nothing on a plan is further out than this
MOVED_S = 45 * 60
LOT = wallmodel.LOT

OUTSIDE, BASEMENT, UPSTAIRS, REST = "outside", "basement", "upstairs", "house"
OUT_WORDS = {"outside", "outdoor", "outdoors", "yard", "backyard", "patio", "driveway", "garden"}
# The first word that fits wins, and a basement stays one: "Basement Main Room" is not on the main floor.
LEVELS = (("basement", -1), ("cellar", -1), ("attic", 3), ("third", 3), ("upstairs", 2), ("second", 2), ("upper", 2),
          ("main", 1), ("first", 1), ("ground", 1), ("downstairs", 0), ("outside", -9))

KINDS = ("lock", "garage", "door", "climate", "light", "media", "speaker", "fan", "motion")     # most wanted first
DOOR_CLASSES = {"door", "window", "opening", "garage_door"}
MOTION_CLASSES = {"motion", "occupancy", "presence", "moving"}
LAYERS = [
    {"id": "all", "name": "Everything", "kinds": [*KINDS, "camera"]},
    {"id": "lights", "name": "Lights", "kinds": ["light"]},
    {"id": "climate", "name": "Climate", "kinds": ["climate", "fan"]},
    {"id": "doors", "name": "Doors", "kinds": ["lock", "garage", "door"]},
    {"id": "motion", "name": "Movement", "kinds": ["motion", "camera"]},
    {"id": "media", "name": "Playing", "kinds": ["media", "speaker"]},
]


class MapError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def level(name: str) -> int:
    low = name.lower()
    return next((n for word, n in LEVELS if word in low), 1)


def listing(names: list[str], most: int = 4) -> str:
    if len(names) > most:
        names = [*names[:most], f"{len(names) - most} more"]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _ago(seconds: float) -> str:
    return "just now" if seconds < 60 else f"{round(seconds / 60)} min ago"


class WallMap:
    def __init__(self, hub: Any):
        self.hub = hub
        self._drawn: dict[str, dict[str, Any]] = {}
        self._measured: tuple[Any, list[dict[str, Any]]] | None = None
        self._waiting: set[int] = set()     # stories with a new scan whose rooms have no names yet
        self.models = wallmodel.load(wallmodel.FOLDER, wallmodel.own_folder(hub))
        self._raised: dict[str, wallmodel.Model] = {}       # by its file name: rooms without a model of their own
        self._settled: dict[str, tuple[wallmodel.Model, int]] = {}      # models made to fit where the room was scanned

    # ------------------------------------------------------------ who, and what they may see

    @staticmethod
    def allowed(s: Subject) -> bool:
        return s.at_home and not s.tv and s.role in ("admin", "adult", "tablet")

    def _areas(self, s: Subject) -> dict[str, dict[str, Any]]:
        seen = self.hub.home.visible_areas(s)
        return {a["id"]: a for a in self.hub.home.areas.values()
                if not a.get("hidden") and (seen is None or a["id"] in seen)}

    def _sensor_kind(self, eid: str, st: dict[str, Any]) -> str | None:
        if not eid.startswith("binary_sensor."):
            return None
        cls = (st.get("attributes") or {}).get("device_class")
        return "door" if cls in DOOR_CLASSES else "motion" if cls in MOTION_CLASSES else None

    def _things(self, s: Subject, areas: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        """{room: its devices}. Contacts and movement sensors come as kinds of their own."""
        home = self.hub.home
        out: dict[str, list[dict[str, Any]]] = {a: [] for a in areas}
        doors = self.hub.policy.has(s, "doors")
        # A guest's own rooms say nothing about whether somebody is moving in them.
        private = {a for p in self.hub.db.people_with_role("guest") for a in p.get("areas") or []}
        contacts: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for eid, st in list(home.states.items()):
            area = home.entity_area.get(eid)
            if area not in areas:
                continue
            kind = self._sensor_kind(eid, st)
            if kind is None:
                d = home.device(eid, s)
                if d is not None and d["kind"] in KINDS:
                    out[area].append(d)
                continue
            if not home.listed(eid, s) or (kind == "door" and not doors):
                continue
            if kind == "motion" and (area in private or self._outside(areas[area])):
                continue    # the cameras say what moves outside
            name = self.hub.wall_devices.name(eid)      # what it watches: "Closet", not "Closet Door Sensor"
            contacts.setdefault((str(area), kind, name.lower()), []).append({
                "id": eid, "kind": kind, "name": name, "state": {"on": st.get("state") == "on"},
                "since": st.get("last_changed"), "available": st.get("state") not in ("unavailable", "unknown"),
                "actions": []})
        for (area, _, _), same in contacts.items():
            # One sensor seen through two integrations is one pin, always the same one, and open when either says so.
            says = max(same, key=lambda d: (d["available"], d["state"]["on"], str(d["since"] or "")))
            out[area].append({**says, "id": min((d["id"] for d in same), key=lambda e: (len(e), e))})
        return out

    def _cameras(self, s: Subject) -> list[dict[str, Any]]:
        from .routes.cameras import camera_list

        may = self.hub.camera_sense.allowed_cameras(s)
        return [c for c in camera_list(self.hub) if c["id"] in may] if may else []

    # ------------------------------------------------------------ what somebody arranged

    def layout(self) -> dict[str, Any]:
        raw = self.hub.db.kv_get(KV)
        raw = raw if isinstance(raw, dict) else {}
        return {**{k: raw[k] if isinstance(raw.get(k), dict) else {} for k in PARTS},
                "updated_at": raw.get("updated_at")}

    def arrange(self, change: dict[str, Any]) -> dict[str, Any]:
        """Merge a change in. None for a room, device or camera puts it back where the hub would draw it."""
        now, areas = self.layout(), self.hub.home.areas
        unknown = set(change) - set(PARTS)
        if unknown or not all(isinstance(change[k], dict) for k in change):
            raise MapError(400, "bad_map", "Send rooms, pins, cameras or links")
        floors = {f["id"] for f in self.hub.home.floors} | {OUTSIDE, BASEMENT, UPSTAIRS, REST}
        for part, rows in change.items():
            for key, raw in list(rows.items())[:300]:
                if part == "links":
                    key = scans._room_key(str(key))
                if raw is None:
                    now[part].pop(key, None)
                    continue
                if part == "links":
                    if raw != "" and raw not in areas:
                        raise MapError(400, "bad_map", f"The hub has no room called {raw}")
                    now[part][key] = raw
                    continue
                if not isinstance(raw, dict):
                    raise MapError(400, "bad_map", "Each place is x and z")
                if part == "rooms":
                    if key not in areas:
                        raise MapError(400, "bad_map", f"The hub has no room called {key}")
                    if raw.get("floor") is not None and raw["floor"] not in floors:
                        raise MapError(400, "bad_map", "The hub doesn't know that floor")
                    row = {**now[part].get(key, {}), **self._numbers(raw, x=(-FAR, FAR), z=(-FAR, FAR), w=(1, 60),
                                                                    d=(1, 60))}
                    if raw.get("floor") is not None:
                        row["floor"] = raw["floor"]
                    if raw.get("turn") is not None:
                        if raw["turn"] not in (0, 90, 180, 270):
                            raise MapError(400, "bad_map", "turn is 0, 90, 180 or 270")
                        row["turn"] = raw["turn"]
                    if ("x" in row) != ("z" in row):
                        raise MapError(400, "bad_map", "x and z go together")
                    now[part][key] = row
                elif part == "pins":
                    if key not in self.hub.home.states:
                        raise MapError(400, "bad_map", "That device isn't in the house")
                    now[part][key] = self._both(self._numbers(raw, fx=(0, 1), fz=(0, 1)), "fx", "fz")
                else:
                    now[part][str(key)[:80]] = self._both(self._numbers(raw, x=(-FAR, FAR), z=(-FAR, FAR)), "x", "z")
        now["updated_at"] = time.time()
        self.hub.db.kv_set(KV, now)
        self.hub.bus.publish({"type": "wall_page", "data": {"ref": "map:"}})
        return now

    @staticmethod
    def _both(row: dict[str, float], a: str, b: str) -> dict[str, float]:
        if a not in row or b not in row:
            raise MapError(400, "bad_map", f"{a} and {b} go together")
        return row

    @staticmethod
    def _numbers(raw: dict[str, Any], **ranges: tuple[float, float]) -> dict[str, float]:
        out = {}
        for key, (low, high) in ranges.items():
            v = raw.get(key)
            if v is None:
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not low <= v <= high:
                raise MapError(400, "bad_map", f"{key} is a number from {low:g} to {high:g}")
            out[key] = round(float(v), 3)
        return out

    # ------------------------------------------------------------ the drawing

    def _scanned(self) -> list[dict[str, Any]]:
        """Every measured room, in its place in the house. Read again only once the house was joined anew, or a room
        got its name.

        A first walk through a floor is cut into rooms by the hub alone: "Room 4", half a hall, two rooms in one. The
        family sees this map on the wall, so such a scan stays off it, and the rooms stay as they were, until somebody
        drew its rooms (PUT /v1/scans/<id>/areas) or said which rooms they are (`links`)."""
        names = {scans._room_key(str(a["name"])) for a in self.hub.home.areas.values()} | set(self.layout()["links"])
        stamp = scans.house(self.hub).get("built_at"), sorted(names)
        if self._measured and self._measured[0] == stamp:
            return self._measured[1]
        out: list[dict[str, Any]] = []
        waiting: set[int] = set()
        try:
            built = json.loads((scans.house_dir(self.hub) / "house.json").read_text())
            ready = [r for r in scans.records(self.hub) if r.get("status") == "ready"]
            rough = {str(r["id"]) for r in ready if scans.unnamed(r, lambda n: scans._room_key(n) in names)}
            if rough:
                waiting = {int(r.get("story") or 0) for r in scans.house(self.hub).get("rooms") or []
                           if r.get("scan_id") in rough}
                ready = [r for r in ready if str(r["id"]) not in rough]
            found = scans._gather_plans(self.hub, ready)
            if rough:       # the house as it is without them: a rough room may also have taken a good one's name
                built = scans.joined(found, scans.layout(self.hub)["rooms"]) if found else {}
            # what a person corrected on the house plan counts here too, with the rooms they drew that nobody scanned
            right, _ = scans._corrected(found, scans._saved_fixes(self.hub), [])
            plans = {p["slug"]: right[str(p["name"])] for p in found}
        except (OSError, ValueError):
            built, plans = {}, {}       # nothing scanned yet
        for row in built.get("rooms") or []:
            try:
                out.append({**shapes.scanned(plans[row["slug"]], row), "name": str(row["name"]),
                            "story": int(row.get("story") or 0)})
            except (KeyError, TypeError, ValueError, IndexError) as exc:
                log.warning("wall map: a scanned room can't be drawn: %s", type(exc).__name__)
        self._measured, self._waiting = (stamp, out), waiting
        return out

    @staticmethod
    def _outside(area: dict[str, Any]) -> bool:
        return bool(OUT_WORDS & set(shapes.words(str(area.get("name") or ""))))

    def _link(self, name: str, areas: dict[str, Any], links: dict[str, str], taken: set[str]) -> str | None:
        """The room in the house a scan is of: "Basement Bath" is Basement Bathroom, not another Bathroom."""
        said = links.get(scans._room_key(name))
        if said is not None:
            return said if said in areas else None
        if (known := wallmodel.SCANNED_AS.get(scans._room_key(name))) in areas and known not in taken:
            return known
        mine = set(shapes.words(name))
        fits = [(len(got), a) for a, row in areas.items()
                if a not in taken and (got := set(shapes.words(str(row["name"])))) and got <= mine]
        return max(fits)[1] if fits else None

    async def plan(self, s: Subject) -> dict[str, Any]:
        areas = self._areas(s)
        things = self._things(s, areas)
        cams = [{"id": c["id"], "name": c["name"], "room_id": c.get("room_id")} for c in self._cameras(s)]
        rooms = {a: [{k: d[k] for k in ("id", "kind", "name")} for d in sorted(
            things[a], key=lambda d: (KINDS.index(d["kind"]), d["id"]))] for a in areas}
        own = next((a for a in s.areas if a in areas), None)
        key = json.dumps([scans.house(self.hub).get("built_at"), self.layout(), self.hub.home.floors,
                          [[a["id"], a["name"], a.get("floor_id")] for a in areas.values()], rooms, cams, own])
        if key not in self._drawn:
            got = await asyncio.to_thread(self._draw, areas, rooms, cams, own)
            while len(self._drawn) >= KEPT:
                self._drawn.pop(next(iter(self._drawn)))
            self._drawn[key] = got
        return self._drawn[key]

    def _draw(self, areas: dict[str, dict[str, Any]], things: dict[str, list[dict[str, Any]]],
              cams: list[dict[str, Any]], own: str | None) -> dict[str, Any]:
        layout, home = self.layout(), self.hub.home
        saved = layout["rooms"]
        names = {str(f["id"]): str(f["name"]) for f in home.floors}
        cellar = next((f for f, n in names.items() if level(n) == -1), BASEMENT)

        def floor_of(a: str) -> str:
            area, said = areas[a], (saved.get(a) or {}).get("floor")
            if said in names or said in (OUTSIDE, BASEMENT, UPSTAIRS, REST):
                return str(said)
            if self._outside(area):
                return OUTSIDE
            if area.get("floor_id") in names:
                return str(area["floor_id"])
            below = level(str(area["name"])) == -1 or (a in self.models and a in wallmodel.SCANNED_AS.values())
            return cellar if below else REST

        # the measured rooms, each on the floor its room in the house is on
        measured: list[tuple[dict[str, Any], str | None]] = []
        linked: set[str] = set()
        # A scan with a room's very name comes first: "Master Closet" is not the Master, and the "Guest Room" is Guest.
        same = {scans._room_key(str(a["name"]) + more) for a in areas.values() for more in ("", " Room")} \
            | set(layout["links"])
        for sc in sorted(self._scanned(), key=lambda r: (scans._room_key(r["name"]) not in same,
                                                         -len(shapes.words(r["name"])), r["name"])):
            of = self._link(sc["name"], areas, layout["links"], linked)
            if of:
                linked.add(of)
            measured.append((sc, of))
        measured = self._whole(measured, saved)
        for story in {sc["story"] for sc, _ in measured}:
            here = [i for i, (sc, _) in enumerate(measured) if sc["story"] == story]
            for i, (dx, dz) in zip(here, shapes.closer([measured[i][0]["outline"] for i in here]), strict=True):
                if dx or dz:
                    measured[i] = shapes.moved(measured[i][0], dx, dz), measured[i][1]
        votes: dict[int, Counter[str]] = {}
        for sc, of in measured:
            if of and floor_of(of) != REST:
                votes.setdefault(sc["story"], Counter())[floor_of(of)] += 1
        by_level = {level(n): f for f, n in reversed(names.items())}

        def floor_for(story: int) -> str:
            here = votes[story].most_common(1)[0][0] if votes.get(story) else None
            if story > 0 and (here is None or here == floor_for(0)):
                # A story of its own, whatever floor Home Assistant has its rooms on: never on top of the one below.
                return by_level.get(story + 1, UPSTAIRS)
            return here or (cellar if story < 0 else by_level.get(1, REST))

        floors: dict[str, list[dict[str, Any]]] = {}
        for sc, of in measured:
            shape = {k: v for k, v in sc.items() if k not in ("name", "story", "spaces")}
            rid = of or "scan:" + scans._room_key(sc["name"])
            floors.setdefault(floor_for(sc["story"]), []).append(
                {**shape, "id": rid,
                 # A scan says where a room is; the model made of it by hand is how it looks. A closet or a hall that is
                 # no room in Home Assistant has one under its scan's name.
                 "drawn": "model" if rid in self.models else "scan", "scan": sc["name"],
                 "name": areas[of]["name"] if of else sc["name"], "area": of})
        # the rooms a person drew on the plan because no scan has them: the garage beside the hall
        drawn: dict[str, tuple[str, dict[str, Any]]] = {}
        for sc, _ in measured:
            floor = floor_for(sc["story"])
            for space in sc.get("spaces") or []:
                near_by = {a: row for a, row in areas.items() if floor_of(a) == floor and a not in self.models}
                if of := self._link(space["name"], near_by, layout["links"], linked | set(drawn)):
                    drawn[of] = floor, space
        # everything else, as boxes
        boxes: dict[str, dict[str, tuple[float, float]]] = {}
        unsure: list[str] = []      # modelled rooms whose place on their floor nobody has said
        for a, area in areas.items():
            if a in linked or not (things[a] or saved.get(a) or a in self.models):
                continue
            if a not in saved and a not in self.models and self._only_a_speaker(area, things[a], areas):
                continue
            floor, row = floor_of(a), saved.get(a) or {}
            if a in drawn and "x" not in row and floor == drawn[a][0]:
                floors.setdefault(floor, []).append({"id": a, "name": area["name"], "area": a, "drawn": "sketch",
                                                     "outline": drawn[a][1]["outline"]})
                continue
            if floor == OUTSIDE:
                floors.setdefault(OUTSIDE, []).append({"id": a, "name": area["name"], "area": a, "drawn": "yard"})
                continue
            if model := self.models.get(a):
                x0, z0, x1, z1 = wallmodel.footprint(model.about["floor"], int(row.get("turn", 0)) // 90)
                w, d = x1 - x0, z1 - z0
                at = (row["x"], row["z"]) if "x" in row else (x0 + near[0], z0 + near[1]) \
                    if (near := wallmodel.TOGETHER.get(a)) and not row.get("turn") else None
                if at:
                    floors.setdefault(floor, []).append({"id": a, "name": area["name"], "area": a, "drawn": "model",
                                                         "outline": shapes.box(at[0], at[1], w, d)})
                else:
                    boxes.setdefault(floor, {})[a] = (w, d)
                    unsure.append(a)
                continue
            w, d = shapes.sketch_size(str(area["name"]))
            w, d = row.get("w", w), row.get("d", d)
            if "x" in row:
                floors.setdefault(floor, []).append({"id": a, "name": area["name"], "area": a, "drawn": "sketch",
                                                     "outline": shapes.box(row["x"], row["z"], w, d)})
            else:
                boxes.setdefault(floor, {})[a] = (w, d)
        for floor, sizes in boxes.items():
            rows = floors.setdefault(floor, [])
            for a, (x, z) in shapes.pack(sizes, shapes.bounds([r["outline"] for r in rows])).items():
                rows.append({"id": a, "name": areas[a]["name"], "area": a,
                             "drawn": "model" if a in self.models else "sketch",
                             "outline": shapes.box(x, z, *sizes[a])})
        indoors = {r["area"] for rows in floors.values() for r in rows if r["drawn"] != "yard" and r["area"]}
        out_cams = [c for c in cams if c["room_id"] not in indoors]
        if out_cams or (floors and LOT in self.models):
            floors.setdefault(OUTSIDE, [])
        rough = {floor_for(story) for story in self._waiting}
        out: list[dict[str, Any]] = []
        # Rooms nobody gave a floor are the main floor, unless Home Assistant has one of its own.
        rest = "The house" if len(floors) - (OUTSIDE in floors) == 1 else \
            "Other rooms" if any(level(n) == 1 for n in names.values()) else "Main Floor"
        names = {REST: rest,
                 BASEMENT: "Basement", UPSTAIRS: "Upstairs", OUTSIDE: "Outside", **names}
        for floor, rows in floors.items():
            if floor == OUTSIDE:
                rows = self._yard(rows)
            for r in rows:
                self._fill(r, things, [c for c in cams if c["room_id"] == r.get("area") and c not in out_cams],
                           layout["pins"], next((h["outline"] for h in rows if h["drawn"] == "house"), None))
            if floor == OUTSIDE:
                self._hang(rows, out_cams, layout["cameras"])
            bare = [r["name"] for r in rows if r["drawn"] == "sketch" and r["area"] not in drawn]
            adrift = [r["name"] for r in rows if r["area"] in unsure]
            for r in rows:
                self._raise(r, saved.get(r["area"]) or {})
            out.append({"id": floor, "name": names[floor], "level": level(names[floor]) if floor != OUTSIDE else -9,
                        "rooms": rows, "note": self._note(floor, rows, bare, adrift, floor in rough),
                        "model": self.models[LOT].placed(0, 0) if floor == OUTSIDE and LOT in self.models else None,
                        "bounds": [shapes.r2(v) for v in shapes.bounds([r["outline"] for r in rows]) or (0, 0, 1, 1)]})
        out.sort(key=lambda f: (-f["level"], f["id"] == REST, f["name"]))
        start = next((f["id"] for f in out if any(r["area"] == own for r in f["rooms"])), None) if own else None
        return {"floors": out, "layers": LAYERS, "every_s": EVERY_S, "here": own if start else None,
                "start": start or next((f["id"] for f in out if f["level"] == 1), out[0]["id"] if out else None),
                "not_scanned": sorted(r["name"] for f in out for r in f["rooms"] if r["drawn"] == "sketch"),
                "message": None if out else "No rooms yet. They come from the areas in Home Assistant."}

    @staticmethod
    def _note(floor: str, rows: list[dict[str, Any]], bare: list[str], adrift: list[str],
              waiting: bool = False) -> str | None:
        if floor == OUTSIDE:
            return "Not to scale. Cameras are placed by their names."
        new = "A new scan of this floor shows here once its rooms have names."
        if bare and len(bare) == len(rows):
            return f"{new} Until then room sizes and places are a guess." if waiting else \
                "Not scanned yet. Room sizes and places are a guess."
        said = [new] if waiting else []
        if bare:
            said.append(f"{listing(sorted(bare))} {'is' if len(bare) == 1 else 'are'} not scanned yet, so "
                        f"{'its' if len(bare) == 1 else 'their'} size and place are a guess.")
        if adrift and len(rows) > 1:
            said.append(f"Where {listing(sorted(adrift))} {'sits' if len(adrift) == 1 else 'sit'} on this floor is a "
                        "guess.")
        return " ".join(said) or None

    @staticmethod
    def _only_a_speaker(area: dict[str, Any], things: list[dict[str, Any]], areas: dict[str, Any]) -> bool:
        """"Basement Office Connect" is a speaker's place in Home Assistant's list, not a room beside the office."""
        mine = shapes.words(str(area["name"]))
        rooms = [shapes.words(str(o["name"])) for o in areas.values()]
        return all(d["kind"] in ("speaker", "media") for d in things) \
            and any(0 < len(w) < len(mine) and mine[:len(w)] == w for w in rooms)

    def _whole(self, measured: list[tuple[dict[str, Any], str | None]], saved: dict[str, Any]
               ) -> list[tuple[dict[str, Any], str | None]]:
        """A model that shows two scanned rooms in one stands over both, and they are one room here: the kitchen's has
        the laundry in it, which would be there twice."""
        out = list(measured)
        for part in measured:
            a = wallmodel.PART_OF.get(scans._room_key(part[0]["name"]))
            of = next((m for m in out if m[1] == a and m[0]["story"] == part[0]["story"]), None)
            if part[1] or not a or a not in self.models or of is None or \
                    not shapes.near(part[0]["outline"], of[0]["outline"]):
                continue
            others = [m[0]["outline"] for m in measured
                      if m[0]["story"] == of[0]["story"] and m[1] != a and m is not part]
            both = {**of[0], **{k: [*of[0][k], *part[0].get(k, [])] for k in of[0]
                                if k not in ("name", "story", "spaces", "label") and isinstance(of[0][k], list)}}
            row, model = saved.get(a) or {}, self.models[a]
            turn = int(row["turn"]) // 90 if "turn" in row else wallmodel.likely_turn(model, both)
            if (at := wallmodel.beside(model, both, turn, others)) is None:
                continue
            x0, z0, x1, z1 = at
            both["outline"] = shapes.box(x0, z0, x1 - x0, z1 - z0)
            out[out.index(of)] = both, a
            out.remove(part)
        return out

    def _raise(self, r: dict[str, Any], row: dict[str, Any]) -> None:
        """The room in 3D: its own model, or its walls raised from the drawing."""
        r["model"] = None
        if r["drawn"] in ("yard", "house"):
            return
        x0, z0, _, _ = shapes.bounds([r["outline"]]) or (0, 0, 1, 1)
        if r["drawn"] == "model":
            model = self.models[r["id"]]
            said = row.get("turn", model.about.get("turn"))     # one drawn after its scan knows how it stands
            turn = int(said or 0) // 90
            if r.get("scan"):
                model, turn = self._settle(model, r, turn if said is not None else None)
                x0, z0 = x0 - wallmodel.THICK / 2, z0 - wallmodel.THICK / 2
            fx, fz, _, _ = wallmodel.footprint(model.about["floor"], turn)
            r["model"] = model.placed(x0 - fx, z0 - fz, turn)
            lamps = {e: i for i, la in enumerate(model.about["lamps"]) for e in la["entities"]}
            for p in r["pins"]:
                if p["id"] in lamps:
                    p["lamp"] = lamps[p["id"]]
                spot = model.spot(p["id"])
                if spot and not p["placed"]:
                    x, z = wallmodel.turned((spot[0], spot[2]), turn)
                    p.update(at=[shapes.r2(x + x0 - fx), shapes.r2(z + z0 - fz)], up=shapes.r2(max(0, spot[1])),
                             placed=True)
            return
        try:
            mesh, x, z = wallmodel.raised(r)
        except (ValueError, IndexError, ZeroDivisionError) as exc:
            log.warning("wall map: a room can't be raised: %s", type(exc).__name__)
            return
        self._raised.setdefault(mesh.url, mesh)
        while len(self._raised) > KEPT_MESHES:
            self._raised.pop(next(iter(self._raised)))
        r["model"] = mesh.placed(x, z)

    def _settle(self, model: wallmodel.Model, r: dict[str, Any], turn: int | None) -> tuple[wallmodel.Model, int]:
        """A room's model made to stand where the room was scanned: turned as its furniture stands, and to its size."""
        x0, z0, x1, z1 = shapes.bounds([r["outline"]]) or (0, 0, 1, 1)
        size = x1 - x0 + wallmodel.THICK, z1 - z0 + wallmodel.THICK
        key = json.dumps([model.rev, turn, r["outline"], r.get("furniture")])
        if key not in self._settled:
            way = turn if turn is not None else wallmodel.likely_turn(model, r)
            while len(self._settled) >= KEPT * 4:
                self._settled.pop(next(iter(self._settled)))
            self._settled[key] = wallmodel.fitted(model, size, way), way
        got = self._settled[key]
        self._raised.setdefault(got[0].url, got[0])
        return got

    def mesh(self, name: str) -> wallmodel.Model | None:
        """The mesh a drawing named. An old name is gone: the tablet asks for the drawing again."""
        url = f"/v1/wall/map/model/{name}"
        return self._raised.get(url) or next((m for m in self.models.values() if m.url == url), None)

    def _yard(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The house as one plain box in its yard; more than one outside room share the yard side by side. With a
        model of the lot, the box is where the house stands on it."""
        w, d = shapes.YARD
        x, z = (w - shapes.HOUSE[0]) / 2, (d - shapes.HOUSE[1]) / 2
        house = shapes.box(x, z, *shapes.HOUSE)
        left, top = 0.0, 0.0
        if LOT in self.models:
            x0, z0, x1, z1 = self.models[LOT].about["house"]
            house = shapes.box(x0, z0, x1 - x0, z1 - z0)
            left, top, w, d = x0 - x, z0 - z, x1 - x0 + 2 * x, z1 - z0 + 2 * z
        rows = rows or [{"id": "scan:yard", "name": "Outside", "area": None, "drawn": "yard"}]
        for i, r in enumerate(rows):
            r["outline"] = shapes.box(left + w / len(rows) * i, top, w / len(rows), d)
        return [*rows, {"id": "scan:house", "name": "House", "area": None, "drawn": "house", "outline": house}]

    @staticmethod
    def _fill(r: dict[str, Any], things: dict[str, list[dict[str, Any]]], cams: list[dict[str, Any]],
              pins: dict[str, Any], house: Any = None) -> None:
        """A room's name, its devices and what a press on it opens."""
        area = r["area"]
        hole = None
        x0, z0, x1, z1 = shapes.bounds([r["outline"]]) or (0, 0, 1, 1)
        label = shapes.label_spot(r["outline"])
        if r["drawn"] == "yard":
            hole = house
            label = ((x0 + x1) / 2, z0 + 1.6)
        r["label"] = [shapes.r2(v) for v in label]
        r["open"] = f"room:{area}" if area else None
        # Lights first: they are pressed on the drawing, so a room with many sensors never pushes one off it.
        own = sorted(things.get(area) or [] if area else [], key=lambda d: d["kind"] != "light")
        rows = [*own, *({**c, "kind": "camera"} for c in cams)][:MAX_PINS]
        loose = [d for d in rows if d["id"] not in pins]
        spots = dict(zip([d["id"] for d in loose], shapes.spread(r["outline"], len(loose), label, hole), strict=True))
        r["pins"] = []
        for d in rows:
            said = pins.get(d["id"])
            at = (x0 + said["fx"] * (x1 - x0), z0 + said["fz"] * (z1 - z0)) if said else spots[d["id"]]
            r["pins"].append({"id": d["id"], "kind": d["kind"], "name": WallMap._short(d["name"], r["name"], area),
                              "at": [shapes.r2(at[0]), shapes.r2(at[1])], "placed": bool(said),
                              "open": f"{'camera' if d['kind'] == 'camera' else 'device'}:{d['id']}"
                              if d["kind"] not in ("door", "motion") else None})

    @staticmethod
    def _short(name: str, room: str, once_called: str | None = None) -> str:
        """"Kitchen Under Counter" in the kitchen is the Under Counter. `once_called` is the room's id: its lights often
        keep the name it had before somebody gave it a better one ("Basement Main Room Candy Shelves")."""
        from .devnames import once
        from .wallcameras import short

        name = once(short(name))
        for said in filter(None, (room, (once_called or "").replace("_", " "))):
            while name.lower().startswith(said.lower() + " ") and (rest := name[len(said):].strip(" -:")):
                name = rest
        return name

    @staticmethod
    def _hang(rows: list[dict[str, Any]], cams: list[dict[str, Any]], saved: dict[str, Any]) -> None:
        """The outside cameras: where somebody put them, else around the house by their names."""
        house = next(r for r in rows if r["drawn"] == "house")
        sides: dict[tuple[float, float], list[dict[str, Any]]] = {}
        for c in cams:
            if c["id"] not in saved:
                sides.setdefault(shapes.around(c["name"], house["outline"]), []).append(c)
        at: dict[str, tuple[float, float]] = {k: (v["x"], v["z"]) for k, v in saved.items()}
        x0, z0, x1, z1 = shapes.bounds([house["outline"]]) or (0, 0, 1, 1)
        for (x, z), group in sides.items():
            across = x0 < x < x1        # in front of or behind the house: side by side, else one below the other
            # Spread along the whole side, so each can be told apart and pressed.
            apart = min(8.0, (x1 - x0 if across else z1 - z0) / len(group))
            for i, c in enumerate(group):
                off = (i - (len(group) - 1) / 2) * apart
                at[c["id"]] = (x + off, z) if across else (x, z + off)
        house["pins"] = [{"id": c["id"], "kind": "camera", "name": WallMap._short(c["name"], house["name"]),
                          "at": [shapes.r2(v) for v in at[c["id"]]], "placed": c["id"] in saved,
                          "open": f"camera:{c['id']}"} for c in cams]

    # ------------------------------------------------------------ what is going on

    def _tap(self, s: Subject, d: dict[str, Any]) -> dict[str, Any] | None:
        """What a press does, for the few things that are safe to switch from a drawing. The garage is not one of
        them, and a lock only opens on a second press. Everything else opens its page."""
        if not d["available"]:
            return None
        on, button = bool(d["state"].get("on")), self.hub.wall_tiles.cards._button
        got: dict[str, Any] | None = None
        if d["kind"] in ("light", "fan"):
            got = button(s, "Turn off" if on else "Turn on", f"{d['kind']}.set", d["id"], {"on": not on})
        elif d["kind"] == "lock":
            shut = bool(d["state"].get("locked"))
            got = button(s, "Unlock" if shut else "Lock", "lock.set", d["id"], {"locked": not shut})
            if got and shut:
                got = {**got, "confirm": f"Tap again to unlock {d['name']}"}
        return got

    @staticmethod
    def _line(d: dict[str, Any], now: float) -> tuple[str, bool, str | None]:
        """(words, lit, tone) of one device."""
        st, kind = d["state"], d["kind"]
        if not d["available"]:
            return "Not answering", False, None
        if kind == "light":
            level_ = st.get("brightness")
            return (f"{level_}%" if level_ is not None else "On") if st.get("on") else "Off", bool(st.get("on")), None
        if kind == "lock":
            return ("Locked", False, None) if st.get("locked") else ("Unlocked", True, "warn")
        if kind in ("garage", "door"):
            up = bool(st.get("open") if kind == "garage" else st.get("on"))
            return ("Open", True, "warn") if up else ("Closed", False, None)
        if kind == "climate":
            t, does = st.get("current_temp"), st.get("hvac_action")
            return f"{round(t)}°" if t is not None else "No reading", does in ("heating", "cooling"), \
                {"heating": "heat", "cooling": "cool"}.get(str(does))
        if kind in ("media", "speaker"):
            return (str(st.get("source") or "Playing"), True, None) if st.get("playing") else \
                ("On" if st.get("on") else "Off", False, None)
        if kind == "motion":
            if st.get("on"):
                return "Moving now", True, None
            since = WallMap._seconds(d.get("since"), now)
            return f"Moved {_ago(since)}" if since is not None and since < MOVED_S else "Nobody lately", False, None
        return "On" if st.get("on") else "Off", bool(st.get("on")), None

    @staticmethod
    def _seconds(since: Any, now: float) -> float | None:
        from .wallcameras import _ts

        at = _ts(since)
        return None if at is None else max(0.0, now - at)

    def now(self, s: Subject) -> dict[str, Any]:
        now, areas = time.time(), self._areas(s)
        temps: dict[str, list[float]] = {}
        for _, v, area, _eid in self.hub.wall_tiles.cards._sensors("temperature"):
            if area in areas and 40 <= v <= 100:
                temps.setdefault(str(area), []).append(v)
        rooms, pins = {}, {}
        for a, things in self._things(s, areas).items():
            if not things and a not in temps:
                continue
            lines = {}
            for d in things:
                line, lit, tone = lines[d["id"]] = self._line(d, now)
                row: dict[str, Any] = {"line": line, "on": lit, "tone": tone, "available": d["available"]}
                if d["kind"] == "light" and lit:
                    row.update(level=d["state"].get("brightness", 100), color=d["state"].get("color"))
                if tap := self._tap(s, d):
                    row["tap"] = tap
                    if d["kind"] == "light":
                        row.update(self._each(d["id"]))
                pins[d["id"]] = row
            lights = [d for d in things if d["kind"] == "light" and d["available"]]
            lit_ = [d for d in lights if d["state"].get("on")]
            shades = [d["state"]["color"] for d in lit_ if d["state"].get("color")]
            stat = next((d["state"]["current_temp"] for d in things if d["kind"] == "climate"
                         and d["available"] and d["state"].get("current_temp") is not None), None)
            temp = stat if stat is not None else median(temps[a]) if a in temps else None
            moves = [d for d in things if d["kind"] == "motion" and d["available"]]
            moving = any(d["state"]["on"] for d in moves)
            ago = min((x for d in moves if (x := self._seconds(d.get("since"), now)) is not None), default=MOVED_S)
            open_ = [self._short(d["name"], str(areas[a]["name"])) for d in things
                     if d["kind"] in ("door", "garage", "lock") and lines[d["id"]][2] == "warn"]
            said = [f"{self._short(d['name'], str(areas[a]['name']))} {'unlocked' if d['kind'] == 'lock' else 'open'}"
                    for d in things if d["kind"] in ("door", "garage", "lock") and lines[d["id"]][2] == "warn"]
            line, _, tone = room_line([d for d in things if d["kind"] not in ("door", "motion")])
            rooms[a] = {"line": line, "tone": "warn" if open_ else tone, "lights": len(lights), "lights_on": len(lit_),
                        # how brightly the room glows: its lights' average, never so dim that one lamp is missed
                        "glow": round(max(0.25, sum(d["state"].get("brightness", 100) for d in lit_)
                                          / 100 / len(lights)), 2) if lit_ else 0,
                        # what a finger that drags the room up or down starts from and sends: its lit lamps, as one
                        "level": round(sum(d["state"].get("brightness", 100) for d in lit_) / len(lit_)) if lit_ else 0,
                        **self._dim(s, a, lights),
                        "color": shades[0] if shades and len(shades) * 2 >= len(lit_) else None,
                        "temp": f"{round(temp)}°" if temp is not None else None,
                        "moving": moving, "moved": "Moving now" if moving else
                        f"Moved {_ago(ago)}" if ago < MOVED_S else None,
                        "open": open_,
                        "open_line": said[0] if len(said) == 1 else f"{len(said)} not shut" if said else None,
                        "playing": next((lines[d["id"]][0] for d in things if d["kind"] in
                                                        ("media", "speaker") and lines[d["id"]][1]), None)}
        cards = self.hub.wall_cameras
        for c in self._cameras(s):
            seen, active, _ = cards._activity(c["id"], now)
            online = c["online"] is not False
            pins[c["id"]] = {"line": seen or ("Nothing lately" if online else "No picture"), "on": active,
                             "tone": "warn" if active else None, "available": online,
                             "frame_url": f"/v1/wall/cameras/{c['id']}/frame.jpg"}
        return {"rooms": rooms, "pins": pins, "line": self._house(rooms, areas), "lamps": self._lamps(s, rooms),
                "sun": self._sun()}

    def _dim(self, s: Subject, area: str, lights: list[dict[str, Any]]) -> dict[str, Any]:
        """How to set all lamps of the room at once, for who may: `dim` where one of them can, else `switch`. The tablet
        adds only how bright, or whether at all."""
        if not lights:
            return {}
        dims = any(can_dim(self.hub.home.states[d["id"]]) for d in lights)
        name, param, sure = ("dim", "brightness", 50) if dims else ("switch", "on", True)
        if self.hub.wall_tiles.cards._button(s, "Lights", "room.lights", area, {param: sure}) is None:
            return {}
        return {name: {"action": "room.lights", "target": area, "param": param}}

    def _each(self, eid: str) -> dict[str, Any]:
        """How to set one light from the drawing, for who may press it: `switch` on or off, and `dim` where it can."""
        ways = {"switch": "on", **({"dim": "brightness"} if can_dim(self.hub.home.states[eid]) else {})}
        return {k: {"action": "light.set", "target": eid, "param": v} for k, v in ways.items()}

    def _lamps(self, s: Subject, rooms: dict[str, Any]) -> dict[str, list[list[Any]]]:
        """How bright each lamp of each 3D room is, 0 to 1, and its colour where it isn't the model's own. A raised room
        has one lamp, the room's glow. The lot's windows show how much of the house is lit."""
        out: dict[str, list[list[Any]]] = {}
        for a, r in rooms.items():
            if model := self.models.get(a):
                out[a] = [self._lamp(s, la["entities"]) for la in model.about["lamps"]]
            else:
                out[a] = [[r["glow"], r["color"]]]
        for key, model in self.models.items():
            if key.startswith("scan:"):
                out[key] = [self._lamp(s, la["entities"]) for la in model.about["lamps"]]
        if LOT in self.models:
            on, all_ = (sum(r[k] for r in rooms.values()) for k in ("lights_on", "lights"))
            whole = round(min(1.0, 0.4 + 1.2 * on / all_), 2) if on else 0
            out[LOT] = [[self._behind(la["words"], rooms) if la.get("words") else whole, None]
                        for la in self.models[LOT].about["lamps"]]
        return out

    def _behind(self, words: list[str], rooms: dict[str, Any]) -> float:
        """How brightly a window of the house shines: as the brightest of the rooms its words name. "upstairs" is every
        room on a floor above the main one."""
        areas = self.hub.home.areas
        high = {f["id"] for f in self.hub.home.floors if level(str(f["name"])) > 1} if "upstairs" in words else set()
        return max((float(r["glow"]) for a, r in rooms.items()
                    if a in areas and (areas[a].get("floor_id") in high
                                       or set(words) & set(shapes.words(str(areas[a]["name"]))))), default=0.0)

    def keep_model(self, key: str, doc: Any) -> None:
        """A better model of a room or the lot, sent to this hub alone: the real house's shape is not in the
        repository. A room that only a scan knows goes by what the drawing calls it, `scan:hallway`."""
        if key != LOT and key not in self.hub.home.areas and \
                key not in {"scan:" + scans._room_key(r["name"]) for r in self._scanned()}:
            raise MapError(400, "bad_model", f"The hub has no room called {key}")
        try:
            self.models[key] = wallmodel.keep(wallmodel.own_folder(self.hub), key, doc)
        except (KeyError, TypeError, ValueError) as exc:
            raise MapError(400, "bad_model", f"That is not a model this hub can use ({exc})") from exc
        self._drawn.clear()
        self.hub.bus.publish({"type": "wall_page", "data": {"ref": "map:"}})

    def _lamp(self, s: Subject, entities: list[str]) -> list[Any]:
        levels, shade = [], None
        for eid in entities:
            st = self.hub.home.states.get(eid)
            if st is None or not self.hub.home.listed(eid, s) or st.get("state") in ("unavailable", "unknown"):
                continue
            domain, state = eid.split(".", 1)[0], str(st.get("state")).lower()
            if domain == "light":
                d = self.hub.home.device(eid, s)
                on = d["state"] if d else {}
                levels.append(on.get("brightness", 100) / 100 if on.get("on") else 0.0)
                shade = shade or (on.get("color") if on.get("on") else None)
            elif domain == "media_player":
                levels.append(1.0 if state in ("on", "playing", "paused") else 0.0)
            else:       # a hood's Off, Dim, High; a switch
                levels.append({"off": 0.0, "dim": 0.4, "low": 0.4}.get(state, 1.0))
        return [round(sum(levels) / len(levels), 2) if levels else 0, shade]

    def _sun(self) -> dict[str, int] | None:
        """Where the sun is, in whole degrees, so the light over the lot is the light outside."""
        at = (self.hub.home.states.get("sun.sun") or {}).get("attributes") or {}
        try:
            return {"up": round(float(at["elevation"])), "from": round(float(at["azimuth"])) % 360}
        except (KeyError, TypeError, ValueError):
            return None

    @staticmethod
    def _house(rooms: dict[str, Any], areas: dict[str, Any]) -> str:
        """One line for the whole house, what matters first."""
        on = sum(r["lights_on"] for r in rooms.values())
        open_ = [f"{n} ({areas[a]['name']})" if n in ("Door", "Window") else n
                 for a, r in rooms.items() for n in r["open"]]
        moving = [str(areas[a]["name"]) for a, r in rooms.items() if r["moving"]]
        facts = [f"{listing(open_, 2)} open" if open_ else "",
                 f"{on} light{'s' if on != 1 else ''} on" if on else "All lights off",
                 f"Movement in {listing(moving, 2)}" if moving else ""]
        return ". ".join(f for f in facts if f)
