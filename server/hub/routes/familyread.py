"""Photo to draft (board, shopping, recipe) and a week of dinner ideas; see hub/familyread.py.

POST /v1/family/read          a photo (and the phone's own reading of its text) -> a draft; nothing is saved
POST /v1/meals/plan/ideas     a dinner for each empty night, with a short why; nothing is saved
POST /v1/meals/plan/save      the nights the person kept -> the Mealie plan, and their ingredients to the list
"""

from __future__ import annotations

import base64
import binascii
from datetime import date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from .. import familyread
from ..adapters.base import AdapterError
from ..brain.models import IMAGE_TYPES
from ..state import Hub
from .deps import Caller, caller, error, hub, need

router = APIRouter(prefix="/v1", tags=["family-read"])


class ReadBody(BaseModel):
    image: str | None = Field(default=None, max_length=7_000_000, description="base64 picture, ~1600 px JPEG")
    media_type: str = Field(default="image/jpeg", max_length=20)
    text: str | None = Field(default=None, max_length=familyread.MAX_TEXT, description="what the phone read")
    hint: str = Field(default="auto", description="auto, board, shopping or recipe")


def _may(h: Hub, c: Caller) -> dict[str, bool]:
    has = lambda cap: h.policy.has(c.subject, cap)  # noqa: E731
    return {"events": has("family.edit"), "chores": has("chores.manage"), "shopping": has("shopping.add"),
            "recipe": has("family.edit")}


