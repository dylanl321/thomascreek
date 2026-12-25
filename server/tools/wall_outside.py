"""Draw the outside of the house for the wall tablets, one picture per light, from the hub's own 3D model of it.

Like `tools/wall_house.py`, for the picture a tablet shows while nobody is near: the house in its garden with nothing on,
the same in snow, one picture for each place the sun can stand, one for each window with a light behind it, and one for
the lights along the eaves. For the flight up to a room's window there is a second set per window, drawn through a
longer lens from the same spot, so growing one picture into the other looks like moving closer.

Neither the model nor these pictures belong in the repository: they are of a real house, and the repository is public.
The result goes in the hub's data folder as `wall_house/outside/` (docs/wall-idle.md).

    /tmp/bv/bin/python tools/wall_outside.py house-model-web.json rooms.json OUT [--test]
    /tmp/bv/bin/python tools/wall_outside.py house-model-web.json rooms.json OUT --shape    (only `shape`, a minute)

`rooms.json` says which hub room is behind which window: {"win:kitchen": "kitchen", ...}. A window it doesn't name
still lights with the house. `"fly": [...]` names the windows a tablet can fly to.
"""

from __future__ import annotations

import json
import math
import random
import sys
from pathlib import Path
from typing import Any

import bpy
import numpy as np
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wall_house import SUN_OUT, blender, save, settings, shot, sky, snow, spot, sun  # noqa: E402

SIZE = (1440, 900)
CLOSER = 5                      # how much longer the second lens is
CLOSE_SIZE = (880, 550)
GROUND = -5.05
SLICES = 144
EYE = {"yaw": -0.32, "pitch": 0.15, "far": 50.0, "target": (-2.2, -0.6, 0.0), "half": 0.29}


def linear(colour: str) -> tuple[float, float, float, float]:
    r, g, b = (((int(colour[i:i + 2], 16) / 255) + 0.055) / 1.055 for i in (1, 3, 5))
    return (r ** 2.4, g ** 2.4, b ** 2.4, 1.0)


def paint(name: str, colour: tuple[float, float, float, float], rough: float = 0.8, metal: float = 0.0) -> Any:
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    n = m.node_tree.nodes["Principled BSDF"]
    n.inputs["Base Color"].default_value = colour
    n.inputs["Roughness"].default_value = rough
    n.inputs["Metallic"].default_value = metal
    return m


def solid(name: str, points: list[Any], faces: list[Any], material: Any) -> Any:
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([blender(p) for p in points], [], faces)
    mesh.materials.append(material)
    o = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(o)
    return o


