"""Room Scanner uploads (hub/scans.py, scanner/docs/upload-contract.md, Dylan, Dec 23 2026).

POST   /v1/scans                       raw zip body, X-Scan-Id, X-Scan-Name -> {scan}; converts in the background
GET    /v1/scans                       {scans: [Scan]}, newest first
GET    /v1/scans/{id}                  {scan}
GET    /v1/scans/{id}/plan.svg         the floor plan, 404 until ready
PUT    /v1/scans/{id}/doors            {links: [{room_index, door_id, leads_to}]} -> {scan}; converts again
PUT    /v1/scans/{id}/areas            {areas: [{room_index, name, outline: [[x, z], ...]}]}: the scan's rooms drawn
                                       by hand -> {scan}; converts again
DELETE /v1/scans/{id}                  admin only
GET    /v1/scans/house                 every ready scan joined into one house:
                                       {house: {rooms, stories, notes, scans}, plan_url}
GET    /v1/scans/house/plan.svg        the whole-house floor plan, 404 until a scan is ready
PUT    /v1/scans/house/layout          {rooms: {name: {beside, side, align, turn, story} | null}} places rooms by
                                       hand -> {house}
GET    /v1/scans/house/fixes           {fixes, rooms}: corrections made by hand, and what the scans put in each room
PUT    /v1/scans/house/fixes           {rooms: {name: {hide, openings, stairs, items, spaces, label, title} | null}}:
                                       what a scan missed or got wrong, in the plan's metres -> {house, fixes, rooms}

The house app's device bearer; admins and adults only (a child, a guest, a pending device or a TV gets 403).

GET /v1/agent/scans, /v1/agent/scans/{id}/zip, /v1/agent/scans/{id}/result.zip, /v1/agent/scans/house,
/v1/agent/scans/house/plan.svg, /v1/agent/scans/house/fixes: an agent login with the
`scans.read` scope (hub/agentlogins.py), home network only, every read logged. For the Mac tools.
PUT /v1/agent/scans/house/layout, /v1/agent/scans/house/fixes, /v1/agent/scans/{id}/areas and
/v1/agent/scans/{id}/doors: the same with the
`scans.layout` scope (arranges and labels the plans only). Doors named this way never replace a person's own edits.

GET /admin/scans/{id}/plan.svg and /admin/scans/house/plan.svg: the plans for the admin page's "Room scans" card
(admin web sign-in).
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .. import agentlogins, scans
from ..state import Hub
from .admin_web import _home_only, _session
from .deps import Caller, caller, error, hub

router = APIRouter(tags=["scans"])
SCOPE = "scans.read"
WRITE_SCOPE = "scans.layout"
SVG_HEADERS = {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:",
               "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _grown_up(c: Caller) -> None:
    if c.subject.tv or c.subject.role not in ("admin", "adult"):
        raise error(403, "forbidden", "Only a grown-up's phone can send or read room scans")


def _scan(h: Hub, sid: str) -> dict[str, Any]:
    rec = scans.get(h, sid) if scans.valid_id(sid) else None
    if rec is None:
        raise error(404, "not_found", "No such scan. It may have been deleted.")
    return rec


def _err(exc: scans.ScanError):
    return error(exc.status, exc.code, exc.message)


def _drop(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink()


def _write(fh: Any, chunk: bytes) -> None:
    fh.write(chunk)


def _later(h: Hub, background: BackgroundTasks, sid: str) -> None:
    background.add_task(scans.convert, h, sid)


def _resume(h: Hub, background: BackgroundTasks) -> None:
    for sid in scans.stuck(h) + scans.stale(h):
        _later(h, background, sid)


@router.post("/v1/scans")
async def upload(request: Request, background: BackgroundTasks, c: Caller = Depends(caller),
                 h: Hub = Depends(hub)) -> dict[str, Any]:
    _grown_up(c)
    too_big = error(413, "too_large", "The scan is bigger than 600 MB. Split it into smaller scans.")
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > scans.MAX_UPLOAD:
        raise too_big
    tmp = scans.incoming_path(h)
    size = 0
    try:
        fh = await asyncio.to_thread(open, tmp, "wb")
        try:
            async for chunk in request.stream():
                if not chunk:
                    continue
                size += len(chunk)
                if size > scans.MAX_UPLOAD:
                    raise too_big
                await asyncio.to_thread(_write, fh, chunk)
        finally:
            await asyncio.to_thread(fh.close)
        if size == 0:
            raise error(400, "bad_package", "The upload was empty. Send the scan again from Room Scanner.")
        try:
            checked = await asyncio.to_thread(scans.check_zip, tmp)
        except scans.ScanError as exc:
            raise _err(exc) from None
        person = h.db.person(c.subject.person_id) if c.subject.person_id else None
        # On the loop: a rename in the same folder, and the index row (database writes stay off worker threads).
        rec = scans.accept(h, tmp, size, checked, client_id=scans.clean_client_id(request.headers.get("x-scan-id")),
                           name=request.headers.get("x-scan-name"), person_id=c.subject.person_id,
                           by=(person or {}).get("name") or c.subject.name)
    except BaseException:
        await asyncio.to_thread(_drop, tmp)
        raise
    h.db.log("scans.upload", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=rec["id"],
             params={"bytes": size, "photos": rec.get("photos"), "voice_notes": rec.get("voice_notes")})
    _later(h, background, rec["id"])
    return {"scan": scans.public(rec)}


@router.get("/v1/scans")
async def list_scans(background: BackgroundTasks, c: Caller = Depends(caller),
                     h: Hub = Depends(hub)) -> dict[str, Any]:
    _grown_up(c)
    _resume(h, background)
    return {"scans": [scans.public(r) for r in scans.records(h)]}


async def _house(h: Hub) -> dict[str, Any]:
    """The joined house; built on first ask when scans were ready before it existed."""
    whole = scans.house(h)
    if whole.get("built_at") is None and any(r.get("status") == "ready" for r in scans.records(h)):
        whole = await scans.rebuild_house(h)
    return {"house": whole, "plan_url": "/v1/scans/house/plan.svg" if whole.get("rooms") else None}


async def _house_svg(h: Hub) -> Response:
    await _house(h)
    path = scans.house_plan_path(h)
    if path is None:
        raise error(404, "not_ready", "There's no whole-house plan yet. It's made once a scan is ready.")
    return FileResponse(path, media_type="image/svg+xml", headers=SVG_HEADERS)


# Before /v1/scans/{sid}, so "house" isn't read as a scan id.
@router.get("/v1/scans/house")
async def whole_house(background: BackgroundTasks, c: Caller = Depends(caller),
                      h: Hub = Depends(hub)) -> dict[str, Any]:
    _grown_up(c)
    _resume(h, background)
    return await _house(h)


@router.get("/v1/scans/house/plan.svg")
async def whole_house_svg(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    _grown_up(c)
    return await _house_svg(h)


class RoomSpot(BaseModel):
    beside: str = Field(default="", max_length=80)
    side: str = Field(default="below", max_length=10)
    align: str = Field(default="start", max_length=10)
    gap: float = 0  # metres left open between the two, for a garage that stands apart from the house
    turn: int | None = None  # degrees clockwise as seen on the plan; without beside it only turns the room
    story: int | None = None  # -1 basement, 0 main floor, 1 upstairs: every room of this room's scan goes there


class LayoutBody(BaseModel):
    rooms: dict[str, RoomSpot | None] = Field(default_factory=dict, max_length=50)


async def _set_layout(h: Hub, body: LayoutBody) -> dict[str, Any]:
    try:
        scans.set_layout(h, {k: (v.model_dump() if v else None) for k, v in body.rooms.items()})
    except scans.ScanError as exc:
        raise _err(exc) from None
    whole = await scans.rebuild_house(h)
    return {"house": whole, "layout": scans.layout(h),
            "plan_url": "/v1/scans/house/plan.svg" if whole.get("rooms") else None}


@router.put("/v1/scans/house/layout")
async def put_layout(body: LayoutBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _grown_up(c)
    out = await _set_layout(h, body)
    h.db.log("scans.layout", "ok", person_id=c.subject.person_id, device_id=c.device["id"],
             params={"rooms": sorted(body.rooms)[:20]})
    return out


Point = tuple[float, float]


class FixedOpening(BaseModel):
    kind: Literal["door", "opening", "window"] = "door"
    a: Point
    b: Point
    leads_to: str | None = Field(default=None, max_length=80)
    double: bool = False


class FixedWall(BaseModel):
    a: Point
    b: Point


class FixedStairs(BaseModel):
    a: Point  # the foot of the flight
    b: Point  # the top
    width: float = Field(default=0.9, ge=0.4, le=5)


class FixedItem(BaseModel):
    name: str = Field(default="", max_length=40)
    outline: list[Point] = Field(min_length=3, max_length=60)
    under: bool = False  # drawn beneath the furniture: a riser, a rug


class FixedSpace(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    outline: list[Point] = Field(min_length=3, max_length=60)


class RoomFixes(BaseModel):
    hide: list[str] = Field(default_factory=list, max_length=100)
    walls: list[FixedWall] = Field(default_factory=list, max_length=20)  # a side drawn open that has a wall
    openings: list[FixedOpening] = Field(default_factory=list, max_length=40)
    stairs: list[FixedStairs] = Field(default_factory=list, max_length=6)
    items: list[FixedItem] = Field(default_factory=list, max_length=80)
    spaces: list[FixedSpace] = Field(default_factory=list, max_length=10)
    label: Point | None = None  # where the room's name goes on the drawing
    title: str | None = Field(default=None, max_length=40)  # a shorter name for the drawing; "" for none


class FixesBody(BaseModel):
    rooms: dict[str, RoomFixes | None] = Field(default_factory=dict, max_length=50)


async def _set_fixes(h: Hub, body: FixesBody) -> dict[str, Any]:
    await _house(h)
    try:
        checked = await asyncio.to_thread(scans.check_fixes, h,
                                          {k: (v.model_dump() if v else None) for k, v in body.rooms.items()})
    except scans.ScanError as exc:
        raise _err(exc) from None
    scans.keep_fixes(h, checked)
    whole = await scans.rebuild_house(h)
    return {"house": whole, **await asyncio.to_thread(scans.fixes, h)}


@router.get("/v1/scans/house/fixes")
async def get_fixes(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _grown_up(c)
    await _house(h)
    return await asyncio.to_thread(scans.fixes, h)


@router.put("/v1/scans/house/fixes")
async def put_fixes(body: FixesBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _grown_up(c)
    out = await _set_fixes(h, body)
    h.db.log("scans.fixes", "ok", person_id=c.subject.person_id, device_id=c.device["id"],
             params={"rooms": sorted(body.rooms)[:20]})
    return out


@router.get("/v1/scans/{sid}")
async def one_scan(sid: str, background: BackgroundTasks, c: Caller = Depends(caller),
                   h: Hub = Depends(hub)) -> dict[str, Any]:
    _grown_up(c)
    rec = _scan(h, sid)
    if sid in scans.stuck(h) or sid in scans.stale(h):
        _later(h, background, sid)
    return {"scan": scans.public(rec)}


def _svg(h: Hub, sid: str) -> Response:
    _scan(h, sid)
    path = scans.plan_path(h, sid)
    if path is None:
        raise error(404, "not_ready", "The floor plan isn't ready yet. Check again in a minute.")
    return FileResponse(path, media_type="image/svg+xml", headers=SVG_HEADERS)


@router.get("/v1/scans/{sid}/plan.svg")
async def plan_svg(sid: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    _grown_up(c)
    return _svg(h, sid)


class DoorLink(BaseModel):
    room_index: int = Field(default=0, ge=0, le=1000)
    door_id: str | None = Field(default=None, max_length=80)
    leads_to: str | None = Field(default=None, max_length=80)
    leads_to_room_index: int | None = Field(default=None, ge=0, le=1000)
    outside: bool | None = None
    position: list[float] | None = Field(default=None, min_length=3, max_length=3)


class DoorsBody(BaseModel):
    links: list[DoorLink] = Field(default_factory=list, max_length=500)


@router.put("/v1/scans/{sid}/doors")
async def put_doors(sid: str, body: DoorsBody, background: BackgroundTasks, c: Caller = Depends(caller),
                    h: Hub = Depends(hub)) -> dict[str, Any]:
    _grown_up(c)
    _scan(h, sid)
    rec = scans.set_user_links(h, sid, [link.model_dump(exclude_none=True) for link in body.links])
    if rec is None:
        raise error(404, "not_found", "No such scan. It may have been deleted.")
    h.db.log("scans.doors", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=sid,
             params={"links": len(rec.get("user_links") or [])})
    _later(h, background, sid)
    return {"scan": scans.public(rec)}


class DrawnArea(BaseModel):
    room_index: int = Field(default=0, ge=0, le=1000)
    name: str = Field(min_length=1, max_length=80)
    outline: list[tuple[float, float]] = Field(min_length=3, max_length=60)


class AreasBody(BaseModel):
    areas: list[DrawnArea] = Field(default_factory=list, max_length=40)


def _set_areas(h: Hub, sid: str, body: AreasBody, background: BackgroundTasks) -> dict[str, Any]:
    _scan(h, sid)
    try:
        rec = scans.set_user_areas(h, sid, [a.model_dump() for a in body.areas])
    except scans.ScanError as exc:
        raise _err(exc) from None
    if rec is None:
        raise error(404, "not_found", "No such scan. It may have been deleted.")
    _later(h, background, sid)
    return {"scan": scans.public(rec)}


@router.put("/v1/scans/{sid}/areas")
async def put_areas(sid: str, body: AreasBody, background: BackgroundTasks, c: Caller = Depends(caller),
                    h: Hub = Depends(hub)) -> dict[str, Any]:
    _grown_up(c)
    out = _set_areas(h, sid, body, background)
    h.db.log("scans.areas", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=sid,
             params={"areas": len(body.areas)})
    return out


@router.delete("/v1/scans/{sid}")
async def delete_scan(sid: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    if c.subject.tv or c.subject.role != "admin":
        raise error(403, "forbidden", "Only an admin can delete a room scan")
    _scan(h, sid)
    scans.remove(h, sid)
    await asyncio.to_thread(shutil.rmtree, scans.scan_dir(h, sid), True)
    await scans.rebuild_house(h)
    h.db.log("scans.delete", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=sid)
    return {"ok": True}


# -- agent logins (the Mac tools) -------------------------------------------------------------------------------------
def _agent(request: Request, h: Hub) -> dict[str, Any]:
    _home_only(request, h)
    row = agentlogins.check(h.db, agentlogins.bearer(request.headers), SCOPE)
    if row is None:
        h.db.log("agent.scans", "refused", target=request.url.path, params={"scope": SCOPE}, source="agent")
        raise error(401, "unauthorized", "This agent login is unknown, turned off, expired or not allowed to do this")
    h.db.log("agent.read", "ok", target=request.url.path, params={"agent": row["name"], "agent_id": row["id"]},
             source="agent")
    return row


@router.get("/v1/agent/scans")
async def agent_scans(request: Request, background: BackgroundTasks, h: Hub = Depends(hub)) -> dict[str, Any]:
    _agent(request, h)
    _resume(h, background)
    return {"scans": [scans.public(r) for r in scans.records(h)]}


@router.get("/v1/agent/scans/house")
async def agent_house(request: Request, background: BackgroundTasks, h: Hub = Depends(hub)) -> dict[str, Any]:
    _agent(request, h)
    _resume(h, background)
    return await _house(h)


@router.get("/v1/agent/scans/house/plan.svg")
async def agent_house_svg(request: Request, h: Hub = Depends(hub)) -> Response:
    _agent(request, h)
    return await _house_svg(h)


@router.get("/v1/agent/scans/house/fixes")
async def agent_read_fixes(request: Request, h: Hub = Depends(hub)) -> dict[str, Any]:
    _agent(request, h)
    await _house(h)
    return await asyncio.to_thread(scans.fixes, h)


def _placer(request: Request, h: Hub) -> dict[str, Any]:
    _home_only(request, h)
    row = agentlogins.check(h.db, agentlogins.bearer(request.headers), WRITE_SCOPE)
    if row is None:
        h.db.log("agent.scans", "refused", target=request.url.path, params={"scope": WRITE_SCOPE}, source="agent")
        raise error(401, "unauthorized", "This agent login is unknown, turned off, expired or not allowed to do this")
    return row


@router.put("/v1/agent/scans/{sid}/areas")
async def agent_areas(sid: str, body: AreasBody, request: Request, background: BackgroundTasks,
                      h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _placer(request, h)
    out = _set_areas(h, sid, body, background)
    h.db.log("scans.areas", "ok", target=sid, params={"agent": row["name"], "areas": len(body.areas)}, source="agent")
    return out


@router.put("/v1/agent/scans/{sid}/doors")
async def agent_doors(sid: str, body: DoorsBody, request: Request, background: BackgroundTasks,
                      h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _placer(request, h)
    _scan(h, sid)
    try:
        rec = scans.add_told_links(h, sid, [link.model_dump(exclude_none=True) for link in body.links])
    except scans.ScanError as exc:
        raise _err(exc) from None
    if rec is None:
        raise error(404, "not_found", "No such scan. It may have been deleted.")
    h.db.log("scans.doors", "ok", target=sid, params={"agent": row["name"], "links": len(body.links)}, source="agent")
    _later(h, background, sid)
    return {"scan": scans.public(rec)}


@router.put("/v1/agent/scans/house/layout")
async def agent_layout(body: LayoutBody, request: Request, h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _placer(request, h)
    out = await _set_layout(h, body)
    h.db.log("scans.layout", "ok", target="house", params={"agent": row["name"], "rooms": sorted(body.rooms)[:20]},
             source="agent")
    return out


@router.put("/v1/agent/scans/house/fixes")
async def agent_fixes(body: FixesBody, request: Request, h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _placer(request, h)
    out = await _set_fixes(h, body)
    h.db.log("scans.fixes", "ok", target="house", params={"agent": row["name"], "rooms": sorted(body.rooms)[:20]},
             source="agent")
    return out


@router.get("/v1/agent/scans/{sid}/zip")
async def agent_zip(sid: str, request: Request, h: Hub = Depends(hub)) -> Response:
    _agent(request, h)
    _scan(h, sid)
    path = scans.upload_path(h, sid)
    if not path.is_file():
        raise error(404, "not_found", "The scan's zip is missing on the hub. Upload it again.")
    return FileResponse(path, media_type="application/zip", filename=f"{sid}.zip")


@router.get("/v1/agent/scans/{sid}/result.zip")
async def agent_result(sid: str, request: Request, h: Hub = Depends(hub)) -> Response:
    _agent(request, h)
    rec = _scan(h, sid)
    if rec.get("status") != "ready":
        raise error(404, "not_ready", "The plans aren't ready yet. Check the scan's status first.")
    data = await asyncio.to_thread(scans.result_zip, h, sid)
    if data is None:
        raise error(404, "not_ready", "The plans aren't on the hub. Convert the scan again.")
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{sid}-result.zip"'})


# -- admin page -------------------------------------------------------------------------------------------------------
@router.get("/admin/scans/house/plan.svg", include_in_schema=False)
async def admin_house_plan(request: Request, h: Hub = Depends(hub)) -> Response:
    _home_only(request, h)
    if not _session(request, h):
        raise error(401, "unauthorized", "Sign in to the hub's admin page first")
    return await _house_svg(h)


@router.get("/admin/scans/{sid}/plan.svg", include_in_schema=False)
async def admin_plan(sid: str, request: Request, h: Hub = Depends(hub)) -> Response:
    _home_only(request, h)
    if not _session(request, h):
        raise error(401, "unauthorized", "Sign in to the hub's admin page first")
    return _svg(h, sid)
