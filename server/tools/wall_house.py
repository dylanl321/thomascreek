"""Draw the house's rooms for the wall tablets, one picture per light (hub/wallhouse.py shows them).

The models are the ones the iPhone app draws (`ios/Rooms`). A wall tablet is too slow to light a room in 3D, so the room
is lit here once: a picture of the room with nothing on, one of daylight, one for each place the sun can stand, and one
for each lamp holding only what that lamp adds. Light adds up, so a tablet that lays them over each other, each as
strong as its lamp really is, shows the room as it is now, with soft shadows no tablet could work out.

Needs Blender's module, which the hub itself does not (Python 3.11):

    python3.11 -m venv /tmp/bv && /tmp/bv/bin/pip install bpy==4.5.18 pillow numpy
    /tmp/bv/bin/python tools/wall_house.py [room ...]        writes hub/wall_house/<room>/*.webp and room.json
"""

from __future__ import annotations

import json
import math
import sys
import tempfile
from pathlib import Path
from typing import Any

import bpy
import numpy as np
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector
from PIL import Image

HERE = Path(__file__).resolve().parents[1]
ROOMS = HERE.parent / "ios" / "Rooms"
OUT = HERE / "hub" / "wall_house"
SIZE = (1200, 900)
SAMPLES = 48
HIDE = {"glow", "cone", "flame", "embers"}        # painted-on light in the phone's model; here the light is real
NOT_DRAWN = ("glow_", "exterior", "light_cone", "projector_beam", "cat_spot", "pet_cat_body", "pet_cat_head", "pet_cat_tail",
             "pet_cat_ear", "recessed_light_")       # downlights with no ceiling to sit in would hang in the air
# Where the sun stands in each sun picture. In a room: degrees from straight at the windows, and how high. Over the
# garden (tools/wall_outside.py): the compass, and how high. The hub takes the nearest to where the sun really is.
SUN_IN = [(-60, 12), (-30, 20), (0, 28), (30, 20), (60, 12), (-45, 48), (0, 58), (45, 48)]
SUN_OUT = [(80, 7), (112, 16), (140, 28), (180, 33), (220, 28), (248, 16), (280, 7), (115, 50), (180, 70), (245, 50)]


def blender(p: Any) -> Vector:
    """A place in the model (y up) as Blender has it (z up)."""
    return Vector((p[0], -p[2], p[1]))


def family(o: Any) -> list[str]:
    """This part's name and those of everything it belongs to: the importer calls every mesh "mesh"."""
    names = []
    while o:
        names.append(o.name)
        o = o.parent
    return names


def load(room: dict[str, Any]) -> dict[str, Any]:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.wm.usd_import(filepath=str(ROOMS / room["model"]), import_lights=False, import_cameras=False,
                          merge_parent_xform=False)
    looks = json.loads((ROOMS / room["appearance"]).read_text())
    for o in bpy.data.objects:
        up = family(o)
        if any(((looks.get("nodes") or {}).get(n) or {}).get("kind") in HIDE or n.startswith(NOT_DRAWN)
               or (n.startswith("pet_cat_pose_") and not n.startswith("pet_cat_pose_sleep")) for n in up):
            o.hide_render = True
    for m in bpy.data.materials:
        for n in (m.node_tree.nodes if m.node_tree else []):
            if n.type == "BSDF_PRINCIPLED":
                for link in list(n.inputs["Emission Color"].links):
                    m.node_tree.links.remove(link)
                n.inputs["Emission Strength"].default_value = 0.0
                if n.inputs["Alpha"].default_value < 0.5:       # glass: let the light through
                    n.inputs["Transmission Weight"].default_value = 1.0
                    n.inputs["Roughness"].default_value = 0.05
    return looks


def camera(view: dict[str, Any]) -> None:
    cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
    bpy.context.scene.collection.objects.link(cam)
    cam.location = blender(view["position"])
    cam.rotation_euler = (blender(view["target"]) - cam.location).to_track_quat("-Z", "Y").to_euler()
    cam.data.sensor_fit = "VERTICAL"
    cam.data.angle = math.radians(view["fov"])
    cam.data.clip_end = 1000
    bpy.context.scene.camera = cam
    bpy.context.view_layer.update()
    frame(cam)


