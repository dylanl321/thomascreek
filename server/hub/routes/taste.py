"""A person's taste profile (hub/taste.py): see it, steer it, forget it, pause it.

A grown-up sees only their own. A parent (admin or adult) also sees and changes a child's, under
/v1/people/{id}/taste. A TV has no profile page, and View as never opens another grown-up's.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from .. import taste
from ..state import Hub
from .deps import Caller, caller, error, hub

router = APIRouter(prefix="/v1", tags=["taste"])


def _mine(h: Hub, c: Caller) -> dict[str, Any]:
    s = c.subject
    if getattr(s, "tv", False):
        raise error(403, "forbidden", "Taste profiles open on a phone, not on a TV")
    if not s.person_id:
        raise error(403, "forbidden", "This device isn't signed in as a person")
    person = h.db.person(s.person_id)
    if person is None:
        raise error(404, "not_found", "No such person")
    if c.viewer is not None and person["role"] != "child":
        raise error(403, "private", "Each grown-up's taste profile is only theirs")
    return person


def _theirs(h: Hub, c: Caller, person_id: str) -> dict[str, Any]:
    me = c.viewer or c.subject
    if getattr(me, "tv", False):
        raise error(403, "forbidden", "Taste profiles open on a phone, not on a TV")
    if person_id == me.person_id:
        return _mine(h, c)
    person = h.db.person(person_id)
    if person is None or person["role"] == "pending":
        raise error(404, "not_found", "No such person")
    if person["role"] != "child":
        raise error(403, "private", "Each grown-up's taste profile is only theirs")
    if me.role not in ("admin", "adult"):
        raise error(403, "forbidden", "Only a parent can see a child's taste profile")
    return person


def _log(h: Hub, c: Caller, person: dict[str, Any], what: str) -> None:
    me = c.viewer or c.subject
    if person["id"] != me.person_id:
        h.db.log("taste.edit", "ok", person_id=me.person_id, device_id=c.device["id"], target=person["id"],
                 detail=what)


async def _page(h: Hub, person: dict[str, Any]) -> dict[str, Any]:
    from ..tvpicks import warm_rows

    await asyncio.to_thread(warm_rows, h)  # titles of what they watched, read off the loop
    return taste.profile(h, person)


class ChangeBody(BaseModel):
    paused: bool | None = None
    more: list[str] | None = Field(default=None, max_length=12)
    less: list[str] | None = Field(default=None, max_length=12)


class ForgetBody(BaseModel):
    key: str | None = Field(default=None, max_length=200)   # one title; none = everything


class HideBody(BaseModel):
    key: str = Field(min_length=1, max_length=200)
    title: str | None = Field(default=None, max_length=200)
    hidden: bool = True


async def _change(h: Hub, c: Caller, person: dict[str, Any], body: ChangeBody) -> dict[str, Any]:
    taste.change(h.db, person["id"], paused=body.paused, more=body.more, less=body.less)
    _log(h, c, person, "taste " + ",".join(k for k, v in body.model_dump().items() if v is not None))
    return await _page(h, person)


async def _forget(h: Hub, c: Caller, person: dict[str, Any], body: ForgetBody) -> dict[str, Any]:
    taste.forget(h.db, person["id"], body.key)
    if body.key is None:
        taste.forget_summary(h, person["id"])
    _log(h, c, person, "taste forget " + ("everything" if body.key is None else "one title"))
    return await _page(h, person)


async def _hide(h: Hub, c: Caller, person: dict[str, Any], body: HideBody) -> dict[str, Any]:
    taste.hide(h.db, person["id"], body.key, body.title, body.hidden)
    _log(h, c, person, "taste hide" if body.hidden else "taste unhide")
    return await _page(h, person)


@router.get("/me/taste")
async def my_taste(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _page(h, _mine(h, c))


@router.patch("/me/taste")
async def change_my_taste(body: ChangeBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _change(h, c, _mine(h, c), body)


@router.post("/me/taste/forget")
async def forget_my_taste(body: ForgetBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _forget(h, c, _mine(h, c), body)


@router.post("/me/taste/hide")
async def hide_for_me(body: HideBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _hide(h, c, _mine(h, c), body)


@router.get("/people/{person_id}/taste")
async def their_taste(person_id: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _page(h, _theirs(h, c, person_id))


@router.patch("/people/{person_id}/taste")
async def change_their_taste(person_id: str, body: ChangeBody, c: Caller = Depends(caller),
                             h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _change(h, c, _theirs(h, c, person_id), body)


@router.post("/people/{person_id}/taste/forget")
async def forget_their_taste(person_id: str, body: ForgetBody, c: Caller = Depends(caller),
                             h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _forget(h, c, _theirs(h, c, person_id), body)


@router.post("/people/{person_id}/taste/hide")
async def hide_for_them(person_id: str, body: HideBody, c: Caller = Depends(caller),
                        h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _hide(h, c, _theirs(h, c, person_id), body)


class TvHideBody(HideBody):
    person: str = Field(min_length=1, max_length=64)


@router.post("/tv/taste/hide")
async def hide_from_tv(body: TvHideBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """"Not for me" on a TV, for the person picked on it. It changes nothing else and returns no profile: the
    profile page is a phone's."""
    if not getattr(c.subject, "tv", False):
        raise error(403, "forbidden", "Use /v1/me/taste/hide from a phone")
    person = h.db.person(body.person)
    if person is None or person["role"] == "pending":
        raise error(404, "not_found", "Pick who's watching first")
    taste.hide(h.db, person["id"], body.key, body.title, body.hidden)
    h.db.log("taste.edit", "ok", device_id=c.device["id"], target=person["id"],
             detail="taste hide from tv" if body.hidden else "taste unhide from tv", source="tv")
    return {"ok": True, "hidden": body.hidden}
