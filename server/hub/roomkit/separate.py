"""Split one walk through several rooms into separate rooms, and sort rooms into stories.

A capture (one RoomPlan CapturedRoom) can hold several rooms: a walkthrough scan, or "Next room" that
kept going through a doorway. The floor is cut into rooms where there is a real wall: a RoomPlan wall
with floor on both sides of it. Doors and openings narrower than 1.3 m stay part of their wall (a
doorway separates rooms); a wider opening is a gap in the wall (an open plan stays one room, and its
areas come from markers or sections as before). Furniture gaps never cut.

How: the floor polygons are drawn on a 5 cm grid turned to the capture's wall direction, every
interior wall is drawn across it as a band one wall thick (15 cm), and what stays connected is one
room. Each room keeps the capture's frame (same angle, same origin), so rooms split from one capture
sit exactly where they were scanned and a doorway between them is the same RoomPlan door in both.

Areas drawn by hand (`areas`: [{room_index, name, outline: [[x, z], ...]}], in the capture's own metres)
replace all of that for their capture: each area is one room, cut where it was drawn and at the scanned
walls inside it, and floor outside every area is left out. This is how an open plan, or a curtain or a
doorless opening RoomPlan saw no wall in, becomes the rooms a person knows.

Stories: floors more than 1.8 m apart in height are different stories. Story 0 is the one with the
most floor; the others count up or down from it by height.
"""
from __future__ import annotations

import math
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import geometry as g
from .geometry import Pt
from .scan import AreaMarker, Element, ScanPackage, ScannedRoom, floor_outline, room_name_for_section

CELL = 0.05             # grid cell, metres
WALL_BAND = 0.075       # half of one wall thickness (house.WALL = 0.15)
WALL_REACH = 0.35       # wall ends are carried this far to close scanning slop at corners
WIDE_OPENING = 1.3      # openings at least this wide do not separate rooms
STORY_GAP = 1.8         # floors further apart than this in height are different stories
MIN_ROOM_M2 = {"walkthrough": 1.0, "rooms": 1.5}


@dataclass
class Piece:
    """One separated room before tidying, with what the pipeline needs to know about it."""
    room: ScannedRoom
    capture: int                   # RoomPlan capture index (manifest rooms[].index)
    floor_y: float
    area_m2: float
    named_by: str                  # hand, marker, voice, section, capture or number
    notes: List[str] = field(default_factory=list)


# ---------------------------------------------------------------- names

def norm_name(name: str) -> str:
    """Case- and space-insensitive key: "the Kitchen" == "kitchen" == "Kit chen"."""
    s = name.strip().lower()
    for lead in ("the ", "a ", "an ", "our ", "my "):
        if s.startswith(lead):
            s = s[len(lead):]
            break
    return "".join(ch for ch in s if ch.isalnum())


def unique_names(names: Sequence[str]) -> List[str]:
    """Keep the first of each name, number the rest: Bedroom, Bedroom 2, Bedroom 3."""
    seen = {norm_name(n) for n in names}
    used: set = set()
    out = []
    for n in names:
        key = norm_name(n)
        if key not in used:
            used.add(key)
            out.append(n)
            continue
        k = 2
        while norm_name(f"{n} {k}") in used or norm_name(f"{n} {k}") in seen:
            k += 1
        used.add(norm_name(f"{n} {k}"))
        out.append(f"{n} {k}")
    return out


def name_markers(names: Optional[Iterable[Dict]]) -> List[AreaMarker]:
    """convert()'s `names` ([{room_index, position, name}], from voice) as area markers."""
    out = []
    for n in names or []:
        pos = n.get("position") if isinstance(n, dict) else None
        label = str(n.get("name") or "").strip() if isinstance(n, dict) else ""
        if not label or not isinstance(pos, (list, tuple)) or len(pos) < 3:
            continue
        try:
            p3 = (float(pos[0]), float(pos[1]), float(pos[2]))
            idx = int(n.get("room_index") or 0)
        except (TypeError, ValueError):
            continue
        out.append(AreaMarker(name=label, position=p3, room_index=idx, source="voice"))
    return out


# ---------------------------------------------------------------- grid

