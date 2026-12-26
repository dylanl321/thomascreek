"""One Room Scanner package -> separated, tidy rooms, a house plan and a floor-plan drawing.

The hub calls convert() for every upload (scanner/docs/upload-contract.md, "Converter entry point");
scanner/tools/scan2room.py uses the same steps on the Mac. Pure standard library, no network, and the
same package always gives the same files.
"""
from __future__ import annotations

import json
import math
import os
import re
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import geometry as g
from .geometry import Pt
from .house import assemble
from .scan import Element, ScanPackage, load_package
from .separate import Piece, norm_name, resolve_door, separate_package, story_clusters, story_numbers, unique_names
from .svg import house_svg_all
from .tidy import TidyOptions, slugify, tidy_room

DOOR_KINDS = ("door", "opening")


# ---------------------------------------------------------------- voice names (fallback)

_THIS_IS = re.compile(r"^\s*(?:this is|this's|here is|here's|we're in|we are in|now in)\s+(?:the |a |an |our |my )?"
                      r"(?P<name>[a-z][a-z0-9 '\-]{1,40}?)[\s.!]*$", re.IGNORECASE)
_NOT_A_ROOM = re.compile(r"\b(door|doors|window|windows|opening|stairs|staircase|glass|wall|closet door)\b",
                         re.IGNORECASE)


def voice_names(notes: Iterable[Dict]) -> List[Dict]:
    """Room names from voice notes when the hub sent none: "this is the entryway" where it was said.
    Notes about doors, windows or stairs ("this is two glass doors") are not names."""
    out = []
    for n in notes:
        m = _THIS_IS.match(str(n.get("text") or ""))
        pos = n.get("position")
        if not m or not isinstance(pos, (list, tuple)) or len(pos) < 3:
            continue
        name = m.group("name").strip()
        if _NOT_A_ROOM.search(name):
            continue
        out.append({"room_index": int(n.get("roomIndex") or 0), "position": list(pos[:3]),
                    "name": name[:1].upper() + name[1:]})
    return out


# ---------------------------------------------------------------- stairs

def _stairs_ends(o: Element) -> Tuple[Pt, Pt]:
    w, _, d = o.dims
    axis = o.xaxis if w >= d else o.zaxis
    run = max(w, d)
    ux, uz = axis[0], axis[2]
    length = math.hypot(ux, uz) or 1.0
    ux, uz = ux / length, uz / length
    c = o.xz
    return ((c[0] - ux * run / 2, c[1] - uz * run / 2), (c[0] + ux * run / 2, c[1] + uz * run / 2))


def _stairs_hints(pkg: ScanPackage, pieces: List[Piece], level_ys: Sequence[float]) -> None:
    """Which end of each flight is up: a stair marker at one end (bottom or top), else the end that
    lands on the floor above. Without either the plan says up_known: false."""
    floors_by_level: Dict[int, List[List[Pt]]] = {}
    for p in pieces:
        outline = p.room.floor_polygon()
        if len(outline) >= 3:
            floors_by_level.setdefault(_level_index(p.floor_y, level_ys), []).append(outline)
    for p in pieces:
        for o in p.room.objects:
            if o.category != "stairs":
                continue
            lo, hi = _stairs_ends(o)
            sign, known = 1, False
            for m in sorted(pkg.stair_markers, key=lambda m: min(g.dist(lo, (m.position[0], m.position[2])),
                                                                 g.dist(hi, (m.position[0], m.position[2])))):
                at = (m.position[0], m.position[2])
                d_lo, d_hi = g.dist(lo, at), g.dist(hi, at)
                if min(d_lo, d_hi) > 1.5:
                    break
                near_hi = d_hi < d_lo
                sign = (1 if near_hi else -1) if m.end == "top" else (-1 if near_hi else 1)
                known = True
                break
            if not known:
                here = _level_index(p.floor_y, level_ys)
                above = floors_by_level.get(here + 1) or []
                if above:
                    in_lo = any(g.point_in_polygon(lo, f) for f in above)
                    in_hi = any(g.point_in_polygon(hi, f) for f in above)
                    if in_lo != in_hi:
                        sign, known = (1 if in_hi else -1), True
            o.hints["up_sign"] = sign
            o.hints["up_known"] = known
            o.hints["top_y"] = o.top
            o.hints["bottom_y"] = o.bottom


