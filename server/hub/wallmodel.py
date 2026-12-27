"""The 3D house on the wall tablets: one small mesh a room, with each lamp's light already worked out.

Two kinds of mesh, one file format (docs/wall-map.md, "The 3D rooms"):

- the rooms the house app has a model of, made ahead of time by tools/wall_model.py into hub/wall_model/;
- every other room, raised here from its outline on the floor plan: real walls, doors, windows and furniture for a
  scanned one, a low plain tray for a guess, so a guess never looks like a model. Its light is one pool from the middle.

The tablet does no lighting of its own. A corner of a mesh carries its shade and how much of each lamp reaches it, and
the tablet multiplies that by how bright the lamp is now.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import itertools
import json
import logging
import math
import struct
from array import array
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Any

from . import wallmapplan as shapes
from .scans import root

log = logging.getLogger("hub.wallmodel")

LAMPS = 7           # lamps a room can have on its own; the shader takes them as two groups of four with the shade
MAGIC = b"TCH1"
FOLDER = Path(__file__).parent / "wall_model"
LOT = "property"    # the model of the lot: the outside floor's ground, with a plain house on it
WARM = "#ffce92"

# Where a model's own zero sits on its floor when nobody placed it. The kitchen's cooktop wall has an opening into the
# living room and both share the wall to the deck, so these two are known; the others are set out beside what is known.
TOGETHER = {"living_room": (0.0, 0.0), "kitchen": (0.0, 6.82)}
# What a scan calls a room that has a model under another name, both of them in the basement.
SCANNED_AS = {"movieroom": "basement_main_room", "basementbedroom": "dylans"}
# Scanned rooms that are part of another room's model, by what the scan calls them: the kitchen's has the laundry in it.
PART_OF = {"laundry": "kitchen", "laundryroom": "kitchen"}

WALL, LOW, SILL, SEAT, STEP = 2.3, 0.25, 0.9, 0.55, 0.18     # heights in metres
THICK = 0.1
SLAB = 0.2
FINE = 0.9          # a pool of light needs a corner about this often
SCAN = {"floor": (178, 152, 122), "wall": (206, 201, 190), "top": (236, 231, 220), "thing": (128, 138, 134)}
MOST = 6 << 20      # bytes in one mesh
GUESS = {"floor": (92, 108, 101), "wall": (112, 129, 121), "top": (140, 158, 149), "thing": (112, 129, 121)}


def pack(v: Any, f: Any, color: Any, shade: Any, shares: Any, own: Any) -> bytes:
    """numpy only: tools/wall_model.py makes the files ahead of time, on a computer that has it."""
    import numpy as np  # type: ignore[import-not-found, unused-ignore]

    scale = float(np.abs(v).max()) / 32000
    row = np.zeros(len(v), dtype=[("p", "<i2", 3), ("own", "<i2"), ("c", "u1", 4), ("w", "u1", 8)])
    row["p"], row["own"] = np.round(v / scale), own
    row["c"][:, :3], row["c"][:, 3] = color, 255
    row["w"][:, 0], row["w"][:, 1:] = shade, shares
    wide = len(v) > 65535
    return MAGIC + struct.pack("<IIfI", len(v), f.size, scale, 4 if wide else 2) + row.tobytes() + \
        f.astype("<u4" if wide else "<u2").tobytes()


class Model:
    """One mesh and what the tablet needs to know to draw it."""

    def __init__(self, key: str, body: bytes, about: dict[str, Any]):
        self.key, self.body, self.about = key, body, about
        self.rev = hashlib.sha256(body).hexdigest()[:12]

    @cached_property
    def packed(self) -> bytes:
        return gzip.compress(self.body, 6)

    @property
    def url(self) -> str:
        return f"/v1/wall/map/model/{self.key.replace(':', '-')}-{self.rev}.bin"

    def spot(self, entity: str) -> list[float] | None:
        got: list[float] | None = (self.about.get("spots") or {}).get(entity)
        return got

    def placed(self, x: float, z: float, turn: int = 0) -> dict[str, Any]:
        """As the tablet gets it: the mesh turned a quarter `turn` times about its own zero, then moved to x, z."""
        return {"url": self.url, "bytes": len(self.body), "x": shapes.r2(x), "z": shapes.r2(z), "turn": turn,
                "height": self.about["height"], "view": self.about.get("view"),
                "lamps": [{"name": la["name"], "color": la["color"]} for la in self.about["lamps"]]}


def own_folder(hub: Any) -> Path:
    """Models kept on this hub only. They win over the ones in the repository."""
    return root(hub).with_name("wall_model")


def checked(key: str, body: bytes, about: dict[str, Any]) -> Model:
    """Refuses a file that would make a tablet read past its end or look for a lamp that isn't there."""
    if body[:4] != MAGIC or len(body) > MOST:
        raise ValueError("not a mesh, or too large")
    corners, count, scale, wide = struct.unpack_from("<IIfI", body, 4)
    if wide not in (2, 4) or count % 3 or not 0 < scale < 1 or len(body) != 20 + corners * 20 + count * wide:
        raise ValueError("the mesh is cut short")
    faces = array("H" if wide == 2 else "I", body[20 + corners * 20:])
    if faces and max(faces) >= corners:
        raise ValueError("the mesh names a corner it doesn't have")
    lamps, floor = about["lamps"], about["floor"]
    if not isinstance(lamps, list) or len(lamps) > LAMPS or len(floor) != 4 or \
            (key == LOT and len(about["house"]) != 4):
        raise ValueError("its description is wrong")
    for la in lamps:
        if not (isinstance(la["name"], str) and isinstance(la["entities"], list) and str(la["color"])[:1] == "#"):
            raise ValueError("a lamp is wrong")
    float(about["height"])
    if about.get("turn") not in (None, 0, 90, 180, 270):
        raise ValueError("turn is 0, 90, 180 or 270")
    return Model(key, body, about)


