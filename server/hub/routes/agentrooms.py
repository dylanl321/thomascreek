"""Agent logins sort lights, switches and fans into the app's rooms (Dylan, Dec 6 2026).

Dylan asked a Claude session to go room by room and put the right Home Assistant lights in each of the app's rooms,
and chose (decision card, Dec 6 2026) to let the agent login do it rather than doing it himself in the room editor.
The login needs the `home.rooms` scope (hub/agentlogins.py), works only from the home network or home VPN, and can do
exactly what the room editor's add and remove do (`PUT /v1/rooms/{id}/layout`), for lights, switches and fans only:
no names, icons, hidden rooms, other devices, people or secrets. Every move is in the activity log with source
"agent" and the login's name, and undone in the app's room editor like any other move.

GET /v1/agent/rooms                 every room, and every light, switch and fan with its Home Assistant room, the
                                    room the app shows it in, its device and whether it answers
PUT /v1/agent/rooms/{area_id}       {add?: [entity ids], remove?: [entity ids]}
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Request

from .. import agentlogins
from ..catalog import LayoutError
from ..state import Hub
from .admin_web import _home_only
from .deps import error, hub

router = APIRouter(prefix="/v1/agent", tags=["agent"])
SCOPE = "home.rooms"
DOMAINS = ("light.", "switch.", "fan.")
MAX_IDS = 200


def _agent(request: Request, h: Hub) -> dict[str, Any]:
    _home_only(request, h)
    row = agentlogins.check(h.db, agentlogins.bearer(request.headers), SCOPE)
    if row is None:
        h.db.log("agent.rooms", "refused", target=request.url.path, params={"scope": SCOPE}, source="agent")
        raise error(401, "unauthorized", "This agent login is unknown, turned off, expired or not allowed to do this")
    return row


def _entity(h: Hub, eid: str) -> dict[str, Any]:
    home = h.home
    st = home.states.get(eid) or {}
    attrs = st.get("attributes") or {}
    dev = home.ha_devices.get(home.entity_device.get(eid, "")) or {}
    ha_room, room = (home.ha_area or {}).get(eid), home.entity_area.get(eid)
    return {"id": eid, "name": attrs.get("friendly_name") or eid, "device": dev.get("name"),
            "model": dev.get("model"), "integration": dev.get("integration"),
            "ha_room_id": ha_room, "room_id": room, "moved": eid in home.layout.moves,
            "hidden": eid in home.layout.hidden, "state": st.get("state"),
            "available": st.get("state") not in ("unavailable", "unknown", None)}


@router.get("/rooms")
async def rooms(request: Request, h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _agent(request, h)
    h.db.log("agent.read", "ok", target="/v1/agent/rooms", params={"agent": row["name"], "agent_id": row["id"]},
             source="agent")
    home = h.home
    return {
        "rooms": [{"id": a["id"], "name": a["name"], "ha_name": (home.base_areas.get(a["id"]) or {}).get("name"),
                   "floor_id": a.get("floor_id"), "hidden": bool(a.get("hidden"))} for a in home.areas.values()],
        "entities": [_entity(h, e) for e in sorted(home.states) if e.startswith(DOMAINS)],
    }


def _ids(body: dict[str, Any], key: str) -> list[str]:
    ids = body.get(key) or []
    if not isinstance(ids, list) or len(ids) > MAX_IDS or not all(isinstance(e, str) for e in ids):
        raise error(400, "bad_ids", f"{key} must be a list of at most {MAX_IDS} entity ids")
    return list(dict.fromkeys(ids))


@router.put("/rooms/{area_id}")
async def move(area_id: str, request: Request, body: dict[str, Any] = Body(...),
               h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _agent(request, h)
    home = h.home
    if area_id not in home.areas:
        raise error(404, "not_found", "That room isn't in the house")
    add, remove = _ids(body, "add"), _ids(body, "remove")
    if not add and not remove:
        raise error(400, "bad_ids", "Send add or remove")
    for e in add + remove:
        if not e.startswith(DOMAINS):
            raise error(403, "forbidden", "An agent login moves only lights, switches and fans")
    for e in add:
        if e not in home.states:
            raise error(404, "not_found", f"{e} isn't in the house")
    try:
        home.layout.set_room(area_id, {"add": add, "remove": remove})
    except LayoutError as exc:
        raise error(exc.status, exc.error, exc.message) from None
    home.recompute()
    h.db.log("agent.room_layout", "ok", target=area_id,
             params={"agent": row["name"], "agent_id": row["id"], "add": add, "remove": remove}, source="agent")
    h.bus.publish({"type": "snapshot", "data": {"reason": "layout"}})
    return {"ok": True, "room_id": area_id,
            "entities": [_entity(h, e) for e in sorted(e for e, a in home.entity_area.items() if a == area_id
                                                        and e.startswith(DOMAINS))]}