def _level_index(y: float, level_ys: Sequence[float]) -> int:
    if not level_ys:
        return 0
    return min(range(len(level_ys)), key=lambda k: abs(level_ys[k] - y))


def _link_stairs(plan: Dict, piece: Piece, level_ys: Sequence[float], numbers: Sequence[int], story: int) -> None:
    """Each flight links the story it stands on with the story above (or below, when it goes down)."""
    by_id = {o.id: o for o in piece.room.objects if o.category == "stairs"}
    here = _level_index(piece.floor_y, level_ys)
    for rec in plan["objects"] + plan["outside"]:
        o = by_id.get(rec.get("source_id") or "")
        if o is None:
            continue
        top, bottom = o.hints.get("top_y", o.top), o.hints.get("bottom_y", o.bottom)
        goes_down = bottom < piece.floor_y - 0.6
        target = None
        for k, y in enumerate(level_ys):
            if k == here:
                continue
            if (not goes_down and abs(y - top) < 0.8) or (goes_down and abs(y - bottom) < 0.8):
                target = k
        rec["story"] = story
        if target is not None:
            rec["to_story"] = numbers[target]
            rec["to_scanned"] = True
        else:
            rec["to_story"] = story - 1 if goes_down else story + 1
            rec["to_scanned"] = False


# ---------------------------------------------------------------- doors

def _door_center_session(plan: Dict, o: Dict) -> Optional[Pt]:
    wall = next((w for w in plan["walls"] + plan.get("partitions", []) if w["id"] == o["wall"]), None)
    if wall is None:
        return None
    a, b = wall["a"], wall["b"]
    length = g.dist(tuple(a), tuple(b)) or 1.0
    t = (o["offset"] + o["width"] / 2) / length
    x, z = a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])
    sx, _, sz = g.mat_apply(g.mat_from_list(plan["to_session"]), (x, 0.0, z))
    return (sx, sz)


def _mark_shared_doors(plans: List[Dict]) -> None:
    """A RoomPlan door that two rooms split from one capture both hold leads from each into the other."""
    seen: Dict[Tuple[str, str], List[Tuple[Dict, Dict]]] = {}
    for p in plans:
        for o in p["openings"]:
            if o["kind"] in DOOR_KINDS and o.get("source_id"):
                seen.setdefault((p["source"]["package"], o["source_id"]), []).append((p, o))
    for holders in seen.values():
        if len(holders) != 2:
            continue
        (pa, oa), (pb, ob) = holders
        if pa["name"] == pb["name"]:
            continue
        oa.update(leads_to=pb["name"], leads_to_room=True, leads_to_source="scan", shared_with=pb["name"])
        ob.update(leads_to=pa["name"], leads_to_room=True, leads_to_source="scan", shared_with=pa["name"])


def apply_door_links(pkg: ScanPackage, plans: List[Dict], links: Iterable[Dict]) -> List[str]:
    """Put each door link on its door: a link naming another scanned room joins the two (house.py reads
    `leads_to_room`), anything else ("Basement stairs", "Garage", "Outside") stays a label."""
    notes: List[str] = []
    mine = [p for p in plans if p["source"]["package"] == pkg.id]
    by_norm = {norm_name(p["name"]): p for p in plans}
    for lk in links:
        cap = int(lk.get("room_index") or 0)
        pos = lk.get("position")
        at = (float(pos[0]), float(pos[2])) if isinstance(pos, (list, tuple)) and len(pos) >= 3 else None
        door = resolve_door(pkg, cap, lk.get("door_id"), at)
        holders = []
        if door is not None:
            holders = [(p, o) for p in mine if p["source"]["room_index"] == cap
                       for o in p["openings"] if o.get("source_id") == door.id]
        if not holders and at is not None:
            near = []
            for p in mine:
                if p["source"]["room_index"] != cap:
                    continue
                for o in p["openings"]:
                    c = _door_center_session(p, o) if o["kind"] in DOOR_KINDS else None
                    if c is not None and g.dist(c, at) <= 1.5:
                        near.append((g.dist(c, at), p["name"], o["id"], p, o))
            if near:
                near.sort(key=lambda t: t[:3])
                holders = [(near[0][3], near[0][4])]
        if not holders:
            notes.append(f"door link to {lk.get('leads_to') or 'somewhere'}: no door found in room {cap}")
            continue
        target: Optional[Dict] = None
        lri = lk.get("leads_to_room_index")
        if lri is not None:
            cands = [p for p in plans if p["source"]["package"] == pkg.id and p["source"]["room_index"] == lri]
            names = {h[0]["name"] for h in holders}
            target = next((p for p in cands if p["name"] in names), None) or (cands[0] if len(cands) == 1 else None)
            if target is None and cands and door is not None:
                target = min(cands, key=lambda p: g.distance_to_polygon(
                    door.xz, [_session_pt(p, q) for q in p["outline"]]))
        elif lk.get("leads_to"):
            target = by_norm.get(norm_name(str(lk["leads_to"])))
        label = str(lk.get("leads_to") or "").strip() or ("Outside" if lk.get("outside") else "")
        source = str(lk.get("source") or "user")
        for p, o in holders:
            if target is not None and target["name"] == p["name"]:
                continue                       # the target's own copy of a shared door
            if target is not None:
                o.update(leads_to=target["name"], leads_to_room=True, leads_to_source=source)
            elif label:
                o.update(leads_to=label[:1].upper() + label[1:], leads_to_room=False, leads_to_source=source)
            if lk.get("outside"):
                o["outside"] = True
        if target is not None:
            # the far side of a shared door points back
            for p, o in holders:
                if p["name"] == target["name"]:
                    other = next((h[0]["name"] for h in holders if h[0]["name"] != target["name"]), None)
                    if other:
                        o.update(leads_to=other, leads_to_room=True, leads_to_source=source)
    return notes