def load(*folders: Path) -> dict[str, Model]:
    """The last folder wins."""
    out: dict[str, Model] = {}
    for folder in folders or (FOLDER,):
        out.update(_shipped() if folder == FOLDER else _read(folder))
    return out


@lru_cache(maxsize=1)
def _shipped() -> dict[str, Model]:
    """The hub's own models never change while it runs, so they are read once (4 MB; each test's hub kept a copy)."""
    return _read(FOLDER)


def _read(folder: Path) -> dict[str, Model]:
    out = {}
    for path in sorted(folder.glob("*.json")):
        try:
            out[path.stem] = checked(path.stem, path.with_suffix(".bin").read_bytes(), json.loads(path.read_text()))
        except (OSError, ValueError, KeyError, TypeError, struct.error) as exc:
            log.warning("wall model %s can't be used: %s", path.stem, type(exc).__name__)
    return out


def keep(folder: Path, key: str, doc: Any) -> Model:
    """`doc` is {"about": the .json, "mesh": the .bin in base64}."""
    about = doc["about"]
    model = checked(key, base64.b64decode(doc["mesh"], validate=True), about)
    folder.mkdir(parents=True, exist_ok=True)
    for name, raw in ((f"{key}.bin", model.body), (f"{key}.json", json.dumps(about).encode())):
        part = folder / f".{name}.part"
        part.write_bytes(raw)
        part.replace(folder / name)
    return model


# ------------------------------------------------------------------------------------------------ turning a model
def turned(p: tuple[float, float], turn: int) -> tuple[float, float]:
    """A quarter turn takes x to z, as the drawing's axes run (x right, z down)."""
    x, z = p
    for _ in range(turn % 4):
        x, z = -z, x
    return x, z


def footprint(floor: list[float], turn: int = 0) -> tuple[float, float, float, float]:
    a, b = turned((floor[0], floor[1]), turn), turned((floor[2], floor[3]), turn)
    return min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])


