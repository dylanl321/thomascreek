"""Web admin: the media pipeline map (/admin/media).

A living picture of the seven steps a film or show takes from "asked for" to "ready to watch": where titles are
now, which step is stuck and why, and the fixes, pressed right there. The data comes from `hub/mediamap.py`
(which reads the detection module when present); the fixes run through the fix module (`hub/mediafix.py`) when
present, otherwise only the hub's existing safe checks run.

The page is signed in by the admin cookie, so its JSON calls live here (not under /v1, which wants a device
bearer). Fix presses carry the page's CSRF token in a header.
"""

from __future__ import annotations

import html
import inspect
import json
import logging
import secrets
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .. import mediamap
from ..state import Hub
from .deps import error, hub

log = logging.getLogger("hub.mediamap_web")
pages = APIRouter(include_in_schema=False)

_HERE = Path(__file__).parent
CSS = (_HERE / "mediamap.css").read_text()
JS = (_HERE / "mediamap.js").read_text()
# Fixes the page may run without the fix module: they only read again, never change anything.
BUILTIN = {"recheck", "downloads_recheck"}


def _headers() -> dict[str, str]:
    from .admin_web import _headers as base

    out = base()
    # Posters come from the hub's own artwork route.
    out["Content-Security-Policy"] = out["Content-Security-Policy"].replace(
        "default-src 'none';", "default-src 'none'; img-src 'self' data:;")
    return out


def _claims(request: Request, h: Hub) -> dict[str, Any] | None:
    from .admin_web import _home_only, _session

    _home_only(request, h)
    return _session(request, h)


