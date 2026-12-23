"""The Network devices page of the hub web page: the Firewalla's list with clear names, kinds, owners and rooms.

Draws hub/netdevices.py: what the hub already applied (with undo), what it suggests (accept or dismiss in bulk),
devices new on the Wi-Fi, and a hand edit per device. Giving a device to a child also gives it that child's
internet pause; the page says so beside every such suggestion.
"""

from __future__ import annotations

import html
import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ..netdevices import TYPES
from ..state import Hub
from .admin_health import ago
from .admin_web import _csrf, _form_session, _headers, _home_only, _login_page, _nav, _page, _session
from .deps import hub

pages = APIRouter(tags=["admin-web"], include_in_schema=False)
PATH = "/admin/network/devices"

SELECT_ALL = ("<script>function tcAll(b,n){document.querySelectorAll('input[name='+n+']').forEach("
              "function(x){x.checked=b.checked})}</script>")


def _go(msg: str, anchor: str = "") -> RedirectResponse:
    return RedirectResponse(f"{PATH}?m={quote(msg)}{anchor}", status_code=303)


def _seen(d: dict[str, Any]) -> str:
    if d.get("online"):
        return "online"
    days = d.get("seen_days")
    if days is None:
        return "not seen"
    if days < 1:
        return "seen today"
    return f"seen {int(days)} day{'s' if int(days) != 1 else ''} ago"


def _suggestion_cells(d: dict[str, Any]) -> str:
    e = html.escape
    s = d["suggestion"] or {}
    bits = []
    if "name" in s:
        bits.append(f"name <b>{e(str(s['name']))}</b>")
    if "type" in s:
        bits.append(f"a <b>{e(str(s.get('type_title') or s['type']).lower())}</b>")
    if "room" in s:
        bits.append(f"in <b>{e(str(s['room']))}</b>")
    if s.get("owner"):
        who = e(str(s.get("owner_name") or "someone"))
        extra = f" <span class=tag>adds {who.split()[0]}'s internet pause</span>" if s.get("child") else ""
        bits.append(f"<b>{who}'s</b>{extra}")
    if s.get("hidden"):
        bits.append("<b>put away</b> (hide from the lists)")
    by = {"ai": "AI", "rules+ai": "rules and AI"}.get(str(s.get("by")), "rules")
    return (f"<div>{' · '.join(bits)}</div><div class=dim>{e(str(s.get('why') or ''))} "
            f"<span class=tag>{by}</span></div>")


def _device_label(d: dict[str, Any]) -> str:
    e = html.escape
    was = f" <span class=dim>was {e(str(d['was']))}</span>" if d.get("was") else ""
    new = " <span class=tag>new</span>" if d.get("new") else ""
    sub = " · ".join(x for x in (d.get("type_title"), d.get("owner_name") and f"{d['owner_name']}'s",
                                 d.get("room"), d.get("maker"), _seen(d)) if x)
    return f"<b>{e(str(d['name']))}</b>{new}{was}<div class=dim>{e(sub)}</div>"


def _edit_form(d: dict[str, Any], csrf: str, people: list[dict[str, Any]]) -> str:
    e = html.escape
    did = e(d["id"])
    types = "".join(f"<option value={k}{' selected' if k == d['type'] else ''}>{e(v)}</option>"
                    for k, v in TYPES.items())
    owners = "<option value=''>Nobody / the house</option>" + "".join(
        f"<option value={e(p['id'])}{' selected' if p['id'] == d.get('owner') else ''}>{e(p['name'])}"
        f"{' (adds internet pause)' if p.get('role') == 'child' else ''}</option>" for p in people)
    return (f"<details><summary class=dim>Change</summary><form method=post action={PATH}/edit class=fform>"
            f"<input type=hidden name=csrf value={csrf}><input type=hidden name=id value='{did}'>"
            f"<input name=name value='{e(str(d['name']))}' maxlength=32 placeholder=Name>"
            f"<select name=type>{types}</select><select name=owner>{owners}</select>"
            f"<input name=room value='{e(str(d.get('room') or ''))}' maxlength=60 placeholder=Room>"
            f"<label><input type=checkbox name=hidden value=1{' checked' if d.get('hidden') else ''}> Put away</label>"
            f"<button>Save</button></form></details>")


