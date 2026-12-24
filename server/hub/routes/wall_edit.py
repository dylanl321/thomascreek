"""Changing a wall tablet's screen on the tablet (hub/walledit.py, docs/wall-edit.md).

GET  /v1/wall/edit            the state; while open also the screen, the gallery, choices, backgrounds, earlier versions
POST /v1/wall/edit/ask        ask the grown-ups' phones for a yes
POST /v1/wall/edit/done       close it again (or take the ask back)
POST /v1/wall/edit/previews   {tiles: [{id, ref|key, w, h, set?}]}: what those tiles show now
PUT  /v1/wall/edit            {rev, pages: [{ref?, name, background?, tiles: [{ref|key, x, y, w, h, set?}]}]}
POST /v1/wall/edit/restore    {version}

`?id=` names another screen, for an admin's device only.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request

from ..state import Hub
from ..wallscreens import WallError
from .deps import Caller, caller, error, hub

router = APIRouter(prefix="/v1/wall/edit", tags=["wall tablets"])
Id = Query(None, max_length=40)


def _fail(exc: WallError):
    return error(exc.status, exc.code, exc.message)


@router.get("")
async def doc(id: str | None = Id, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    try:
        return h.wall_edit.doc(c.subject, id)
    except WallError as exc:
        raise _fail(exc) from None


@router.post("/ask")
async def ask(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    try:
        return await h.wall_edit.ask(c.subject)
    except WallError as exc:
        raise _fail(exc) from None


@router.post("/done")
async def done(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    await h.wall_edit.done(c.subject)
    return {"ok": True}


@router.post("/previews")
async def previews(request: Request, body: dict[str, Any] = Body(...), id: str | None = Id,
                   c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    try:
        return {"tiles": await h.wall_edit.previews(request.app, c.subject, body.get("tiles"), id)}
    except WallError as exc:
        raise _fail(exc) from None


@router.put("")
async def save(body: dict[str, Any] = Body(...), id: str | None = Id, c: Caller = Depends(caller),
               h: Hub = Depends(hub)) -> dict[str, Any]:
    try:
        return h.wall_edit.save(c.subject, body, id)
    except WallError as exc:
        raise _fail(exc) from None


@router.post("/restore")
async def restore(body: dict[str, Any] = Body(...), id: str | None = Id, c: Caller = Depends(caller),
                  h: Hub = Depends(hub)) -> dict[str, Any]:
    try:
        return h.wall_edit.restore(c.subject, str(body.get("version") or ""), id)
    except WallError as exc:
        raise _fail(exc) from None