def frame(cam: Any) -> None:
    """Step back along the same line until the whole room is in the picture, and put it in the middle."""
    points = [o.matrix_world @ Vector(c) for o in bpy.data.objects if o.type == "MESH" and not o.hide_render
              for c in o.bound_box]
    turn = cam.matrix_world.to_3x3().inverted()
    size = bpy.context.scene.render
    up = math.tan(cam.data.angle / 2) * 0.96
    side = up * size.resolution_x / size.resolution_y
    p = [turn @ q for q in points]                   # seen from the camera: x right, y up, -z ahead
    # the nearest place whose view holds every point: one plane per edge of the picture
    right = max(q.x + side * q.z for q in p)
    left = min(q.x - side * q.z for q in p)
    top = max(q.y + up * q.z for q in p)
    low = min(q.y - up * q.z for q in p)
    z = max((right - left) / (2 * side), (top - low) / (2 * up))
    cam.location = cam.matrix_world.to_3x3() @ Vector(((right + left) / 2, (top + low) / 2, z))
    print("  room", [round(min(q[i] for q in points), 1) for i in range(3)],
          [round(max(q[i] for q in points), 1) for i in range(3)])


def settings(size: tuple[int, int], samples: int) -> None:
    s = bpy.context.scene
    s.render.engine = "CYCLES"
    s.cycles.device = "CPU"
    s.cycles.samples = samples
    s.cycles.use_denoising = True
    s.cycles.denoiser = "OPENIMAGEDENOISE"
    s.cycles.max_bounces = 6
    s.cycles.caustics_reflective = s.cycles.caustics_refractive = False
    s.render.use_persistent_data = True
    s.render.film_transparent = True
    s.render.resolution_x, s.render.resolution_y = size
    s.render.image_settings.file_format = "OPEN_EXR"
    s.render.image_settings.color_mode = "RGBA"
    s.render.image_settings.color_depth = "16"
    s.world = bpy.data.worlds.new("world")
    s.world.use_nodes = True


def sky(strength: float, colour: tuple[float, float, float] = (1, 1, 1)) -> None:
    bg = bpy.context.scene.world.node_tree.nodes["Background"]
    bg.inputs["Color"].default_value = (*colour, 1)
    bg.inputs["Strength"].default_value = strength


def shot() -> np.ndarray:
    with tempfile.TemporaryDirectory() as d:
        bpy.context.scene.render.filepath = f"{d}/a.exr"
        bpy.ops.render.render(write_still=True)
        img = bpy.data.images.load(f"{d}/a.exr")
        w, h = img.size
        px = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(px)
        bpy.data.images.remove(img)
    return px.reshape(h, w, 4)[::-1]


def tone(rgb: np.ndarray, exposure: float = 1.0) -> np.ndarray:
    """Straight in the dark, a soft shoulder in the light, then the screen's own curve."""
    x = np.clip(rgb * exposure, 0, None)
    x = np.where(x < 0.6, x, 0.6 + 0.4 * (1 - np.exp(-(x - 0.6) / 0.4)))
    return np.where(x < 0.0031308, x * 12.92, 1.055 * x ** (1 / 2.4) - 0.055)


def save(name: Path, px: np.ndarray, exposure: float, alpha: bool = False) -> int:
    name.parent.mkdir(parents=True, exist_ok=True)
    a = np.clip(px[..., 3:4], 0, 1)
    rgb = tone(px[..., :3] / np.maximum(a, 1e-3) if alpha else px[..., :3], exposure)
    out = np.concatenate([rgb, a], axis=2) if alpha else rgb
    Image.fromarray((np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8), "RGBA" if alpha else "RGB").save(
        name, quality=80, method=6)
    return name.stat().st_size


def lamps(looks: dict[str, Any], device: dict[str, Any]) -> list[Any]:
    """This lamp's lights, where the model has them."""
    made = []
    for node in device.get("light_nodes") or []:
        at, how = bpy.data.objects.get(node), looks["lights"].get(node)
        if at is None or how is None:
            continue
        spot = how["type"] == "spot"
        light = bpy.data.lights.new("lamp", "SPOT" if spot else "POINT")
        light.energy = how["intensity"] * (45 if spot else 25)
        light.shadow_soft_size = 0.05
        if spot:
            light.spot_size = math.radians(min(170, 2 * how["outer_deg"]))
            light.spot_blend = 0.8
        o = bpy.data.objects.new("lamp", light)
        o.visible_camera = o.visible_glossy = False
        bpy.context.scene.collection.objects.link(o)
        m = at.matrix_world
        o.location = m.translation
        # a glTF light shines along its own -Z, as Blender's does; the importer keeps the node's turn
        o.rotation_euler = m.to_euler()
        if spot:            # out of the fitting it sits in
            o.location += (m.to_3x3() @ Vector((0, 0, -1))).normalized() * 0.15
        made.append(o)
    return made


