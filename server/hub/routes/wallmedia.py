"""The wall tablets' Watch page (hub/wallmedia.py): pick a film or a show, and it plays on the room's TV.

GET  /v1/wall/media               {title, now, rows[{id, title, items}]}: what there is to watch, and what is on
GET  /v1/wall/media/now           what that TV is doing, in words, with the buttons it takes
GET  /v1/wall/media/title?ref=    one film or show: its words, what Play starts, its seasons
GET  /v1/wall/media/search?q=     films and shows by name
POST /v1/wall/media/pick          {skip?, wait?}: "Pick for me", a few titles with the reason for each
POST /v1/wall/media/play          {ref, shuffle?, lights?}: turn the TV on, open Thomas Creek TV and play it
POST /v1/wall/media/something     "Put something on": the hub picks one title and starts it
POST /v1/wall/media/press         {key, position_s?, track?}: a button from `now`, `seek` or `track`

Which TV comes from the Watch tile on the tablet's own screen, never from the call. `id` is a screen, as on
/v1/wall/screen, for an admin looking at one.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from ..actions import ActionError
from ..state import Hub
from ..wallmedia import Screen, _the
from ..wallscreens import VIEWERS, WallError
from ..walltiles import TileError
from .deps import Caller, caller, error, hub, need

log = logging.getLogger("hub.wallmedia")
router = APIRouter(prefix="/v1/wall/media", tags=["wall tablets"])


def _params(h: Hub, c: Caller, screen: str | None) -> dict[str, Any]:
    if c.subject.role not in VIEWERS:
        raise error(403, "forbidden", "Wall screens are for the household's own devices")
    need(h, c, "media.all")
    if not c.subject.at_home:
        raise error(403, "forbidden", "Only at home")
    try:
        return h.wall_media.params(c.subject, c.device.get("id"), screen)
    except (WallError, TileError) as exc:
        raise error(exc.status, exc.code, exc.message) from None


def _screen(h: Hub, c: Caller, screen: str | None) -> Screen:
    sc = h.wall_media.screen(c.subject, _params(h, c, screen))
    if sc.why_not:
        raise error(409, "no_tv", sc.why_not)
    return sc


async def _said(work: Awaitable[Any]) -> Any:
    try:
        return await work
    except TileError as exc:
        raise error(exc.status, exc.code, exc.message) from None


@router.get("")
async def media(id: str | None = None, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    sc = _screen(h, c, id)
    rows = await h.wall_media.rows(sc)
    return {"title": f"Watch on {_the(sc.name)}", "now": h.wall_media.now(c.subject, sc), "rows": rows}


@router.get("/now")
async def now(id: str | None = None, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return h.wall_media.now(c.subject, h.wall_media.screen(c.subject, _params(h, c, id)))


@router.get("/title")
async def title(ref: str = Query(min_length=1, max_length=120), id: str | None = None, c: Caller = Depends(caller),
                h: Hub = Depends(hub)) -> dict[str, Any]:
    page: dict[str, Any] = await _said(h.wall_media.title(_screen(h, c, id), ref))
    lights = h.wall_lights.offer(c.subject, ref) if page.get("play") else None
    return {**page, "lights": lights} if lights else page


@router.get("/search")
async def search(q: str = Query(max_length=80), id: str | None = None, c: Caller = Depends(caller),
                 h: Hub = Depends(hub)) -> dict[str, Any]:
    return {"q": q, "items": await _said(h.wall_media.search(_screen(h, c, id), q))}


class Pick(BaseModel):
    skip: list[str] = Field(default_factory=list, max_length=60)    # the `key` of each pick already shown
    wait: bool = False          # the model's picks, after an answer that said `pending`


@router.post("/pick")
async def pick(body: Pick, id: str | None = None, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    skip = [k for k in body.skip if 0 < len(k) <= 200]
    return await _said(h.wall_media.picks(_screen(h, c, id), skip, wait=body.wait))


class Play(BaseModel):
    ref: str = Field(min_length=1, max_length=120)
    shuffle: bool = False       # with a show's id: its episodes in a random order
    lights: str | None = Field(default=None, max_length=120)    # one of the title's `lights.options`


@router.post("/play")
async def play(body: Play, id: str | None = None, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    params = _params(h, c, id)
    if body.lights:
        try:
            h.wall_lights.choose(c.subject, body.ref, body.lights)
        except ActionError as exc:      # a scene that is gone meanwhile: the film matters more
            log.info("wall play: its lights: %s", exc.error)
    return await _said(h.wall_media.play(c.subject, params, body.ref, shuffle=body.shuffle))


@router.post("/something")
async def something(id: str | None = None, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _said(h.wall_media.something(c.subject, _params(h, c, id)))


class Press(BaseModel):
    key: str = Field(max_length=20)
    position_s: int | None = Field(default=None, ge=0, le=86_400)      # for `seek`
    track: str | None = Field(default=None, max_length=8)               # for `track`: an id from now.audio or subtitles


@router.post("/press")
async def press(body: Press, id: str | None = None, c: Caller = Depends(caller),
                h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _said(h.wall_media.press(c.subject, _params(h, c, id), body.key, position_s=body.position_s,
                                          track=body.track))
