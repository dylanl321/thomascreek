"""Smart home devices that stopped answering (hub/devsweep.py) and plain names for them (hub/devnames.py).

Admins only: the causes name integrations and Home Assistant entries, and approving a name writes it into Home
Assistant. Everyone else gets 403 with a reason.

GET  /v1/devices/upkeep          {causes: [{key, kind, title, why, fix, short, integration, entities, names, since,
                                  watched}], hidden: count, checked_at}
GET  /v1/devices/tidy            {rows: [{id, current, suggested, why, source, room, kind}], done: [...]}
POST /v1/devices/tidy/refresh    work the list out again now (suggestions for new names)
POST /v1/devices/tidy/accept     {ids: [...], names?: {id: edited name}} -> {renamed, failed, rows, done}
POST /v1/devices/tidy/dismiss    {ids: [...]}: not suggested again for the same name
POST /v1/devices/tidy/undo       {ids?: [...]} (none: every rename) -> {undone, failed, rows, done}
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Body, Depends

from ..state import Hub
from .deps import Caller, caller, error, hub

router = APIRouter(tags=["devices"])
MAX_IDS = 300


def _admin(c: Caller) -> None:
    s = c.subject
    if s.role != "admin" or s.tv:
        raise error(403, "forbidden", "Only an admin can fix devices and rename them",
                    ask_parent=s.is_child_like)


def _ids(body: dict[str, Any], required: bool = True) -> list[str] | None:
    ids = body.get("ids")
    if ids is None and not required:
        return None
    if not isinstance(ids, list) or not ids or len(ids) > MAX_IDS or not all(isinstance(i, str) for i in ids):
        raise error(400, "bad_ids", f"Send ids: a list of 1 to {MAX_IDS} device ids")
    return list(dict.fromkeys(ids))


def _view(h: Hub) -> dict[str, Any]:
    return {"rows": h.devnames.pending(), "done": h.devnames.done(), "ai": h.db.kv_get("devices.tidy_ai")}


@router.get("/v1/devices/upkeep")
async def upkeep(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _admin(c)
    sw = h.devsweep
    causes = sw.causes()
    return {"causes": causes, "hidden": sum(1 for e in sw.since if sw.hidden(e)), "entries_ok": sw.entries_ok,
            "dating": sum(1 for e in sw.since if e not in sw.dated),
            "checked_at": datetime.fromtimestamp(sw.checked_at, tz=timezone.utc).isoformat() if sw.checked_at else None}


@router.get("/v1/devices/tidy")
async def tidy(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _admin(c)
    return _view(h)


@router.post("/v1/devices/tidy/refresh")
async def refresh(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _admin(c)
    await h.devnames.refresh(force=True)
    return _view(h)


@router.post("/v1/devices/tidy/accept")
async def accept(body: dict[str, Any] = Body(...), c: Caller = Depends(caller),
                 h: Hub = Depends(hub)) -> dict[str, Any]:
    _admin(c)
    ids = _ids(body) or []
    names = body.get("names") or {}
    if not isinstance(names, dict) or not all(isinstance(k, str) and isinstance(v, str) and len(v) <= 40
                                               for k, v in names.items()):
        raise error(400, "bad_names", "names must map device ids to names of at most 40 characters")
    if not h.ha_ws.ready:
        raise error(503, "ha_down", "Home Assistant isn't connected, so names can't be saved. Try again in a minute.")
    out = await h.devnames.accept(ids, names, c.subject.person_id)
    n = len(out["renamed"])
    msg = f"Renamed {n} device{'s' if n != 1 else ''}" + (f", {len(out['failed'])} not saved" if out["failed"] else "")
    return {"ok": not out["failed"], "message": msg, **out, **_view(h)}


@router.post("/v1/devices/tidy/dismiss")
async def dismiss(body: dict[str, Any] = Body(...), c: Caller = Depends(caller),
                  h: Hub = Depends(hub)) -> dict[str, Any]:
    _admin(c)
    n = h.devnames.dismiss(_ids(body) or [])
    return {"ok": True, "message": f"Won't suggest {'that' if n == 1 else 'those'} again", **_view(h)}


@router.post("/v1/devices/tidy/undo")
async def undo(body: dict[str, Any] = Body(default={}), c: Caller = Depends(caller),
               h: Hub = Depends(hub)) -> dict[str, Any]:
    _admin(c)
    if not h.ha_ws.ready:
        raise error(503, "ha_down", "Home Assistant isn't connected, so names can't be changed back. Try again soon.")
    out = await h.devnames.undo(_ids(body, required=False), c.subject.person_id)
    n = len(out["undone"])
    return {"ok": not out["failed"], "message": f"Changed {n} name{'s' if n != 1 else ''} back", **out, **_view(h)}
