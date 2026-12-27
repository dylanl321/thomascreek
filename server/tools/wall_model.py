"""Make the wall tablets' 3D house out of the app's own room models (ios/Rooms/*/*.usdz): hub/wall_model/*.bin.

    pip install usd-core numpy scipy trimesh embreex fast-simplification pillow
    python tools/wall_model.py                 # every room, about half a minute
    python tools/wall_model.py Kitchen         # one
    python tools/wall_model.py Property --house house.json --out FOLDER
    python tools/wall_model.py --rooms OUT/rooms/wall --out FOLDER     # rooms made with models/dollhouse/rooms

The third puts the real house on the lot in place of the plain blocks. Its shape is private, and so are a real home's
rooms: FOLDER is never in this repository, and the results go to the hub with PUT /v1/agent/wall/map/model/<name>.

A wall tablet's graphics are weak, so everything costly is worked out here, once. The shade in the corners and what each
lamp lights are traced against the real model and kept per corner of the mesh; the tablet only multiplies each lamp's
share by how bright that lamp is now, and draws a room in one call without a single texture. See docs/wall-map.md for
the file format, hub/wallmodel.py for who reads it.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

import fast_simplification
import numpy as np
import trimesh
from PIL import Image
from pxr import Usd, UsdGeom, UsdShade

sys.path.insert(0, str(Path(__file__).parent.parent))
from hub.wallmodel import LAMPS, pack  # noqa: E402

ROOT = Path(__file__).parent.parent.parent
ROOMS, OUT = ROOT / "ios" / "Rooms", Path(__file__).parent.parent / "hub" / "wall_model"

# What a doll's house leaves out: the ceiling, what stands outside, the cat's spare poses, a day's clutter.
LEAVE = re.compile(r"/(exterior_\w+|vaulted_ceiling|tray_ceiling\w*|ceiling_band\w*|crown\w*|springing\w*|prop_\w+|pm_\w+|"
                   r"pet_cat\w*|terrain_soil_sides|terrain_plinth|living_room_glimpse|sunroom_glimpse|\w*curtain_cut)(/|$)")
SKIP_KINDS = {"glow", "cone", "flame", "embers"}
SMALLEST = 0.05         # metres: what is smaller than this can't be seen from above
CELL = 0.4             # a lamp's pool of light needs a corner this often
LAMP_COLOR = (255, 206, 146)
COLORS = {"screen_bias_light": (150, 170, 255), "tv": (140, 170, 255), "projector": (170, 190, 255),
          "skylight_glow": (205, 225, 255), "fireplace": (255, 140, 60)}
NOT_LAMPS = {"ceiling_fan"}     # the entity is the fan, not its light
HANGING = re.compile(r"recessed|downlight")


def srgb(c: Any) -> np.ndarray:
    c = np.clip(np.asarray(c, float), 0, 1)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


def material(prim: Any, zf: zipfile.ZipFile, cache: dict[str, Any]) -> tuple[np.ndarray, float, Any]:
    """(colour as shown, opacity, its picture)."""
    mat = UsdShade.MaterialBindingAPI(prim).ComputeBoundMaterial()[0]
    if not mat:
        return np.array([0.8, 0.78, 0.74]), 1.0, None
    key = str(mat.GetPath())
    if key in cache:
        return cache[key]
    sh = mat.ComputeSurfaceSource()[0]
    color, opacity, pic = np.array([0.8, 0.78, 0.74]), 1.0, None
    inp = sh.GetInput("diffuseColor") if sh else None
    if inp:
        got = inp.GetConnectedSources()[0] if inp.HasConnectedSource() else []
        if got:
            tex = UsdShade.Shader(got[0].source.GetPrim())
            name = str(tex.GetInput("file").Get().path)
            raw = next((zf.read(n) for n in zf.namelist() if n.endswith(Path(name).name)), None)
            if raw:
                pic = np.asarray(Image.open(io.BytesIO(raw)).convert("RGB"), float) / 255
                scale = tex.GetInput("scale")
                tint = np.array(list(scale.Get())[:3]) if scale and scale.Get() else np.ones(3)
                pic = pic * srgb(tint)
                color = pic.reshape(-1, 3).mean(0)
        elif inp.Get() is not None:
            color = srgb(list(inp.Get()))
    op = sh.GetInput("opacity") if sh else None
    if op and op.Get() is not None and not op.HasConnectedSource():
        opacity = float(op.Get())
    cache[key] = (color, opacity, pic)
    return cache[key]


def read(room: str, rooms: Path = ROOMS) -> tuple[list[dict[str, Any]], dict[str, np.ndarray]]:
    """Every mesh worth drawing in world metres, and where the model's own lights are."""
    path = next((rooms / room).glob("*.usdz"))
    kinds = {k: v["kind"] for k, v in json.loads((rooms / room / "appearance.json").read_text()).get("nodes", {}).items()}
    stage, zf, cache = Usd.Stage.Open(str(path)), zipfile.ZipFile(path), {}
    xf = UsdGeom.XformCache()
    parts, lights = [], {}
    for prim in stage.Traverse():
        path_ = str(prim.GetPath())
        names = path_.split("/")
        if names[-1].startswith("light_") and not prim.IsA(UsdGeom.Mesh):
            lights[names[-1]] = np.array(xf.GetLocalToWorldTransform(prim).ExtractTranslation())
        if not prim.IsA(UsdGeom.Mesh) or LEAVE.search(path_):
            continue
        kind = next((kinds[n] for n in reversed(names) if n in kinds), "")
        if kind in SKIP_KINDS or any(n.startswith("glow_") for n in names):
            continue
        color, opacity, pic = material(prim, zf, cache)
        if opacity < 0.6 and kind not in ("shade", "bulb"):
            continue
        m = UsdGeom.Mesh(prim)
        world = np.array(xf.GetLocalToWorldTransform(prim))
        pts = np.asarray(m.GetPointsAttr().Get(), float)
        pts = pts @ world[:3, :3] + world[3, :3]
        idx = np.asarray(m.GetFaceVertexIndicesAttr().Get()).reshape(-1, 3)
        if np.linalg.det(world[:3, :3]) < 0:
            idx = idx[:, ::-1]
        if np.ptp(pts, axis=0).max() < SMALLEST:
            continue
        paint = None
        if pic is not None:
            uv = UsdGeom.PrimvarsAPI(prim).GetPrimvar("st")
            if uv and uv.Get() is not None and len(uv.ComputeFlattened()) == len(pts):
                paint = (np.asarray(uv.ComputeFlattened(), float), pic)
        parts.append({"names": names, "pts": pts, "idx": idx, "color": color, "kind": kind, "paint": paint})
    return parts, lights


