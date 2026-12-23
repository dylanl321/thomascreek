"""The AI page (every AI feature, its month cost, its switch, the monthly limit) and "Why is this broken?".
Admins only. The web admin page has the same controls (admin_web.py)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import aiusage, whybroken
from ..state import Hub
from .deps import Caller, caller, error, hub

router = APIRouter(tags=["ai"])


def _admin(c: Caller, what: str = "the AI settings") -> None:
    if c.subject.role != "admin":
        raise error(403, "forbidden", f"Only an admin can see {what}")


@router.get("/v1/ai")
async def ai_summary(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """This month's AI spend, the limit, a suggested limit from real use, and every AI feature with its switch."""
    _admin(c)
    return aiusage.summary(h)


class FeatureSwitch(BaseModel):
    on: bool


@router.post("/v1/ai/features/{feature_id}")
async def ai_feature(feature_id: str, body: FeatureSwitch, c: Caller = Depends(caller),
                     h: Hub = Depends(hub)) -> dict[str, Any]:
    _admin(c)
    aiusage.register_brain_jobs(h)
    if feature_id not in aiusage.FEATURES:
        raise error(404, "not_found", "No AI feature by that name")
    aiusage.set_on(h, feature_id, body.on)
    h.db.log("ai.feature", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=feature_id,
             params={"on": body.on})
    return aiusage.summary(h)


class CapBody(BaseModel):
    usd: float | None = Field(default=None, ge=0, le=10000)  # None or 0 = no limit


@router.post("/v1/ai/cap")
async def ai_cap(body: CapBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Set the monthly limit. Past it every AI call on the hub is refused until the 1st."""
    _admin(c)
    aiusage.set_cap(h, body.usd)
    h.db.log("ai.cap", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target="ai",
             params={"usd": body.usd})
    return aiusage.summary(h)


@router.get("/v1/admin/why")
async def why(key: str = Query(min_length=2, max_length=200), fresh: bool = False, c: Caller = Depends(caller),
              h: Hub = Depends(hub)) -> dict[str, Any]:
    """Explain one "Needs you" item (by its key) in plain words, with at most one safe fix to approve."""
    _admin(c, "why something is broken")
    out = await whybroken.explain(h, key, fresh=fresh)
    if out is None:
        raise error(404, "gone", "That isn't on the Needs you list any more. It looks fixed.")
    return out


class FixBody(BaseModel):
    key: str = Field(min_length=2, max_length=200)
    fix: str = Field(min_length=2, max_length=40)


@router.post("/v1/admin/why/fix")
async def why_fix(body: FixBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Run the fix the admin approved. Only fixes offered for that item run."""
    _admin(c, "fixes")
    ok, message = await whybroken.apply(h, body.key, body.fix, by=f"admin:{c.subject.person_id}")
    h.db.log("why.fix", "ok" if ok else "failed", person_id=c.subject.person_id, device_id=c.device["id"],
             target=body.fix, params={"key": body.key}, detail=None if ok else message)
    return {"ok": ok, "message": message}
