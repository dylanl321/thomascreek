"""The shapes on the wall tablets' floor plan (hub/wallmap.py), in metres. Plain geometry: no house, no live state.

- `scanned`: a room the Room Scanner measured, turned and moved to its place in the house: walls with the doors and
  windows cut out of them, furniture and stairs.
- `sketch_size` and `pack`: a room nobody scanned is a plain box of a likely size, set out in rows under the real ones.
- `label_spot` and `spread`: where a room's name goes, and where its devices go until somebody says where they are.
"""

from __future__ import annotations

import math
import re
from typing import Any

from .roomkit import geometry as g
from .roomkit.geometry import Pt

GAP = 0.6           # between sketched rooms
APART = 3.0         # the most between two parts of a floor that have no rooms between them
BELOW = 1.0         # between the scanned rooms and the sketched ones
DEEP = 1.3          # this much deeper than wide, the sketched ones go to the side
ROW_RATIO = 1.7     # a floor of sketches is about this much wider than it is deep, like a tablet
INSET = 0.45        # devices keep this far from a wall

# The first word found in a room's name gives its likely size (width, depth).
SIZES: tuple[tuple[str, tuple[float, float]], ...] = (
    ("powder", (1.6, 2.0)), ("bath", (2.6, 2.8)), ("closet", (1.8, 2.0)), ("laundry", (2.4, 2.4)),
    ("hall", (1.8, 4.0)), ("entry", (2.4, 3.0)), ("stairs", (2.0, 3.6)), ("garage", (6.5, 6.5)),
    ("apartment", (7.0, 6.0)), ("living", (6.0, 5.5)), ("main room", (6.0, 5.5)), ("kitchen", (4.6, 5.2)),
    ("dining", (4.2, 3.6)), ("master", (5.0, 4.6)), ("sunroom", (4.6, 3.6)), ("porch", (4.6, 2.6)),
    ("office", (3.8, 3.6)),
)
PLAIN = (4.0, 3.8)
YARD = (30.0, 24.0)
HOUSE = (15.0, 9.0)     # the house's own box in the middle of the yard


def words(name: str) -> list[str]:
    """"Basement Bath" and "Basement Bathroom" are the same room."""
    swap = {"bath": "bathroom", "bedrm": "bedroom", "rm": "room"}
    return [swap.get(w, w) for w in re.findall(r"[a-z0-9]+", name.lower().replace("'", ""))]


def r2(v: float) -> float:
    return round(float(v), 2) + 0.0


def pts(points: Any) -> list[list[float]]:
    return [[r2(p[0]), r2(p[1])] for p in points]


def box(x: float, z: float, w: float, d: float) -> list[list[float]]:
    return pts([(x, z), (x + w, z), (x + w, z + d), (x, z + d)])


def bounds(outlines: list[Any]) -> tuple[float, float, float, float] | None:
    flat = [(p[0], p[1]) for o in outlines for p in o]
    if not flat:
        return None
    return min(p[0] for p in flat), min(p[1] for p in flat), max(p[0] for p in flat), max(p[1] for p in flat)


def inside(poly: Any, p: Pt) -> bool:
    hit = False
    j = len(poly) - 1
    for i in range(len(poly)):
        (xi, zi), (xj, zj) = poly[i], poly[j]
        if (zi > p[1]) != (zj > p[1]) and p[0] < (xj - xi) * (p[1] - zi) / (zj - zi) + xi:
            hit = not hit
        j = i
    return hit


def near(a: Any, b: Any, reach: float = 0.6) -> bool:
    """Two rooms with no more than a wall between them."""
    return any(edge_gap(b, p) < reach for p in a) or any(edge_gap(a, p) < reach for p in b)


def edge_gap(poly: Any, p: Pt) -> float:
    """How far a point is from the nearest wall."""
    best = math.inf
    for i in range(len(poly)):
        a, b = poly[i], poly[(i + 1) % len(poly)]
        vx, vz = b[0] - a[0], b[1] - a[1]
        size = vx * vx + vz * vz
        t = 0.0 if size == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * vx + (p[1] - a[1]) * vz) / size))
        best = min(best, math.hypot(p[0] - a[0] - t * vx, p[1] - a[1] - t * vz))
    return best


# -------------------------------------------------------------------------------------------------- a scanned room
def _pieces(wall: dict[str, Any], openings: list[dict[str, Any]]) -> tuple[list[Any], dict[str, list[Any]]]:
    """The solid parts of a wall, and the gaps by what fills them."""
    a, b = wall["a"], wall["b"]
    length = math.hypot(b[0] - a[0], b[1] - a[1])
    gaps: dict[str, list[Any]] = {"door": [], "opening": [], "window": []}
    if length < 0.02:
        return [], gaps

    def at(t: float) -> Pt:
        return a[0] + (b[0] - a[0]) * t / length, a[1] + (b[1] - a[1]) * t / length

    solid, done = [], 0.0
    for o in sorted(openings, key=lambda o: float(o["offset"])):
        start = max(done, float(o["offset"]))
        end = min(length, float(o["offset"]) + float(o["width"]))
        if end <= start:
            continue
        if start - done > 0.02:
            solid.append((at(done), at(start)))
        gaps.setdefault(str(o.get("kind")), []).append((at(start), at(end)))
        done = end
    if length - done > 0.02:
        solid.append((at(done), at(length)))
    return solid, gaps


