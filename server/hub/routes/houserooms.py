"""The house's own dollhouse rooms (hub/houserooms.py).

GET    /v1/house-rooms               every room the hub keeps, with its files by hash
GET    /v1/house-rooms/file/{sha}    one of those files, kept for good: a changed file has another hash
PUT    /v1/agent/house-rooms/{id}    a tool sends a room (scans.layout, home network only)
DELETE /v1/agent/house-rooms/{id}    and takes it away again
"""

from __future__ import annotations

import asyncio
import gzip
from typing import Any

from fastapi import APIRouter, Body, Depends, Request, Response

from .. import agentlogins
from ..houserooms import RoomError
from ..state import Hub
from .admin_web import _home_only
from .deps import Caller, caller, error, hub

router = APIRouter(prefix="/v1", tags=["house rooms"])
READERS = ("admin", "adult", "child")
SCOPE = "scans.layout"
KINDS = {".usdz": "model/vnd.usdz+zip", ".json": "application/json", ".png": "image/png"}


def _allowed(c: Caller) -> None:
    if c.subject.role not in READERS:
        raise error(403, "forbidden", "Not available for this person")


@router.get("/house-rooms")
async def rooms(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _allowed(c)
    return await asyncio.to_thread(h.house_rooms.listing)


@router.get("/house-rooms/file/{sha}")
async def file(sha: str, request: Request, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    _allowed(c)
    got = await asyncio.to_thread(h.house_rooms.file, sha)
    if got is None:
        raise error(404, "changed", "This room was just updated. Open it again.")
    path, kind = got
    body = await asyncio.to_thread(path.read_bytes)
    headers = {"Cache-Control": "private, max-age=31536000, immutable", "Vary": "Accept-Encoding"}
    if kind != ".png" and "gzip" in request.headers.get("accept-encoding", ""):       # a model shrinks to a sixth
        body, headers["Content-Encoding"] = await asyncio.to_thread(gzip.compress, body, 6), "gzip"
    return Response(body, media_type=KINDS[kind], headers=headers)


def _agent(request: Request, h: Hub) -> dict[str, Any]:
    _home_only(request, h)
    row = agentlogins.check(h.db, agentlogins.bearer(request.headers), SCOPE)
    if row is None:
        h.db.log("agent.house_rooms", "refused", target=request.url.path, params={"scope": SCOPE}, source="agent")
        raise error(401, "unauthorized", "This agent login is unknown, turned off, expired or not allowed to do this")
    return row


@router.put("/agent/house-rooms/{rid}")
async def keep(rid: str, request: Request, body: dict[str, Any] = Body(...), h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _agent(request, h)
    try:
        got = await asyncio.to_thread(h.house_rooms.keep, rid, body)
    except RoomError as exc:
        raise error(400, "bad_room", f"The hub can't use this room: {exc}") from None
    size = sum(f["bytes"] for f in got["files"])
    h.db.log("house.rooms", "kept", source="agent", target=rid, params={"agent": row["name"], "bytes": size})
    return {"id": rid, "files": len(got["files"]), "bytes": size}


@router.delete("/agent/house-rooms/{rid}")
async def drop(rid: str, request: Request, h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _agent(request, h)
    if not await asyncio.to_thread(h.house_rooms.drop, rid):
        raise error(404, "not_found", "The hub has no such room")
    h.db.log("house.rooms", "removed", source="agent", target=rid, params={"agent": row["name"]})
    return {"ok": True}