# ----------------------------------------------------------------- a model in the place of a scanned room
STRETCH = (0.7, 1.4)    # beyond this the scan and the model are not of the same room as it is now
STANDS = (0.3, 1.2)     # metres off the floor where furniture is told from walls and lamps
FREE = 0.45             # and this far from the walls
GIVES = 1.0             # a side gives way to a neighbour by this much at most


def _stretches(model: Model, size: tuple[float, float], turn: int) -> bool:
    x0, z0, x1, z1 = footprint(model.about["floor"], turn)
    return all(STRETCH[0] <= k <= STRETCH[1] for k in (size[0] / (x1 - x0), size[1] / (z1 - z0)))


def fitted(model: Model, size: tuple[float, float], turn: int) -> Model:
    """The model as wide and deep as `size`, once turned. One that is far off keeps its own size."""
    x0, z0, x1, z1 = model.about["floor"]
    want = size if turn % 2 == 0 else (size[1], size[0])
    kx, kz = want[0] / (x1 - x0), want[1] / (z1 - z0)
    if not _stretches(model, size, turn):
        return model
    most = max(kx, kz, 1.0)
    corners, count, scale, wide = struct.unpack_from("<IIfI", model.body, 4)
    body = bytearray(model.body)
    struct.pack_into("<f", body, 12, scale * most)
    at = array("h", bytes(body[20:20 + corners * 20]))
    for i in range(0, corners * 10, 10):
        at[i], at[i + 1], at[i + 2] = (round(at[i] * kx / most), round(at[i + 1] / most), round(at[i + 2] * kz / most))
    body[20:20 + corners * 20] = at.tobytes()

    def moved(p: list[float]) -> list[float]:
        return [p[0] * kx, p[1], p[2] * kz]

    about = {**model.about, "floor": [x0 * kx, z0 * kz, x1 * kx, z1 * kz],
             "spots": {e: moved(p) for e, p in (model.about.get("spots") or {}).items()}}
    if view := model.about.get("view"):
        about["view"] = {**view, "position": moved(view["position"]), "target": moved(view["target"])}
    return Model(model.key, bytes(body), about)


def likely_turn(model: Model, room: dict[str, Any]) -> int:
    """Which way round a model stands in a scanned room: the way its furniture lies on the furniture the scan saw, and
    among equals the way that needs the least stretching."""
    x0, z0, x1, z1 = shapes.bounds([room["outline"]]) or (0, 0, 1, 1)
    wide, deep = x1 - x0, z1 - z0
    corners, _, scale, _ = struct.unpack_from("<IIfI", model.body, 4)
    at = array("h", model.body[20:20 + corners * 20])
    a0, b0, a1, b1 = model.about["floor"]
    # Where its furniture stands, from 0 to 1 along the model's own sides; each spot counts once.
    spots = set()
    for i in range(0, corners * 10, 10):
        x, y, z = at[i] * scale, at[i + 1] * scale, at[i + 2] * scale
        if STANDS[0] < y < STANDS[1] and a0 + FREE < x < a1 - FREE and b0 + FREE < z < b1 - FREE:
            spots.add((round((x - a0) / (a1 - a0), 1), round((z - b0) / (b1 - b0), 1)))
    best = (-math.inf, 0)
    for turn in range(4):
        f = footprint(model.about["floor"], turn)
        w, d = f[2] - f[0], f[3] - f[1]
        squeeze = abs(math.log(wide / w)) + abs(math.log(deep / d))
        hits = 0
        for u, v in spots:
            x, z = turned((a0 + u * (a1 - a0), b0 + v * (b1 - b0)), turn)
            p = x0 + (x - f[0]) / w * wide, z0 + (z - f[1]) / d * deep
            hits += any(shapes.inside(o, p) for o in room.get("furniture") or [])
        best = max(best, (hits / max(1, len(spots)) - squeeze, -turn))
    return -best[1]


