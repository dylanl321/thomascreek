"""An agent login lists, moves and removes wall tablets (scope `wall.tablets`).

Dylan, Dec 26 2026, about the Wall tablets page: "You are the one who mde this site so you should be able to manage
it". The login moves a joined wall tablet to a room and takes one off the hub, and nothing else: it can't let a waiting
tablet in (that stays with an admin), and it touches no other kind of device, no person, key or lock. Home network or
home VPN only; every use is in the activity log with the login's name.

GET    /v1/agent/wall/tablets               the joined wall tablets and the rooms one can go in
POST   /v1/agent/wall/tablets/{id}/move     {"room": <room id>}
DELETE /v1/agent/wall/tablets/{id}
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from .. import agentlogins
from ..state import Hub
from . import wall_web
from .admin_web import _home_only
from .deps import error, hub

router = APIRouter(prefix="/v1/agent/wall/tablets", tags=["agent"])
SCOPE = "wall.tablets"


class Move(BaseModel):
    room: str


def _agent(request: Request, h: Hub) -> dict[str, Any]:
    _home_only(request, h)
    row = agentlogins.check(h.db, agentlogins.bearer(request.headers), SCOPE)
    if row is None:
        h.db.log("agent.wall", "refused", target=request.url.path, params={"scope": SCOPE}, source="agent")
        raise error(401, "unauthorized", "This agent login is unknown, turned off, expired or not allowed to do this")
    return row


def _tablet(h: Hub, row: dict[str, Any], device_id: str) -> dict[str, Any]:
    """A joined tablet running our wall app. A waiting one, a phone or a TV is "not found" here."""
    d = h.db.device(device_id)
    if d is None or d["status"] != "active" or d.get("platform") != wall_web.WALL_PLATFORM:
        h.db.log("agent.wall", "refused", target=device_id, params={"agent": row["name"]}, source="agent")
        raise error(404, "not_found", "No joined wall tablet with that id. Read /v1/agent/wall/tablets for them.")
    return d


def _log(h: Hub, row: dict[str, Any], action: str, target: str, **params: Any) -> None:
    h.db.log(action, "ok", target=target, params={"agent": row["name"], "agent_id": row["id"], **params},
             source="agent")


@router.get("")
async def tablets(request: Request, h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _agent(request, h)
    _log(h, row, "agent.read", "/v1/agent/wall/tablets")
    out = []
    for t in wall_web.tablets(h):
        if not t["ours"]:
            continue
        d = h.db.device(t["id"]) or {}
        out.append({"id": t["id"], "name": t["name"], "model": t.get("model"), "app_version": t.get("app_version"),
                    "areas": t["areas"], "house": (t["person"] or {}).get("role") == "tablet",
                    "test": d.get("kind") == "test", "last_seen_at": t.get("last_seen_at"),
                    "joined_at": t.get("created_at"), "joined_from": t.get("enrolled_ip")})
    return {"tablets": out, "rooms": [{"id": i, "name": n} for i, n in await wall_web.rooms(h)]}


@router.post("/{device_id}/move")
async def move(device_id: str, body: Move, request: Request, h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _agent(request, h)
    d = _tablet(h, row, device_id)
    names = dict(await wall_web.rooms(h))
    if body.room not in names:
        raise error(400, "no_room", "No such room. Read /v1/agent/wall/tablets for the rooms.")
    wall_web.place(h, d, body.room, names[body.room])
    _log(h, row, "agent.wall_move", device_id, name=d.get("name"), room=body.room)
    return {"ok": True, "id": device_id, "room": body.room}


@router.delete("/{device_id}")
async def remove(device_id: str, request: Request, h: Hub = Depends(hub)) -> dict[str, Any]:
    """Signed out at once; it joins again from home Wi-Fi and waits for an admin's approval."""
    row = _agent(request, h)
    d = _tablet(h, row, device_id)
    h.revoke_device(d, reason=f"by the agent login {row['name']}")
    h.db.execute("UPDATE inbox SET acked_at=? WHERE group_key=? AND acked_at IS NULL",
                 [time.time(), f"device:{device_id}"])
    _log(h, row, "agent.wall_remove", device_id, name=d.get("name"))
    return {"ok": True, "id": device_id}