def lighten(part: dict[str, Any], keep: float) -> tuple[np.ndarray, np.ndarray]:
    """Fewer triangles where nobody will miss them: a lamp's bowl, a pillow, a tree."""
    mesh = trimesh.Trimesh(part["pts"], part["idx"], process=True)
    mesh.merge_vertices(merge_tex=True, merge_norm=True)
    n, size = len(mesh.faces), np.ptp(mesh.vertices, axis=0).max()
    want = max(20, int(min(n, 30 + 190 * size) * keep))
    if n > want * 1.2:
        v, f = fast_simplification.simplify(mesh.vertices.astype(np.float32), mesh.faces, 1 - want / n)
        if len(f) >= 4:
            return np.asarray(v, float), np.asarray(f)
    return np.asarray(mesh.vertices), np.asarray(mesh.faces)


def windows(walls: dict[str, Any], every: int) -> list[dict[str, Any]]:
    """Panes on the outside walls of one of the lot's blocks, two storeys, wherever there is wall enough for one."""
    mesh = trimesh.Trimesh(walls["pts"], walls["idx"], process=True)
    lo, hi = mesh.bounds
    out = []
    for axis, sign in ((0, 1), (0, -1), (2, 1), (2, -1)):
        along = 2 - axis
        for k, t in enumerate(np.arange(lo[along] + 1.8, hi[along] - 1.4, 2.7)):
            for y in (lo[1] + 2.0, lo[1] + 4.7):
                if k % every:
                    continue
                corners = [(-0.55, -0.7), (0.55, -0.7), (0.55, 0.7), (-0.55, 0.7)]
                at = np.zeros((4, 3))
                at[:, along], at[:, 1] = [t + c[0] for c in corners], [y + c[1] for c in corners]
                at[:, axis] = hi[axis] + 5 if sign > 0 else lo[axis] - 5
                way = np.zeros((4, 3))
                way[:, axis] = -sign
                hit, ray, _ = mesh.ray.intersects_location(at, way, multiple_hits=False)
                if len(ray) < 4 or np.ptp(hit[:, axis]) > 0.02:
                    continue
                pts = hit[np.argsort(ray)]
                pts[:, axis] += sign * 0.04
                idx = np.array([[0, 1, 2], [0, 2, 3]])
                if np.cross(pts[1] - pts[0], pts[2] - pts[0])[axis] * sign < 0:
                    idx = idx[:, ::-1]
                out.append({"names": ["windows"], "pts": pts, "idx": idx, "color": np.array([0.33, 0.37, 0.42]),
                            "kind": "bulb", "paint": None})
    return out


