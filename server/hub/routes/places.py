"""GET /v1/places: one line per room, ranked by what matters now (see hub/places.py)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from .. import places as engine
from ..state import Hub
from .deps import Caller, caller, error, hub

router = APIRouter(prefix="/v1", tags=["places"])


@router.get("/places")
async def places(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """`rooms`: [{id, name, floor_id, line, rank, tone}], best first; `floors`: [{id, name}] that have rooms."""
    if c.subject.role == "pending":
        raise error(403, "forbidden", "This phone isn't assigned to anyone yet")
    return engine.places(h, c.subject)