def _session_pt(plan: Dict, p: Sequence[float]) -> Pt:
    sx, _, sz = g.mat_apply(g.mat_from_list(plan["to_session"]), (p[0], 0.0, p[1]))
    return (sx, sz)


# ---------------------------------------------------------------- building the plans

def build_plans(pkg: ScanPackage, *, door_links: Optional[List[Dict]] = None, names: Optional[List[Dict]] = None,
                split_rooms: bool = True, opts: Optional[TidyOptions] = None,
                rooms: Optional[Sequence[int]] = None,
                areas: Optional[List[Dict]] = None) -> Tuple[List[Dict], List[str]]:
    """Separate, tidy, sort into stories and link doors. Returns the plans and notes for the package."""
    opts = opts or TidyOptions()
    links = list(pkg.door_links if door_links is None else door_links)
    if names is None:
        names = voice_names(pkg.voice_notes)
    pieces = separate_package(pkg, names, split=split_rooms, door_links=links, areas=areas)
    if rooms:
        pieces = [p for p in pieces if p.capture in rooms]
    level_ys = story_clusters([p.floor_y for p in pieces])
    level_area = [0.0] * len(level_ys)
    for p in pieces:
        level_area[_level_index(p.floor_y, level_ys)] += p.area_m2
    numbers = story_numbers(level_ys, level_area)
    stories: List[Optional[int]] = [None] * len(pieces)
    if len(level_ys) > 1:
        stories = [numbers[_level_index(p.floor_y, level_ys)] for p in pieces]
    else:
        phone = _numbers_from_phone(pieces)
        if phone:
            stories = list(phone)
    start = _start_floor(pkg)
    if start is not None and pieces:
        shift = start - (stories[0] or 0)  # the first piece is where the scan started
        stories = [(s or 0) + shift for s in stories]
        numbers = [n + shift for n in numbers]
    _stairs_hints(pkg, pieces, level_ys)
    plans: List[Dict] = []
    notes: List[str] = []
    for p, story in zip(pieces, stories, strict=True):
        made = tidy_room(pkg, p.room, opts)
        for plan in made:
            plan["named_by"] = p.named_by if plan["name"] == p.room.name else "area"
            plan["notes"] = plan["notes"] + p.notes
            if story is not None:
                plan["story"] = story
            _link_stairs(plan, p, level_ys, numbers, story or 0)
        plans += made
    for plan, n in zip(plans, unique_names([pl["name"] for pl in plans]), strict=True):
        plan["name"] = n
    slugs = unique_names([slugify(pl["name"]) for pl in plans])
    for plan, s in zip(plans, slugs, strict=True):
        plan["slug"] = slugify(s)
    _mark_shared_doors(plans)
    notes += apply_door_links(pkg, plans, links)
    return plans, notes