# The real house's windows, by the room behind them, and the words that find that room in the house's own list.
WINDOWS = {"kitchen": ["kitchen"], "living": ["living"], "entry": ["entry", "foyer", "front"], "sunroom": ["sunroom"],
           "master": ["master", "primary"], "upstairs": ["upstairs"], "garage": ["garage", "apartment"]}
BEHIND = {"up1": "upstairs", "up2": "upstairs", "guestrm": "upstairs", "porch": "garage", "apartment": "garage"}
STANDS = (9.5, 5.6, 68.0)       # where the house's own zero is on the lot: its garage by the drive, its front to the street


def real_house(path: Path) -> list[dict[str, Any]]:
    got = json.loads(path.read_text())
    out = []
    for g in got["groups"]:
        at = g["k"][4:] if g["k"].startswith("win:") else None
        color = got["mats"][g["m"]].lstrip("#")
        mesh = trimesh.Trimesh(np.reshape(g["p"], (-1, 3)) + STANDS, np.reshape(g["i"], (-1, 3)), process=True)
        whole = [m for m in mesh.split(only_watertight=False)]
        for m in whole:
            if m.is_watertight:
                trimesh.repair.fix_normals(m)
            else:       # an open sheet is seen from both sides
                m.faces = np.concatenate([m.faces, m.faces[:, ::-1]])
        mesh = trimesh.util.concatenate([trimesh.Trimesh(m.vertices, m.faces, process=False) for m in whole])
        out.append({"names": ["house", BEHIND.get(at, at) if at else g["k"]], "pts": np.asarray(mesh.vertices),
                    "idx": np.asarray(mesh.faces), "kind": "bulb" if at else "", "paint": None,
                    "color": np.array([int(color[i:i + 2], 16) / 255 for i in (0, 2, 4)])})
    return out


def finer(part: dict[str, Any], box: np.ndarray) -> None:
    """The lawn round the house gets corners enough to show the light from its windows."""
    tri = part["pts"][part["idx"]]
    lo, hi = tri.min(1)[:, [0, 2]], tri.max(1)[:, [0, 2]]
    at = ((hi > box[:2] - 9) & (lo < box[2:] + 9)).all(1)
    if part["paint"] or not at.any():
        return
    v, f = trimesh.remesh.subdivide_to_size(part["pts"], part["idx"][at], 1.8, max_iter=12)
    part["idx"] = np.concatenate([part["idx"][~at], f + len(part["pts"])])
    part["pts"] = np.concatenate([part["pts"], v])


def hemisphere(n: int, seed: int = 4) -> np.ndarray:
    r = np.random.default_rng(seed)
    d = r.normal(size=(n, 3))
    return d / np.linalg.norm(d, axis=1, keepdims=True)


def free(scene: Any, at: np.ndarray, way: np.ndarray, far: np.ndarray | None = None) -> np.ndarray:
    """1 where nothing stands in the way."""
    out = np.ones(len(at), bool)
    if far is None:
        return ~scene.ray.intersects_any(at, way)
    hit, ray, _ = scene.ray.intersects_location(at, way, multiple_hits=False)
    out[ray] = np.linalg.norm(hit - at[ray], axis=1) >= far[ray] - 0.03
    return out