def _body(h: Hub, claims: dict[str, Any], msg: str | None) -> str:
    e = html.escape
    csrf = _csrf(claims)
    nd = h.netdevices
    data = nd.listing()
    devices = data["devices"]
    people = [p for p in h.db.people() if p.get("role") in ("admin", "adult", "child")]
    last = data.get("last") or {}
    ai = last.get("ai") or {}
    flash = f"<p class=flash>{e(msg)}</p>" if msg else ""
    if not h.firewalla.enabled:
        return f"{_nav(PATH, h)}<h1>Network devices</h1><p class=flash>The Firewalla isn't connected to the hub.</p>"
    if not devices:
        return (f"{_nav(PATH, h)}<h1>Network devices</h1>{flash}<p class=dim>The hub hasn't read the Firewalla yet."
                f"</p><form method=post action={PATH}/sweep><input type=hidden name=csrf value={csrf}>"
                f"<button>Read it now</button></form>")

    shown = [d for d in devices if not d["hidden"]]
    owned = sum(1 for d in shown if d.get("owner"))
    sugg = [d for d in devices if d.get("suggestion")]
    new = [d for d in devices if d.get("new")]
    ai_line = ""
    if ai:
        ai_line = (f" The AI last looked {ago(ai.get('at'))}: {ai.get('answered', 0)} of {ai.get('asked', 0)} answered"
                   + (f" ({e(str(ai['error']))})" if ai.get("error") else "") + ".")

    new_html = ""
    if new:
        rows = "".join(f"<div class=row><div>{_device_label(d)}"
                       f"{_suggestion_cells(d) if d.get('suggestion') else ''}</div>"
                       f"<div>{_edit_form(d, csrf, people)}</div></div>" for d in new)
        new_html = (f"<h2 id=new>New on the Wi-Fi</h2><p class=dim>Joined in the last 3 days. If one is a child's, "
                    f"pick them under Change: the device gets their internet pause.</p><div class=card>{rows}</div>")

    sugg_html = "<p class=dim>Nothing to suggest right now.</p>"
    if sugg:
        rows = "".join(
            f"<div class=row><label style='display:flex;gap:10px;align-items:flex-start'>"
            f"<input type=checkbox name=id value='{e(d['id'])}' checked>"
            f"<div>{_device_label(d)}<div style='margin-top:4px'>Suggest: {_suggestion_cells(d)}</div></div>"
            f"</label></div>" for d in sugg)
        sugg_html = (f"{SELECT_ALL}<form method=post action={PATH}/decide><input type=hidden name=csrf value={csrf}>"
                     f"<div class=card><div class=row><label><input type=checkbox checked onclick=\"tcAll(this,'id')\">"
                     f" Select all</label><div><button name=act value=accept>Accept selected</button> "
                     f"<button class='btn light' name=act value=dismiss>Dismiss selected</button></div></div>"
                     f"{rows}</div></form>")

    groups: dict[str, list[dict[str, Any]]] = {}
    for d in shown:
        groups.setdefault(d["type_title"], []).append(d)
    lists = "".join(
        f"<details class=key><summary><span>{e(t)}</span><span class=dim>{len(ds)}</span></summary><div class=kbody>"
        + "".join(f"<div class=row><div>{_device_label(d)}</div><div>{_edit_form(d, csrf, people)}</div></div>"
                  for d in ds) + "</div></details>"
        for t, ds in sorted(groups.items()))
    hidden = [d for d in devices if d["hidden"]]
    hidden_html = ""
    if hidden:
        hidden_html = (f"<details style='margin-top:12px'><summary>Put away ({len(hidden)})</summary><div class=card>"
                       + "".join(f"<div class=row><div>{_device_label(d)}</div><div>{_edit_form(d, csrf, people)}"
                                 f"</div></div>" for d in hidden) + "</div></details>")

    names = {d["id"]: d["name"] for d in devices}
    hist = [c for c in reversed(nd.history()) if not c.get("undone")][:60]
    hrows = []
    for c in hist:
        what = ", ".join(f"{k} {e(str(c['before'].get(k) or '(none)'))} → {e(str(v if v is not None else '(none)'))}"
                         for k, v in c["after"].items() if k != "owner")
        if "owner" in c["after"]:
            p = next((p for p in people if p["id"] == c["after"]["owner"]), None)
            what = ", ".join(x for x in (what, f"owner {e(p['name']) if p else '(none)'}") if x)
        note = f" ({e(str(c['before']['_note']))})" if c["before"].get("_note") else ""
        who = "the hub" if c.get("by") == "hub" else "by hand"
        hrows.append(f"<div class=row><div><b>{e(str(names.get(c['mac'], c['mac'][-5:])))}</b>: {what}{note}"
                     f"<div class=dim>{who} {ago(c.get('at'))} · {e(str(c.get('why') or ''))}</div></div>"
                     f"<form method=post action={PATH}/undo class=inline><input type=hidden name=csrf value={csrf}>"
                     f"<input type=hidden name=change value={e(c['id'])}><button class='btn light small'>Undo</button>"
                     f"</form></div>")
    hist_html = ("<div class=card>" + "".join(hrows) + "</div>") if hrows else "<p class=dim>No changes yet.</p>"

    return f"""{_nav(PATH, h)}
<div class=head><div><h1>Network devices</h1><div class=dim>{len(shown)} devices on the Thomas Creek Firewalla ·
{owned} with an owner · {len(sugg)} suggestions · read {ago(data.get('read_at'))}</div></div>
<div><form method=post action={PATH}/sweep class=inline><input type=hidden name=csrf value={csrf}>
<button class='btn light'>Look again now (asks the AI)</button></form>
<form method=post action={PATH}/undo-hub class=inline><input type=hidden name=csrf value={csrf}>
<button class='btn light'>Undo everything the hub did</button></form></div></div>
{flash}
<p class=lede>The hub names a device by itself only when it's sure: a grown-up's phone their Thomas Creek app uses,
a hub TV at the same address, the name and area Home Assistant has for the same device, or a grown-up's name already
in the device name. Only names that say nothing ("iPhone", "espressif", a model number) are replaced, and names are
written back to the Firewalla app so its lists match. Everything else, and anything about the children, is a
suggestion for you below.{ai_line}</p>
{new_html}
<h2>Suggestions</h2>{sugg_html}
<h2>All devices</h2><div class=card>{lists}</div>{hidden_html}
<h2>Recent changes</h2>{hist_html}"""


