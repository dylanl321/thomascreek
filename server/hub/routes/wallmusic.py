"""Music on the wall tablets (hub/wallmusic.py, docs/wall-music.md).

GET  /v1/wall/music                {title, line, mine?, groups[], speakers[], sleep_min[]}: every speaker and what plays
GET  /v1/wall/music/library        {rows[{id, title, items}], pending, line?}: what to pick from
GET  /v1/wall/music/search?q=      {q, rows[], line?}
GET  /v1/wall/music/item?ref=      one playlist, album, station, artist or song, with its songs
GET  /v1/wall/music/art/{key}      a cover, as the lists above name it
POST /v1/wall/music/play           {speaker, ref, how, inside?}
POST /v1/wall/music/press          {speaker, key, position_s?, on?}
POST /v1/wall/music/volume         {speaker, volume, group?}
POST /v1/wall/music/together       {speaker, speakers[]}: exactly these play what that one plays
POST /v1/wall/music/move           {speaker, to}
POST /v1/wall/music/sleep          {speaker, minutes}: 0 takes it back
POST /v1/wall/music/keep           {ref, on}

Every POST but `keep` answers {ok, message?, now}, with `now` as the first GET. The `wall_music` event says to read it
again.
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..state import Hub
from ..wallscreens import VIEWERS
from ..walltiles import TileError
from .deps import Caller, caller, error, hub, need

router = APIRouter(prefix="/v1/wall/music", tags=["wall tablets"])

Speaker = Field(min_length=1, max_length=200)
Ref = Field(min_length=1, max_length=500)


def listener(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Caller:
    """The household's own devices, at home, that may play anywhere. Never a child's: music isn't
    sorted by age."""
    if c.subject.role not in VIEWERS or c.subject.is_child_like:
        raise error(403, "forbidden", "Music on the wall is for the household's own devices")
    need(h, c, "media.all")
    if not c.subject.at_home:
        raise error(403, "forbidden", "Only at home")
    return c


async def _said(work: Awaitable[dict[str, Any]]) -> dict[str, Any]:
    try:
        return await work
    except TileError as exc:
        raise error(exc.status, exc.code, exc.message) from None


@router.get("")
async def state(c: Caller = Depends(listener), h: Hub = Depends(hub)) -> dict[str, Any]:
    return h.wall_music.state(c.subject, c.device["id"])


@router.get("/library")
async def library(_c: Caller = Depends(listener), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _said(h.wall_music.rows())


@router.get("/search")
async def search(q: str = Query(max_length=80), _c: Caller = Depends(listener),
                 h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _said(h.wall_music.search(q))


@router.get("/item")
async def item(ref: str = Query(min_length=1, max_length=500), _c: Caller = Depends(listener),
               h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _said(h.wall_music.item(ref))


@router.get("/art/{key}")
async def art(key: str, _c: Caller = Depends(listener), h: Hub = Depends(hub)) -> Response:
    data = await h.wall_music.art(key)
    if data is None:
        raise error(404, "not_found", "No cover")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=604800, immutable"})


class Play(BaseModel):
    speaker: str = Speaker
    ref: str = Ref
    how: Literal["now", "shuffle", "next", "add", "like"] = "now"
    inside: str | None = Field(default=None, max_length=500)


@router.post("/play")
async def play(body: Play, c: Caller = Depends(listener), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _said(h.wall_music.play(c.subject, c.device["id"], body.speaker, body.ref, body.how, body.inside))


class Press(BaseModel):
    speaker: str = Speaker
    key: str = Field(max_length=20)
    position_s: int | None = Field(default=None, ge=0, le=86_400)
    on: bool | None = None


@router.post("/press")
async def press(body: Press, c: Caller = Depends(listener), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _said(h.wall_music.press(c.subject, c.device["id"], body.speaker, body.key, position_s=body.position_s,
                                          on=body.on))


class Volume(BaseModel):
    speaker: str = Speaker
    volume: int = Field(ge=0, le=100)
    group: bool = False


@router.post("/volume")
async def volume(body: Volume, c: Caller = Depends(listener), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _said(h.wall_music.volume(c.subject, c.device["id"], body.speaker, body.volume, whole=body.group))


class Together(BaseModel):
    speaker: str = Speaker
    speakers: list[str] = Field(min_length=1, max_length=40)


@router.post("/together")
async def together(body: Together, c: Caller = Depends(listener), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _said(h.wall_music.together(c.subject, c.device["id"], body.speaker, body.speakers))


class Move(BaseModel):
    speaker: str = Speaker
    to: str = Speaker


@router.post("/move")
async def move(body: Move, c: Caller = Depends(listener), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _said(h.wall_music.move(c.subject, c.device["id"], body.speaker, body.to))


class Sleep(BaseModel):
    speaker: str = Speaker
    minutes: int = Field(ge=0, le=180)


@router.post("/sleep")
async def sleep(body: Sleep, c: Caller = Depends(listener), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _said(h.wall_music.sleep(c.subject, c.device["id"], body.speaker, body.minutes))


class Keep(BaseModel):
    ref: str = Ref
    on: bool = True


@router.post("/keep")
async def keep(body: Keep, c: Caller = Depends(listener), h: Hub = Depends(hub)) -> dict[str, Any]:
    try:
        return h.wall_music.keep(c.subject, body.ref, body.on)
    except TileError as exc:
        raise error(exc.status, exc.code, exc.message) from None