def beside(model: Model, room: dict[str, Any], turn: int, others: list[Any]
           ) -> tuple[float, float, float, float] | None:
    """Where a model goes that covers several scanned rooms: over all of them, but where they step back for a neighbour
    the box doesn't, so a side gives way when the model's own floor would lie in that neighbour. None
    when the model is too far off their size."""
    whole = x0, z0, x1, z1 = shapes.bounds([room["outline"]]) or (0, 0, 1, 1)
    corners, _, scale, _ = struct.unpack_from("<IIfI", model.body, 4)
    at = array("h", model.body[20:20 + corners * 20])
    f = footprint(model.about["floor"], turn)
    floor = set()       # where it has floor, from 0 to 1 along its sides
    for i in range(0, corners * 10, 10):
        if at[i + 1] * scale < 0.1:
            x, z = turned((at[i] * scale, at[i + 2] * scale), turn)
            floor.add((round((x - f[0]) / (f[2] - f[0]), 2), round((z - f[1]) / (f[3] - f[1]), 2)))
    sides: list[set[float]] = [{v} for v in whole]
    for a0, b0, a1, b1 in (b for o in others if (b := shapes.bounds([o]))):
        if min(x1, a1) - max(x0, a0) <= 0 or min(z1, b1) - max(z0, b0) <= 0:
            continue
        for k, edge, deep in ((0, a1, a1 - x0), (1, b1, b1 - z0), (2, a0, x1 - a0), (3, b0, z1 - b0)):
            if 0 < deep <= GIVES:
                sides[k].add(edge + (THICK if k < 2 else -THICK))
    best: tuple[float, tuple[float, float, float, float]] | None = None
    for box in itertools.product(sides[0], sides[1], sides[2], sides[3]):
        w, d = box[2] - box[0], box[3] - box[1]
        if not _stretches(model, (w + THICK, d + THICK), turn):
            continue
        spots = [(box[0] + u * w, box[1] + v * d) for u, v in floor]
        lost = sum(any(shapes.inside(o, p) for o in others) for p in spots) / max(1, len(floor))
        given = 1 - w * d / ((x1 - x0) * (z1 - z0))
        if best is None or (lost + given / 10, box) < best:
            best = lost + given / 10, box
    return best[1] if best else None


# ----------------------------------------------------------------------------------------- raising a room from its plan
Point = tuple[float, float, float]


