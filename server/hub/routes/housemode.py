"""House mode (hub/housemode.py): which part of the day the house is in, and a grown-up's pick.

GET  /v1/house/mode            the mode, why, until when, what's next; a grown-up also gets the choices and a
                               suggested manual mode (the hub never runs it)
POST /v1/house/mode            {mode: "<id>" | "auto", hours?}: a grown-up picks a mode, or puts it back to automatic
GET  /v1/house/mode/history    the last changes and why (grown-ups)

A mode changes what screens show, never a device. A guest's or a pending phone gets nothing.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..housemode import HIDDEN_ROLES, MODES
from ..state import Hub
from .deps import Caller, caller, error, hub

router = APIRouter(prefix="/v1/house", tags=["house mode"])


class PickBody(BaseModel):
    mode: str = Field(min_length=1, max_length=30)
    hours: float | None = Field(default=None, gt=0, le=24)


def _who(h: Hub, c: Caller) -> str | None:
    p = h.db.person(c.subject.person_id) if c.subject.person_id else None
    return str(p["name"]).split()[0] if p and p.get("name") else None


@router.get("/mode")
async def get_mode(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    s = c.subject
    if s.role in HIDDEN_ROLES:
        raise error(403, "forbidden", "House mode isn't shown on this device")
    return {"house_mode": h.housemode.public(None if getattr(s, "tv", False) else s)}


@router.post("/mode")
async def pick_mode(body: PickBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    s = c.subject
    if c.viewer is not None:
        raise error(403, "preview", "View as can't change the house mode")
    if not h.housemode.can_set(s):
        raise error(403, "forbidden", "Only a grown-up can change the house mode")
    if body.mode != "auto" and body.mode not in MODES:
        raise error(400, "bad_params", "Unknown house mode")
    h.housemode.set(s, body.mode, body.hours, who=_who(h, c), device_id=c.device.get("id"))
    cur = h.housemode.public(s)
    name = (cur or {}).get("name", "")
    msg = "Back to automatic" if body.mode == "auto" else f"House mode: {name}"
    return {"ok": True, "message": msg, "house_mode": cur}


@router.get("/mode/history")
async def mode_history(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    if not h.housemode.can_set(c.subject):
        raise error(403, "forbidden", "Only a grown-up can see this")
    return {"history": h.housemode.history()}
