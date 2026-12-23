"""One line per room for the house app's Places tab (layout A, Dec 23), ranked by what matters now.

The hub decides what a room's line says and which rooms lead: an open garage or an unlocked door first, then
something playing, then lights left on, then the rest. Built from the same devices and the same policy as
`/v1/home`, so a person only hears about rooms and devices they may see. Plain rules, no AI.
"""

from __future__ import annotations

from typing import Any

from .policy import Subject

# Weights for ranking a room; the line lists facts in the same order.
OPEN = 30       # a garage door open or a lock unlocked
PLAYING = 20    # a TV or speaker playing
LIGHTS = 10     # lights on (plus one per light)
WARM = 1        # anything else that is on


def room_line(devices: list[dict[str, Any]]) -> tuple[str, int, str]:
    """(line, rank, tone) for one room's devices. tone: warn (open or unlocked), on, off."""
    facts: list[str] = []
    rank = 0
    garages = [d for d in devices if d["kind"] == "garage" and d["state"].get("open")]
    unlocked = [d for d in devices if d["kind"] == "lock" and d["state"].get("locked") is False]
    if garages:
        facts.append("Garage open" if len(garages) == 1 else f"{len(garages)} garage doors open")
        rank += OPEN
    if unlocked:
        facts.append(f"{unlocked[0]['name']} unlocked" if len(unlocked) == 1 else f"{len(unlocked)} locks unlocked")
        rank += OPEN
    playing = next((d for d in devices if d["kind"] in ("media", "speaker") and d["state"].get("playing")), None)
    if playing:
        src = playing["state"].get("source")
        facts.append(f"{playing['name']} playing" + (f" {src}" if src else ""))
        rank += PLAYING
    lights = sum(1 for d in devices if d["kind"] == "light" and d["state"].get("on"))
    if lights:
        facts.append(f"{lights} light{'s' if lights != 1 else ''} on")
        rank += LIGHTS + lights
    others = [d for d in devices if d["kind"] in ("fan", "switch", "oven", "valve", "shower") and d["state"].get("on")]
    if others:
        facts.append(others[0]["name"] + " on" if len(others) == 1 else f"{len(others)} other things on")
        rank += WARM * len(others)
    climate = next((d for d in devices if d["kind"] == "climate" and d["state"].get("current_temp") is not None), None)
    if climate:
        facts.append(f"{round(climate['state']['current_temp'])}°")
    if not facts or (len(facts) == 1 and climate):
        facts.insert(0, "All off")
    tone = "warn" if (garages or unlocked) else ("on" if rank else "off")
    return ", ".join(facts[:3]), rank, tone


def places(hub: Any, s: Subject) -> dict[str, Any]:
    """Rooms this person may see, each with `line`, `rank` and `tone`, best first; and the floors in house order."""
    home = hub.home
    vis = home.visible_areas(s)
    devices = [d for eid in list(home.states) if home.entity_area.get(eid)
               and (d := home.device(eid, s)) is not None and d["room_id"]]
    rooms = []
    for a in home.areas.values():
        if (vis is not None and a["id"] not in vis) or a.get("hidden"):
            continue
        in_room = [d for d in devices if d["room_id"] == a["id"]]
        if not in_room:
            continue
        line, rank, tone = room_line(in_room)
        rooms.append({"id": a["id"], "name": a["name"], "floor_id": a["floor_id"], "line": line, "rank": rank,
                      "tone": tone})
    rooms.sort(key=lambda r: (-r["rank"], r["name"]))
    floors = [{"id": f["id"], "name": f["name"]} for f in home.floors
              if any(r["floor_id"] == f["id"] for r in rooms)]
    return {"rooms": rooms, "floors": floors}