def scanned(plan: dict[str, Any], placed: dict[str, Any]) -> dict[str, Any]:
    """`plan` is one room as hub/roomkit measured it, `placed` its row in the whole house (hub/scans.py)."""
    spot = placed.get("placement") or {}
    turn = int(spot.get("quarter_turns") or 0) * math.pi / 2
    dx, dz = float(spot.get("x") or 0), float(spot.get("z") or 0)

    def put(p: Any) -> list[float]:
        q = g.rot2((float(p[0]), float(p[1])), turn)
        return [r2(q[0] + dx), r2(q[1] + dz)]

    by_wall: dict[str, list[dict[str, Any]]] = {}
    for o in plan.get("openings") or []:
        by_wall.setdefault(str(o.get("wall")), []).append(o)
    out: dict[str, Any] = {"outline": pts(placed["outline"]), "walls": [], "doors": [], "windows": [],
                           "furniture": [], "stairs": [],
                           # drawn by hand on the plan (hub/roomkit/fixes.py): rooms beside this one that no scan has
                           "spaces": [{"name": str(sp["name"]), "outline": [put(p) for p in sp["outline"]]}
                                      for sp in plan.get("spaces") or []]}
    for w in [*(plan.get("walls") or []), *(plan.get("partitions") or [])]:
        if w.get("open"):
            continue        # the room runs on into the next one here
        solid, gaps = _pieces(w, by_wall.get(str(w.get("id"))) or [])
        out["walls"] += [put(a) + put(b) for a, b in solid]
        out["doors"] += [put(a) + put(b) for a, b in gaps["door"]]
        out["windows"] += [put(a) + put(b) for a, b in gaps["window"]]
    for ob in plan.get("objects") or []:
        x, _, z = ob["position"]
        w, _, d = ob["size"]
        yaw = float(ob.get("yaw2d") or 0)

        def corner(cx: float, cz: float, x: float = x, z: float = z, yaw: float = yaw) -> list[float]:
            q = g.rot2((cx, cz), yaw)
            return put((x + q[0], z + q[1]))

        shape = [corner(-w / 2, -d / 2), corner(w / 2, -d / 2), corner(w / 2, d / 2), corner(-w / 2, d / 2)]
        if ob.get("category") != "stairs":
            out["furniture"].append(shape)
            continue
        run, across, along_x = (w, d, True) if w >= d else (d, w, False)
        steps = max(2, min(30, int(ob.get("steps") or round(run / 0.27))))
        cuts = [-run / 2 + run * k / steps for k in range(1, steps)]
        out["stairs"].append({"outline": shape, "steps": [
            corner(t, -across / 2) + corner(t, across / 2) if along_x else
            corner(-across / 2, t) + corner(across / 2, t) for t in cuts]})
    out["furniture"] += [[put(p) for p in it["outline"]] for it in plan.get("items") or [] if not it.get("under")]
    return out


# ------------------------------------------------------------------------------------------------ a room nobody scanned
def sketch_size(name: str) -> tuple[float, float]:
    low = " ".join(words(name))
    return next((size for word, size in SIZES if word in low), PLAIN)


def pack(sizes: dict[str, tuple[float, float]], taken: tuple[float, float, float, float] | None) -> dict[str, Pt]:
    """Rows of boxes, the deep ones first so a row wastes little, below what is `taken`. Beside something deep they
    stand in columns to its left instead: a floor stays compact, and a guess hides no real room in 3D."""
    if taken and taken[3] - taken[1] > DEEP * (taken[2] - taken[0]):
        on_side = pack({k: (d, w) for k, (w, d) in sizes.items()}, (taken[1], 0.0, taken[3], 0.0))
        return {k: (taken[0] - off - sizes[k][0], z) for k, (z, off) in on_side.items()}
    x0, z = (taken[0], taken[3] + BELOW) if taken else (0.0, 0.0)
    area = sum((w + GAP) * (d + GAP) for w, d in sizes.values())
    row = max([math.sqrt(area * ROW_RATIO), taken[2] - taken[0] if taken else 0.0,
               *(w for w, _ in sizes.values())])
    out: dict[str, Pt] = {}
    x, deep = x0, 0.0
    for key in sorted(sizes, key=lambda k: (-sizes[k][1], k)):
        w, d = sizes[key]
        if x > x0 and x + w - x0 > row + 0.01:
            x, z, deep = x0, z + deep + GAP, 0.0
        out[key] = (x, z)
        x, deep = x + w + GAP, max(deep, d)
    return out


