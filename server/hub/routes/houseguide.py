"""The house guide for signed-in family (hub/houseguide.py). Changing it is for grown-ups."""

from __future__ import annotations

import mimetypes
from typing import Any

from fastapi import APIRouter, Depends, Response

from ..houseguide import GuideError, HouseGuide
from ..state import Hub
from .deps import Caller, caller, error, hub

router = APIRouter(prefix="/v1/house-guide", tags=["house guide"])

READERS = ("admin", "adult", "child")
GROWN_UPS = ("admin", "adult")


def _guide(h: Hub, c: Caller, change: bool = False) -> HouseGuide:
    if c.subject.role not in (GROWN_UPS if change else READERS):
        raise error(403, "forbidden", "Only a grown-up can change the house guide" if change
                    else "Not available for this person")
    if not h.house_guide.enabled:
        raise error(404, "not_set_up", "The house guide isn't set up on the hub")
    return h.house_guide


@router.get("")
async def listing(h: Hub = Depends(hub), c: Caller = Depends(caller)) -> dict[str, Any]:
    g = _guide(h, c)
    try:
        grown_up = c.subject.role in GROWN_UPS
        return {**await g.listing(grown_up), "can_edit": grown_up}
    except GuideError as exc:
        raise error(exc.status, exc.error, exc.message) from None


@router.get("/file/{sha}")
async def file(sha: str, h: Hub = Depends(hub), c: Caller = Depends(caller)) -> Response:
    g = _guide(h, c)
    try:
        data, name = await g.file(sha, c.subject.role in GROWN_UPS)
    except GuideError as exc:
        raise error(exc.status, exc.error, exc.message) from None
    kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
    # Handed out as a download: these pages run in the app's own guide screen, never on the hub's address.
    return Response(data, media_type=kind, headers={
        "Cache-Control": "private, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "attachment"})


@router.get("/notes")
async def notes(h: Hub = Depends(hub), c: Caller = Depends(caller)) -> dict[str, Any]:
    g = _guide(h, c)
    try:
        return await g.notes()
    except GuideError as exc:
        raise error(exc.status, exc.error, exc.message) from None


async def _change(h: Hub, c: Caller, item: str, value: dict[str, Any] | None) -> dict[str, Any]:
    g = _guide(h, c, change=True)
    if not h.actions.is_live("house_guide.edit"):
        h.db.log("house_guide.edit", "dry_run", person_id=c.subject.person_id, device_id=c.device["id"], target=item)
        return {"ok": True, "dry_run": True}
    try:
        await g.change(item, value)
    except GuideError as exc:
        h.db.log("house_guide.edit", "failed", person_id=c.subject.person_id, device_id=c.device["id"], target=item)
        raise error(exc.status, exc.error, exc.message) from None
    h.db.log("house_guide.edit", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=item)
    return {"ok": True}


@router.put("/notes/{kind}/{item}")
async def save(kind: str, item: str, body: dict[str, Any], h: Hub = Depends(hub),
               c: Caller = Depends(caller)) -> dict[str, Any]:
    return await _change(h, c, f"{kind}/{item}", body)


@router.delete("/notes/{kind}/{item}")
async def remove(kind: str, item: str, h: Hub = Depends(hub), c: Caller = Depends(caller)) -> dict[str, Any]:
    return await _change(h, c, f"{kind}/{item}", None)