def glowing(looks: dict[str, Any], device: dict[str, Any], on: bool) -> None:
    """The bulbs and shades themselves."""
    for node in device.get("mesh_nodes") or []:
        how = looks["nodes"].get(node) or {}
        o = bpy.data.objects.get(node)
        for c in ([o, *o.children_recursive] if o else []):
            c.visible_shadow = not on           # a lamp doesn't stand in its own light
        if how.get("kind") not in ("bulb", "shade", "led", "screen", "flame") or not how.get("strength"):
            continue
        for c in ([o, *o.children_recursive] if o else []):
            if how["kind"] == "flame":
                c.hide_render = not on
            for slot in getattr(c, "material_slots", []):
                if on and slot.material:
                    slot.link = "OBJECT"
                    m = slot.material = (slot.material or c.data.materials[0]).copy()
                    for n in m.node_tree.nodes:
                        if n.type == "BSDF_PRINCIPLED":
                            n.inputs["Emission Color"].default_value = (1, 1, 1, 1)
                            n.inputs["Emission Strength"].default_value = 1.6 if how["kind"] != "shade" else 0.9
                elif not on:
                    slot.link = "DATA"


def sun(turn: float, height: float, facing_x: bool) -> Any:
    """The sun, `turn` from straight at the windows (which look out along +X), or by the compass (north is -Z)."""
    up = math.radians(height)
    a = math.radians(turn)
    x, z = (math.cos(a), math.sin(a)) if facing_x else (math.sin(a), -math.cos(a))
    at = blender((x * math.cos(up), math.sin(up), z * math.cos(up)))
    light = bpy.data.lights.new("sun", "SUN")
    light.energy = 5.0
    light.angle = math.radians(1.2)
    o = bpy.data.objects.new("sun", light)
    bpy.context.scene.collection.objects.link(o)
    o.rotation_euler = at.to_track_quat("Z", "Y").to_euler()        # shines from there
    return o


def shell() -> list[Any]:
    """The walls and ceiling the cutaway leaves out, seen by the sun only: it comes in through the windows."""
    points = [o.matrix_world @ Vector(c) for o in bpy.data.objects if o.type == "MESH" and not o.hide_render
              for c in o.bound_box]
    lo = Vector([min(p[i] for p in points) - 0.05 for i in range(3)])
    hi = Vector([max(p[i] for p in points) + 0.05 for i in range(3)])
    faces = [((lo.x, lo.y, hi.z), (hi.x, lo.y, hi.z), (hi.x, hi.y, hi.z), (lo.x, hi.y, hi.z)),
             ((lo.x, lo.y, lo.z), (lo.x, hi.y, lo.z), (lo.x, hi.y, hi.z), (lo.x, lo.y, hi.z)),
             ((lo.x, lo.y, lo.z), (hi.x, lo.y, lo.z), (hi.x, lo.y, hi.z), (lo.x, lo.y, hi.z)),
             ((lo.x, hi.y, lo.z), (hi.x, hi.y, lo.z), (hi.x, hi.y, hi.z), (lo.x, hi.y, hi.z))]
    made = []
    for f in faces:
        m = bpy.data.meshes.new("shell")
        m.from_pydata([Vector(v) for v in f], [], [(0, 1, 2, 3)])
        o = bpy.data.objects.new("shell", m)
        bpy.context.scene.collection.objects.link(o)
        o.visible_camera = o.visible_diffuse = o.visible_glossy = o.visible_transmission = False
        made.append(o)
    return made


def spot(at: Vector) -> list[float]:
    """Where a place in the room is in the picture: across and down, 0 to 1."""
    p = world_to_camera_view(bpy.context.scene, bpy.context.scene.camera, at)
    return [round(p.x, 4), round(1 - p.y, 4)]


