"""The Cameras screen on the TV: every camera, a picture and live video, with the TV's own sign-in.

GET  /v1/tv/cameras                     [{id, name, room, door, snapshot_url, stream_url, stream}] door cameras first,
                                        one row per camera: a Home Assistant camera with the same name as a Frigate
                                        one is the same camera and is left out
GET  /v1/tv/cameras/{cam}/snapshot.jpg  the latest frame (Frigate for its own cameras, else Home Assistant); 404 for
                                        a Frigate camera with no frames, instead of Frigate's "No frames" picture
GET  /v1/tv/cameras/{cam}/stream        HLS through go2rtc (lines point back here), else MJPEG
GET  /v1/tv/cameras/{cam}/media?src=    one go2rtc playlist or segment; `src` is a go2rtc path, never a URL

Grown-up TV profiles only: a kids' profile gets 403 and the TV hides the screen. The TV never sees go2rtc,
Frigate or the camera logins.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import Response

from ..adapters.base import AdapterError
from ..home_alerts import playlist_folder, rewrite_playlist
from ..state import Hub
from .deps import Caller, caller, error, hub
from .home_alerts import _relay

router = APIRouter(prefix="/v1/tv/cameras", tags=["tv"])

PLAYLIST = "application/vnd.apple.mpegurl"


def _see(c: Caller) -> None:
    s = c.subject
    if not s.tv or s.is_child_like:
        raise error(403, "forbidden", "Not available")


def _key(name: Any) -> str:
    """`140 Front House`, `140_front_house` and `140 front-house` are one camera."""
    return re.sub(r"[^a-z0-9]", "", str(name or "").casefold())


# Home Assistant `camera.` entities that aren't cameras for a wall of pictures: a vacuum's map, a wall tablet's own
# front camera or screensaver (Fully Kiosk).
NOT_A_CAMERA = re.compile(r"(^|[\s_])(map|tablet|kiosk|screensaver)($|[\s_])", re.I)
# A camera integration's extra streams of one camera (Reolink: `_fluent`, `_clear`, `_lens_0`); Frigate already shows
# the house's cameras, so with Frigate on these are the same cameras again.
SUBSTREAM = re.compile(r"_(fluent|clear|sub|main|snapshots?)(_lens_\d+)?$|_lens_\d+$", re.I)


def screen_rows(h: Hub) -> list[dict[str, Any]]:
    """The catalog with one row per camera. Home Assistant often lists a Frigate camera again under another entity id
    (the Frigate integration, or the camera's own integration); the Frigate row stays, as it has the live stream."""
    rows = h.home_alerts._catalog()
    frigate = set(h.frigate._info)
    taken = {_key(r["name"]) for r in rows if r["id"] in frigate} | {_key(r["id"]) for r in rows if r["id"] in frigate}

    def again(r: dict[str, Any]) -> bool:
        # `front_house_3`: Home Assistant's numbered copy of Frigate's `front_house`.
        base = re.sub(r"_\d+$", "", str(r["id"]))
        return _key(r["name"]) in taken or _key(r["id"]) in taken or (base != r["id"] and base in frigate)

    doorbell = (h.alerts.sources() or {}).get("doorbell_camera")

    def other(r: dict[str, Any]) -> bool:
        if r["id"] == doorbell:
            return False  # the camera the doorbell alert shows always stays
        if NOT_A_CAMERA.search(f"{r['id']} {r['name']}"):
            return True
        return bool(frigate) and bool(SUBSTREAM.search(str(r["id"])))

    return [r for r in rows if r["id"] in frigate or not (again(r) or other(r))]


def _camera(h: Hub, cam: str) -> dict[str, Any]:
    for row in h.home_alerts._catalog():
        if row["id"] == cam:
            return row
    raise error(404, "not_found", "No such camera")


def _route(cam: str) -> str:
    return f"/v1/tv/cameras/{cam}/media"


@router.get("")
async def cameras(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _see(c)
    go2rtc = bool(h.frigate.cfg.go2rtc_url)
    frigate = set(h.frigate._info)
    rows = [{
        **row,
        "snapshot_url": f"/v1/tv/cameras/{row['id']}/snapshot.jpg",
        "stream_url": f"/v1/tv/cameras/{row['id']}/stream",
        # go2rtc only carries Frigate's cameras; Home Assistant's own come as MJPEG from Home Assistant.
        "stream": "hls" if go2rtc and row["id"] in frigate else "mjpeg",
    } for row in screen_rows(h)]
    return {"cameras": rows}


@router.get("/{cam}/snapshot.jpg")
async def snapshot(cam: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    _see(c)
    _camera(h, cam)
    info = h.frigate._info.get(cam) if h.frigate.enabled else None
    if info is not None and info.get("online") is False:
        # Frigate answers a camera without frames with its own "No frames have been received" picture.
        raise error(404, "gone", "The camera isn't sending a picture")
    try:
        if info is not None:
            data = await h.frigate.latest_jpg(cam)
        else:
            # Not one of Frigate's cameras: asking Frigate for it failed every time and left the tile blank.
            data = await h.ha.camera_proxy(f"camera.{cam}")
    except AdapterError:
        raise error(404, "gone", "The camera didn't answer") from None
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/{cam}/stream")
async def stream(cam: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    _see(c)
    _camera(h, cam)
    on_go2rtc = bool(h.frigate.cfg.go2rtc_url) and cam in h.frigate._info
    playlist = await h.frigate.hls_playlist(cam) if on_go2rtc else None
    if playlist:
        body = rewrite_playlist(playlist, cam, "api/", route=_route(cam))
        return Response(body, media_type=PLAYLIST, headers={"Cache-Control": "no-store"})
    upstream = await h.frigate.open_go2rtc("api/stream.mjpeg", {"src": cam}) if on_go2rtc else None
    if upstream is None:
        try:
            upstream = await h.ha.camera_stream(f"camera.{cam}")
        except AdapterError:
            raise error(404, "gone", "The camera didn't answer") from None
    return _relay(upstream)


@router.get("/{cam}/media")
async def media(cam: str, src: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    _see(c)
    _camera(h, cam)
    upstream = await h.frigate.open_go2rtc(src)
    if upstream is None:
        raise error(404, "gone", "That part of the stream has passed")
    if src.split("?", 1)[0].endswith(".m3u8"):
        try:
            text = (await upstream.aread()).decode("utf-8", "replace")
        finally:
            await upstream.aclose()
        return Response(rewrite_playlist(text, cam, playlist_folder(src), route=_route(cam)),
                        media_type=PLAYLIST, headers={"Cache-Control": "no-store"})
    return _relay(upstream)
