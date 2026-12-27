#!/usr/bin/env python3
"""Turn what `node tool.mjs export` wrote into what the two apps read.

    pip install usd-core
    python3 models/dollhouse/rooms/pack.py OUT/glb OUT/rooms

OUT/rooms/phone is a folder like ios/Rooms (catalog.json and a folder a room). OUT/rooms/wall is the same for
server/tools/wall_model.py --rooms, which makes the tablets' meshes of it. Nothing here goes in the repository when the
rooms are a real home's.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

USDZ = Path(__file__).resolve().parents[3] / "ios" / "scripts" / "gltf_to_usdz.py"
ACTIONS = {"light": "light.set", "switch": "switch.set", "fan": "fan.set"}


def write(path: Path, doc: Any) -> None:
    path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")


def room(src: Path, out: Path, target: str) -> dict[str, Any]:
    got = json.loads((src / f"{target}.json").read_text())
    slug, to = got["id"], out / got["id"]
    to.mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, str(USDZ), str(src / f"{target}.glb"), str(to / f"{slug}.usdz"),
                    str(to / "appearance.json"), "--no-devices"], check=True, stdout=subprocess.DEVNULL)
    names = [d["name"] for d in got["devices"]]
    write(to / "devices.json", {
        "room": slug, "units": "meters", "up": "+Y", "inward": True,
        "presets": {"all_off": {}, "all_on": dict.fromkeys(names, 1)},
        "devices": [{**{k: v for k, v in d.items() if k not in ("entities", "control")}, "room": slug,
                     "on_state": {"shows": []}} for d in got["devices"]]})
    write(to / "hub-mapping.json", {
        "room_id": got["area"] or got["key"], "title": got["title"], "climate_entity_id": None,
        "devices": {d["name"]: {"control": d["control"], "entities": [
            {"id": e, "action": ACTIONS[e.split(".")[0]]} for e in d["entities"]]} for d in got["devices"]},
        "also": got["also"]})
    return {"id": slug, "key": got["key"], "title": got["title"], "symbol": got["symbol"], "order": 0, "model": f"{slug}/{slug}.usdz",
            "devices": f"{slug}/devices.json", "mapping": f"{slug}/hub-mapping.json",
            "appearance": f"{slug}/appearance.json", "views": got["views"]}


def main() -> None:
    src, out = Path(sys.argv[1]), Path(sys.argv[2])
    rooms = sorted(p for p in src.iterdir() if (p / "phone.json").exists())
    listed = src / "order.json"         # the order of ROOMS, from tool.mjs
    order = json.loads(listed.read_text()) if listed.exists() else []
    for target in ("phone", "wall"):
        rows = [room(p, out / target, target) for p in rooms
                if target == "wall" or not json.loads((p / "phone.json").read_text())["wall_only"]]
        rows.sort(key=lambda r: order.index(r["id"]) if r["id"] in order else len(order))
        for i, r in enumerate(rows):
            r["order"] = i
        write(out / target / "catalog.json", {"rooms": rows})
        print(target, len(rows), "rooms")


if __name__ == "__main__":
    main()