class Grid:
    def __init__(self, box: Tuple[float, float, float, float], cell: float = CELL):
        self.cell = cell
        self.x0 = box[0] - 2 * cell
        self.z0 = box[1] - 2 * cell
        self.nx = int(math.ceil((box[2] - self.x0) / cell)) + 3
        self.nz = int(math.ceil((box[3] - self.z0) / cell)) + 3

    def centre(self, i: int, j: int) -> Pt:
        return (self.x0 + (i + 0.5) * self.cell, self.z0 + (j + 0.5) * self.cell)

    def cell_of(self, p: Pt) -> Tuple[int, int]:
        return (int((p[0] - self.x0) / self.cell), int((p[1] - self.z0) / self.cell))

    def fill_polygon(self, mask: bytearray, poly: Sequence[Pt]) -> None:
        """Scanline fill: cells whose centre is inside the polygon."""
        n = len(poly)
        for j in range(self.nz):
            z = self.z0 + (j + 0.5) * self.cell
            xs = []
            for k in range(n):
                (ax, az), (bx, bz) = poly[k], poly[(k + 1) % n]
                if (az > z) != (bz > z):
                    xs.append(ax + (z - az) * (bx - ax) / (bz - az))
            xs.sort()
            for a, b in zip(xs[0::2], xs[1::2], strict=False):
                i0 = max(0, int(math.ceil((a - self.x0) / self.cell - 0.5)))
                i1 = min(self.nx - 1, int(math.floor((b - self.x0) / self.cell - 0.5)))
                for i in range(i0, i1 + 1):
                    mask[j * self.nx + i] = 1

    def get(self, mask: bytearray, p: Pt) -> bool:
        i, j = self.cell_of(p)
        return 0 <= i < self.nx and 0 <= j < self.nz and bool(mask[j * self.nx + i])


def _components(grid: Grid, free: bytearray) -> List[List[int]]:
    seen = bytearray(len(free))
    comps: List[List[int]] = []
    nx = grid.nx
    for start in range(len(free)):
        if not free[start] or seen[start]:
            continue
        comp = []
        q = deque([start])
        seen[start] = 1
        while q:
            c = q.popleft()
            comp.append(c)
            i, j = c % nx, c // nx
            for ni, nj in ((i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)):
                if 0 <= ni < nx and 0 <= nj < grid.nz:
                    k = nj * nx + ni
                    if free[k] and not seen[k]:
                        seen[k] = 1
                        q.append(k)
        comps.append(comp)
    return comps


def _outer_loop(grid: Grid, cells: List[int]) -> List[Pt]:
    """Outer boundary of a set of cells as a CCW polygon in grid-plan coordinates."""
    inside = set(cells)
    nx = grid.nx
    edges: Dict[Tuple[int, int], List[Tuple[int, int]]] = {}

    def add(a: Tuple[int, int], b: Tuple[int, int]) -> None:
        edges.setdefault(a, []).append(b)

    for c in sorted(inside):
        i, j = c % nx, c // nx
        if (j - 1) * nx + i not in inside or j == 0:
            add((i, j), (i + 1, j))
        if i + 1 >= nx or j * nx + i + 1 not in inside:
            add((i + 1, j), (i + 1, j + 1))
        if (j + 1) * nx + i not in inside:
            add((i + 1, j + 1), (i, j + 1))
        if i == 0 or j * nx + i - 1 not in inside:
            add((i, j + 1), (i, j))
    best: List[Tuple[int, int]] = []
    best_area = 0.0
    while edges:
        start = min(edges)
        loop = [start]
        cur = start
        while True:
            outs = edges.get(cur)
            if not outs:
                break
            nxt = outs.pop()
            if not outs:
                del edges[cur]
            if nxt == start:
                break
            loop.append(nxt)
            cur = nxt
        a = g.signed_area([(float(p[0]), float(p[1])) for p in loop])
        if a > best_area:
            best, best_area = loop, a
    pts = [grid.centre(i, j) for i, j in best]
    pts = [(x - grid.cell / 2, z - grid.cell / 2) for x, z in pts]
    return g.drop_collinear(pts, 1e-6)


# ---------------------------------------------------------------- walls that separate

def _interior(seg: Tuple[Pt, Pt], grid: Grid, floor: bytearray) -> bool:
    """A wall with floor on both sides along most of its length."""
    (ax, az), (bx, bz) = seg
    length = math.hypot(bx - ax, bz - az)
    if length < 0.5:
        return False
    nxv, nzv = -(bz - az) / length, (bx - ax) / length
    hits = 0
    for t in (0.2, 0.35, 0.5, 0.65, 0.8):
        px, pz = ax + t * (bx - ax), az + t * (bz - az)
        left = grid.get(floor, (px + nxv * 0.25, pz + nzv * 0.25))
        right = grid.get(floor, (px - nxv * 0.25, pz - nzv * 0.25))
        hits += 1 if (left and right) else 0
    return hits >= 3


