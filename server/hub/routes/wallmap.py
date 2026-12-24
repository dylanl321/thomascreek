"""The house as a floor plan on the wall tablets (hub/wallmap.py; contract: docs/wall-map.md).

GET  /v1/wall/map            the drawing: floors, rooms, walls, where devices sit (ETag; 304 when unchanged)
GET  /v1/wall/map/now        what is lit, open, playing, warm and moving in it (ETag; 304 when unchanged)

GET  /v1/wall/map/model/...  a room's 3D mesh, by the name the drawing gave (kept for good: a new mesh has a new name)

GET  /v1/agent/wall/map      the Mac tools: the rooms as drawn, without the devices (scans.read)
PUT  /v1/agent/wall/map/model/{room}   the Mac tools: a model this hub keeps to itself (scans.layout)
PUT  /v1/agent/wall/house    the Mac tools: the real house's pictures for the screensaver; DELETE takes them away
PUT  /v1/agent/wall/map      the Mac tools: move and size rooms on the drawing (scans.layout); never a device

GET  /admin/wall/map         the hub's web page: drag rooms and devices to where they are
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .. import agentlogins, wallhouse
from ..policy import Subject
from ..state import Hub
from ..wallmap import MapError
from . import admin_web
from .admin_web import _csrf, _form_session, _headers, _home_only, _login_page, _nav, _page, _session
from .deps import Caller, caller, error, hub

router = APIRouter(tags=["wall tablets"])
pages = APIRouter(tags=["admin-web"], include_in_schema=False)
PATH = "/admin/wall/map"
ICON = '<path d="M4 4h16v16H4zM4 11h7m0-7v5m0 5v6m0-6h4m3 0h2"/>'
READ, WRITE = "scans.read", "scans.layout"
SCRIPT = (Path(__file__).parent / "wallmap_editor.js").read_text()

admin_web.add_page(PATH, "Floor plan", group="Watching", after="/admin/wall", icon=ICON, words="map rooms tablets")


def _allowed(h: Hub, c: Caller) -> None:
    if not h.wall_map.allowed(c.subject):
        raise error(403, "forbidden", "The house map is for grown-ups, at home", ask_parent=c.subject.is_child_like)


def _tagged(request: Request, body: dict[str, Any]) -> Response:
    raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
    headers = {"ETag": f'"{hashlib.sha256(raw).hexdigest()[:20]}"', "Cache-Control": "no-cache"}
    if request.headers.get("if-none-match") == headers["ETag"]:
        return Response(status_code=304, headers=headers)
    return Response(raw, media_type="application/json", headers=headers)


@router.get("/v1/wall/map")
async def plan(request: Request, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    _allowed(h, c)
    return _tagged(request, await h.wall_map.plan(c.subject))


@router.get("/v1/wall/map/now")
async def now(request: Request, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    _allowed(h, c)
    return _tagged(request, h.wall_map.now(c.subject))


@router.get("/v1/wall/map/model/{name}")
async def model(name: str, request: Request, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    _allowed(h, c)
    mesh = h.wall_map.mesh(name)
    if mesh is None:
        raise error(404, "map_changed", "The house was redrawn. Open the map again.")
    headers = {"Cache-Control": "private, max-age=31536000, immutable", "Vary": "Accept-Encoding"}
    if "gzip" in request.headers.get("accept-encoding", ""):
        return Response(await asyncio.to_thread(lambda: mesh.packed), media_type="application/octet-stream",
                        headers={**headers, "Content-Encoding": "gzip"})
    return Response(mesh.body, media_type="application/octet-stream", headers=headers)


# -- agent logins (the Mac tools) ------------------------------------------------------------------------------------
def _agent(request: Request, h: Hub, scope: str) -> dict[str, Any]:
    _home_only(request, h)
    row = agentlogins.check(h.db, agentlogins.bearer(request.headers), scope)
    if row is None:
        h.db.log("agent.wall_map", "refused", target=request.url.path, params={"scope": scope}, source="agent")
        raise error(401, "unauthorized", "This agent login is unknown, turned off, expired or not allowed to do this")
    return row


def _admin(person_id: str | None = None) -> Subject:
    return Subject(person_id=person_id, role="admin", at_home=True)


async def _rooms(h: Hub) -> dict[str, Any]:
    got = await h.wall_map.plan(_admin())
    keep = ("id", "name", "drawn", "outline")
    layout = h.wall_map.layout()
    return {"floors": [{**{k: f[k] for k in ("id", "name", "note", "bounds")},
                        "rooms": [{k: r[k] for k in keep} for r in f["rooms"]]} for f in got["floors"]],
            "not_scanned": got["not_scanned"], "layout": {k: layout[k] for k in ("rooms", "links")}}


@router.get("/v1/agent/wall/map")
async def agent_plan(request: Request, h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _agent(request, h, READ)
    h.db.log("agent.read", "ok", target=request.url.path, params={"agent": row["name"], "agent_id": row["id"]},
             source="agent")
    return await _rooms(h)


@router.put("/v1/agent/wall/map")
async def agent_arrange(request: Request, body: dict[str, Any] = Body(...), h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _agent(request, h, WRITE)
    if set(body) - {"rooms", "links"}:
        raise error(400, "bad_map", "An agent login moves rooms on the drawing, not devices or cameras")
    _arrange(h, body)
    h.db.log("wall.map", "arranged", source="agent",
             params={"agent": row["name"], "rooms": sorted(str(k) for k in body.get("rooms") or {})[:20]})
    return await _rooms(h)


@router.put("/v1/agent/wall/map/model/{key}")
async def agent_model(key: str, request: Request, body: dict[str, Any] = Body(...),
                      h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _agent(request, h, WRITE)
    try:
        await asyncio.to_thread(h.wall_map.keep_model, key, body)
    except MapError as exc:
        raise error(exc.status, exc.code, exc.message) from None
    got = h.wall_map.models[key]
    h.db.log("wall.map", "model", source="agent", target=key, params={"agent": row["name"], "bytes": len(got.body)})
    return {"key": key, "rev": got.rev, "bytes": len(got.body)}


@router.put("/v1/agent/wall/house")
async def agent_house(request: Request, body: dict[str, Any] = Body(...), h: Hub = Depends(hub)) -> dict[str, Any]:
    """The real house's pictures for the screensaver: {"files": {"outside.json": base64, "day.webp": base64, ...}}."""
    row = _agent(request, h, WRITE)
    try:
        size = await asyncio.to_thread(wallhouse.keep_outside, dict(body["files"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise error(400, "bad_house", str(exc)[:120]) from None
    h.db.log("wall.house", "kept", source="agent", params={"agent": row["name"], "bytes": size})
    info = wallhouse.meta(wallhouse.outside_folder()) or {}
    return {"bytes": size, "version": info.get("version")}


@router.delete("/v1/agent/wall/house")
async def agent_no_house(request: Request, h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _agent(request, h, WRITE)
    had = await asyncio.to_thread(wallhouse.forget_outside)
    h.db.log("wall.house", "removed", source="agent", params={"agent": row["name"]})
    return {"removed": had}


def _arrange(h: Hub, change: dict[str, Any]) -> None:
    try:
        h.wall_map.arrange(change)
    except MapError as exc:
        raise error(exc.status, exc.code, exc.message) from None


# -- the web page ----------------------------------------------------------------------------------------------------
@pages.get(PATH)
async def page(request: Request, h: Hub = Depends(hub)) -> Response:
    _home_only(request, h)
    claims = _session(request, h)
    if not claims:
        return HTMLResponse(_login_page(), headers=_headers())
    body = f"""{_nav(PATH)}<h1>Floor plan</h1>
<p class=dim>What the wall tablets draw. Scanned rooms and rooms with a 3D model are real. Dashed rooms are a guess
until somebody scans them: drag them to where they are, and drag a corner to size them. Drag a dot to where that device
or camera hangs. This only changes the drawing.</p>
<style>#map{{width:100%;height:min(70vh,640px);touch-action:none;display:block;border-radius:10px}}
#floors button{{margin:0 6px 6px 0}}#floors button:not(.on){{background:transparent;color:var(--acc)}}
#pick{{min-height:44px;display:flex;gap:10px;align-items:center;flex-wrap:wrap;padding:8px 0}}</style>
<div id=floors></div><div class=card style="padding:8px"><svg id=map></svg></div>
<div id=pick class=dim>Press a room or a dot.</div><div id=said role=status class=dim></div>
<script>const CSRF={json.dumps(_csrf(claims))},PATH={json.dumps(PATH)};
{SCRIPT}</script>"""
    return HTMLResponse(_page("Floor plan", body), headers=_headers())


@pages.get(PATH + "/plan")
async def page_plan(request: Request, h: Hub = Depends(hub)) -> Response:
    _home_only(request, h)
    claims = _session(request, h)
    if not claims:
        raise error(401, "unauthorized", "Sign in again")
    got = await h.wall_map.plan(_admin(claims.get("per")))
    areas = sorted((str(a["name"]), a["id"]) for a in h.home.areas.values() if not a.get("hidden"))
    return JSONResponse({**got, "areas": areas}, headers=_headers())


@pages.post(PATH + "/save")
async def page_save(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    try:
        change = json.loads(str(form.get("doc") or ""))
    except ValueError:
        change = None
    if not isinstance(change, dict):
        raise error(400, "bad_map", "Nothing to save")
    _arrange(h, change)
    h.db.log("wall.map", "arranged", person_id=claims.get("per"),
             params={k: sorted(str(x) for x in v)[:20] for k, v in change.items()})
    return JSONResponse({"ok": True}, headers=_headers())