class _Mesh:
    def __init__(self, outline: Any, middle: tuple[float, float], reach: float):
        self.outline, self.middle, self.reach = outline, middle, reach
        self.seen: dict[tuple[Any, ...], int] = {}
        self.points: list[Point] = []
        self.rows: list[bytes] = []
        self.faces = array("H")

    def corner(self, p: Point, n: Point, color: tuple[int, int, int], dim: float) -> int:
        key = (round(p[0], 3), round(p[1], 3), round(p[2], 3), n, color)
        if key in self.seen:
            return self.seen[key]
        facing = 0.86 + 0.14 * (-0.45 * n[0] + 0.75 * n[1] + 0.48 * n[2])
        shade = dim * facing
        if n[1] > 0.5 and p[1] < 0.05:      # the floor darkens towards the walls
            shade *= 0.7 + 0.3 * min(1.0, shapes.edge_gap(self.outline, (p[0], p[2])) / 0.7)
        to = (self.middle[0] - p[0], 1.9 - p[1], self.middle[1] - p[2])
        far = math.sqrt(sum(t * t for t in to)) or 1.0
        cos = max(0.0, sum(a * b for a, b in zip(to, n, strict=True)) / far)
        light = min(1.0, (0.35 + 0.65 * cos) / (0.55 + (far / self.reach) ** 2) * 0.75) * dim
        self.seen[key] = len(self.points)
        self.points.append(p)
        self.rows.append(struct.pack("<h4B8B", -1, *color, 255, round(min(1.0, shade) * 255),
                                     round(math.sqrt(light) * 255), *[0] * (LAMPS - 1)))
        return self.seen[key]

    def face(self, a: Point, b: Point, c: Point, n: Point, color: tuple[int, int, int], dim: float = 1.0) -> None:
        """One triangle seen from the side `n` points to, cut until its corners can carry the light."""
        longest = max(((math.dist(p, q), i) for i, (p, q) in enumerate(((a, b), (b, c), (c, a)))))
        if longest[0] > FINE and len(self.points) < 60000:
            a, b, c = ((a, b, c), (b, c, a), (c, a, b))[longest[1]]
            m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2)
            self.face(a, m, c, n, color, dim)
            self.face(m, b, c, n, color, dim)
            return
        u, w = [b[i] - a[i] for i in range(3)], [c[i] - a[i] for i in range(3)]
        cross = (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
        if math.hypot(*cross) < 1e-6:
            return
        if sum(x * y for x, y in zip(cross, n, strict=True)) < 0:
            b, c = c, b
        self.faces.extend(self.corner(p, n, color, dim) for p in (a, b, c))

    def quad(self, a: Point, b: Point, c: Point, d: Point, n: Point, color: tuple[int, int, int],
             dim: float = 1.0) -> None:
        self.face(a, b, c, n, color, dim)
        self.face(a, c, d, n, color, dim)

    def flat(self, poly: Any, y: float, color: tuple[int, int, int], dim: float = 1.0) -> None:
        for a, b, c in triangles(poly):
            self.face((a[0], y, a[1]), (b[0], y, b[1]), (c[0], y, c[1]), (0.0, 1.0, 0.0), color, dim)

    def block(self, poly: Any, low: float, high: float, color: tuple[int, int, int]) -> None:
        """A piece of furniture or a step."""
        self.flat(poly, high, color)
        x, z = sum(p[0] for p in poly) / len(poly), sum(p[1] for p in poly) / len(poly)
        for a, b in zip(poly, [*poly[1:], poly[0]], strict=True):
            n = _side(a, b, lambda p: math.dist(p, (x, z)), away=True)
            if n:
                self.quad((a[0], low, a[1]), (b[0], low, b[1]), (b[0], high, b[1]), (a[0], high, a[1]), n, color, 0.8)

    def wall(self, a: Any, b: Any, high: float, colors: dict[str, tuple[int, int, int]]) -> None:
        """Seen from inside the room and from above. From outside it is left out, so turning the house never puts a wall
        in front of the room. A wall with the room on both sides shows both."""
        length = math.dist(a, b)
        if length < 0.02:
            return
        n = (-(b[1] - a[1]) / length, 0.0, (b[0] - a[0]) / length)
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        sides = [s for s in (1, -1) if shapes.inside(self.outline, (mid[0] + s * n[0] * 0.2, mid[1] + s * n[2] * 0.2))]
        for s in sides or [1, -1]:
            self.quad((a[0], 0, a[1]), (b[0], 0, b[1]), (b[0], high, b[1]), (a[0], high, a[1]),
                      (s * n[0], 0.0, s * n[2]), colors["wall"])
        # A tall wall has no top: seen from outside that would be all there is of it, a strip in the air.
        if len(sides) == 1 and high <= LOW:
            out = -sides[0] * n[0] * THICK, -sides[0] * n[2] * THICK
            self.quad((a[0], high, a[1]), (b[0], high, b[1]), (b[0] + out[0], high, b[1] + out[1]),
                      (a[0] + out[0], high, a[1] + out[1]), (0.0, 1.0, 0.0), colors["top"])

    def edge(self, a: Any, b: Any, deep: float, color: tuple[int, int, int]) -> None:
        """The side of the floor's slab, seen from outside: what a room stands on in a doll's house."""
        length = math.dist(a, b)
        if length < 0.02:
            return
        n = (-(b[1] - a[1]) / length, (b[0] - a[0]) / length)
        if shapes.inside(self.outline, ((a[0] + b[0]) / 2 + n[0] * 0.05, (a[1] + b[1]) / 2 + n[1] * 0.05)):
            n = (-n[0], -n[1])
        self.quad((a[0], -deep, a[1]), (b[0], -deep, b[1]), (b[0], 0, b[1]), (a[0], 0, a[1]), (n[0], 0.0, n[1]), color)

    def done(self) -> bytes:
        scale = max((abs(v) for p in self.points for v in p), default=1.0) / 32000 or 1.0
        rows = b"".join(struct.pack("<3h", *(round(v / scale) for v in p)) + row
                        for p, row in zip(self.points, self.rows, strict=True))
        faces = struct.pack(f"<{len(self.faces)}H", *self.faces)
        return MAGIC + struct.pack("<IIfI", len(self.points), len(self.faces), scale, 2) + rows + faces


def _side(a: Any, b: Any, far: Any, away: bool) -> Point | None:
    length = math.dist(a, b)
    if length < 0.01:
        return None
    n = (-(b[1] - a[1]) / length, (b[0] - a[0]) / length)
    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    further = far((mid[0] + n[0] * 0.01, mid[1] + n[1] * 0.01)) > far(mid)
    s = 1.0 if further == away else -1.0
    return s * n[0], 0.0, s * n[1]


def triangles(poly: Any) -> list[tuple[Any, Any, Any]]:
    """A room's floor in triangles, whatever its shape, by cutting off one ear at a time."""
    pts = [(float(p[0]), float(p[1])) for p in poly]
    turn = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, [*pts[1:], *pts[:1]], strict=True))
    if turn < 0:
        pts.reverse()

    def cross(a: Any, b: Any, c: Any) -> float:
        return float((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]))

    out = []
    while len(pts) > 3:
        for i in range(len(pts)):
            a, b, c = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
            if cross(a, b, c) <= 1e-9:
                continue
            if any(p not in (a, b, c) and cross(a, b, p) >= 0 and cross(b, c, p) >= 0 and cross(c, a, p) >= 0
                   for p in pts):
                continue
            out.append((a, b, c))
            del pts[i]
            break
        else:
            i = min(range(len(pts)), key=lambda i: abs(cross(pts[i - 1], pts[i], pts[(i + 1) % len(pts)])))
            del pts[i]      # corners on one line, or an outline that crosses itself: drop the flattest and go on
    return [*out, (pts[0], pts[1], pts[2])] if len(pts) == 3 else out


