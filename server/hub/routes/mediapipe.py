"""The media pipeline map (hub/mediapipe.py): every title between "asked for" and "ready to watch", admins only.

Each route answers at two addresses with the same handler: `/v1/admin/pipeline...` (the contract's names, home only
through the outside proxy) and `/v1/pipeline/...` (the iPhone's names, which also answer away from home). The old
`GET /v1/pipeline` (routes/media.py) is unchanged.
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import Response

from ..state import Hub
from .deps import Caller, caller, error, hub, need

router = APIRouter(prefix="/v1", tags=["pipeline"])

POSTER_CACHE = "private, max-age=86400"


def _admin(h: Hub, c: Caller) -> Any:
    need(h, c, "pipeline")
    if c.subject.role != "admin":
        raise error(403, "forbidden", "The pipeline map is for admins")
    mp = getattr(h, "mediapipe", None)
    if mp is None:
        raise error(503, "unavailable", "The pipeline watch isn't running on this hub")
    return mp


async def _map(h: Hub, c: Caller) -> dict[str, Any]:
    mp = _admin(h, c)
    body = mp.map()
    if body is None or time.time() - float(body.get("checked_at") or 0) > 600:
        try:
            body = await mp.check()
        except Exception:  # noqa: BLE001 - say what happens next instead of a bare 500
            if body is None:
                raise error(503, "unavailable", "The hub couldn't read the media services yet; it tries again "
                                                "every minute") from None
    return body  # type: ignore[no-any-return]


@router.get("/admin/pipeline")
@router.get("/pipeline/map")
async def pipeline_map(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Seven steps, their health, the issues and the titles in flight."""
    return await _map(h, c)


@router.get("/admin/pipeline/titles")
@router.get("/pipeline/titles")
async def pipeline_titles(step: str | None = None, status: str | None = None, q: str | None = None, limit: int = 200,
                          c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    mp = _admin(h, c)
    if mp.map() is None:
        await _map(h, c)
    return {"titles": mp.titles_list(step=step, status=status, q=(q or "")[:100] or None, limit=limit)}


@router.get("/admin/pipeline/history")
@router.get("/pipeline/history")
async def pipeline_history(hours: float = 72, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    return _admin(h, c).history(hours)  # type: ignore[no-any-return]


@router.post("/admin/pipeline/recheck")
@router.post("/pipeline/recheck")
async def pipeline_recheck(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Read every service now (the "Check again" button)."""
    mp = _admin(h, c)
    try:
        return await mp.check(slow=True)  # type: ignore[no-any-return]
    except Exception:  # noqa: BLE001
        raise error(503, "unavailable", "The check didn't finish; the map shows the last one") from None


@router.get("/admin/pipeline/poster/{key:path}")
@router.get("/pipeline/poster/{key:path}")
async def pipeline_poster(key: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    """A title's poster, from Radarr's or Sonarr's own cover cache (no outside service)."""
    mp = _admin(h, c)
    got = await mp.poster(key)
    if got is None:
        raise error(404, "not_found", "No poster for that title")
    data, media = got
    return Response(content=data, media_type=media, headers={"Cache-Control": POSTER_CACHE})


@router.get("/admin/pipeline/title/{key:path}")
@router.get("/pipeline/title/{key:path}")
async def pipeline_title(key: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """One title's journey, its downloads, issues and fixes."""
    mp = _admin(h, c)
    if mp.map() is None:
        await _map(h, c)
    t = mp.title(key[:80])
    if t is None:
        raise error(404, "not_found", "That title isn't on the map any more; it may have finished")
    return t  # type: ignore[no-any-return]
