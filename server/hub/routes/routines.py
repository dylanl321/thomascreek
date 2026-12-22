"""Suggested routines (hub/routines.py) and each person's daily digest and roll-up settings (hub/digest.py).

Routines are grown-ups only: the list, accepting or turning down a suggestion, pausing and removing. A child,
a guest, the wall tablet or a TV gets 403 with a reason. The digest is each person's own.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..routines import GROWNUPS
from ..state import Hub
from .deps import Caller, caller, error, hub

router = APIRouter(tags=["routines"])


def _grownup(c: Caller) -> None:
    s = c.subject
    if s.role not in GROWNUPS or not s.person_id or s.tv:
        raise error(403, "forbidden", "Routines are for grown-ups", ask_parent=s.is_child_like)


@router.get("/v1/routines")
async def routines(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _grownup(c)
    return h.routines.view()


@router.post("/v1/routines/suggestions/{sid}/accept")
async def accept(sid: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _grownup(c)
    r = h.routines.accept(c.subject, sid)
    if r is None:
        raise error(404, "not_found", "That suggestion has gone. The house may have stopped seeing the habit.")
    return {"ok": True, "message": "Routine on. Pause or remove it any time.", **h.routines.view()}


@router.post("/v1/routines/suggestions/{sid}/dismiss")
async def dismiss(sid: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _grownup(c)
    if not h.routines.dismiss(c.subject, sid):
        raise error(404, "not_found", "That suggestion has already gone")
    return {"ok": True, "message": "Won't suggest that again", **h.routines.view()}


class RoutineChange(BaseModel):
    enabled: bool


@router.patch("/v1/routines/{rid}")
async def change(rid: str, body: RoutineChange, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _grownup(c)
    if h.routines.set_enabled(c.subject, rid, body.enabled) is None:
        raise error(404, "not_found", "That routine isn't there any more")
    return {"ok": True, "message": "Routine on" if body.enabled else "Routine paused", **h.routines.view()}


@router.delete("/v1/routines/{rid}")
async def remove(rid: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _grownup(c)
    if not h.routines.remove(c.subject, rid):
        raise error(404, "not_found", "That routine isn't there any more")
    return {"ok": True, "message": "Routine removed", **h.routines.view()}


def _person(c: Caller, h: Hub) -> dict[str, Any]:
    s = c.subject
    p = h.db.person(s.person_id) if s.person_id and not s.tv else None
    if not p:
        raise error(403, "forbidden", "The digest belongs to a person. Sign in on this device first.")
    return p


@router.get("/v1/digest")
async def digest(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Tonight's digest (or the last one), this person's settings and how many quiet notices are waiting."""
    p = _person(c, h)
    return {"digest": h.digests.latest(p["id"]), "settings": h.digests.settings(p),
            "waiting": len(h.digests.held(p["id"])), "time": h.config.brain.digest_time,
            "rollup_times": list(h.config.brain.rollup_times)}


class DigestSettings(BaseModel):
    digest: bool | None = None
    digest_push: bool | None = None
    rollup: bool | None = None


@router.post("/v1/digest/settings")
async def digest_settings(body: DigestSettings, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    p = _person(c, h)
    changes = body.model_dump(exclude_none=True)
    if p.get("role") not in GROWNUPS:
        changes.pop("rollup", None)  # kids' few notices always come at once
    settings = h.digests.set_settings(p["id"], changes)
    return {"digest": h.digests.latest(p["id"]), "settings": settings, "waiting": len(h.digests.held(p["id"])),
            "time": h.config.brain.digest_time, "rollup_times": list(h.config.brain.rollup_times)}
