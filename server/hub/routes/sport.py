"""Follow my teams (hub/sportfollow.py): the team picker's lists, a person's own games, and Watch on TV.

What a person follows is a setting (`sport.teams`, `sport.hide_scores`, `sport.game_push`), changed with
PATCH /v1/me/settings like every other, so it follows them to every screen."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from .. import sportfollow, tvsport
from ..state import Hub
from .deps import Caller, caller, error, hub
from .tvguide import _media, _ready

router = APIRouter(prefix="/v1/sport", tags=["sport"])


@router.get("/teams")
async def teams(league: str | None = None, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Without `league`: the leagues to pick from (`whole` ones are followed as a series) and what this person
    follows. With `?league=NFL`: that league's teams, A to Z, each with the id to put in `sport.teams`."""
    _media(h, c)
    ids, hide, push = sportfollow.choices(h, c.subject.person_id)
    if league is None:
        return {"leagues": sportfollow.leagues(), "following": await sportfollow.teams(h).named(ids),
                "hide_scores": hide, "game_push": push}
    try:
        rows = await sportfollow.teams(h).league(league)
    except tvsport.SportError as exc:
        status = 404 if "doesn't follow" in str(exc) else 503
        raise error(status, "not_found" if status == 404 else "unavailable", str(exc)) from None
    mine = set(ids)
    return {"league": league, "whole": sportfollow.series(league),
            "teams": [{**t, "following": t["id"] in mine} for t in rows]}


@router.get("/mine")
async def mine(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """This person's teams and their games on now or soon, each with the house channel to watch it on. Scores are
    left out for someone who hides them."""
    kids = _media(h, c)
    ids, hide, push = sportfollow.choices(h, c.subject.person_id)
    body: dict[str, Any] = {"teams": await sportfollow.teams(h).named(ids), "hide_scores": hide, "game_push": push,
                            "games": [], "at": time.time()}
    if not ids:
        return body
    await _ready(h)
    games = await sportfollow.matched(h, kids, body["at"])
    body["games"] = [g for g in sportfollow.personalize(games, ids, hide) if g.get("mine")]
    return body


class WatchBody(BaseModel):
    game_id: str = Field(min_length=1, max_length=200)
    tv_id: str | None = Field(default=None, max_length=200)


@router.post("/watch")
async def watch(body: WatchBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Play a game on a TV: the one named, else the TV this person uses most. The channel is the hub's pick."""
    _media(h, c)
    try:
        return await sportfollow.watch(h, c.subject, body.game_id, body.tv_id)
    except sportfollow.WatchError as exc:
        raise error(exc.status, exc.code, exc.message) from None