async def _page_or_login(request: Request, h: Hub) -> Response:
    _home_only(request, h)
    claims = _session(request, h)
    if not claims:
        return HTMLResponse(_login_page(), headers=_headers())
    nd = h.netdevices
    if h.firewalla.enabled and not nd.rows:
        try:
            await nd.sweep(ai=False)
        except Exception:  # noqa: BLE001 - the page says it hasn't read the list
            pass
    return HTMLResponse(_page("Network devices", _body(h, claims, request.query_params.get("m"))),
                        headers=_headers())


@pages.get(PATH)
async def network_page(request: Request, h: Hub = Depends(hub)) -> Response:
    return await _page_or_login(request, h)


def _who(claims: dict[str, Any]) -> str:
    return str(claims.get("per") or "admin")


@pages.post(PATH + "/decide")
async def decide(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    ids = [str(i) for i in form.getlist("id")]
    if not ids:
        return _go("Nothing selected.")
    if form.get("act") == "dismiss":
        n = h.netdevices.dismiss(ids, by=_who(claims))
        return _go(f"Dismissed {n}. The hub won't suggest those again.")
    res = await h.netdevices.accept(ids, by=_who(claims))
    msg = f"Accepted {len(res['accepted'])}."
    if res["internet_linked"]:
        msg += f" {len(res['internet_linked'])} got a child's internet pause."
    if res["notes"]:
        msg += " " + " ".join(res["notes"])
    return _go(msg)


@pages.post(PATH + "/edit")
async def edit(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    did = str(form.get("id") or "")
    fields = {"name": str(form.get("name") or ""), "type": str(form.get("type") or ""),
              "owner": str(form.get("owner") or "") or None, "room": str(form.get("room") or ""),
              "hidden": form.get("hidden") == "1"}
    cur = next((d for d in h.netdevices.listing()["devices"] if d["id"] == did), None)
    if cur is None:
        return _go("That device isn't on the list any more.")
    # Only what changed counts as the person's own choice.
    if fields["name"] == cur["name"]:
        fields.pop("name")
    if fields["type"] == cur["type"]:
        fields.pop("type")
    if fields["owner"] == cur.get("owner"):
        fields.pop("owner")
    if fields["room"] == (cur.get("room") or ""):
        fields.pop("room")
    if fields["hidden"] == cur["hidden"]:
        fields.pop("hidden")
    if not fields:
        return _go("Nothing changed.")
    try:
        await h.netdevices.edit(did, fields, by=_who(claims))
    except ValueError as exc:
        return _go(str(exc))
    return _go(f"Saved {fields.get('name') or cur['name']}.")


@pages.post(PATH + "/undo")
async def undo(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    ok = await h.netdevices.undo(str(form.get("change") or ""), by=_who(claims))
    return _go("Undone." if ok else "That change was already undone.")


@pages.post(PATH + "/undo-hub")
async def undo_hub(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, _ = await _form_session(request, h)
    n = await h.netdevices.undo_all_hub(by=_who(claims))
    return _go(f"Undid {n} change{'s' if n != 1 else ''} the hub made. It won't make them again by itself.")


@pages.post(PATH + "/sweep")
async def sweep(request: Request, h: Hub = Depends(hub)) -> Response:
    await _form_session(request, h)
    started = time.monotonic()
    try:
        out = await h.netdevices.sweep(ai=True)
    except Exception as exc:  # noqa: BLE001
        return _go(f"The Firewalla didn't answer ({type(exc).__name__}). Try again in a minute.")
    took = time.monotonic() - started
    return _go(f"Read {out['devices']} devices in {took:.0f} s: {out['applied']} named by the hub, "
               f"{out['suggested']} suggestions.")


__all__ = ["pages"]
