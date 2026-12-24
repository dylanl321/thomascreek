"""The wall tablets' cameras (hub/wallcameras.py): pictures cut to size, and one live video.

GET /v1/wall/cameras/{cam}                an opened camera: its live video and what it saw lately
GET /v1/wall/cameras/{cam}/frame.jpg?h=   the latest picture, about `h` pixels tall; 404 while the camera sends none
GET /v1/wall/cameras/{cam}/stream         HLS through go2rtc, every line pointing back at the hub
GET /v1/wall/cameras/{cam}/media?src=     one go2rtc playlist or segment; `src` is a go2rtc path, never a URL
GET /v1/wall/cameras/{cam}/clips/{event}  one recorded clip, passed on as Frigate writes it

For whoever may see that camera (hub/policy.py: our wall app at home, and grown-ups at home). The tablet never sees
go2rtc, Frigate or the cameras' logins.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from ..adapters.base import AdapterError
from ..home_alerts import playlist_folder, rewrite_playlist
from ..state import Hub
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
async def stream(cam: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    _see(h, c, cam)
    playlist = await h.wall_cameras.playlist(cam)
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
