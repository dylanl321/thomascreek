"""Putting another app on an Android TV through the hub (hub/tvapps.py; how to use it: docs/tv-apps.md).

For agents (a login with the `tv.apps` scope, hub/agentlogins.py; home network or home VPN only; every use logged):
GET  /v1/agent/tv-apps                              the TVs an app can go on, and every app sent with its state
POST /v1/agent/tv-apps?tv=&name=&now=&sha256=       body: the APK. 202 with the app and its state

Nobody has to allow an install first (Dylan's choice, Dec 27 2026). An agent can't take an app off or undo a block; that
is an admin on the hub web page, signed in with Face ID:
GET  /admin/devices/apps
POST /admin/devices/apps/{retry|block|unblock|remove}
"""

from __future__ import annotations

import asyncio
import html
from typing import Any, BinaryIO
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import agentlogins
from ..state import Hub
from ..tvapp_common import MAX_APK, TvAppError
from .admin_ui import ago, chip, empty, head, section, size
from .admin_web import _csrf, _form_session, _headers, _home_only, _login_page, _nav, _page, _session, add_subpage
from .deps import error, hub

router = APIRouter(prefix="/v1/agent/tv-apps", tags=["agent"])
pages = APIRouter(tags=["admin-web"], include_in_schema=False)
SCOPE = "tv.apps"
PATH = "/admin/devices/apps"
add_subpage("/admin/devices", PATH, "Other apps")

CHIPS = {"queued": ("off", "On its way"), "installing": ("off", "Installing"),
         "waiting_tv": ("warn", "Waiting for the TV"),
         "installed": ("ok", "Installed"), "failed": ("bad", "Failed"), "blocked": ("off", "Blocked")}


def _agent(request: Request, h: Hub) -> dict[str, Any]:
    _home_only(request, h)
    row = agentlogins.check(h.db, agentlogins.bearer(request.headers), SCOPE)
    if row is None:
        h.db.log("agent.tv_apps", "refused", target=request.url.path, params={"scope": SCOPE}, source="agent")
        raise error(401, "unauthorized", "This agent login is unknown, turned off, expired or not allowed to do this")
    return row


