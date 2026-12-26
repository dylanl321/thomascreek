"""Linking the PlayStation on the Connections page (hub/playstation.py): sign in at Sony, paste the address it ends on,
type the console's 8 digits. The address can be read while it is pasted; once sent,
nothing here shows or logs any of them."""

from __future__ import annotations

import html
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ..playstation import ACCOUNT, ConsoleError
from ..state import Hub
from .admin_web import _back, _form_session, _headers, _home_only, _login_page, _session
from .deps import hub

router = APIRouter(include_in_schema=False)
e = html.escape


def card_state(h: Hub) -> dict[str, Any]:
    ps = h.playstation
    if ps.paired:
        if ps.ready():
            return {"state": "ok", "pill": "Works", "why": "Linked. The basement tablet can turn it on and off."}
        return {"state": "warn", "pill": "Check soon", "why": "Linked, but the hub's PlayStation helper isn't running."}
    return {"state": "optional", "pill": "Optional",
            "why": "Not set up. Without it the basement tablet only shows whether the PlayStation is on."}


def link_html(h: Hub, csrf: str) -> str:
    """The step it is at, as one form."""
    hid = f"<input type=hidden name=csrf value={csrf}>"
    out = (f"<form method=post action=/admin/playstation/unlink class=inline>{hid}<button class=ghost "
           f"onclick=\"return confirm('Forget the PlayStation?')\">{{}}</button></form>")
    if h.playstation.paired:
        body, badge = f"<div class=factions>{out.format('Unlink')}</div>", "<span class=pill-ok>Linked</span>"
    elif h.vault.has(ACCOUNT):
        body = (f"<div class=dim>2 of 2. On the PlayStation, with it on and your own user signed in: Settings, System, "
                f"Remote Play. Turn on Enable Remote Play, open Pair Device (Link Device on older versions) and type "
                f"its 8 digits here while they show.</div><div class=factions>"
                f"<form method=post action=/admin/playstation/link class=fform>{hid}"
                f"<input name=pin inputmode=numeric autocomplete=off pattern='[0-9 ]{{8,9}}' placeholder='12345678' "
                f"required><button>Link</button></form>{out.format('Start over')}</div>")
        badge = "<span class=pill-miss>Waiting for the code</span>"
    else:
        body = (f"<div class=dim>1 of 2. <a href=/admin/connections/playstation target=_blank rel=noopener>"
                f"Sign in at Sony &#8599;</a> with the account you use on this PlayStation. It ends on a "
                f"page that only says redirect. Copy that page's whole address and paste it here. "
                f"The hub never sees your password.</div>"
                f"<div class=factions><form method=post action=/admin/playstation/account class=fform>{hid}"
                f"<input name=address autocomplete=off autocapitalize=off spellcheck=false "
                f"style='flex:1;min-width:200px' "
                f"placeholder='https://remoteplay.dl.playstation.net/…' "
                f"required><button>Next</button></form></div>")
        badge = "<span class=pill-miss>Not linked</span>"
    return (f"<details class=key open><summary><span>Link the PlayStation</span>{badge}</summary>"
            f"<div class=kbody>{body}</div></details>{_input_html(h, hid)}")


def _input_html(h: Hub, hid: str) -> str:
    """Which of the receiver's inputs is the console's: it may be called anything."""
    got = h.wall_picture.inputs()
    if got is None:
        return ""
    mine, picked = got["console"], got["picked"]
    rows = "".join(
        f"<option value='{e(n)}'{' selected' if picked and n == mine else ''}>{e(n)}"
        f"{' (showing now)' if n == got['shows'] else ''}</option>" for n in got["names"])
    auto = f"By itself: {e(mine)}" if mine and not picked else "By itself"
    badge = f"<span class=pill-ok>{e(mine)}</span>" if mine else "<span class=pill-miss>Not known yet</span>"
    return (f"<details class=key open><summary><span>Its input on the receiver</span>{badge}</summary><div class=kbody>"
            f"<div class=dim>The receiver's name for the input the PlayStation is plugged into. Without it the tablet "
            f"can't bring up its picture. The hub also learns it while a game runs.</div><div class=factions>"
            f"<form method=post action=/admin/playstation/input class=fform>{hid}<select name=input>"
            f"<option value=''>{auto}</option>{rows}</select><button>Save</button></form></div></div></details>")


@router.get("/admin/connections/playstation")
async def sign_in(request: Request, h: Hub = Depends(hub)) -> Response:
    _home_only(request, h)
    if not _session(request, h):
        return HTMLResponse(_login_page(), headers=_headers())
    try:
        url = await h.playstation.sign_in_url()
    except ConsoleError as exc:
        return _back(exc.message)
    if not url.startswith("https://auth.api.sonyentertainmentnetwork.com/"):
        return _back("The PlayStation helper gave no sign-in page")
    return RedirectResponse(url, status_code=303)


@router.post("/admin/playstation/account")
async def account(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    try:
        name = await h.playstation.signed_in(str(form.get("address") or "").strip())
    except ConsoleError as exc:
        return _back(f"PlayStation: {exc.message}")
    _log(h, "admin.playstation_sign_in", claims)
    return _back(f"Signed in as {name}. Now the code from the PlayStation.")


@router.post("/admin/playstation/link")
async def link(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    try:
        await h.playstation.link(str(form.get("pin") or ""))
    except ConsoleError as exc:
        return _back(f"PlayStation: {exc.message}")
    _log(h, "admin.playstation_link", claims)
    return _back("The PlayStation is linked. The basement tablet has its buttons now.")


@router.post("/admin/playstation/unlink")
async def unlink(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, _ = await _form_session(request, h)
    h.playstation.unlink()
    _log(h, "admin.playstation_unlink", claims)
    return _back("The PlayStation is forgotten. Its own Remote Play settings list the hub until you remove it there.")


@router.post("/admin/playstation/input")
async def choose_input(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    name = str(form.get("input") or "")
    if not h.wall_picture.choose(name):
        return _back("The receiver has no input of that name now")
    _log(h, "admin.playstation_input", claims)
    return _back(f"The PlayStation is on {name}." if name else "The hub tells the PlayStation's input by itself.")


def _log(h: Hub, what: str, claims: dict[str, Any]) -> None:
    h.db.log(what, "ok", person_id=claims.get("per"), device_id=claims.get("dev"), source="web")