def _gaps_in(wall: Element, seg: Tuple[Pt, Pt], openings: List[Tuple[Element, Pt]]) -> List[Tuple[float, float]]:
    """Spans (metres along the wall) of openings wide enough to join the two sides."""
    (ax, az), (bx, bz) = seg
    length = math.hypot(bx - ax, bz - az) or 1.0
    ux, uz = (bx - ax) / length, (bz - az) / length
    out = []
    for e, c in openings:
        if e.dims[0] < WIDE_OPENING:
            continue
        d, _ = g.point_segment_distance(c, seg[0], seg[1])
        if e.parent != wall.id and d > 0.25:
            continue
        t = (c[0] - ax) * ux + (c[1] - az) * uz
        out.append((t - e.dims[0] / 2, t + e.dims[0] / 2))
    return out


def _draw_wall(grid: Grid, blocked: bytearray, seg: Tuple[Pt, Pt], gaps: List[Tuple[float, float]],
               reach: float = WALL_REACH) -> None:
    (ax, az), (bx, bz) = seg
    length = math.hypot(bx - ax, bz - az) or 1.0
    ux, uz = (bx - ax) / length, (bz - az) / length
    lo, hi = -reach, length + reach
    xs = [ax + ux * lo, ax + ux * hi]
    zs = [az + uz * lo, az + uz * hi]
    i0, j0 = grid.cell_of((min(xs) - WALL_BAND, min(zs) - WALL_BAND))
    i1, j1 = grid.cell_of((max(xs) + WALL_BAND, max(zs) + WALL_BAND))
    for j in range(max(0, j0), min(grid.nz, j1 + 1)):
        for i in range(max(0, i0), min(grid.nx, i1 + 1)):
            px, pz = grid.centre(i, j)
            t = (px - ax) * ux + (pz - az) * uz
            if t < lo or t > hi:
                continue
            off = abs((px - ax) * uz - (pz - az) * ux)
            if off > WALL_BAND:
                continue
            if any(g0 < t < g1 for g0, g1 in gaps):
                continue
            blocked[j * grid.nx + i] = 1


# ---------------------------------------------------------------- one story of one capture

def _cut_floor(floors: List[List[Pt]], walls: List[Element], openings: List[Element], phi: float,
               min_m2: float) -> Tuple[List[List[Pt]], List[str]]:
    """Rooms of one story of one capture, as outlines in session plan space."""
    notes: List[str] = []
    turned = [[g.rot2(p, -phi) for p in poly] for poly in floors if len(poly) >= 3]
    if not turned:
        return [], notes
    grid = Grid(g.bbox([p for poly in turned for p in poly]))
    floor = bytearray(grid.nx * grid.nz)
    for poly in turned:
        grid.fill_polygon(floor, poly)
    blocked = bytearray(len(floor))
    ops = [(e, g.rot2(e.xz, -phi)) for e in openings]
    cuts = 0
    for w in walls:
        a, b = w.segment()
        seg = (g.rot2(a, -phi), g.rot2(b, -phi))
        if not _interior(seg, grid, floor):
            continue
        _draw_wall(grid, blocked, seg, _gaps_in(w, seg, ops))
        cuts += 1
    if not cuts and len(turned) < 2:
        return [], notes
    free = bytearray(f and not b for f, b in zip(floor, blocked, strict=True))
    comps = _components(grid, free)
    min_cells = min_m2 / (grid.cell * grid.cell)
    big = [c for c in comps if len(c) >= min_cells]
    small = len(comps) - len(big)
    if small:
        notes.append(f"left out {small} scrap{'s' if small > 1 else ''} of floor under {min_m2:g} m2 between walls")
    out = []
    for comp in big:
        loop = _outer_loop(grid, comp)
        if len(loop) >= 3:
            out.append([g.rot2(p, phi) for p in loop])
    return out, notes


# ---------------------------------------------------------------- stories

