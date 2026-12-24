"""Smart "Right now" cards: the list, "Not now", and which suggestions a person turned off."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..state import Hub
from .deps import Caller, caller, error, hub

router = APIRouter(prefix="/v1/smart", tags=["smart"])


@router.get("")
async def smart(plan: str | None = None, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """`?plan=open` comes from the app's Home screen: only then may the house brain re-plan the layout."""
    arranged, cards = h.home.plan_and_cards(c.subject, open_home=plan == "open")
    out = {"cards": cards, "weather": h.home.weather_now(c.subject)}
    if arranged is not None:
        out["plan"] = arranged
    handled = h.smart.handled(c.subject)
    if handled:
        out["handled"] = handled
    return out


class DismissBody(BaseModel):
    id: str = Field(max_length=200)
    rule: str = Field(max_length=40)
    handled: bool = False  # True: the person used the card (Done, Got it); False: "Not now"


@router.post("/dismiss")
async def dismiss(body: DismissBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    if not body.handled and body.rule and c.viewer is None and getattr(h, "uselog", None) is not None:
        # "Not now": the use log counts it, and a card waved away again and again is offered to quiet (uselog.py).
        h.uselog.record(f"person:{c.subject.person_id}"[:80] if c.subject.person_id else None,
                        f"card:{body.rule}", "dismiss", screen="home")
    return h.smart.dismiss(c.subject, body.id, body.rule, body.handled)


@router.get("/settings")
async def settings(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return h.smart.settings(c.subject)


class MuteBody(BaseModel):
    rule: str = Field(max_length=40)
    muted: bool


@router.post("/settings")
async def set_settings(body: MuteBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    h.smart.set_muted(c.subject, body.rule, body.muted)
    return h.smart.settings(c.subject)


@router.get("/explain")
async def explain(owner: str | None = None, screen: str | None = None, c: Caller = Depends(caller),
                  h: Hub = Depends(hub)) -> dict[str, Any]:
    """Admin: what the house's one editor (editor.py) last showed on each screen, what it merged and what it held,
    with the step and the reason. `owner` is person:<id> or tv:<id>; `screen` home, push, tv_home, lock ..."""
    if c.subject.role != "admin":
        raise error(403, "forbidden", "Only an admin can see why things are hidden")
    return {"edits": h.editor.explain(owner, screen)}