def noise(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    def h(a: np.ndarray, b: np.ndarray) -> np.ndarray:
        v = np.sin(a * 12.9 + b * 78.2) * 43758.5
        return v - np.floor(v)
    i, j = np.floor(x), np.floor(y)
    f, g = x - i, y - j
    f, g = f * f * (3 - 2 * f), g * g * (3 - 2 * g)
    return ((h(i, j) * (1 - f) + h(i + 1, j) * f) * (1 - g) + (h(i, j + 1) * (1 - f) + h(i + 1, j + 1) * f) * g)


def garden() -> None:
    """Lawn, drive, path and creek as one painted ground, and pines behind and beside the house."""
    n, half = 2400, 75.0
    x, z = np.meshgrid(np.linspace(-half, half, n), np.linspace(-half, half, n))

    def step(a: float, b: float, v: np.ndarray) -> np.ndarray:
        t = np.clip((v - a) / (b - a), 0, 1)
        return t * t * (3 - 2 * t)

    def box(cx: Any, cz: Any, bx: float, bz: float) -> np.ndarray:
        a, b = np.abs(x - cx) - bx, np.abs(z - cz) - bz
        return np.hypot(np.maximum(a, 0), np.maximum(b, 0)) + np.minimum(np.maximum(a, b), 0)

    much = noise(x * 0.35, z * 0.35) * 0.6 + noise(x * 1.7, z * 1.7) * 0.25 + noise(x * 9, z * 9) * 0.15
    lawn = np.array([0.055, 0.092, 0.034]) + much[..., None] * np.array([0.05, 0.062, 0.026])
    creek = np.abs(z - (22 + np.sin(x * 0.09) * 3.4 + np.sin(x * 0.23 + 1) * 0.9)) - 1.7 - np.sin(x * 0.31) * 0.35
    drive = np.minimum(box(7.8, 5.5, 3, 7), box(37, 12.6 + np.sin((x - 8) * 0.07) * 1.5, 32, 1.5)) - 0.6
    path = box(-8.7 + np.sin((z - 8) * 0.5) * 0.7, 11, 0.7, 3.4) - 0.1
    for edge, soft, colour in ((np.minimum(drive, path), 0.12, (0.21, 0.205, 0.19)), (creek - 0.25, 0.7, (0.12, 0.10, 0.075))):
        k = (1 - step(0, soft, edge))[..., None]
        lawn = lawn * (1 - k) + np.array(colour) * (0.85 + 0.3 * much[..., None]) * k
    img = bpy.data.images.new("ground", n, n, float_buffer=True)
    img.colorspace_settings.name = "Non-Color"
    img.pixels.foreach_set(np.dstack([lawn, np.ones((n, n))]).astype(np.float32).ravel())
    m = paint("ground", (1, 1, 1, 1), 0.95)
    tree = m.node_tree
    tex, at, scale = (tree.nodes.new(k) for k in ("ShaderNodeTexImage", "ShaderNodeNewGeometry", "ShaderNodeMapping"))
    tex.image, tex.extension = img, "EXTEND"
    scale.inputs["Location"].default_value = (0.5, 0.5, 0)
    scale.inputs["Scale"].default_value = (0.5 / half, -0.5 / half, 1)           # Blender's y is the model's -z
    tree.links.new(at.outputs["Position"], scale.inputs["Vector"])
    tree.links.new(scale.outputs["Vector"], tex.inputs["Vector"])
    tree.links.new(tex.outputs["Color"], tree.nodes["Principled BSDF"].inputs["Base Color"])
    r = 400.0
    solid("ground", [(-r, GROUND, -r), (r, GROUND, -r), (r, GROUND, r), (-r, GROUND, r)], [(0, 1, 2, 3)], m)
    # the creek: a strip of still water a hand above the bank's paint
    xs = np.linspace(-half, half, 160)
    mid = 22 + np.sin(xs * 0.09) * 3.4 + np.sin(xs * 0.23 + 1) * 0.9
    wide = 1.7 + np.sin(xs * 0.31) * 0.35
    pts = [(a, GROUND + 0.02, b - c) for a, b, c in zip(xs, mid, wide, strict=True)]
    pts += [(a, GROUND + 0.02, b + c) for a, b, c in zip(xs, mid, wide, strict=True)]
    k = len(xs)
    solid("river", pts, [(i, i + 1, k + i + 1, k + i) for i in range(k - 1)], paint("river", (0.03, 0.05, 0.055, 1), 0.08))
    dice = random.Random(7)
    needles = [paint(f"pine{i}", (0.018 + 0.006 * i, 0.048 + 0.012 * i, 0.028 + 0.004 * i, 1), 0.95) for i in range(3)]
    places = [(-27, -9), (-31, -2), (-24, -15), (-15, -17), (-33, 7), (-29, 15), (33, -8), (36, 3), (-38, -12)]
    for _ in range(1500):
        a, far = dice.uniform(-math.pi * 0.62, math.pi * 0.62), 26 + 110 * dice.random() ** 1.3
        px, pz = math.sin(a) * far, -math.cos(a) * far
        if pz > -14 and (abs(px) < 34 or pz > 8):
            continue
        places.append((px, pz))
    kinds = []
    for _ in range(9):              # nine trees, planted many times
        px = pz = 0.0
        tall, points, faces = 12.0, [], []
        for s in range(6):
            low, wide_at = tall * (0.08 + s * 0.145), tall * 0.2 * (1 - s * 0.145)
            base = len(points)
            for c in range(12):
                a = c / 12 * math.tau + s
                w = wide_at * (1 if c % 2 else 0.72) * dice.uniform(0.9, 1.1)
                points.append((px + math.cos(a) * w, GROUND + low - (0.25 if c % 2 else 0), pz + math.sin(a) * w))
            points.append((px, GROUND + low + tall * 0.27, pz))
            faces += [(base + c, base + (c + 1) % 12, base + 12) for c in range(12)]
        kinds.append(solid("pine", points, faces, dice.choice(needles)))
    for px, pz in places:
        o = bpy.data.objects.new("pine", dice.choice(kinds).data)
        bpy.context.scene.collection.objects.link(o)
        size = dice.uniform(0.65, 1.25)
        o.scale, o.rotation_euler = (size, size, size), (0, 0, dice.uniform(0, math.tau))
        o.location = blender((px, GROUND * (1 - size), pz))
    for o in kinds:
        bpy.data.objects.remove(o)


def build(model: dict[str, Any]) -> tuple[dict[str, Any], list[Any]]:
    """The house itself: its windows by name, and the bulbs along the eaves."""
    looks = {k: paint(k, linear(v), 0.12 if "window" in k or k == "warmglass" else 0.45 if "metal" in k else 0.85)
             for k, v in model["mats"].items()}
    windows = {}
    for g in model["groups"]:
        p = g["p"]
        o = solid(g.get("k") or g["m"], [p[i:i + 3] for i in range(0, len(p), 3)],
                  [tuple(g["i"][i:i + 3]) for i in range(0, len(g["i"]), 3)], looks[g["m"]])
        if (g.get("k") or "").startswith("win:"):
            o.data.materials[0] = looks[g["m"]].copy()
            windows[g["k"]] = o
    bulb, bulbs = paint("bulb", (0.3, 0.3, 0.3, 1), 0.3), []
    for line in model.get("lines") or []:
        a, b = Vector(line[:3]), Vector(line[3:])
        for i in range(max(2, int((b - a).length / 0.45))):
            at = a.lerp(b, i / max(1, int((b - a).length / 0.45) - 1))
            bpy.ops.mesh.primitive_ico_sphere_add(radius=0.055, subdivisions=1, location=blender(at + Vector((0, -0.05, 0.08))))
            o = bpy.context.object
            o.data.materials.append(bulb)
            bulbs.append(o)
    return windows, bulbs


def glow(material: Any, strength: float) -> None:
    n = next(n for n in material.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    n.inputs["Emission Color"].default_value = (1, 1, 1, 1)
    n.inputs["Emission Strength"].default_value = strength


def falls(window: Any) -> list[Any]:
    """The light a window throws on the wall and the lawn in front of it."""
    at = [window.matrix_world @ v.co for v in window.data.vertices]
    lo, hi = (Vector([f(p[i] for p in at) for i in range(3)]) for f in (min, max))
    made = []
    for k in range(3):
        light = bpy.data.lights.new("spill", "POINT")
        light.energy, light.shadow_soft_size = 45, 0.5
        o = bpy.data.objects.new("spill", light)
        o.location = (lo.x + (hi.x - lo.x) * (k + 0.5) / 3, lo.y - 0.9, (lo.z + hi.z) / 2)
        o.visible_camera = o.visible_glossy = False
        bpy.context.scene.collection.objects.link(o)
        made.append(o)
    return made


def eye() -> None:
    """Where the picture is taken from."""
    s = bpy.context.scene
    cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
    s.collection.objects.link(cam)
    t = Vector(EYE["target"])
    away = Vector((math.sin(EYE["yaw"]) * math.cos(EYE["pitch"]), math.sin(EYE["pitch"]), math.cos(EYE["yaw"]) * math.cos(EYE["pitch"])))
    cam.location = blender(t + away * EYE["far"])
    cam.rotation_euler = (blender(t) - cam.location).to_track_quat("-Z", "Y").to_euler()
    cam.data.sensor_fit, cam.data.angle, cam.data.clip_end = "VERTICAL", 2 * EYE["half"], 1000
    s.camera = cam
    bpy.context.view_layer.update()


def shape() -> dict[str, list[float]]:
    """Where things stand in the picture, in SLICES columns from left to right, as a part of its height from the top: the
    treetops, the roofs, the foot of the house and the two banks of the creek (1 where there is none). The tablet lays
    the clock and the words out by it. Called last: only the house is left standing."""
    s = bpy.context.scene
    s.render.use_border, s.cycles.samples, s.cycles.use_denoising = False, 4, False
    s.render.resolution_x, s.render.resolution_y = SIZE

    def edges(only: str | None) -> tuple[np.ndarray, np.ndarray]:
        for o in s.objects:
            what = o.name.split(".")[0]
            o.hide_render = what in ("ground", "river", "pine") if only is None else what != only
        on = shot()[..., 3] > 0.5
        high = np.where(on.any(0), on.argmax(0), SIZE[1])
        low = np.where(on.any(0), SIZE[1] - on[::-1].argmax(0), SIZE[1])
        each = SIZE[0] // SLICES
        return high.reshape(SLICES, each).min(1) / SIZE[1], low.reshape(SLICES, each).max(1) / SIZE[1]
    roof, foot = edges(None)
    (trees, _), (far, near) = edges("pine"), edges("river")
    named = {"trees": np.minimum(trees, roof), "roof": roof, "foot": foot, "far_bank": far, "near_bank": near}
    return {k: [round(float(y), 4) for y in v] for k, v in named.items()}


def main(model: str, rooms: str, out: str, *more: str) -> None:
    test = "--test" in more
    behind = json.loads(Path(rooms).read_text())
    where = Path(out)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    settings((640, 400) if test else SIZE, 12 if test else 20)
    windows, bulbs = build(json.loads(Path(model).read_text()))
    garden()
    s = bpy.context.scene
    eye()
    if "--shape" in more:           # the pictures stay as they are
        told = json.loads((where / "outside.json").read_text())
        (where / "outside.json").write_text(json.dumps({**told, "shape": shape()}) + "\n")
        return

    middle = {k: spot(sum((o.matrix_world @ v.co for v in o.data.vertices), Vector()) / len(o.data.vertices))
              for k, o in windows.items()}
    body: dict[str, Any] = {"suns": [{"file": f"sun{i}", "turn": a, "height": b} for i, (a, b) in enumerate(SUN_OUT)],
                            "windows": [{"file": f"w{i}", "room": behind.get(k), "at": middle[k]}
                                        for i, k in enumerate(windows)], "fly": [], "closer": CLOSER}

    def light(folder: Path, only: str | None) -> None:
        sky(1.0)
        save(folder / "day.webp", shot(), 1.25, alpha=True)
        sky(0.0)
        for i, (a, b) in enumerate(SUN_OUT):
            o = sun(a, b, False)
            save(folder / f"sun{i}.webp", shot(), 0.85)
            bpy.data.objects.remove(o)
        for i, (k, w) in enumerate(windows.items()):
            if only in (None, k):
                glow(w.data.materials[0], 1.1)
                spill = falls(w)
                save(folder / f"w{i}.webp", shot(), 1.0)
                glow(w.data.materials[0], 0.0)
                for o in spill:
                    bpy.data.objects.remove(o)
        glow(bulbs[0].data.materials[0], 60.0)
        save(folder / "eaves.webp", shot(), 1.0)
        glow(bulbs[0].data.materials[0], 0.0)

    light(where, None)
    s.render.resolution_x, s.render.resolution_y = (v * CLOSER for v in ((400, 250) if test else CLOSE_SIZE))
    s.render.use_border = s.render.use_crop_to_border = True
    for k in behind.get("fly") or []:
        x, y = (min(1 - 0.5 / CLOSER, max(0.5 / CLOSER, v)) for v in middle[k])
        s.render.border_min_x, s.render.border_max_x = x - 0.5 / CLOSER, x + 0.5 / CLOSER
        s.render.border_min_y, s.render.border_max_y = 1 - y - 0.5 / CLOSER, 1 - y + 0.5 / CLOSER
        name = f"near{len(body['fly'])}"
        light(where / name, k)
        body["fly"].append({"folder": name, "room": behind.get(k), "file": f"w{list(windows).index(k)}", "at": [round(x, 4), round(y, 4)]})
        print("near", name, flush=True)
    snow()
    sky(1.0)
    for i, f in enumerate(body["fly"]):
        x, y = f["at"]
        s.render.border_min_x, s.render.border_max_x = x - 0.5 / CLOSER, x + 0.5 / CLOSER
        s.render.border_min_y, s.render.border_max_y = 1 - y - 0.5 / CLOSER, 1 - y + 0.5 / CLOSER
        save(where / f"near{i}" / "snow.webp", shot(), 1.25, alpha=True)
    s.render.use_border = False
    s.render.resolution_x, s.render.resolution_y = (640, 400) if test else SIZE
    save(where / "snow.webp", shot(), 1.25, alpha=True)
    body["shape"] = shape()
    (where / "outside.json").write_text(json.dumps(body) + "\n")
    print("drawn", sum(f.stat().st_size for f in where.rglob("*.*")) // 1024, "KB")


if __name__ == "__main__":
    main(*sys.argv[1:])
