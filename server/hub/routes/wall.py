"""Wall tablet screens (hub/wallscreens.py).

GET    /v1/wall/screen?id=          the screen this tablet shows, its theme and the grid (ETag; 304 when unchanged)
GET    /v1/wall/screens             admin: every screen, theme and which tablet shows which
PUT    /v1/wall/screens/{id}        admin: save a screen (checked; every tablet showing it reloads)
DELETE /v1/wall/screens/{id}        admin: remove a saved screen (a starter comes back)
PUT    /v1/wall/themes/{id}         admin: save a theme
PUT    /v1/wall/devices/{device_id} admin: {screen: id|null} which screen a tablet shows

A tablet learns of a change from the `wall_screen` event on /v1/events and asks again with If-None-Match.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse, Response

from ..state import Hub
from ..wallscreens import WallError
from .deps import Caller, caller, error, hub, need

router = APIRouter(prefix="/v1/wall", tags=["wall tablets"])


def _fail(exc: WallError):
    return error(exc.status, exc.code, exc.message)


@router.get("/screen")
async def screen(request: Request, id: str | None = None, c: Caller = Depends(caller),
                 h: Hub = Depends(hub)) -> Response:
    try:
        body = h.wall.body(c.subject, c.device.get("id"), id)
    except WallError as exc:
        raise _fail(exc) from None
    etag = f'"{body["rev"]}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return JSONResponse(body, headers={"ETag": etag, "Cache-Control": "no-cache"})


@router.get("/screens")
async def screens(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    devices = []
    for d in h.db.all("SELECT id, name, model, person_id, last_seen_at FROM devices WHERE status='active'"):
        person = h.db.person(d["person_id"]) if d.get("person_id") else None
        if person and person.get("role") == "tablet":
            devices.append({**d, "person": person.get("name")})
    return {"screens": list(h.wall.screens().values()), "themes": list(h.wall.themes().values()),
            "assign": h.wall.assignments(), "tablets": devices}


@router.put("/screens/{sid}")
async def save_screen(sid: str, body: dict[str, Any] = Body(...), c: Caller = Depends(caller),
                      h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    try:
        saved = h.wall.save_screen(sid, body)
    except WallError as exc:
        raise _fail(exc) from None
    h.db.log("wall.screen", "saved", person_id=c.subject.person_id, device_id=c.device["id"], target=sid)
    return saved


@router.delete("/screens/{sid}")
async def delete_screen(sid: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    try:
        h.wall.delete_screen(sid)
    except WallError as exc:
        raise _fail(exc) from None
    h.db.log("wall.screen", "removed", person_id=c.subject.person_id, device_id=c.device["id"], target=sid)
    return {"ok": True}


@router.put("/themes/{tid}")
async def save_theme(tid: str, body: dict[str, Any] = Body(...), c: Caller = Depends(caller),
                     h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    try:
        return h.wall.save_theme(tid, body)
    except WallError as exc:
        raise _fail(exc) from None


@router.put("/devices/{device_id}")
async def assign(device_id: str, body: dict[str, Any] = Body(...), c: Caller = Depends(caller),
                 h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    if h.db.device(device_id) is None:
        raise error(404, "not_found", "No such device")
    sid = body.get("screen")
    if sid is not None and not isinstance(sid, str):
        raise error(400, "bad_request", "screen is a screen id or null")
    try:
        h.wall.assign(device_id, sid)
    except WallError as exc:
        raise _fail(exc) from None
    return {"ok": True, "assign": h.wall.assignments()}
