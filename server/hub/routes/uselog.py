"""What the hub learned from a person's taps (hub/uselog.py): see it, answer its "Quiet it?" offers, forget, pause.

A grown-up sees only their own. A parent (admin or adult) also sees and changes a child's, under
/v1/people/{id}/use. A TV has no page, and View as never opens another grown-up's.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from .. import uselog
from ..state import Hub
from .deps import Caller, caller, error, hub

router = APIRouter(prefix="/v1", tags=["uselog"])


def _mine(h: Hub, c: Caller) -> dict[str, Any]:
    s = c.subject
    if getattr(s, "tv", False):
        raise error(403, "forbidden", "What the hub learned opens on a phone, not on a TV")
    if not s.person_id:
        raise error(403, "forbidden", "This device isn't signed in as a person")
    person = h.db.person(s.person_id)
    if person is None:
        raise error(404, "not_found", "No such person")
    if c.viewer is not None and person["role"] != "child":
        raise error(403, "private", "What the hub learned about each grown-up is only theirs")
    return person


def _theirs(h: Hub, c: Caller, person_id: str) -> dict[str, Any]:
    me = c.viewer or c.subject
    if getattr(me, "tv", False):
        raise error(403, "forbidden", "What the hub learned opens on a phone, not on a TV")
    if person_id == me.person_id:
        return _mine(h, c)
    person = h.db.person(person_id)
    if person is None or person["role"] == "pending":
        raise error(404, "not_found", "No such person")
    if person["role"] != "child":
        raise error(403, "private", "What the hub learned about each grown-up is only theirs")
    if me.role not in ("admin", "adult"):
        raise error(403, "forbidden", "Only a parent can see what the hub learned about a child")
    return person


def _owner(person: dict[str, Any]) -> str:
    return f"person:{person['id']}"[:80]


def _still_on(h: Hub, person: dict[str, Any]) -> Any:
    cats = h.notify.prefs(person)

    def on(use_key: str) -> bool:
        kind, _, ident = use_key.partition(":")
        return bool(cats.get(ident)) if kind == "notify" else True
    return on


def _page(h: Hub, person: dict[str, Any]) -> dict[str, Any]:
    return h.uselog.page(_owner(person), still_on=_still_on(h, person))


def _log(h: Hub, c: Caller, person: dict[str, Any], what: str) -> None:
    me = c.viewer or c.subject
    h.db.log("use.edit", "ok", person_id=me.person_id, device_id=c.device["id"], target=person["id"], detail=what)


class ChangeBody(BaseModel):
    paused: bool


class ForgetBody(BaseModel):
    use_key: str | None = Field(default=None, max_length=100)   # one thing; none = everything


class QuietBody(BaseModel):
    use_key: str = Field(min_length=3, max_length=100)
    quiet: bool                                                 # true = yes, quiet it; false = not now / bring back


def _quiet(h: Hub, c: Caller, person: dict[str, Any], body: QuietBody) -> dict[str, Any]:
    got = uselog.split(body.use_key)
    if got is None or got[0] not in uselog.OFFER_KINDS:
        raise error(400, "bad_request", "Only notices and Home cards can be quieted")
    kind, ident = got
    owner = _owner(person)
    was_quiet = h.uselog.quieted(owner, body.use_key)
    h.uselog.answer(owner, body.use_key, body.quiet)
    if kind == "notify" and body.quiet:
        # Yes: that notice category is off for this person, the same switch as Settings > Notifications.
        # The screen editor still lets a safety alert through.
        h.notify.set_prefs(person["id"], {ident: False}, by_admin=False)
    elif kind == "notify" and was_quiet:
        # Brought back after a yes: the category is on again. A plain "Not now" leaves it as it is.
        h.notify.set_prefs(person["id"], {ident: True}, by_admin=False)
    _log(h, c, person, f"use quiet {body.use_key} {'yes' if body.quiet else 'no'}")
    return _page(h, person)


@router.get("/me/use")
async def my_use(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """{paused, learned:[{use_key, kind, id, label, weight, last_used}], sinking:[{use_key, label, why}],
    quieted:[{use_key, at}], offers:[{use_key, kind, id, label, why, ask}]}"""
    return _page(h, _mine(h, c))


@router.patch("/me/use")
async def change_my_use(body: ChangeBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    person = _mine(h, c)
    h.uselog.pause(_owner(person), body.paused)
    return _page(h, person)


@router.post("/me/use/forget")
async def forget_my_use(body: ForgetBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    person = _mine(h, c)
    h.uselog.forget(_owner(person), body.use_key)
    return _page(h, person)


@router.post("/me/use/quiet")
async def quiet_mine(body: QuietBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return _quiet(h, c, _mine(h, c), body)


@router.get("/people/{person_id}/use")
async def their_use(person_id: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return _page(h, _theirs(h, c, person_id))


@router.patch("/people/{person_id}/use")
async def change_their_use(person_id: str, body: ChangeBody, c: Caller = Depends(caller),
                           h: Hub = Depends(hub)) -> dict[str, Any]:
    person = _theirs(h, c, person_id)
    h.uselog.pause(_owner(person), body.paused)
    _log(h, c, person, "use pause" if body.paused else "use resume")
    return _page(h, person)


@router.post("/people/{person_id}/use/forget")
async def forget_their_use(person_id: str, body: ForgetBody, c: Caller = Depends(caller),
                           h: Hub = Depends(hub)) -> dict[str, Any]:
    person = _theirs(h, c, person_id)
    h.uselog.forget(_owner(person), body.use_key)
    _log(h, c, person, "use forget " + (body.use_key or "everything"))
    return _page(h, person)


@router.post("/people/{person_id}/use/quiet")
async def quiet_theirs(person_id: str, body: QuietBody, c: Caller = Depends(caller),
                       h: Hub = Depends(hub)) -> dict[str, Any]:
    return _quiet(h, c, _theirs(h, c, person_id), body)
