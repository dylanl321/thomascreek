"""The wall tablets' cameras (hub/wallcameras.py): pictures cut to size, and one live video.

GET /v1/wall/cameras/{cam}                an opened camera: its live video and what it saw lately
GET /v1/wall/cameras/{cam}/frame.jpg?h=   the latest picture, about `h` pixels tall; 404 while the camera sends none
GET /v1/wall/cameras/{cam}/stream?full=   HLS through go2rtc, every line pointing back at the hub
GET /v1/wall/cameras/{cam}/media?src=     one go2rtc playlist or segment; `src` is a go2rtc path, never a URL
GET /v1/wall/cameras/{cam}/clips/{event}  one recorded clip, passed on as Frigate writes it

Looking back (hub/wallfootage.py):
GET /v1/wall/cameras/visits?day=&kind=&camera=&before=   what every camera saw, newest first
GET /v1/wall/cameras/{cam}/day?day=                      one camera's day: its small pictures and its visits
GET /v1/wall/cameras/{cam}/film/{start}.jpg              one sheet of small pictures
GET /v1/wall/cameras/{cam}/at.jpg?t=&h=                  one sharp picture of a moment
GET /v1/wall/cameras/{cam}/footage/{start}/{end}/{file}  the recording as HLS, master.m3u8 first; an hour at most

For whoever may see that camera (hub/policy.py: our wall app at home, and grown-ups at home). The tablet never sees
go2rtc, Frigate or the cameras' logins.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from ..adapters.base import AdapterError
from ..camerasense import KIND_LABELS
from ..home_alerts import playlist_folder, rewrite_playlist
from ..state import Hub
from ..wallfootage import playlist as footage_playlist
from .deps import Caller, caller, error, hub, need
from .home_alerts import _relay

router = APIRouter(prefix="/v1/wall/cameras", tags=["wall tablets"])

PLAYLIST = "application/vnd.apple.mpegurl"


def _see(h: Hub, c: Caller, cam: str) -> None:
    need(h, c, "cameras")
    if not c.subject.at_home:
        # Away from home a camera asks for Face ID (/v1/cameras/{cam}/pass); a wall is never away.
        raise error(403, "forbidden", "Only at home")
    info = h.frigate._info.get(cam) or {}
    if cam not in h.camera_sense.allowed_cameras(c.subject) or not info.get("enabled", True):
        raise error(404, "not_found", "No such camera")


@router.get("/visits")
async def visits(day: str | None = None, kind: str | None = None, camera: str | None = None,
                 before: float | None = None, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "cameras")
    if not c.subject.at_home:
        raise error(403, "forbidden", "Only at home")
    if camera:
        _see(h, c, camera)
    if kind and kind not in KIND_LABELS:
        raise error(400, "bad_kind", "Kind is person, car, package or animal")
    try:
        return await h.wall_footage.visits(c.subject, day=day, kind=kind, camera=camera, before=before)
    except ValueError:
        raise error(400, "bad_day", "Day is YYYY-MM-DD") from None
    except AdapterError:
        raise error(503, "unavailable", "The cameras aren't answering right now. Try again in a minute.") from None


@router.get("/{cam}")
async def opened(cam: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _see(h, c, cam)
    return await h.wall_cameras.opened(cam)


@router.get("/{cam}/frame.jpg")
async def frame(cam: str, height: int = Query(default=360, alias="h", ge=1, le=4000), c: Caller = Depends(caller),
                h: Hub = Depends(hub)) -> Response:
    _see(h, c, cam)
    try:
        data = await h.wall_cameras.frame(cam, height)
    except AdapterError:
        raise error(404, "gone", "The camera isn't sending a picture") from None
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/{cam}/stream")
async def stream(cam: str, full: bool = False, c: Caller = Depends(caller),
                h: Hub = Depends(hub)) -> Response:
    _see(h, c, cam)
    playlist = await h.wall_cameras.playlist(cam, full)
    if not playlist:
        raise error(404, "gone", "No live video from this camera right now")
    h.db.log("camera.view", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=f"camera.{cam}")
    return Response(rewrite_playlist(playlist, cam, "api/", route=f"/v1/wall/cameras/{cam}/media"),
                    media_type=PLAYLIST, headers={"Cache-Control": "no-store"})


@router.get("/{cam}/clips/{event_id}")
async def clip(cam: str, event_id: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    """A clip starts on the tablet while the rest is still coming: half a minute of a 4K camera is about 40 MB, and
    waiting for all of it (/v1/cameras/events/{id}/clip.mp4) took longer than a tablet waits."""
    _see(h, c, cam)
    if not re.fullmatch(r"[0-9A-Za-z.\-_]{1,80}", event_id) or ".." in event_id:
        raise error(404, "not_found", "No such clip")
    try:
        event = await h.frigate.event(event_id)
    except AdapterError:
        event = {}
    if event.get("camera") != cam:
        raise error(404, "not_found", "No such clip")
    upstream = await h.frigate.open_event_clip(event_id)
    if upstream is None:
        raise error(404, "gone", "That clip isn't there any more")
    return _relay(upstream)


@router.get("/{cam}/day")
async def day(cam: str, day: str | None = None, c: Caller = Depends(caller),
                h: Hub = Depends(hub)) -> dict[str, Any]:
    _see(h, c, cam)
    try:
        return await h.wall_footage.day(cam, day)
    except ValueError:
        raise error(400, "bad_day", "Day is YYYY-MM-DD, today at the latest") from None
    except AdapterError:
        raise error(503, "unavailable", "The recordings aren't answering right now. Try again in a minute.") from None


@router.get("/{cam}/film/{start}.jpg")
async def film(cam: str, start: int, c: Caller = Depends(caller),
                h: Hub = Depends(hub)) -> Response:
    _see(h, c, cam)
    try:
        data = await h.wall_footage.film(cam, start)
    except AdapterError:
        data = None
    if not data:
        raise error(404, "gone", "No pictures of that time")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/{cam}/at.jpg")
async def at(cam: str, t: float, height: int = Query(default=720, alias="h", ge=1, le=4000),
             c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    _see(h, c, cam)
    try:
        data = await h.wall_footage.at(cam, t, height)
    except AdapterError:
        raise error(404, "gone", "Nothing was recorded then") from None
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/{cam}/footage/{start}/{end}/{name}")
async def footage(cam: str, start: int, end: int, name: str, c: Caller = Depends(caller),
                h: Hub = Depends(hub)) -> Response:
    _see(h, c, cam)
    upstream = await h.wall_footage.footage(cam, start, end, name)
    if upstream is None:
        raise error(404, "gone", "Nothing was recorded then")
    if not name.endswith(".m3u8"):
        return _relay(upstream)
    try:
        text = (await upstream.aread()).decode("utf-8", "replace")
    finally:
        await upstream.aclose()
    if name == "master.m3u8":
        h.db.log("camera.playback", "ok", person_id=c.subject.person_id, device_id=c.device["id"],
                 target=f"camera.{cam}")
    return Response(footage_playlist(text), media_type=PLAYLIST, headers={"Cache-Control": "no-store"})


@router.get("/{cam}/media")
async def media(cam: str, src: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    _see(h, c, cam)
    path = src.split("?", 1)[0]
    if not path.startswith("api/hls/"):
        raise error(404, "not_found", "Not part of a stream")
    upstream = await h.frigate.open_go2rtc(src)
    if upstream is None:
        raise error(404, "gone", "That part of the stream has passed")
    if path.endswith(".m3u8"):
        try:
            text = (await upstream.aread()).decode("utf-8", "replace")
        finally:
            await upstream.aclose()
        return Response(rewrite_playlist(text, cam, playlist_folder(src), route=f"/v1/wall/cameras/{cam}/media"),
                        media_type=PLAYLIST, headers={"Cache-Control": "no-store"})
    return _relay(upstream)
