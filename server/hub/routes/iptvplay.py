"""Ask for a canonical title and open the stream the hub chose."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from ..iptvcanon import copies
from ..iptvplay import accounts, fail_checked, held_by, login_number, read_twins, target, tune, warm_twins
from ..policy import Target
from ..tvapp import TvAppError
from .deps import Caller, caller, caller_ip, error, hub, need
from .tvguide import _media

router = APIRouter(prefix="/v1/tv", tags=["tv"])


def _not_for_kids(h: Any, c: Caller, canonical_id: str) -> str | None:
    """Why a child, a guest or a kids' TV can't open this title, or None when it may.

    The same rule as a phone's `/v1/tv/phone/play`: the title is in the kids' library and inside the child's own
    level (`kidratings`). It holds for every id a TV can send: a film (`vod:`), an episode (`ep:`), and a folded
    id, which is judged by the copies it stands for. A folded id used to pass unchecked (Dec 1 2026)."""
    from ..iptvplay import _canonical
    from .tvphone import _level_allows

    cat = h.tv_catalog
    word = ("show" if canonical_id.startswith("ep:") else "film" if canonical_id.startswith("vod:")
            else "channel" if canonical_id.startswith("xc:") else "title")
    no = f"That {word} isn't in the kids' library."
    if cat is None:
        return no
    if canonical_id.startswith(("ep:", "vod:", "xc:")):  # a title's own key: judged by its own row, folded or not
        refs = [canonical_id]
    else:
        item = _canonical(h, canonical_id)
        if item is None:
            return None  # not in the catalog at all: the usual answer follows
        refs = [str(source.get("ref") or "") for source in item.get("sources") or []]
    for ref in refs:
        if ref.startswith("ep:"):
            row = cat.episode(ref)
        elif ref.startswith("vod:"):
            row = cat.movie(ref)
        elif ref.startswith("series:"):
            row = None  # a whole series is never tuned for a child; its episodes are, one by one
        else:
            row = cat.channel(ref)
        if row and row.get("kids") and _level_allows(h, c, None, row):
            return None
    return no


@router.get("/accounts")
async def tv_accounts(c: Caller = Depends(caller), h=Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    return accounts(h)


@router.get("/copies")
async def tv_copies(c: Caller = Depends(caller), h=Depends(hub)) -> dict[str, Any]:
    """Titles the provider lists more than once. A TV shows one row for each and plays it through /tune."""
    _media(h, c)
    # Off the loop: the first read after a start parses the folded titles (several MB).
    return await asyncio.to_thread(copies, h.db)


@router.post("/tune")
async def tv_tune(body: dict[str, Any], c: Caller = Depends(caller), h=Depends(hub)) -> dict[str, Any]:
    kids = _media(h, c)
    canonical_id = str((body or {}).get("canonical_id") or (body or {}).get("episode_id") or "")
    if not canonical_id:
        return {"ok": False, "message": "That title isn't in the catalog."}
    if kids:
        refused = await asyncio.to_thread(_not_for_kids, h, c, canonical_id)
        if refused:
            return {"ok": False, "message": refused}
    if c.subject.tv and c.subject.tv_id:
        tv_id = c.subject.tv_id
    else:
        device = str((body or {}).get("device") or "")
        if not device:
            return {"ok": False, "message": "Say which room."}
        try:
            tv_id, tv = h.tv_app.resolve(device)
        except TvAppError:
            return {"ok": False, "message": "That room isn't one you can use."}
        where = Target(entity_id=tv.get("media_entity") or tv_id, area=tv.get("room"), kind="tv")
        if not h.policy.decide(c.subject, "tv.play", where, {}).allowed:
            return {"ok": False, "message": "That room isn't one you can use."}
    out = tune(h, canonical_id, tv_id)
    if not out.get("ok") and canonical_id.startswith("ep:") and await read_twins(h, canonical_id):
        out = tune(h, canonical_id, tv_id)  # the same episode from another provider
    warm_twins(h, canonical_id)
    return out


@router.post("/tune/fail")
async def tv_tune_fail(body: dict[str, Any], c: Caller = Depends(caller), h=Depends(hub)) -> dict[str, Any]:
    _media(h, c)
    if not c.subject.tv or not c.subject.tv_id:
        return {"ok": False, "message": "That stream has ended."}
    # A blocked provider address moves the stream to the provider's next address before another login.
    # `silent`: no data at all yet, and no error. The hub moves it only when another login is free (iptvplay.fail).
    silent = (body or {}).get("silent") is True
    had = held_by(h, c.subject.tv_id)
    out = await fail_checked(h, str((body or {}).get("session") or ""), c.subject.tv_id, silent=silent)
    has = held_by(h, c.subject.tv_id) if out.get("ok") else None

    def number(row: dict[str, Any] | None) -> str | None:
        return login_number(h, str(row.get("provider")), str(row.get("login"))) if row else None
    # Kept for the TV's past week (hub/tvweek.py): which play failed and what the hub did next, never an address.
    h.db.log("tv.tune_fail", "ok" if silent else "error", device_id=f"tv:{c.subject.tv_id}", target=c.subject.tv_id,
             params={"retried": bool(out.get("ok")), "reason": out.get("reason"),
                     "silent": silent or None, "login": number(had), "next": number(has),
                     "after_s": round(time.time() - float(had.get("since") or 0)) if had else None,
                     "message": str(out.get("message") or "")[:120] or None}, source="tv")
    return out


@router.get("/stream/{session}")
async def tv_stream(session: str, request: Request, c: Caller = Depends(caller), h=Depends(hub)) -> RedirectResponse:
    if not h.is_home(caller_ip(request, h)) or not c.subject.tv or not c.subject.tv_id:
        raise error(404, "not_found", "That stream has ended.")
    url = target(h, session, c.subject.tv_id)
    if not url:
        raise error(404, "not_found", "That stream has ended.")
    return RedirectResponse(url, status_code=302)
