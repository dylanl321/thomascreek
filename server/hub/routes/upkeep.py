"""House upkeep and the fix log (hub/selffix.py). Admins only. Not under /v1/admin, so the iPhone reaches it from away
(the outside proxy answers 404 for /v1/admin/*)."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import selffix, whybroken
from ..state import Hub
from .deps import Caller, caller, error, hub

router = APIRouter(tags=["upkeep"])


def _admin(c: Caller) -> None:
    if c.subject.role != "admin":
        raise error(403, "forbidden", "Only an admin can see house upkeep")


@router.get("/v1/upkeep")
async def upkeep(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Chores waiting (warnings off the Needs you list and other parts of the hub), what the hub is fixing now, and
    what it fixed this week, with when the Sunday reminder goes out."""
    _admin(c)
    return h.self_fix.body(h.needs_you.everything())


@router.get("/v1/fixes")
async def fixes(area: str | None = Query(default=None, pattern="^(house|media)$"),
                days: int = Query(default=7, ge=1, le=90), c: Caller = Depends(caller),
                h: Hub = Depends(hub)) -> dict[str, Any]:
    """The shared fix log: what the hub (or an admin) fixed or tried, newest first."""
    _admin(c)
    return {"fixes": selffix.recent(h, since=time.time() - days * 86400, area=area, limit=200)}


class FixBody(BaseModel):
    key: str = Field(min_length=2, max_length=200)
    fix: str = Field(min_length=2, max_length=40)


@router.post("/v1/upkeep/fix")
async def upkeep_fix(body: FixBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Run one fix offered for an item, on the admin's press. Only safe fixes are offered."""
    _admin(c)
    ok, message = await whybroken.apply(h, body.key, body.fix, by=f"admin:{c.subject.person_id}")
    h.db.log("upkeep.fix", "ok" if ok else "failed", person_id=c.subject.person_id, device_id=c.device["id"],
             target=body.fix, params={"key": body.key}, detail=None if ok else message)
    return {"ok": ok, "message": message, **h.self_fix.body(h.needs_you.everything())}
