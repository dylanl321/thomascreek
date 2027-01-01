"""The Holidays page of the hub web page: show or hide everything Christmas, and the dates it happens by itself."""

from __future__ import annotations

import html
from datetime import date
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ..holidays import HolidayError
from ..state import Hub
from .admin_web import _csrf, _form_session, _headers, _home_only, _login_page, _nav, _page, _session, add_page
from .deps import hub

pages = APIRouter(tags=["admin-web"], include_in_schema=False)
PATH = "/admin/holidays"
ICON = '<path d="M12 3 7 9h2.5L5.5 14H9l-4 5h14l-4-5h3.5L14.5 9H17z"/><path d="M12 19v2.5"/>'
add_page(PATH, "Holidays", group="House", after="/admin/network", icon=ICON,
         words="christmas tree light show season hide show dates")


def _day(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%B} {d.day}, {d.year}"


def _service(a: Any, what: str, fix: str) -> str:
    """One thing to plug in again, and whether the hub hears from it."""
    if not (a.cfg.enabled and a.cfg.url):
        return f"<div class=row><div>{what}<div class=dim>Not set up on the hub</div></div></div>"
    if a.last_error or a.last_ok is None:
        return f"<div class=row><div>{what}<div class=dim>Not answering yet. {fix}</div></div></div>"
    return f"<div class=row><div>{what}<div class=dim>Answering</div></div></div>"


def _body(h: Hub, claims: dict[str, Any], msg: str | None) -> str:
    st = h.holidays.status()
    csrf, e, year = _csrf(claims), html.escape, h.holidays.today().year
    when = _day(st["changes"]) if st["changes"] else None
    if st["on"]:
        head, line = "Christmas is showing in the apps", f"It goes away by itself on {when}." if when else ""
    else:
        head, line = "Christmas is put away", f"It comes back by itself on {when}." if when else ""
    if st["by"] == "button":
        line += " Someone pressed the button; the dates take over again after that."
    act, word = ("hide", "Hide now") if st["on"] else ("show", "Show now")

    def button(name: str, label: str, cls: str = "") -> str:
        return (f"<form method=post action={PATH} class=inline><input type=hidden name=csrf value={csrf}>"
                f"<input type=hidden name=do value={name}><button{cls}>{label}</button></form>")

    buttons = button(act, word) + (button("dates_only", "Follow the dates", " class='btn light'")
                                   if st["by"] == "button" else "")
    if st["on"]:
        ready = (_service(h.show_player, "Outside light show",
                          "Start the light show computer and plug in the light boxes.")
                 + _service(h.tree_lights, "Living room tree", "Plug in the tree and its light controller."))
    else:
        ready = ("<div class=row><div>Plug in the tree, the light boxes and the light show computer, then press "
                 "Show now<div class=dim>Or wait for the date. Every key, address and saved look is still here, and "
                 "this page then says whether the tree and the show answer.</div></div></div>")
    if h.show_player.cfg.enabled and not h.vault.has("show_player.app_token"):
        ready += ("<div class=row><div>Show player app token<div class=dim>Missing. Without it the light show can't be "
                  "started from the app. Add it under <a href=/admin/connections>Connections</a>, Christmas show."
                  "</div></div></div>")
    note = f"<div class=msg>{e(msg)}</div>" if msg else ""
    return f"""{_nav(PATH, h)}
<h1>Holidays</h1>{note}
<div class=card><div class=row><div>{head}<div class=dim>{e(line)}</div></div>
<div class=factions>{buttons}</div></div></div>
<h2>Every year</h2>
<div class=card><div class=kbody><form method=post action={PATH} class=fform>
<input type=hidden name=csrf value={csrf}><input type=hidden name=do value=dates>
<label>First day <input type=date name=start value={year}-{e(st['start'])} required></label>
<label>Last day <input type=date name=end value={year}-{e(st['end'])} required></label>
<button>Save dates</button></form><div class=dim>The year doesn't matter, only the month and the day.</div></div></div>
<h2>Getting ready</h2><div class=card>{ready}</div>
<h2>What this covers</h2><div class=card><div class=kbody>The Christmas tree and Holiday lights in the house app and on
the kids' iPads, the tree tile on the wall tablets, the "Holiday lights tonight" card, Christmas scenes in Ambiance on
the TVs and phones, the holiday film row, and the decorated house on the tablets. Hiding deletes nothing, and it
doesn't switch any lights off.</div></div>"""


@pages.get(PATH)
async def holidays_page(request: Request, h: Hub = Depends(hub)) -> Response:
    _home_only(request, h)
    claims = _session(request, h)
    if not claims:
        return HTMLResponse(_login_page(), headers=_headers())
    return HTMLResponse(_page("Holidays", _body(h, claims, request.query_params.get("m"))), headers=_headers())


@pages.post(PATH)
async def change(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    do = str(form.get("do") or "")
    try:
        if do == "dates":
            h.holidays.dates(form.get("start"), form.get("end"))
            msg = "Dates saved."
        elif do in ("show", "hide", "dates_only"):
            h.holidays.show({"show": True, "hide": False}.get(do))
            msg = "Christmas is showing in the apps." if h.holidays.on() else "Christmas is put away."
        else:
            msg = "That isn't something this page does."
    except HolidayError as exc:
        msg = str(exc)
    else:
        h.db.log("holidays.change", "ok", person_id=claims.get("per"), target=do, source="web")
    return RedirectResponse(f"{PATH}?m={quote(msg)}", status_code=303)