def story_clusters(ys: Sequence[float]) -> List[float]:
    """Distinct floor heights, lowest first: heights within STORY_GAP of the previous one merge."""
    out: List[List[float]] = []
    for y in sorted(ys):
        if out and y - out[-1][-1] <= STORY_GAP:
            out[-1].append(y)
        else:
            out.append([y])
    return [min(c) for c in out]


def level_of(y: float, levels: Sequence[float]) -> int:
    return min(range(len(levels)), key=lambda k: abs(levels[k] - y))


def story_numbers(levels: Sequence[float], areas: Sequence[float]) -> List[int]:
    """Story number per level: the level with the most floor is 0, the others count from it by height."""
    if not levels:
        return []
    main = max(range(len(levels)), key=lambda k: (round(areas[k], 3), -k))
    return [k - main for k in range(len(levels))]


def _level_for(e: Element, levels: Sequence[float]) -> int:
    """The story an element stands on: the highest floor at or below its bottom (with some slack)."""
    below = [k for k, y in enumerate(levels) if y <= e.bottom + 0.5]
    return max(below) if below else 0


# ---------------------------------------------------------------- the whole package

def _inside_or_near(p: Pt, poly: Sequence[Pt], reach: float) -> bool:
    return g.point_in_polygon(p, poly) or g.distance_to_polygon(p, poly) < reach


def _wall_touches(w: Element, poly: Sequence[Pt]) -> bool:
    """A wall that runs along (or through) the room for at least half a metre, or most of its length."""
    a, b = w.segment()
    length = g.dist(a, b)
    n = max(2, int(length / 0.1))
    hits = 0
    for k in range(n + 1):
        t = k / n
        p = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
        if _inside_or_near(p, poly, 0.3):
            hits += 1
    covered = hits / (n + 1)
    return covered * length >= 0.5 or covered > 0.6


def _nearest(p: Pt, polys: List[List[Pt]]) -> int:
    best, best_d = 0, 1e9
    for k, poly in enumerate(polys):
        d = 0.0 if g.point_in_polygon(p, poly) else g.distance_to_polygon(p, poly)
        if d < best_d:
            best, best_d = k, d
    return best


CONTENT_NAMES = [
    (("toilet", "bathtub"), "Bathroom"),
    (("bed",), "Bedroom"),
    (("stove", "refrigerator", "oven", "dishwasher"), "Kitchen"),
    (("washerDryer",), "Laundry"),
    (("sofa", "television", "fireplace"), "Living room"),
]
GENERIC_NAME = re.compile(r"^(room|scan|area)( \d+)?$", re.IGNORECASE)


def made_up(name: str) -> bool:
    """A name given here, not by a person: "Room 4", or what stands in the room ("Bathroom 2")."""
    plain = re.sub(r" \d+$", "", name.strip()).lower()
    return bool(GENERIC_NAME.match(name.strip())) or plain in {n.lower() for _, n in CONTENT_NAMES}


def name_from_contents(categories: Iterable[str]) -> Optional[str]:
    """What a room is from what stands in it: a bed makes a bedroom, a toilet a bathroom."""
    have = set(categories)
    for cats, name in CONTENT_NAMES:
        if have.intersection(cats):
            return name
    return None


def _marker_name(markers: List[AreaMarker], source: str) -> Optional[str]:
    kept = [m.name for m in markers if not m.exclude and m.source == source]
    if not kept:
        return None
    others = [n for n in kept[1:] if norm_name(n) != norm_name(kept[0])]
    name = kept[0] if not others else f"{kept[0]} and {others[0]}"
    return name[:1].upper() + name[1:]


def _came_from(pkg: ScanPackage, capture: int, door: Element, when: Optional[float],
               pieces: List[Piece], sides: List[int]) -> Optional[int]:
    """Which side of a door the walker came from when they marked it: the side holding the last photo
    taken before the marker, at least 0.6 m from the door. Photos share the marker's AR clock."""
    if when is None:
        return None
    trail = [ph for ph in pkg.photos if ph.room_index == capture and ph.timestamp is not None and ph.timestamp < when
             and g.dist((ph.position[0], ph.position[2]), door.xz) >= 0.6]
    for ph in sorted(trail, key=lambda ph: ph.timestamp or 0.0, reverse=True):
        at = (ph.position[0], ph.position[2])
        holding = [k for k in sides if g.point_in_polygon(at, pieces[k].room.outline or [])]
        if len(holding) == 1:
            return holding[0]
    return None