@router.get("")
async def listing(request: Request, h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _agent(request, h)
    h.db.log("agent.read", "ok", target="/v1/agent/tv-apps", params={"agent": row["name"], "agent_id": row["id"]},
             source="agent")
    return {"tvs": [{k: t[k] for k in ("id", "name", "room")} for t in h.tv_apps.tvs()], "apps": h.tv_apps.listing()}


@router.post("", status_code=202)
async def send(request: Request, tv: str, name: str | None = None, now: bool = False, sha256: str | None = None,
               h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _agent(request, h)
    too_big = error(413, "too_large", "The app is bigger than 200 MB")
    length = request.headers.get("content-length") or ""
    if length.isdigit() and int(length) > MAX_APK:
        raise too_big
    try:
        h.tv_apps.find_tv(tv)  # before the upload, so a wrong name costs nothing
        tmp = h.tv_apps.incoming()
        try:
            fh: BinaryIO = await asyncio.to_thread(open, tmp, "wb")
            got = 0
            try:
                async for chunk in request.stream():
                    got += len(chunk)
                    if got > MAX_APK:
                        raise too_big
                    await asyncio.to_thread(fh.write, chunk)
            finally:
                await asyncio.to_thread(fh.close)
            key, app = await h.tv_apps.submit(tmp, tv=tv, name=name, by=row["name"], now=now, sha256=sha256)
        finally:
            tmp.unlink(missing_ok=True)
    except TvAppError as exc:
        h.db.log("agent.tv_app", "refused", target=tv[:80], params={"agent": row["name"], "code": exc.code},
                 source="agent")
        raise error(exc.status, exc.code, exc.message) from None
    h.db.log("agent.tv_app", "ok", target=key, source="agent",
             params={"agent": row["name"], "agent_id": row["id"], "sha256": app["sha256"], "state": app["state"]})
    return {"app": app, "next": "Read GET /v1/agent/tv-apps until the state is installed or failed."}


# -- the admin's page --------------------------------------------------------------------------------------------
@pages.get(PATH)
async def page(request: Request, h: Hub = Depends(hub)) -> Response:
    _home_only(request, h)
    claims = _session(request, h)
    if not claims:
        return HTMLResponse(_login_page(), headers=_headers())
    return HTMLResponse(_html(h, _csrf(claims), request.query_params.get("m")), headers=_headers())


@pages.post(PATH + "/{action}")
async def act(action: str, request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    key, by = str(form.get("key") or ""), claims.get("name")
    try:
        if action == "retry":
            h.tv_apps.retry(key)
            said = "Trying again."
        elif action == "block":
            h.tv_apps.block(key, by)
            said = "Blocked. No more of it goes on this TV."
        elif action == "unblock":
            h.tv_apps.unblock(key, by)
            said = "Agents may send it again."
        elif action == "remove":
            await h.tv_apps.remove(key, by)
            said = "Taken off the TV."
        else:
            raise error(404, "not_found", "No such action")
    except TvAppError as exc:
        said = exc.message
    return RedirectResponse(f"{PATH}?m={quote(said)}", status_code=303)


def _button(csrf: str, r: dict[str, Any], action: str, label: str) -> str:
    e = html.escape
    return (f"<form method=post action='{PATH}/{action}' class=inline><input type=hidden name=csrf value={csrf}>"
            f"<input type=hidden name=key value='{e(r['key'])}'>"
            f"<button class='light small'>{e(label)}</button></form>")


def _short(permission: str) -> str:
    return permission.rsplit(".", 1)[-1].replace("_", " ").lower()


def _html(h: Hub, csrf: str, msg: str | None) -> str:
    e = html.escape
    rows = h.tv_apps.rows()

    def item(r: dict[str, Any]) -> str:
        row = rows[r["key"]]
        level, words = CHIPS[r["state"]]
        facts = [f"Version {r['version_name']} ({r['version_code']}), {size(r['size'])}",
                 f"sent by {r['sent_by']} {ago(r['sent_at'])}"]
        if r["installed"] and r["installed"]["sha256"] != r["sha256"]:
            facts.append(f"on the TV now: {r['installed']['version_name']}")
        asks = ", ".join(_short(p) for p in row["want"]["permissions"]) or "nothing special"
        buttons = []
        if r["state"] in ("failed", "waiting_tv"):
            buttons.append(_button(csrf, r, "retry", "Try again"))
        buttons.append(_button(csrf, r, "unblock", "Unblock") if r["state"] == "blocked"
                       else _button(csrf, r, "block", "Block"))
        if r["installed"]:
            buttons.append(_button(csrf, r, "remove", "Take off the TV"))
        return (f"<div class=item style='flex-wrap:wrap'>"
                f"<div class=grow style='flex-basis:260px;overflow-wrap:anywhere'>"
                f"<div class=t>{e(r['name'])} on {e(r['tv_name'])} {chip(level, words)}"
                f"</div><div class=s>{e(' · '.join(facts))}</div><div class=s>{e(r['message'] or '')}</div>"
                f"<details><summary>Details</summary><div class=s>Package <code>{e(r['package'])}</code><br>"
                f"Asks for: {e(asks)}<br>Signing key <code>{e(row['signer'])}</code><br>"
                f"File SHA-256 <code>{e(r['sha256'])}</code></div></details></div>{''.join(buttons)}</div>")

    apps = h.tv_apps.listing()
    body = section("Sent to the TVs") + "<div class='card list pad'>" + "".join(map(item, apps)) + "</div>"
    if not apps:
        body = empty("No other apps yet", "When an agent puts an app on a TV, it shows here.")
    top = head("Other apps",
               "Apps your agents put on the Android TVs, newest first. Block stops an app from going on that "
               "TV again; Take off the TV removes it and its data.",
               crumbs=[("/admin/devices", "TVs")], flash=msg)
    return _page("Other apps · TVs", f"{_nav(PATH, h)}{top}{body}")
