"""GET /v1/apps: the full directory of apps, systems and feature screens for this person (see hub/apps.py)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from .. import apps as engine
from ..state import Hub
from .deps import Caller, caller, error, hub

router = APIRouter(prefix="/v1", tags=["apps"])


@router.get("/apps")
async def apps(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """`pinned`, `frequent` and `groups` of apps and systems this person may open, with live subtitles."""
    if c.subject.role == "pending":
        raise error(403, "forbidden", "This phone isn't assigned to anyone yet")
    return engine.directory(h, c.subject)
