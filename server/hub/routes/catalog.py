"""The folded catalog: one title, every provider copy."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends

from ..iptvcanon import merge, search, split, unsure
from .deps import Caller, caller, error, hub, need
from .tvguide import _media

router = APIRouter(prefix="/v1/tv/catalog", tags=["tv"])


@router.get("")
async def catalog(q: str = "", kind: str | None = None, c: Caller = Depends(caller), h=Depends(hub)) -> dict[str, Any]:
    if _media(h, c):
        # Every provider title, unfiltered: a child or a kids' TV reads its titles from the kids' lists instead.
        return {"items": []}
    if kind not in (None, "", "movie", "series", "live"):
        raise error(400, "bad_request", "kind is movie, series, or live")
    return search(h.db, q, kind or None)


@router.get("/unsure")
async def catalog_unsure(c: Caller = Depends(caller), h=Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    return await asyncio.to_thread(unsure, h.db)


@router.post("/merge")
async def catalog_merge(body: dict[str, Any], c: Caller = Depends(caller), h=Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    ids = body.get("ids")
    if not isinstance(ids, list) or len(ids) < 2:
        raise error(400, "bad_request", "Name the two titles to fold together.")
    result = await asyncio.to_thread(merge, h.db, [str(item) for item in ids])
    if not result:
        raise error(404, "not_found", "That title isn't in the catalog.")
    return result


@router.post("/split")
async def catalog_split(body: dict[str, Any], c: Caller = Depends(caller), h=Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    item_id = str(body.get("id") or "")
    provider = str(body.get("provider") or "")
    stream_id = str(body.get("stream_id") or "")
    if not item_id or not provider or not stream_id:
        raise error(400, "bad_request", "Name the title and the copy to separate.")
    result = await asyncio.to_thread(split, h.db, item_id, provider, stream_id)
    if not result:
        raise error(404, "not_found", "That title isn't in the catalog.")
    return result


@router.get("/playlists")
async def catalog_playlists(c: Caller = Depends(caller), h=Depends(hub)) -> dict[str, Any]:
    """What each provider's playlist holds and what the hub's cleaners make of it (hub/playlists.py). Counted at
    the end of every provider read; `building` is true while a first or newer one is being counted."""
    need(h, c, "systems")
    building = h.tv_catalog.playlist_report_soon()
    report = await asyncio.to_thread(h.tv_catalog.playlist_report)
    return {**report, "building": building, "ready": bool(report)}


@router.get("/sources")
async def catalog_sources(movie_id: str | None = None, series_id: str | None = None, person: str | None = None,
                          c: Caller = Depends(caller), h=Depends(hub)) -> dict[str, Any]:
    """Every source of one film or series for its page: a line per provider (its copies as versions, best first)
    and Plex when the house has it (hub/titlesources.py). Names, quality and language only, never an address. A
    child, a kids' TV or someone watching as a child gets only a title and copies their level allows."""
    from ..titlesources import sources
    from .tvguide import child_ratings, watcher

    if getattr(c.subject, "tv", False):
        kids_only = _media(h, c)
    else:
        kids_only = watcher(h, c, person)[1]
    ref = str(movie_id or series_id or "")
    if not ref or (movie_id and not ref.startswith("vod:")) or (series_id and not ref.startswith("series:")):
        raise error(400, "bad_params", "Say which film or series")
    allowed = child_ratings(h, c, person)
    if kids_only and allowed is None:
        from .. import kidratings

        allowed = kidratings.for_person(h, None)
    found = await asyncio.to_thread(sources, h, ref, allowed=allowed)
    if found is None:
        raise error(404, "not_found", "That isn't in the library")
    return found
