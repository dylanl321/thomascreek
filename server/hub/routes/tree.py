"""The Christmas tree's lights for everyone in the house (Dec 2026).

Grown-ups, kids and the wall tablet can switch it, pick a vibe, a color or an effect and recall a preset. Saving
and deleting presets is for grown-ups. Guests and phones nobody has been given to yet don't see it. Each change is
in the activity log; a hub in practice mode logs it and leaves the tree alone.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..state import Hub
from ..treelights import TreeError, TreeLights, wrap
from .deps import Caller, caller, error, hub

router = APIRouter(prefix="/v1/tree", tags=["christmas tree"])

USERS = ("admin", "adult", "child", "tablet")


def can_use(h: Hub, c: Caller) -> bool:
    s = c.subject
    return s.role in USERS and (h.policy.has(s, "lights.all") or h.policy.has(s, "lights.own_room"))


def can_save(h: Hub, c: Caller) -> bool:
    return c.subject.role in ("admin", "adult") and h.policy.has(c.subject, "lights.all")


def _tree(h: Hub, c: Caller) -> TreeLights:
    if not can_use(h, c):
        raise error(403, "forbidden", "Not available for this person")
    t = h.tree_lights
    if h.holidays.away():
        raise error(404, "out_of_season", "The Christmas tree is put away until next season")
    if not t.enabled:
        raise error(404, "not_set_up", "The Christmas tree isn't set up on the hub")
    return t


def _fail(exc: Exception):
    e = wrap(exc)
    return error(e.status, e.error, e.message)


async def _view(h: Hub, c: Caller, t: TreeLights) -> dict[str, Any]:
    try:
        return await t.view(can_save=can_save(h, c))
    except Exception as exc:  # noqa: BLE001 - wrap() re-raises anything that isn't the tree's
        raise _fail(exc) from None


async def _write(h: Hub, c: Caller, what: str, params: dict[str, Any], op) -> dict[str, Any]:
    t = _tree(h, c)
    if not h.actions.is_live("tree.control"):
        h.db.log("tree.control", "dry_run", person_id=c.subject.person_id, device_id=c.device["id"], target=what,
                 params=params)
        return {**await _view(h, c, t), "dry_run": True, "message": "Practice mode: the tree was not changed"}
    try:
        await op(t)
    except Exception as exc:  # noqa: BLE001
        h.db.log("tree.control", "error", person_id=c.subject.person_id, device_id=c.device["id"], target=what,
                 params=params)
        raise _fail(exc) from None
    h.db.log("tree.control", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=what, params=params)
    return await _view(h, c, t)


Output = Field(default=None, max_length=40, description="An output id from the tree body, or \"all\" (the default)")


@router.get("")
async def tree(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """The tree now, each output (strand), and the menu: quick buttons, vibes, colors, effects, palettes, presets."""
    return await _view(h, c, _tree(h, c))


class Quick(BaseModel):
    id: str = Field(max_length=40)


@router.post("/quick")
async def quick(body: Quick, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """One of the body's `quick` buttons."""
    return await _write(h, c, f"quick:{body.id}", {}, lambda t: t.quick(body.id))


class Power(BaseModel):
    on: bool
    output: str | None = Output


@router.post("/power")
async def power(body: Power, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _write(h, c, "power", body.model_dump(), lambda t: t.set_power(body.on, body.output))


class Brightness(BaseModel):
    percent: int = Field(ge=0, le=100)
    output: str | None = Output


@router.post("/brightness")
async def brightness(body: Brightness, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _write(h, c, "brightness", body.model_dump(), lambda t: t.set_brightness(body.percent, body.output))


class Vibe(BaseModel):
    id: str = Field(max_length=40)
    output: str | None = Output


@router.post("/vibe")
async def vibe(body: Vibe, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _write(h, c, f"vibe:{body.id}", body.model_dump(), lambda t: t.apply_vibe(body.id, body.output))


class Color(BaseModel):
    color: str = Field(max_length=20, description="A color id from the body, or #RRGGBB")
    slot: Literal[0, 1, 2] = 0
    output: str | None = Output


@router.post("/color")
async def color(body: Color, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _write(h, c, "color", body.model_dump(), lambda t: t.set_color(body.color, body.output, body.slot))


class Effect(BaseModel):
    effect: str | None = Field(default=None, max_length=40)
    palette: str | None = Field(default=None, max_length=40)
    speed: int | None = Field(default=None, ge=0, le=100)
    size: int | None = Field(default=None, ge=0, le=100)
    down: bool | None = None
    output: str | None = Output


@router.post("/effect")
async def effect(body: Effect, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """An effect, palette, speed, size or direction (down: from the top of the tree), in any mix."""
    return await _write(h, c, "effect", body.model_dump(exclude_none=True),
                        lambda t: t.set_effect(effect=body.effect, palette=body.palette, speed=body.speed,
                                               size=body.size, down=body.down, output=body.output))


@router.post("/presets/{pid}/apply")
async def apply_preset(pid: int, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return await _write(h, c, f"preset:{pid}", {}, lambda t: t.apply_preset(pid))


class SavePreset(BaseModel):
    name: str = Field(min_length=1, max_length=32)


@router.post("/presets")
async def save_preset(body: SavePreset, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Save how the tree looks now as a preset (grown-ups). The same name replaces that preset."""
    if not can_save(h, c):
        raise error(403, "forbidden", "Ask a grown-up to save it", ask_parent=c.subject.is_child_like)
    name = " ".join(body.name.split())
    return await _write(h, c, "preset.save", {"name": name}, lambda t: t.save_preset(name))


@router.delete("/presets/{pid}")
async def delete_preset(pid: int, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    if not can_save(h, c):
        raise error(403, "forbidden", "Ask a grown-up", ask_parent=c.subject.is_child_like)
    return await _write(h, c, f"preset.delete:{pid}", {}, lambda t: t.delete_preset(pid))


__all__ = ["router", "TreeError"]