def _door_names(pkg: ScanPackage, pieces: List[Piece], links: Iterable[Dict],
                undecided: Optional[List[Tuple[List[int], str]]] = None) -> Dict[int, str]:
    """A door link from one separated room names the room on the other side of that door. The other
    side is the one the walker didn't come from (photo trail before the marker), else the one the
    marker isn't standing in. Links that can't tell go to `undecided` as (both sides, name)."""
    out: Dict[int, str] = {}
    for lk in links or []:
        target = str(lk.get("leads_to") or "").strip()
        if not target or lk.get("outside") or lk.get("leads_to_room_index") is not None:
            continue
        cap = lk.get("room_index")
        mine = [k for k, p in enumerate(pieces) if p.capture == cap and p.room.outline]
        if len(mine) < 2:
            continue
        pos = lk.get("position")
        at: Optional[Pt] = (float(pos[0]), float(pos[2])) if isinstance(pos, (list, tuple)) and len(pos) >= 3 else None
        door = resolve_door(pkg, int(cap or 0), lk.get("door_id"), at)
        if door is None:
            continue
        sides = [k for k in mine if any(e.id == door.id for e in pieces[k].room.doors + pieces[k].room.openings)]
        if len(sides) != 2:
            continue
        label = target[:1].upper() + target[1:]
        came = _came_from(pkg, int(cap or 0), door, lk.get("timestamp"), pieces, sides)
        if came is not None:
            out.setdefault(next(k for k in sides if k != came), label)
            continue
        if at is not None:
            far = [k for k in sides if not g.point_in_polygon(at, pieces[k].room.outline or [])]
            if len(far) == 1:
                out.setdefault(far[0], label)
                continue
        if undecided is not None:
            undecided.append((sides, label))
    return out


def resolve_door(pkg: ScanPackage, capture: int, door_id: Optional[str], at: Optional[Pt],
                 reach: float = 1.5) -> Optional[Element]:
    """The RoomPlan door or opening a link means: by id, else the nearest one to where the person stood."""
    room = next((r for r in pkg.rooms if r.index == capture), None)
    if room is None:
        return None
    ops = room.doors + room.openings
    if door_id:
        hit = next((e for e in ops if e.id == door_id), None)
        if hit is not None or at is None:
            return hit
    if at is None:
        return None
    best = min(ops, key=lambda e: g.dist(e.xz, at), default=None)
    return best if best is not None and g.dist(best.xz, at) <= reach else None


def _first_photo_at(pkg: ScanPackage, capture: int) -> Optional[Pt]:
    for ph in pkg.photos:
        if ph.room_index == capture:
            return (ph.position[0], ph.position[2])
    return None


def _name_pieces(pkg: ScanPackage, pieces: List[Piece], links: Iterable[Dict]) -> None:
    """Name rooms split from one capture, first hint that has something wins: a door link from the next
    room, an area marker, a voice name, the pass's own name (for the room it started in), the RoomPlan
    section, what stands in it. A capture that stayed one room keeps its own name."""
    undecided: List[Tuple[List[int], str]] = []
    by_door = _door_names(pkg, pieces, links, undecided)
    starts: Dict[int, Optional[Pt]] = {}
    for k, p in enumerate(pieces):
        r = p.room
        if not r.outline or p.named_by == "hand":
            continue
        if p.capture not in starts:
            starts[p.capture] = _first_photo_at(pkg, p.capture)
        start = starts[p.capture]
        capture_name = r.split_from or ""
        tries = [
            (by_door.get(k), "door link"),
            (_marker_name(r.markers or [], "marker"), "marker"),
            (_marker_name(r.markers or [], "voice"), "voice"),
            (capture_name if (start is not None and capture_name and not GENERIC_NAME.match(capture_name)
                              and g.point_in_polygon(start, r.outline)) else None, "start"),
            (_section_name(r), "section"),
            (name_from_contents(o.category for o in r.objects), "contents"),
        ]
        name, how = next(((n, h) for n, h in tries if n), ("", "number"))
        r.name, p.named_by = name, how
    # A door picked in the Doors list (no position, no time) between two rooms of one pass: when one
    # side already has a name the person gave (marker, voice, the pass name), the link names the other.
    given = ("hand", "door link", "marker", "voice", "start")
    for sides, label in undecided:
        a, b = sides
        if norm_name(pieces[a].room.name) == norm_name(label) or norm_name(pieces[b].room.name) == norm_name(label):
            continue
        weak = [k for k in sides if pieces[k].named_by not in given]
        if len(weak) == 1:
            pieces[weak[0]].room.name, pieces[weak[0]].named_by = label, "door link"