def bake(room: str, house: Path | None = None, out_: Path = OUT, rooms: Path = ROOMS) -> None:
    began = time.time()
    lot = room == "Property"
    parts, lights = read(room, rooms)
    about = json.loads((rooms / room / "devices.json").read_text())
    devices, inward = about["devices"], bool(about.get("inward"))     # inward: its walls have no outside to leave out
    links = json.loads((rooms / room / "hub-mapping.json").read_text())
    lamps = []
    for d in devices:
        ids = [e["id"] for e in links["devices"].get(d["name"], {}).get("entities", []) if e.get("id")]
        if ids and d["type"] in ("light", "media", "fireplace", "fan") and d["name"] not in NOT_LAMPS:
            lamps.append({"name": d["name"], "entities": ids, "nodes": d.get("light_nodes") or [],
                          "group": d.get("group_node") or d["name"], "at": d.get("position_m")})
    if house:
        parts = [p for p in parts if not any("massing" in x or x.startswith("tree_yard") for x in p["names"])]
        real = real_house(house)
        flat = np.concatenate([p["pts"] for p in real])[:, [0, 2]]
        for p in parts:
            if "terrain" in p["names"] or "field" in p["names"]:
                finer(p, np.concatenate([flat.min(0), flat.max(0)]))
                p["names"].append("fine")
        parts += real
        lamps = [{"name": k, "entities": [], "words": w, "nodes": [], "group": k, "at": STANDS} for k, w in WINDOWS.items()]
    elif lot:
        # The lot's house is plain blocks. At night its windows show that somebody is home: they follow the whole house.
        lamps.append({"name": "windows", "entities": [], "nodes": [], "group": "windows", "at": [18, 3, 66]})
        for name, few in (("house_massing_walls", 1), ("garage_massing_walls", 2)):
            parts += windows(next(p for p in parts if name in p["names"]), few)
    if len(lamps) > LAMPS:
        raise SystemExit(f"{room}: {len(lamps)} lamps, room for {LAMPS}")
    middle = np.concatenate([p["pts"] for p in parts if any(n.startswith(("floor_", "terrain")) for n in p["names"])])
    middle = (middle.min(0) + middle.max(0)) / 2

    verts, faces, normals, colors, own, sure = [], [], [], [], [], []
    solid_v, solid_f, count, solid = [], [], 0, 0
    stands: list[np.ndarray] = []       # what of it stands in the room, for a room whose walls are seen through from behind
    bulbs: dict[int, list[np.ndarray]] = {}
    for p in parts:
        lamp = next((i for i, la in enumerate(lamps) if la["group"] in p["names"] or la["name"] in p["names"]), -1)
        shines = lamp >= 0 and p["kind"] in ("bulb", "shade", "screen", "led")
        fine = lot and ("fine" in p["names"] or not any(x in ("ground", "paving") for x in p["names"]))      # trees and house are plain already
        v, f = (p["pts"], p["idx"]) if fine else lighten(p, 0.4 if lot else 1.0)
        tri = v[f]
        n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        big = np.linalg.norm(n, axis=1)
        f, n, big, tri = f[big > 1e-7], n[big > 1e-7], big[big > 1e-7], tri[big > 1e-7]
        n = n / big[:, None]
        if not len(f):
            continue
        if not shines:
            solid_v.append(v)
            solid_f.append(f + solid)
            if "walls" not in p["names"]:
                stands.append(f + solid)
            solid += len(v)
        else:
            bulbs.setdefault(lamp, []).append(tri.mean(1) + (n * 0.5 if lot else 0))
        if lamp >= 0 and HANGING.search(lamps[lamp]["name"]):
            continue        # there is no ceiling to hold them: they shine, but aren't drawn
        if any(x.startswith("wall_") for x in p["names"]) and not lot and not inward:
            # The outside of a wall is left out, so turning the house never puts a wall in front of the room.
            away = tri.mean(1) - middle
            out = (n[:, 0] * away[:, 0] + n[:, 2] * away[:, 2]) > 0.05
            f = f[~(out & (np.abs(n[:, 1]) < 0.5))]
        # what looks straight down (an underside) is never seen from above
        tri = v[f]
        n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)
        f = f[(n[:, 1] > -0.7) | shines]
        if not len(f):
            continue
        uv = None
        if p["paint"] is not None and lot:
            near = trimesh.proximity.cKDTree(p["pts"])
            uv = p["paint"][0][near.query(v)[1]]
        cut = not lot and np.ptp(v, axis=0).max() > 1.2 and np.sort(np.ptp(v, axis=0))[1] > 0.3
        v2, f2 = trimesh.remesh.subdivide_to_size(v, f, CELL, max_iter=12) if cut else (v, f)
        soft = trimesh.graph.smooth_shade(trimesh.Trimesh(v2, f2, process=True), angle=0.7)
        v2, f2, n2 = np.asarray(soft.vertices), np.asarray(soft.faces), np.asarray(soft.vertex_normals)
        c = np.tile(p["color"], (len(v2), 1))
        if uv is not None:
            u = uv[trimesh.proximity.cKDTree(v).query(v2)[1]]
            pic = p["paint"][1]
            c = pic[((1 - u[:, 1]) % 1 * (pic.shape[0] - 1)).astype(int), (u[:, 0] % 1 * (pic.shape[1] - 1)).astype(int)]
        verts.append(v2)
        faces.append(f2 + count)
        normals.append(n2)
        colors.append(c)
        sure.append(np.full(len(v2), "house" in p["names"]))
        own.append(np.full(len(v2), lamp if shines else -1))
        count += len(v2)

    v, f = np.concatenate(verts), np.concatenate(faces)
    n, c, o = np.concatenate(normals), np.concatenate(colors), np.concatenate(own)
    scene = trimesh.Trimesh(np.concatenate(solid_v), np.concatenate(solid_f), process=False)
    start = v + n * 0.012

    # shade: how much of the sky over the open house each corner sees, a little brighter from one side
    ways = hemisphere(72 if not lot else 40)
    # Nothing hides the back of a bookcase from someone outside a wall that is only drawn from inside.
    bare = trimesh.Trimesh(scene.vertices, np.concatenate(stands), process=False) if inward else None
    seen, total, behind = np.zeros(len(v)), np.zeros(len(v)), np.zeros(len(v))
    for d in ways:
        d = np.where([False, d[1] < 0, False], -d, d)
        cos = np.clip(n @ d, 0, 1)
        at = cos > 0.02
        got = np.zeros(len(v))
        got[at] = free(scene, start[at], np.tile(d, (at.sum(), 1)))
        seen += got * cos
        if bare is not None:
            got[at] = free(bare, start[at], np.tile(d, (at.sum(), 1)))
            behind += got * cos
        total += cos
    sky = np.maximum(seen, 0.45 * behind) / np.maximum(total, 1e-6)
    f = f[(sky[f] > 0.015).any(1) | np.concatenate(sure)[f[:, 0]] | (o[f[:, 0]] >= 0)]      # never seen, from anywhere above
    used, f = np.unique(f, return_inverse=True)
    f = f.reshape(-1, 3)
    v, n, c, o, start, sky = v[used], n[used], c[used], o[used], start[used], sky[used]
    facing = 0.86 + 0.14 * (n @ np.array([-0.45, 0.75, 0.48]))
    shade = np.clip((0.22 + 0.78 * sky) * facing, 0, 1)

    # each lamp: its bulbs as a handful of points, what they reach, and a little off the walls everywhere
    shares = np.zeros((len(v), LAMPS))
    rng = np.random.default_rng(7)
    for i, la in enumerate(lamps):
        spots = [lights[x] for x in la["nodes"] if x in lights]
        glow = np.concatenate(bulbs[i]) if i in bulbs else np.zeros((0, 3))
        if len(glow):
            spots = list(glow[rng.choice(len(glow), min(len(glow), 14), replace=False)]) + spots
        if not spots:
            spots = [np.array(la["at"], float)]
        got = np.zeros(len(v))
        for s in spots:
            s = s - np.array([0, 0.06, 0]) if HANGING.search(la["name"]) else s
            to = s - start
            far = np.linalg.norm(to, axis=1)
            way = to / np.maximum(far[:, None], 1e-6)
            cos = np.clip((n * way).sum(1), 0, 1)
            power = (cos * 0.92 + 0.08) / (far ** 2 + 0.35)
            at = power > 0.004
            clear = np.zeros(len(v))
            clear[at] = free(scene, start[at], way[at], far[at])
            got += power * clear
        got /= len(spots)
        if lot:
            got = got * 5       # a window lights the lawn before it, not the street
        else:
            got = got / (np.percentile(got[got > 0], 97) if (got > 0).any() else 1) + 0.10 * shade
        got[o == i] = 1.0
        shares[:, i] = np.clip(got, 0, 1) ** 0.5       # kept as a root, so dim places have steps too

    lit = o >= 0
    if not lot:
        c = np.where(lit[:, None], np.clip(c * 0.6 + 0.4, 0, 1), c)
    elif house:
        c = np.where(lit[:, None], c * 0.45 + 0.45, c)
    floor = v if not lot else np.concatenate([p["pts"] for p in parts if "ground" in p["names"]] or [v])
    lo, hi = floor.min(0), floor.max(0)
    # where each device hangs, so its mark on the map sits on the thing itself
    spots_: dict[str, list[float]] = {}
    for d in devices:
        ids = [e["id"] for e in links["devices"].get(d["name"], {}).get("entities", []) if e.get("id")]
        nodes = [lights[x] for x in d.get("light_nodes") or [] if x in lights]
        for k, e in enumerate(ids):
            at = nodes[k * len(nodes) // len(ids)] if len(nodes) >= len(ids) > 1 else \
                np.array(d["position_m"], float) + [0.5 * (k - (len(ids) - 1) / 2), 0, 0]
            spots_[e] = [round(float(x), 2) for x in at]
    blocks = [p["pts"] for p in parts if any("massing" in x or x == "house" for x in p["names"])]
    extra = {}
    if lot:
        b = np.concatenate(blocks)
        extra = {"house": [round(float(x), 2) for x in (b[:, 0].min(), b[:, 2].min(), b[:, 0].max(), b[:, 2].max())]}
    body = pack(v, f, np.round(np.clip(c, 0, 1) * 255), np.round(shade * 255), np.round(shares * 255), o)
    slug = links["room_id"]
    out_.mkdir(exist_ok=True)
    (out_ / f"{slug}.bin").write_bytes(body)
    view = next(r for r in json.loads((rooms / "catalog.json").read_text())["rooms"] if r["id"] in (
        room, slug, {"basement_main_room": "movie_room", "dylans": "basement_bedroom"}.get(slug)))["views"]["dollhouse"]
    (out_ / f"{slug}.json").write_text(json.dumps({
        "room": slug, "floor": [round(float(x), 2) for x in (lo[0], lo[2], hi[0], hi[2])],
        "height": round(float(v[:, 1].max()), 2), "view": view, **extra, **({"turn": 0} if inward else {}), "spots": spots_,
        "lamps": [{"name": la["name"], "entities": la["entities"], **({"words": la["words"]} if "words" in la else {}),
                   "color": "#%02x%02x%02x" % COLORS.get(la["name"], LAMP_COLOR)} for la in lamps]}, indent=1) + "\n")
    print(f"{slug}: {len(v)} corners, {len(f)} triangles, {len(body) // 1024} KB, {len(lamps)} lamps, "
          f"{time.time() - began:.0f} s")


if __name__ == "__main__":
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("names", nargs="*", metavar="room")
    ask.add_argument("--rooms", type=Path, default=ROOMS, help="a folder like ios/Rooms, such as pack.py's (private)")
    ask.add_argument("--house", type=Path, help="the real house, for Property (private)")
    ask.add_argument("--out", type=Path, default=OUT)
    said = ask.parse_args()
    if said.house and said.out.resolve().is_relative_to(ROOT):
        ask.error("the real house's shape is private: give an --out outside this repository")
    if said.rooms != ROOMS and said.out == OUT:
        ask.error("--out too: rooms from elsewhere don't go among the hub's own")
    for name in said.names or sorted(p.parent.name for p in said.rooms.glob("*/devices.json")):
        bake(name, said.house if name == "Property" else None, said.out, said.rooms)