def closer(outlines: list[Any]) -> list[Pt]:
    """How far to move each room so that the parts of a floor stand no more than APART from each other. The rooms over a
    garage are far from the other bedrooms, with only roof between; drawn in their true place both would be tiny. The
    largest part stays where it is, and rooms that belong together move as one."""
    boxes = {i: b for i, o in enumerate(outlines) if (b := bounds([o]))}       # one without a shape stays put
    moves: list[Pt] = [(0.0, 0.0)] * len(outlines)

    def gaps(a: Any, b: Any) -> Pt:
        """From a to b, along each side; 0 where they lie beside each other."""
        dx, dz = (b[k] - a[k + 2] if b[k] > a[k + 2] else min(0.0, b[k + 2] - a[k]) for k in (0, 1))
        return dx, dz

    def around(part: list[int]) -> tuple[float, ...]:
        return (min(boxes[i][0] for i in part), min(boxes[i][1] for i in part),
                max(boxes[i][2] for i in part), max(boxes[i][3] for i in part))

    parts: list[list[int]] = []
    for i, b in boxes.items():
        beside = [p for p in parts if any(max(map(abs, gaps(boxes[j], b))) <= APART for j in p)]
        parts = [p for p in parts if p not in beside] + [[i, *(j for p in beside for j in p)]]
    parts.sort(key=lambda p: -sum((boxes[i][2] - boxes[i][0]) * (boxes[i][3] - boxes[i][1]) for i in p))
    still = around(parts[0]) if parts else (0.0, 0.0, 0.0, 0.0)
    left = parts[1:]
    while left:
        part = min(left, key=lambda p: math.hypot(*gaps(still, around(p))))
        left.remove(part)
        x, z = (math.copysign(max(0.0, abs(v) - APART), -v) for v in gaps(still, around(part)))
        a = around(part)
        still = (min(still[0], a[0] + x), min(still[1], a[1] + z), max(still[2], a[2] + x), max(still[3], a[3] + z))
        for i in part:
            moves[i] = x, z
    return moves


def moved(room: dict[str, Any], dx: float, dz: float) -> dict[str, Any]:
    """A room as `scanned` gives it, somewhere else."""
    def shift(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: shift(x) for k, x in v.items()}
        if not isinstance(v, (list, tuple)):
            return v
        if v and all(isinstance(x, (int, float)) for x in v):
            return [r2(x + (dz if i % 2 else dx)) for i, x in enumerate(v)]
        return [shift(x) for x in v]
    return {k: shift(v) for k, v in room.items()}


# ------------------------------------------------------------------------------------------------------ inside a room
def _grid(poly: Any, hole: Any = None) -> list[tuple[float, Pt]]:
    """(distance to a wall, point) all over the room."""
    x0, z0, x1, z1 = bounds([poly]) or (0, 0, 0, 0)
    step = max(0.15, math.sqrt(max((x1 - x0) * (z1 - z0), 0.01)) / 24)
    out = []
    for i in range(1, int((x1 - x0) / step) + 1):
        for k in range(1, int((z1 - z0) / step) + 1):
            p = (x0 + i * step, z0 + k * step)
            if inside(poly, p) and not (hole and (inside(hole, p) or edge_gap(hole, p) < INSET)):
                out.append((edge_gap(poly, p), p))
    return out


def label_spot(poly: Any) -> Pt:
    """The middle of the roomiest part, so an L-shaped room's name isn't in its corner."""
    cx, cz = g.centroid([(p[0], p[1]) for p in poly])
    grid = _grid(poly)
    if not grid:
        return cx, cz
    best = max(gap for gap, _ in grid)
    return min((p for gap, p in grid if gap >= best * 0.85), key=lambda p: math.hypot(p[0] - cx, p[1] - cz))


def spread(poly: Any, count: int, label: Pt, hole: Any = None) -> list[Pt]:
    """`count` places in the room, each as far as it can be from the name and from the ones before it."""
    grid = _grid(poly, hole)
    free = [p for gap, p in grid if gap >= INSET] or [p for _, p in grid] or [label]
    out: list[Pt] = []
    near = [math.hypot(p[0] - label[0], (p[1] - label[1]) * 1.6) for p in free]     # a name is wide, not tall
    for _ in range(count):
        i = max(range(len(free)), key=near.__getitem__)
        out.append(free[i])
        near = [min(n, math.hypot(p[0] - free[i][0], p[1] - free[i][1])) for n, p in zip(near, free, strict=True)]
    return out


def around(name: str, hole: Any) -> Pt:
    """Where a camera outside likely hangs, from its name: the front of the house is the bottom of the drawing."""
    x0, z0, x1, z1 = bounds([hole]) or (0, 0, 0, 0)
    got = set(words(name))
    cx, cz = (x0 + x1) / 2, (z0 + z1) / 2
    right = bool(got & {"driveway", "garage", "drive", "right"})
    left = not right and bool(got & {"left", "side", "breezeway"})
    x = x1 + 1.5 if right else x0 - 1.5 if left else cx
    if got & {"back", "backyard", "rear", "creek", "yard", "deck", "patio", "pool", "garden"}:
        return x, z0 - 1.5
    if got & {"street", "road", "gate", "mailbox"} and not (right or left):
        return x, z1 + 5.0
    if "front" in got or not (right or left):
        return x, z1 + 1.5
    return x, cz