def _section_name(r: ScannedRoom) -> Optional[str]:
    labelled = [(room_name_for_section(s.label), s) for s in r.sections]
    labelled = [(n, s) for n, s in labelled if n]
    if not labelled or not r.outline:
        return None
    c = g.centroid(r.outline)
    n, _ = min(labelled, key=lambda ns: g.dist(c, (ns[1].center[0], ns[1].center[2])))
    return n


def separate_package(pkg: ScanPackage, names: Optional[Iterable[Dict]] = None, split: bool = True,
                     door_links: Optional[Iterable[Dict]] = None,
                     areas: Optional[Iterable[Dict]] = None) -> List[Piece]:
    """Every capture of the package as one or more rooms, in capture order then position."""
    voice = name_markers(names)
    drawn = list(areas or [])
    pieces: List[Piece] = []
    for room in pkg.rooms:
        mine = [a for a in drawn if int(a.get("room_index") or 0) == room.index]
        by_hand = _drawn_rooms(room, mine) if mine else []
        if by_hand:
            pieces += by_hand
            continue
        markers = [m for m in pkg.areas if m.room_index == room.index]
        markers += [m for m in voice if m.room_index == room.index]
        pieces += _separate_capture(pkg, room, markers, split)
    _name_pieces(pkg, pieces, list(door_links or []))
    # names: "Room N" for the unnamed, then no two alike
    for k, p in enumerate(pieces):
        if not p.room.name:
            p.room.name = f"Room {k + 1}"
    for p, n in zip(pieces, unique_names([p.room.name for p in pieces]), strict=True):
        p.room.name = n
    return pieces


def _drawn_rooms(room: ScannedRoom, areas: List[Dict]) -> List[Piece]:
    """The capture's rooms as drawn by hand, on the story with the most floor. Empty when no area covers any floor."""
    phi = g.dominant_angle([w.segment() for w in room.walls]) if room.walls else 0.0
    levels = story_clusters([f.center[1] for f in room.floors])
    if not levels:
        return []
    on = [[f for f in room.floors if level_of(f.center[1], levels) == k] for k in range(len(levels))]
    main = max(range(len(levels)), key=lambda k: sum(g.area(floor_outline(f)) for f in on[k]))

    def here(items: List[Element]) -> List[Element]:
        return [e for e in items if _level_for(e, levels) == main]

    walls, openings = here(room.walls), here(room.openings)
    floors = [[g.rot2(p, -phi) for p in floor_outline(f)] for f in on[main] if len(floor_outline(f)) >= 3]
    if not floors:
        return []
    grid = Grid(g.bbox([p for poly in floors for p in poly]))
    floor = bytearray(grid.nx * grid.nz)
    for poly in floors:
        grid.fill_polygon(floor, poly)
    free = bytearray(floor)
    blocked = bytearray(len(floor))
    ops = [(e, g.rot2(e.xz, -phi)) for e in openings]
    for w in walls:
        a, b = w.segment()
        seg = (g.rot2(a, -phi), g.rot2(b, -phi))
        if _interior(seg, grid, floor):
            # no reach past the wall's ends: the drawing already closes the corners, and a longer wall would bite
            # into the room next to it
            _draw_wall(grid, blocked, seg, _gaps_in(w, seg, ops), reach=0.0)
    for k, hit in enumerate(blocked):
        if hit:
            free[k] = 0
    made: List[Tuple[str, List[Pt]]] = []
    for area in areas:
        mask = bytearray(len(floor))
        grid.fill_polygon(mask, [g.rot2((float(x), float(z)), -phi) for x, z in area["outline"]])
        comps = _components(grid, bytearray(m and f for m, f in zip(mask, free, strict=True)))
        loop = _outer_loop(grid, max(comps, key=len)) if comps else []
        if len(loop) >= 3 and g.area(loop) >= 0.5:
            made.append((str(area["name"]), [g.rot2(p, phi) for p in loop]))
            for c in max(comps, key=len):
                free[c] = 0  # areas that overlap: the first one keeps the floor
    polys = [poly for _, poly in made]
    objects = [o for o in here(room.objects) if polys and any(_inside_or_near(o.xz, p, 0.3) for p in polys)]
    owner = [_nearest(o.xz, polys) for o in objects]
    out: List[Piece] = []
    for n, (name, poly) in enumerate(made):
        def near(items: List[Element], poly: List[Pt] = poly) -> List[Element]:
            return [e for e in here(items) if _inside_or_near(e.xz, poly, 0.45)]

        cut = ScannedRoom(
            index=room.index, name=name, description=room.description,
            walls=[w for w in walls if _wall_touches(w, poly)], floors=on[main], doors=near(room.doors),
            windows=near(room.windows), openings=near(room.openings),
            objects=[o for o, w in zip(objects, owner, strict=True) if w == n], sections=[], outline=poly,
            floor_y_override=levels[main], markers=[], plan_angle=phi, split_from=room.name, level=room.level,
            drawn=True)
        out.append(Piece(room=cut, capture=room.index, floor_y=levels[main], area_m2=round(g.area(poly), 2),
                         named_by="hand"))
    return out