def snow() -> None:
    """Everything that looks at the sky turns white."""
    for m in bpy.data.materials:
        tree = m.node_tree
        for n in list(tree.nodes) if tree else []:
            if n.type != "BSDF_PRINCIPLED" or m.name.startswith("river"):
                continue
            base = n.inputs["Base Color"]
            face, axis = tree.nodes.new("ShaderNodeNewGeometry"), tree.nodes.new("ShaderNodeSeparateXYZ")
            much, mix = tree.nodes.new("ShaderNodeMapRange"), tree.nodes.new("ShaderNodeMix")
            much.inputs["From Min"].default_value, much.inputs["From Max"].default_value = 0.25, 0.7
            mix.data_type = "RGBA"
            mix.inputs[6].default_value, mix.inputs[7].default_value = base.default_value, (0.88, 0.91, 0.96, 1)
            if base.links:
                tree.links.new(base.links[0].from_socket, mix.inputs[6])
            tree.links.new(face.outputs["Normal"], axis.inputs[0])
            tree.links.new(axis.outputs["Z"], much.inputs["Value"])
            tree.links.new(much.outputs["Result"], mix.inputs[0])
            tree.links.new(mix.outputs[2], base)


def inside(room: dict[str, Any], looks: dict[str, Any], where: Path) -> dict[str, Any]:
    camera(room["views"]["dollhouse"])
    sky(1.0)
    save(where / "day.webp", shot(), 0.9, alpha=True)
    sky(0.0)
    found = []
    for d in json.loads((ROOMS / room["devices"]).read_text())["devices"]:
        made = lamps(looks, d)
        if not made:
            continue
        glowing(looks, d, True)
        save(where / f"{d['name']}.webp", shot(), 1.0)
        glowing(looks, d, False)
        found.append({"lamp": d["name"], "label": d["label"], "at": [spot(o.location) for o in made]})
        for o in made:
            bpy.data.objects.remove(o)
    suns = []
    if room.get("sun"):
        made = shell()
        for o in bpy.data.objects:
            if any("glass" in n or n.startswith("pet_") for n in family(o)):
                o.visible_shadow = False
        for i, (turn, height) in enumerate(SUN_IN):
            o = sun(turn, height, True)
            save(where / f"sun{i}.webp", shot(), 0.8)
            suns.append({"file": f"sun{i}", "turn": turn, "height": height})
            bpy.data.objects.remove(o)
        for o in made:
            bpy.data.objects.remove(o)
    mapping = json.loads((ROOMS / room["mapping"]).read_text())
    for f in found:
        links = (mapping["devices"].get(f["lamp"]) or {}).get("entities", [])
        # A ceiling fan on a dimmer is a light to Home Assistant and turns the blades: it lights nothing, and a press isn't for it.
        f["entities"] = [e["id"] for e in links if e.get("id") and not e["id"].endswith("_fan")]
    return {"room": mapping["room_id"], "lamps": found, "suns": suns, "windows": (room.get("sun") or {}).get("bearing_x")}


def trim(where: Path, body: dict[str, Any]) -> None:
    """Cut every picture of a room to where the room is, and the lamps' places with them: no empty edge to carry about."""
    with Image.open(where / "day.webp") as day:
        w, h = day.size
        x0, y0, x1, y1 = day.convert("RGBA").getchannel("A").point(lambda v: 255 if v > 8 else 0).getbbox() or (0, 0, w, h)
    box = (max(0, x0 - 4), max(0, y0 - 4), min(w, x1 + 4), min(h, y1 + 4))
    for f in where.glob("*.webp"):
        with Image.open(f) as im:
            cut = im.crop(box)
        cut.save(f, "WEBP", quality=88, method=6)
    for lamp in body["lamps"]:
        lamp["at"] = [[round((x * w - box[0]) / (box[2] - box[0]), 4), round((y * h - box[1]) / (box[3] - box[1]), 4)]
                      for x, y in lamp["at"]]


def main(names: list[str]) -> None:
    test = "--test" in names
    names = [n for n in names if not n.startswith("--")]
    size, samples = ((640, 480), 16) if test else (SIZE, SAMPLES)
    out = Path("/tmp/wh") if test else OUT
    for room in json.loads((ROOMS / "catalog.json").read_text())["rooms"]:
        if (names and room["id"] not in names) or room.get("kind") == "property":
            continue
        looks = load(room)
        settings(size, samples)
        where = out / room["id"]
        body = inside(room, looks, where)
        cam = bpy.context.scene.camera
        body["camera"] = {"at": [round(v, 3) for v in (cam.location.x, cam.location.z, -cam.location.y)],
                          "fov": round(math.degrees(cam.data.angle), 2)}
        if not test:
            trim(where, body)
        (where / "room.json").write_text(json.dumps(body, indent=1) + "\n")
        print("drawn", room["id"], sum(f.stat().st_size for f in where.iterdir()) // 1024, "KB", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
