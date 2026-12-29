"""Wall tablet screens (hub/wallscreens.py).

GET    /v1/wall/screen?id=          the screen this tablet shows, its theme and the grid (ETag; 304 when unchanged)
                                    an admin's device may ask for any, and for another hour: id=basement--13
GET    /v1/wall/screens             admin: every screen, theme and which tablet shows which
PUT    /v1/wall/screens/{id}        admin: save a screen (checked; every tablet showing it reloads)
DELETE /v1/wall/screens/{id}        admin: remove a saved screen (a starter comes back)
PUT    /v1/wall/themes/{id}         admin: save a theme
PUT    /v1/wall/devices/{device_id} admin: {screen: id|null} which screen a tablet shows

GET    /v1/wall/now                 a camera to show over the page and the tablet's own light (hub/wallsignals.py)
GET    /v1/wall/data?id=            what the wall's own tiles on that screen show (hub/walltiles.py)
GET    /v1/wall/page?ref=&tab=&range=  one thing in full, opened from a tile (hub/wallpages)
POST   /v1/wall/steam               {on: true, minutes, temp} or {on: false}
POST   /v1/wall/tick                {kind: step|chore|shopping, id, person, list?, done?}
GET    /v1/wall/photos/{id}         one of the family's pictures for backgrounds and photo frames (hub/wallphotos.py)
GET    /v1/wall/scenes/{name}       the house by the creek, for backgrounds (hub/wallidle.py)
GET    /v1/wall/house               the house in 3D as it is lit now, and this tablet's room (hub/wallhouse.py)
GET    /v1/wall/house/{name}        one of its pictures
GET    /v1/wall/radar/{view}/{time}/{w}x{h}.jpg   one radar picture, as `radar` lists them (hub/wallradar.py)
GET    /v1/wall/radar/map           the radar to move, zoom and step through time (docs/wall-weather.md)
GET    /v1/wall/radar/map/{id}/{z}/{x}/{y}/{w}x{h}.jpg
GET    /v1/wall/update?version_code the wall app's own update (hub/phoneapp.py WallApp)
GET    /v1/wall/update/apk

A tablet learns of a change from the `wall_screen` event on /v1/events and asks again with If-None-Match.
"""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from .. import wallhouse, wallidle, wallphotos
from ..faults import note
from ..policy import WALL_PLATFORM
from ..state import Hub
from ..wallpages import Ask, PageError
from ..wallscreens import VIEWERS, WallError
from ..walltiles import TileError
from .deps import Caller, caller, error, hub, need

router = APIRouter(prefix="/v1/wall", tags=["wall tablets"])


def _fail(exc: WallError | TileError | PageError):
    return error(exc.status, exc.code, exc.message)


