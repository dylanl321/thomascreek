"""Pipeline fixes for the iPhone and the hub page (hub/mediafix.py). Admins only.

- `GET  /v1/admin/pipeline/fixes`: every fix (label, risk, step, runs by itself, last run) and the recent runs.
- `POST /v1/admin/pipeline/fix`: preview (`dry_run`) or run one fix. A fix that removes torrents or files answers
  `needs_confirm` with its list and a `token`; send the same body again with `confirm` set to it.
- `GET  /v1/admin/pipeline/fix/runs`, `/v1/admin/pipeline/fix/runs/{id}`: the record, and one run's progress.
- `POST /v1/admin/pipeline/fixes/{id}/auto`: a safe fix's "runs by itself" switch (`all` for every fix).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import mediafix
from ..state import Hub
from .deps import Caller, caller, error, hub

router = APIRouter(tags=["pipeline"])


def _admin(c: Caller) -> None:
    if c.subject.role != "admin":
        raise error(403, "forbidden", "Only an admin can fix the download pipeline")


def _who(c: Caller, h: Hub) -> str:
    p = h.db.person(c.subject.person_id) if c.subject.person_id else None
    return str((p or {}).get("name") or "admin")


@router.get("/v1/admin/pipeline/fixes")
async def fixes(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _admin(c)
    return mediafix.catalog(h)


class FixBody(BaseModel):
    fix: str = Field(min_length=2, max_length=40)
    issue: str | None = Field(default=None, max_length=120)
    title: str | None = Field(default=None, max_length=80)
    dry_run: bool = False
    confirm: str | None = Field(default=None, max_length=80)


@router.post("/v1/admin/pipeline/fix")
async def fix(body: FixBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Preview or run one fix. A long one answers `running`: poll its run."""
    _admin(c)
    out = await mediafix.run(h, body.fix, issue=body.issue, title=body.title, dry_run=body.dry_run,
                             by=_who(c, h), confirm=body.confirm)
    if out.get("message") == "There's no fix by that name.":
        raise error(404, "not_found", out["message"])
    return out


@router.get("/v1/admin/pipeline/fix/runs")
async def runs(limit: int = Query(30, ge=1, le=200), fix: str | None = Query(None, max_length=40),
               c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _admin(c)
    return {"runs": mediafix.recent_runs(h, limit, fix)}


@router.get("/v1/admin/pipeline/fix/runs/{run_id}")
async def one_run(run_id: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _admin(c)
    r = mediafix.get_run(h, run_id[:20])
    if r is None:
        raise error(404, "not_found", "No fix run by that id")
    return r


class AutoBody(BaseModel):
    on: bool


@router.post("/v1/admin/pipeline/fixes/{fix_id}/auto")
async def auto(fix_id: str, body: AutoBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _admin(c)
    try:
        mediafix.set_auto(h, None if fix_id == "all" else fix_id, body.on)
    except mediafix.FixError as exc:
        raise error(400, "not_allowed", str(exc)) from None
    h.db.log("pipeline.fix.auto", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=fix_id,
             params={"on": body.on})
    return mediafix.catalog(h)