def _separate_capture(pkg: ScanPackage, room: ScannedRoom, markers: List[AreaMarker], split: bool) -> List[Piece]:
    whole = Piece(room=room, capture=room.index, floor_y=room.floor_y, area_m2=0.0, named_by="capture")
    room.markers = markers
    outline = room.floor_polygon()
    whole.area_m2 = round(g.area(outline), 2) if len(outline) >= 3 else 0.0
    if not split or not room.walls:
        return [whole]
    phi = g.dominant_angle([w.segment() for w in room.walls])
    levels = story_clusters([f.center[1] for f in room.floors]) or [room.floor_y]
    min_m2 = MIN_ROOM_M2.get(pkg.scan_mode, 1.5)
    groups: List[Tuple[float, List[List[Pt]], List[str]]] = []
    for k, y in enumerate(levels):
        floors = [f for f in room.floors if level_of(f.center[1], levels) == k]
        walls = [w for w in room.walls if _level_for(w, levels) == k]
        ops = [e for e in room.doors + room.openings if _level_for(e, levels) == k]
        polys, notes = _cut_floor([p for p in (floor_outline(f) for f in floors) if len(p) >= 3],
                                  walls, ops, phi, min_m2)
        if not polys:
            polys = [max((floor_outline(f) for f in floors), key=g.area)] if floors else []
        groups.append((y, polys, notes))
    total = sum(len(polys) for _, polys, _ in groups)
    if total <= 1:
        return [whole]
    out: List[Piece] = []
    for k, (y, polys, notes) in enumerate(groups):
        polys = sorted(polys, key=lambda p: (round(g.centroid(p)[0], 1), round(g.centroid(p)[1], 1)))
        walls = [w for w in room.walls if _level_for(w, levels) == k]
        doors = [e for e in room.doors if _level_for(e, levels) == k]
        windows = [e for e in room.windows if _level_for(e, levels) == k]
        openings = [e for e in room.openings if _level_for(e, levels) == k]
        objects = [e for e in room.objects if _level_for(e, levels) == k]
        owner = [_nearest(o.xz, polys) for o in objects]
        for n, poly in enumerate(polys):
            inside_markers = [m for m in markers if g.point_in_polygon((m.position[0], m.position[2]), poly)
                              and abs(m.position[1] - y) < STORY_GAP]
            secs = [s for s in room.sections if g.point_in_polygon((s.center[0], s.center[2]), poly)]
            piece_room = ScannedRoom(
                index=room.index, name="", description=room.description,
                walls=[w for w in walls if _wall_touches(w, poly)],
                floors=[f for f in room.floors if level_of(f.center[1], levels) == k
                        and g.point_in_polygon(g.centroid(floor_outline(f)), poly)],
                doors=[e for e in doors if _inside_or_near(e.xz, poly, 0.45)],
                windows=[e for e in windows if _inside_or_near(e.xz, poly, 0.45)],
                openings=[e for e in openings if _inside_or_near(e.xz, poly, 0.45)],
                objects=[o for o, w in zip(objects, owner, strict=True) if w == n],
                sections=secs, outline=poly, floor_y_override=y, markers=inside_markers, plan_angle=phi,
                split_from=room.name, level=room.level)
            out.append(Piece(room=piece_room, capture=room.index, floor_y=y, area_m2=round(g.area(poly), 2),
                             named_by="number", notes=list(notes)))
    return out