def _start_floor(pkg: ScanPackage) -> Optional[int]:
    """The floor the person said they started on (manifest `startFloor`): -1 basement, 0 main floor, 1 upstairs."""
    v = pkg.manifest.get("startFloor")
    return v if isinstance(v, int) and not isinstance(v, bool) and -3 <= v <= 5 else None


def _numbers_from_phone(pieces: List[Piece]) -> Optional[List[int]]:
    """Story per piece from the phone's pass levels (rooms[].level), when floor heights say nothing."""
    levels = [p.room.level for p in pieces]
    if any(v is None for v in levels) or len(set(levels)) < 2:
        return None
    area: Dict[int, float] = {}
    for p in pieces:
        area[int(p.room.level or 0)] = area.get(int(p.room.level or 0), 0.0) + p.area_m2
    main = max(sorted(area), key=lambda k: area[k])
    return [int(v or 0) - main for v in levels]


def write_room(pkg: ScanPackage, plan: Dict, folder: str, photos: bool = True) -> None:
    """plan.json, the best reference photo of each wall (photos/) and each object's crop (objects/)."""
    os.makedirs(folder, exist_ok=True)
    if photos:
        wanted = sorted({f for w in plan["walls"] for f in w.get("photos", [])})
        if wanted:
            os.makedirs(os.path.join(folder, "photos"), exist_ok=True)
        for f in wanted:
            data = pkg.read_bytes(f)
            if data:
                with open(os.path.join(folder, "photos", os.path.basename(f)), "wb") as fh:
                    fh.write(data)
        plan["reference_photos"] = [f"photos/{os.path.basename(f)}" for f in wanted]
    for o in plan["objects"] + plan["outside"]:
        src = o.pop("photo_source", None)
        if not o.get("photo") or not src:
            continue
        data = pkg.read_bytes(src)
        if not data:
            o.pop("photo", None)
            continue
        dest = os.path.join(folder, o["photo"])
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as fh:
            fh.write(data)
    with open(os.path.join(folder, "plan.json"), "w") as fh:
        json.dump(plan, fh, indent=2)
        fh.write("\n")


def _summary_room(plan: Dict, house_room: Optional[Dict]) -> Dict:
    doors = []
    for o in plan["openings"]:
        if o["kind"] not in DOOR_KINDS:
            continue
        doors.append({"id": o.get("source_id") or o["id"], "room_index": plan["source"]["room_index"],
                      "kind": o["kind"], "leads_to": o.get("leads_to"), "source": o.get("leads_to_source")})
    return {"name": plan["name"], "slug": plan["slug"],
            "story": house_room["story"] if house_room else int(plan.get("story", 0)),
            "area_m2": round(g.area([tuple(p) for p in plan["outline"]]), 2),
            "stairs": sum(1 for o in plan["objects"] if o.get("category") == "stairs"),
            "doors": doors}


def convert(package_path: str, out_dir: str, *, door_links: Optional[List[Dict]] = None,
            names: Optional[List[Dict]] = None, areas: Optional[List[Dict]] = None) -> Dict:
    """Convert one package: <out_dir>/<slug>/plan.json per room, house.json and plan.svg.

    door_links: [{room_index, door_id, leads_to, leads_to_room_index, outside, position, source}], merged by
    the hub (None: the package's own doorlinks.json). names: [{room_index, position, name}] from voice
    (None: read "this is the ..." from the package's voicenotes.json). areas: [{room_index, name, outline}], rooms drawn
    by hand (see separate.py); a capture with any is cut there and nowhere else.
    """
    pkg = load_package(package_path)
    plans, notes = build_plans(pkg, door_links=door_links, names=names, areas=areas)
    if not plans:
        raise ValueError("the package has no rooms to convert")
    os.makedirs(out_dir, exist_ok=True)
    for plan in plans:
        write_room(pkg, plan, os.path.join(out_dir, plan["slug"]))
    house = assemble(plans)
    house["notes"] = house["notes"] + notes
    with open(os.path.join(out_dir, "house.json"), "w") as fh:
        json.dump(house, fh, indent=2)
        fh.write("\n")
    by_name = {p["name"]: p for p in plans}
    with open(os.path.join(out_dir, "plan.svg"), "w") as fh:
        fh.write(house_svg_all(house, by_name))
    rooms_by_name = {r["name"]: r for r in house["rooms"]}
    return {"rooms": [_summary_room(p, rooms_by_name.get(p["name"])) for p in plans], "svg": "plan.svg",
            "notes": house["notes"]}