@router.post("/family/read")
async def read(body: ReadBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Read a photo into a draft the person checks. The picture is used for this one answer and never kept."""
    may = _may(h, c)
    if not any(may.values()):
        raise error(403, "forbidden", "Not available")
    if body.hint not in familyread.HINTS:
        raise error(400, "bad_params", "hint is auto, board, shopping or recipe")
    image: bytes | None = None
    if body.image:
        if body.media_type not in IMAGE_TYPES:
            raise error(400, "bad_params", "Send a JPEG or PNG")
        try:
            image = base64.b64decode(body.image, validate=True)
        except (binascii.Error, ValueError):
            raise error(400, "bad_params", "That picture didn't come through") from None
        if len(image) > familyread.MAX_IMAGE_BYTES:
            raise error(413, "too_big", "That picture is too big. Try again; the app makes it smaller.")
    if not image and not (body.text or "").strip():
        raise error(400, "bad_params", "Send a photo")
    who = c.subject.person_id or c.device["id"]
    if image and not familyread.allowed(str(who)):
        image = None  # past the hour's limit the phone's own reading still gives a draft
    draft = await familyread.read_photo(h, image=image, media_type=body.media_type, text=body.text or "",
                                        hint=body.hint, who=c.subject.person_id, today=h.policy.now().date())
    h.db.log("family.read", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=body.hint,
             params={"by": draft["by"], "events": len(draft["events"]), "chores": len(draft["chores"]),
                     "shopping": len(draft["shopping"]), "recipe": bool(draft["recipe"])})
    out = familyread.trim_for(draft, may)
    out["family"] = sorted(set(familyread._family(h).values()))  # who the person can pick on each line
    return out


# -- dinners ---------------------------------------------------------------------------------------------------
class IdeasBody(BaseModel):
    start: str | None = None
    days: int = Field(default=7, ge=1, le=14)
    note: str | None = Field(default=None, max_length=200, description="'no fish', 'something new'")
    nights: list[str] | None = Field(default=None, max_length=14, description="Only these dates (a re-roll)")
    exclude: list[str] | None = Field(default=None, max_length=60, description="Slugs not to suggest")


def _day(v: str) -> date:
    try:
        return date.fromisoformat(v)
    except ValueError:
        raise error(400, "bad_params", "Use a date like 2026-11-14") from None


@router.post("/meals/plan/ideas")
async def ideas(body: IdeasBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """A dinner for each empty night (or each night asked for), from the family's recipes, with why."""
    from .recipes import _week

    need(h, c, "family.edit")
    start = _day(body.start) if body.start else h.policy.now().date()
    try:
        week = await _week(h, start, body.days)
        library = (await h.mealie.recipes(per_page=300))["items"]
    except AdapterError as exc:
        raise error(503, "unavailable", str(exc)) from None
    all_days = [d["date"] for d in week]
    if body.nights:
        nights = [d for d in dict.fromkeys(body.nights) if d in all_days]
    else:
        nights = [d["date"] for d in week if not d["dinner"]]
    planned = {d["dinner"]["slug"] for d in week if d["dinner"] and d["dinner"].get("slug")
               and d["date"] not in nights} | set(body.exclude or [])
    cal = None
    try:
        from .family import calendar_for

        cal = await calendar_for(h, c, body.days + (start - h.policy.now().date()).days)
    except Exception:  # noqa: BLE001  the calendar only helps; no calendar, no busy nights
        cal = None
    now = datetime.fromtimestamp(h.policy.now().timestamp())
    out = await familyread.week_ideas(h, library=library, nights=nights, planned=planned, cal=cal,
                                      note=(body.note or "").strip(), who=c.subject.person_id, now=now)
    out["days"] = week
    return out


class SaveNight(BaseModel):
    date: str
    slug: str | None = Field(default=None, max_length=200)
    title: str | None = Field(default=None, max_length=120)


class SaveBody(BaseModel):
    nights: list[SaveNight] = Field(min_length=1, max_length=14)
    shop: bool = False
    list_id: str | None = Field(default=None, max_length=40)


@router.post("/meals/plan/save")
async def save(body: SaveBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Put the kept nights on the plan; with shop, add each recipe's ingredients to the shopping list."""
    from .recipes import SLUG, UUID, _edit, _week

    days = sorted({_day(n.date) for n in body.nights})
    if days[-1] - days[0] > timedelta(days=21):
        raise error(400, "bad_params", "Plan up to three weeks at a time")
    for n in body.nights:
        if n.slug and not SLUG.match(n.slug):
            raise error(404, "not_found", "No such recipe")
        if not n.slug and not (n.title or "").strip():
            raise error(400, "bad_params", "Each night needs a recipe or a note")
    if body.shop:
        need(h, c, "shopping.add")
        if body.list_id and not UUID.match(body.list_id):
            raise error(400, "bad_params", "Unknown list")
    if not _edit(h, c, "plan_save", days[0].isoformat(), nights=len(body.nights), shop=body.shop):
        return {"ok": True, "dry_run": True}
    planned = shopped = 0
    try:
        recipes: dict[str, dict[str, Any]] = {}
        for n in body.nights:
            rid = None
            if n.slug:
                recipes[n.slug] = recipes.get(n.slug) or await h.mealie.recipe(n.slug)
                rid = recipes[n.slug]["id"]
            await h.mealie.plan_set(_day(n.date), rid, None if rid else (n.title or "").strip()[:120])
            planned += 1
        if body.shop and recipes and h.actions.is_live("shopping.add"):
            list_id = body.list_id or await h.mealie.first_list()
            if not list_id:
                raise error(409, "no_list", "Make a shopping list in Mealie first")
            for r in recipes.values():
                await h.mealie.add_recipe_to_list(list_id, r["id"])
                shopped += 1
            h.db.log("shopping.recipe", "ok", person_id=c.subject.person_id, device_id=c.device["id"],
                     target=",".join(recipes)[:200])
        h.home.slow_at = 0  # tonight's dinner on Home
        week = await _week(h, days[0], (days[-1] - days[0]).days + 1)
    except AdapterError as exc:
        raise error(503, "unavailable", str(exc)) from None
    msg = f"Planned {planned} dinner{'s' if planned != 1 else ''}"
    if shopped:
        msg += f" and added {shopped} recipe{'s' if shopped != 1 else ''} to the list"
    return {"ok": True, "planned": planned, "shopped": shopped, "message": msg, "days": week}