def _json(body: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


@pages.get("/admin/media")
async def media_page(request: Request, h: Hub = Depends(hub)) -> Response:
    from .admin_web import _csrf, _login_page, _nav, _page

    claims = _claims(request, h)
    if not claims:
        from .admin_web import _headers as plain

        return HTMLResponse(_login_page(), headers=plain())
    first = await mediamap.snapshot(h)
    boot = json.dumps(first).replace("</", "<\\/")
    body = f"""{_nav('/admin/media', h)}
<style>{CSS}</style>
<div id=pm data-csrf="{html.escape(_csrf(claims))}">
  <noscript>The pipeline map needs JavaScript.</noscript>
</div>
<script id=pm-boot type=application/json>{boot}</script>
<script>{JS}</script>"""
    return HTMLResponse(_page("Media pipeline · Thomas Creek Hub", body), headers=_headers())


@pages.get("/admin/media/map.json")
async def media_map(request: Request, h: Hub = Depends(hub)) -> Response:
    if not _claims(request, h):
        return _json({"error": "Sign in again"}, 401)
    if request.query_params.get("demo") == "1":
        return _json(mediamap.normalize(mediamap.demo()))
    return _json(await mediamap.snapshot(h, fresh=request.query_params.get("fresh") == "1"))


@pages.get("/admin/media/poster/{key:path}")
async def media_poster(key: str, request: Request, h: Hub = Depends(hub)) -> Response:
    """A title's poster for the page (the /v1 poster route wants a device bearer, which images never send)."""
    if not _claims(request, h):
        return Response(status_code=401, headers={"Cache-Control": "no-store"})
    d = mediamap.detector(h)
    got = None
    if d is not None and hasattr(d, "poster"):
        try:
            got = await _await(d.poster(key[:80]))
        except Exception as exc:  # noqa: BLE001 - the card draws its placeholder
            log.info("media poster failed: %s", type(exc).__name__)
    if not got:
        # 204, not 404: the page's image check falls back to its placeholder without a red console line.
        return Response(status_code=204, headers={"Cache-Control": "private, max-age=600"})
    data, media = got
    return Response(content=data, media_type=media, headers={"Cache-Control": "private, max-age=86400"})


@pages.get("/admin/media/title.json")
async def media_title(request: Request, h: Hub = Depends(hub)) -> Response:
    if not _claims(request, h):
        return _json({"error": "Sign in again"}, 401)
    key = str(request.query_params.get("key") or "")[:120]
    if key.startswith("demo:"):
        got = mediamap.journey(mediamap.normalize(mediamap.demo()), key)
    else:
        got = await mediamap.title(h, key)
    if got is None:
        return _json({"error": "That title isn't in the pipeline now"}, 404)
    return _json(got)


def _fixer() -> Any:
    """The fix module (`hub/mediafix.py`), when this hub has it."""
    try:
        from .. import mediafix  # type: ignore[attr-defined]
    except ImportError:
        return None
    return mediafix if hasattr(mediafix, "run") else None


async def _await(v: Any) -> Any:
    return await v if inspect.isawaitable(v) else v


async def _run_fix(h: Hub, fix: str, issue: str, title: str | None, dry: bool, by: str,
                   confirm: str | None = None) -> dict[str, Any]:
    mediafix = _fixer()
    if mediafix is not None:
        out = await _await(mediafix.run(h, fix, issue=issue or None, title=title, dry_run=dry, by=by,
                                        confirm=confirm, wait_s=12.0))
        return out if isinstance(out, dict) else {"ok": bool(out), "message": "Done."}
    if fix not in BUILTIN:
        return {"ok": False, "message": "This fix isn't installed on the hub yet."}
    if dry:
        return {"ok": True, "message": "Reads every service again. Changes nothing.", "preview": True}
    if fix == "downloads_recheck":
        sent = set()
        for a in h.download_watch.apps():
            for cmd in ("RefreshMonitoredDownloads", "CheckHealth"):
                try:
                    await a.post_json("/api/v3/command", {"name": cmd})
                    sent.add(a.name)
                except Exception as exc:  # noqa: BLE001
                    log.info("media fix: %s %s failed: %s", a.name, cmd, type(exc).__name__)
        await h.download_watch.check()
        if not sent:
            return {"ok": False, "message": "Neither Radarr nor Sonarr took the request."}
        left = (h.download_watch.latest or {}).get("stuck", 0)
        return {"ok": True, "message": f"Asked {' and '.join(sorted(sent)).title()} to look again. {left} still stuck."}
    if mediamap.detector(h) is not None:
        await mediamap.snapshot(h, fresh=True)
    else:
        await h.download_watch.check()
    return {"ok": True, "message": "Read everything again."}


@pages.post("/admin/media/fix")
async def media_fix(request: Request, h: Hub = Depends(hub)) -> Response:
    from .admin_web import _csrf

    claims = _claims(request, h)
    if not claims:
        return _json({"ok": False, "message": "Sign in again"}, 401)
    if not secrets.compare_digest(request.headers.get("x-csrf", ""), _csrf(claims)):
        return _json({"ok": False, "message": "Reload the page and try again"}, 403)
    try:
        body = await request.json()
    except ValueError as exc:
        raise error(400, "bad_request", "Send JSON") from exc
    fix = str(body.get("fix") or "")[:60]
    issue = str(body.get("issue") or "")[:120]
    title = str(body["title"])[:120] if body.get("title") else None
    dry = bool(body.get("dry_run"))
    confirm = str(body["confirm"])[:200] if body.get("confirm") else None
    if not fix:
        return _json({"ok": False, "message": "Which fix?"}, 400)
    person = h.db.one("SELECT name FROM people WHERE id=?", (claims.get("per"),)) if claims.get("per") else None
    by = (person or {}).get("name") or "admin"
    try:
        out = await _run_fix(h, fix, issue, title, dry, by, confirm)
    except Exception as exc:  # noqa: BLE001 - the press always gets an answer
        log.info("media fix %s failed: %s", fix, type(exc).__name__)
        out = {"ok": False, "message": f"The fix stopped with an error ({type(exc).__name__})."}
    if not dry:
        h.db.log("media.fix", "ok" if out.get("ok") else "failed", person_id=claims.get("per"),
                 device_id=claims.get("dev"), target=f"{fix}:{issue}"[:120])
    done = not dry and out.get("state") not in ("preview", "needs_confirm")
    out["map"] = await mediamap.snapshot(h) if done else None
    return _json(out)


@pages.get("/admin/media/run.json")
async def media_run(request: Request, h: Hub = Depends(hub)) -> Response:
    if not _claims(request, h):
        return _json({"error": "Sign in again"}, 401)
    mediafix = _fixer()
    rid = str(request.query_params.get("id") or "")[:80]
    if mediafix is None or not hasattr(mediafix, "get_run"):
        return _json({"error": "No such run"}, 404)
    got = await _await(mediafix.get_run(h, rid))
    if not got:
        return _json({"error": "No such run"}, 404)
    if got.get("state") in ("done", "failed"):
        got["map"] = await mediamap.snapshot(h)
    return _json(got)


@pages.get("/admin/media/fixes.json")
async def media_fixes(request: Request, h: Hub = Depends(hub)) -> Response:
    """Every fix the hub knows, whether it runs by itself, and the record of recent runs."""
    if not _claims(request, h):
        return _json({"error": "Sign in again"}, 401)
    mediafix = _fixer()
    if mediafix is None:
        return _json({"installed": False, "fixes": [], "runs": []})
    cat = await _await(mediafix.catalog(h)) if hasattr(mediafix, "catalog") else []
    fixes, master = (cat.get("fixes") or [], cat.get("auto")) if isinstance(cat, dict) else (cat or [], None)
    runs = await _await(mediafix.recent_runs(h, limit=30)) if hasattr(mediafix, "recent_runs") else []
    return _json({"installed": True, "fixes": fixes, "auto": master, "runs": runs or []})


@pages.post("/admin/media/auto")
async def media_auto(request: Request, h: Hub = Depends(hub)) -> Response:
    """Turn one fix's "run by itself" on or off."""
    from .admin_web import _csrf

    claims = _claims(request, h)
    if not claims:
        return _json({"ok": False, "message": "Sign in again"}, 401)
    if not secrets.compare_digest(request.headers.get("x-csrf", ""), _csrf(claims)):
        return _json({"ok": False, "message": "Reload the page and try again"}, 403)
    body = await request.json()
    mediafix = _fixer()
    if mediafix is None or not hasattr(mediafix, "set_auto"):
        return _json({"ok": False, "message": "Fixes that run by themselves aren't installed yet."})
    fix = str(body.get("fix") or "")[:60] or None
    on = bool(body.get("on"))
    await _await(mediafix.set_auto(h, fix, on))
    h.db.log("media.auto", "on" if on else "off", person_id=claims.get("per"), device_id=claims.get("dev"),
             target=fix or "all")
    return _json({"ok": True, "message": f"{'Runs by itself now' if on else 'Waits for you now'}."})