def raised(room: dict[str, Any]) -> tuple[Model, float, float]:
    """A room of the floor plan as a mesh, and where its zero (the corner of its outline) is on the floor."""
    x0, z0, x1, z1 = shapes.bounds([room["outline"]]) or (0, 0, 1, 1)

    def at(p: Any) -> tuple[float, float]:
        return round(p[0] - x0, 3), round(p[1] - z0, 3)

    real = room["drawn"] == "scan"
    colors = SCAN if real else GUESS
    outline = [at(p) for p in room["outline"]]
    m = _Mesh(outline, at(room["label"]), max(1.2, min(x1 - x0, z1 - z0) * 0.55))
    m.flat(outline, 0.0, colors["floor"])
    for a, b in zip(outline, [*outline[1:], outline[0]], strict=True):
        m.edge(a, b, SLAB, colors["top"])
    if real:
        for w in room["walls"]:
            m.wall(at(w[:2]), at(w[2:]), WALL, colors)
        for w in room["windows"]:
            m.wall(at(w[:2]), at(w[2:]), SILL, colors)
        for shape in room["furniture"]:
            m.block([at(p) for p in shape], 0.0, SEAT, colors["thing"])
        for st in room["stairs"]:
            edges = [st["outline"][:2], *[(s[:2], s[2:]) for s in st["steps"]]]
            for k, (a, b) in enumerate(zip(edges[1:], edges[2:], strict=False)):
                m.block([at(a[0]), at(a[1]), at(b[1]), at(b[0])], 0.0, STEP * (k + 1), colors["thing"])
    else:
        for a, b in zip(outline, [*outline[1:], outline[0]], strict=True):
            m.wall(a, b, LOW, colors)
    key = "".join(c if c.isalnum() else "_" for c in str(room["id"]).lower())[:60]
    return Model(key, m.done(), {"height": WALL if real else LOW, "lamps": [{"name": "room", "color": WARM}]}), x0, z0
