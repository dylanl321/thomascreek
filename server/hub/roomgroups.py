"""Rooms the house app shows as one place: the whole basement is one tile on House (Dylan, Dec 27 2026).

The rooms stay rooms: their lights, names and favorites are untouched, and a wall tablet or a voice command still knows
each one. `/v1/home` only adds which of them belong together (`groups`), and which 3D rooms go with them, so the app
draws one tile and one page. A person who may see just one room of a group gets that room as before.
"""

from __future__ import annotations

from typing import Any

from . import scans, wallmodel
from .wallmap import BASEMENT, OUTSIDE, level

LEAST = 2       # fewer rooms than this are no group


def in_basement(hub: Any) -> set[str]:
    """Every room below ground: where the map on the wall has it, else its floor in Home Assistant, else its name."""
    home = hub.home
    floors = {str(f["id"]): level(str(f["name"])) for f in home.floors}
    placed = hub.wall_map.layout()["rooms"]
    known = set(wallmodel.SCANNED_AS.values())
    out = set()
    for a, area in home.areas.items():
        said = (placed.get(a) or {}).get("floor")
        if said == OUTSIDE or said is None and hub.wall_map._outside(area):
            continue
        if said is not None:
            below = said == BASEMENT or floors.get(said) == -1
        elif area.get("floor_id") in floors:
            below = floors[area["floor_id"]] == -1 or level(str(area["name"])) == -1
        else:
            below = level(str(area["name"])) == -1 or a in known
        if below:
            out.add(a)
    return out


def _models(hub: Any, rooms: set[str]) -> list[str]:
    """The hub's own 3D rooms among these. A closet or a hall that is no room in Home Assistant goes by its scan."""
    below = {"scan:" + scans._room_key(str(r.get("name") or "")) for r in scans.house(hub).get("rooms") or []
             if int(r.get("story") or 0) < 0}
    return [rid for rid, of in hub.house_rooms.of().items() if of in rooms or of in below]


def groups(hub: Any, rooms: list[dict[str, Any]], devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The groups among the rooms this person sees (`rooms` and `devices` as `/v1/home` lists them)."""
    below = in_basement(hub)
    mine = [r["id"] for r in rooms if r["id"] in below]
    if len(mine) < LEAST:
        return []
    return [{"id": "basement", "name": "Basement", "symbol": "stairs", "room_ids": mine,
             "summary": hub.home._summary([d for d in devices if d["room_id"] in mine]),
             "model_ids": _models(hub, below)}]