@router.get("/screen")
async def screen(request: Request, id: str | None = None, app: str | None = Query(None, max_length=40),
                 c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    h.wall.runs(c.device, app)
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


@router.get("/now")
async def now(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """The doorbell or movement to show over whatever is up, and the light that goes with the house right now."""
    try:
        body = h.wall.body(c.subject, c.device.get("id"))
    except WallError as exc:
        raise _fail(exc) from None
    picked = body.get("picked") or {}
    going = body["screen"].get("moment") if picked.get("by") == "activity" else None
    timers = h.wall_timers.view(c.subject)  # a kitchen timer shows, and rings, over whatever is up
    glow = h.wall.glow(c.subject, c.device.get("id"))
    try:
        on = h.wall_on.light(c.subject, c.device.get("id"))
    except Exception as exc:  # noqa: BLE001  nor does a colour that can't be told
        note("wall light", exc)
        on = None
    out = {**h.wall_signals.now(c.subject, body.get("light"), going, glow, on),
           **({"timers": timers} if timers else {})}
    try:
        playing = h.wall_media.playing(c.subject, c.device.get("id"))
    except Exception as exc:  # noqa: BLE001  a player that can't be read never costs a tablet its doorbell
        note("wall playing", exc)
        playing = None
    return {**out, **({"playing": playing} if playing else {})}


@router.get("/data")
async def data(request: Request, id: str | None = None, c: Caller = Depends(caller),
               h: Hub = Depends(hub)) -> dict[str, Any]:
    """The hub's own tiles on this tablet's screen, each under its place (`steam@0,1`)."""
    try:
        screen = h.wall.body(c.subject, c.device.get("id"), id)["screen"]
    except WallError as exc:
        raise _fail(exc) from None
    idle = screen.get("idle") or {}
    layouts = [screen["layout"], idle.get("layout") or [], (idle.get("night") or {}).get("layout") or []]
    layouts += [p["layout"] for p in screen.get("pages") or []]
    with wallidle.as_if(h.wall.hour(id)):   # an admin's test device: the day board says what it would at that hour
        out: dict[str, Any] = {"tiles": await h.wall_tiles.data(request.app, c.subject, layouts)}
    if any(x["id"] == "steam_shower" for x in screen["links"]) and not c.subject.is_child_like:
        out["steam"] = h.wall_tiles.steam(c.subject)  # the pill that opens the screen says how long is left
    return out


@router.get("/page")
async def page(ref: str = Query(max_length=200), tab: str | None = Query(None, max_length=60),
               range: str | None = Query(None, max_length=20), c: Caller = Depends(caller),
               h: Hub = Depends(hub)) -> dict[str, Any]:
    """A subpage as sections the tablet draws. Every kind decides for itself what this caller may see."""
    if c.subject.role not in VIEWERS or c.subject.tv:
        raise error(403, "forbidden", "Wall pages are for the household's own devices")
    try:
        return await h.wall_pages.page(c.subject, ref, Ask(tab=tab, range=range))
    except PageError as exc:
        raise _fail(exc) from None


class Steam(BaseModel):
    on: bool
    minutes: int = Field(default=15, ge=1, le=60)
    temp: int = Field(default=110, ge=60, le=130)


@router.post("/steam")
async def steam(body: Steam, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    if c.subject.is_child_like or c.subject.tv or not h.policy.has(c.subject, "climate.all"):
        raise error(403, "forbidden", "A grown-up runs the steam shower")
    try:
        if body.on:
            return await h.wall_tiles.steam_start(c.subject, body.minutes, body.temp)
        return await h.wall_tiles.steam_stop(c.subject)
    except TileError as exc:
        raise _fail(exc) from None


class Tick(BaseModel):
    kind: Literal["step", "chore", "shopping"]
    id: str = Field(min_length=1, max_length=80)
    person: str = Field(default="", max_length=60)
    list: str | None = Field(default=None, max_length=30)
    done: bool = True


@router.post("/tick")
async def tick(body: Tick, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """A step on a child's list (kept for the day) or one of their chores on the family board."""
    try:
        return await h.wall_tiles.tick(c.subject, body.model_dump())
    except TileError as exc:
        raise _fail(exc) from None


@router.get("/photos/{pid}")
async def photo(pid: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    if c.subject.role not in VIEWERS:
        raise error(403, "forbidden", "Wall pictures are for the household's own devices")
    path = wallphotos.files(h).get(pid)
    if path is None:
        raise error(404, "not_found", "That picture was removed")
    return FileResponse(path, media_type=wallphotos.TYPES[path.suffix[1:]],
                        headers={"Cache-Control": "private, max-age=31536000, immutable"})


@router.get("/scenes/{name}")
async def scene(name: str, c: Caller = Depends(caller)) -> Response:
    if c.subject.role not in VIEWERS:
        raise error(403, "forbidden", "Wall pictures are for the household's own devices")
    path = wallidle.scene_file(name)
    if path is None:
        raise error(404, "not_found", "No such picture")
    return FileResponse(path, media_type="image/webp",
                        headers={"Cache-Control": "private, max-age=31536000, immutable"})


@router.get("/house")
async def house(request: Request, id: str | None = None, c: Caller = Depends(caller),
                h: Hub = Depends(hub)) -> dict[str, Any]:
    """What the screensaver shows of the house, and what to do when somebody walks in."""
    try:
        screen = h.wall.body(c.subject, c.device.get("id"), id)["screen"]
    except WallError as exc:
        raise _fail(exc) from None
    if c.subject.is_child_like:             # the line may be from the grown-ups' calendar (CHILD_NOT)
        return await h.wall_house.body(c.subject, c.device.get("id"), screen)
    tile = {"tile": "glance", "x": 0, "y": 0, "w": 12, "h": 1}
    line = (await h.wall_tiles.data(request.app, c.subject, [[tile]])).get("glance@0,0") or {}
    row = next(iter((line.get("card") or {}).get("rows") or []), None)
    with wallidle.as_if(h.wall.hour(id)):   # an admin's test device looking at another hour
        return await h.wall_house.body(c.subject, c.device.get("id"), screen, row)


@router.get("/house/{name}")
async def house_picture(name: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    if c.subject.role not in VIEWERS or c.subject.tv:
        raise error(403, "forbidden", "Wall pictures are for the household's own devices")
    keep = {"Cache-Control": "private, max-age=31536000, immutable"}
    if (path := wallhouse.lamp_file(name)) is not None:
        return FileResponse(path, media_type="image/webp", headers=keep)
    got = await asyncio.to_thread(h.wall_house.drawn.get, name)
    if got is None:
        raise error(404, "not_found", "No such picture")
    return Response(got, media_type="image/webp", headers=keep)


def _radar_only(c: Caller) -> None:
    if c.subject.role not in VIEWERS or c.subject.is_child_like:
        raise error(403, "forbidden", "The radar is for the house's own wall tablets and grown-ups")


@router.get("/radar/map")
async def radar_map(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _radar_only(c)
    try:
        got = await h.wall_radar.map()
    except Exception as exc:  # noqa: BLE001  said below
        note("wall radar map", exc)
        raise error(503, "radar", "The radar didn't answer. Try again in a minute.") from None
    if got is None:
        raise error(404, "no_place", "The hub doesn't know where the house is yet")
    return got


@router.get("/radar/map/{at}/{z}/{x}/{y}/{w}x{h}.jpg")
async def radar_map_picture(at: str, z: int, x: int, y: int, w: int, h: int, c: Caller = Depends(caller),
                            hb: Hub = Depends(hub)) -> Response:
    _radar_only(c)
    try:
        data = await hb.wall_radar.map_picture(at, z, x, y, w, h)
    except Exception as exc:  # noqa: BLE001  answered below as a missing picture
        note("wall radar map", exc)
        data = None
    if data is None:
        raise error(404, "gone", "No radar picture for that time and place")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=10800, immutable"})


@router.get("/radar/{view}/{at}/{w}x{h}.jpg")
async def radar(view: str, at: str, w: int, h: int, c: Caller = Depends(caller),
                hb: Hub = Depends(hub)) -> Response:
    """The map shows where the house is, so it goes where the radar tile goes and nowhere else."""
    _radar_only(c)
    try:
        data = await hb.wall_radar.picture(view, at, w, h)
    except Exception as exc:  # noqa: BLE001  answered below as a missing picture
        note("wall radar", exc)
        data = None
    if data is None:
        raise error(404, "gone", "No radar picture for that time")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=10800, immutable"})


def _wall_only(c: Caller) -> None:
    if c.subject.role != "admin" and c.device.get("platform") != WALL_PLATFORM:
        raise error(403, "forbidden", "Only a wall tablet updates itself from here")


@router.get("/update")
async def update(version_code: int | None = None, c: Caller = Depends(caller),
                 h: Hub = Depends(hub)) -> dict[str, Any]:
    """The newest `wall-*` build the hub keeps, in the same shape as the phone app's update. The tablet checks the
    file's sha256 and signer itself before it installs it."""
    _wall_only(c)
    build = await h.wall_app.ensure()
    code = (build or {}).get("version_code")
    if not build or not isinstance(code, int):
        why = h.wall_app.last_error or "No wall app build yet"
        raise error(503, "no_build", f"{why}. The tablet looks again later.")
    if version_code is not None and version_code >= code:
        return {"up_to_date": True, "version_code": code}
    return {"up_to_date": False, "version_code": code, "version_name": build.get("version_name"),
            "notes": build.get("notes") or "", "size": build.get("size"), "sha256": build.get("sha256"),
            "signer_sha256": build.get("signer_sha256"), "tag": build.get("tag"), "apk_path": "/v1/wall/update/apk"}


@router.get("/update/apk")
async def update_apk(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    _wall_only(c)
    build = await h.wall_app.ensure()
    if not build:
        raise error(503, "no_build", "No wall app build yet. The tablet looks again later.")
    h.db.log("wallapp.update", "ok", device_id=c.device["id"], params={"tag": build.get("tag")})
    return FileResponse(h.wall_app.path, media_type="application/vnd.android.package-archive",
                        filename=h.wall_app.apk)
