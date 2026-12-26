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

from ..adapters.firewalla import RateLimited
from ..netdevices import TYPES
from ..state import Hub
from .admin_health import ago
from .admin_web import _csrf, _form_session, _headers, _home_only, _login_page, _nav, _page, _session
from .deps import hub

pages = APIRouter(tags=["admin-web"], include_in_schema=False)
PATH = "/admin/network/devices"

SELECT_ALL = ("<script>function tcAll(b,n){document.querySelectorAll('input[name='+n+']').forEach("
              "function(x){x.checked=b.checked})}</script>")


def _ai_why(err: str) -> str:
    """The AI's failure in words, not an exception class name."""
    if err == "off":
        return "device naming is switched off on the AI page"
    if err == "capped":
        return "the month's AI limit is reached"
    if err.endswith("Error") or err in ("no answer",):
        return "the AI call didn't work; the hub tries again on the next read"
    return err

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


def _dialog(csrf: str, people: list[dict[str, Any]]) -> str:
    """One edit form for every device, filled from the row's data when Change is pressed."""
    e = html.escape
    types = "".join(f"<option value={k}>{e(v)}</option>" for k, v in TYPES.items())
    owners = "<option value=''>Nobody / the house</option>" + "".join(
        f"<option value={e(p['id'])}>{e(p['name'])}{' (adds internet pause)' if p.get('role') == 'child' else ''}"
        f"</option>" for p in people)
    return (f"<dialog class=nv-dlg id=dlg><form method=post action={PATH}/edit><input type=hidden name=csrf "
            f"value={csrf}><input type=hidden name=id id=f-id><b id=f-title>Change device</b>"
            f"<label>Name<input name=name id=f-name maxlength=32 required></label>"
            f"<label>What it is<select name=type id=f-type>{types}</select></label>"
            f"<label>Whose<select name=owner id=f-owner>{owners}</select></label>"
            f"<label>Room<input name=room id=f-room maxlength=60 placeholder='Optional'></label>"
            f"<label class=cb><input type=checkbox name=hidden value=1 id=f-hidden> Put away (hide from the lists)"
            f"</label><div class=dim>Giving a device to a child also gives it their internet pause.</div>"
            f"<div class=acts><button type=button class='btn light' onclick=\"this.closest('dialog').close()\">"
            f"Cancel</button><button>Save</button></div></form></dialog>")


SCRIPT = """<script>(function(){
var f='',q='';var p=new URLSearchParams(location.search);if(p.get('f'))f=p.get('f');
function match(r){var d=r.dataset;if(q&&d.q.indexOf(q)<0)return false;
if(f==='hidden')return d.hidden==='1';if(d.hidden==='1')return false;
if(f==='online')return d.online==='1';if(f==='new')return d.new==='1';if(f==='nobody')return !d.owner;
if(f)return d.owner===f;return true}
function run(){var n=0;document.querySelectorAll('#devs tr').forEach(function(r){var ok=match(r);
r.style.display=ok?'':'none';
if(ok)n++});var c=document.getElementById('shown');if(c)c.textContent=n;
document.querySelectorAll('#fchips button').forEach(function(b){b.classList.toggle('on',b.dataset.f===f)});
var em=document.getElementById('none');if(em)em.style.display=n?'none':''}
document.querySelectorAll('#fchips button').forEach(function(b){b.onclick=function(){f=b.dataset.f;run();
var u=new URL(location);if(f)u.searchParams.set('f',f);else u.searchParams.delete('f');
history.replaceState(null,'',u)}});
var s=document.getElementById('dq');if(s)s.oninput=function(){q=s.value.toLowerCase().trim();run()};
document.querySelectorAll('[data-edit]').forEach(function(b){b.onclick=function(){var d=b.closest('[data-id]').dataset;
['id','name','type','owner','room'].forEach(function(k){document.getElementById('f-'+k).value=d[k]||''});
document.getElementById('f-hidden').checked=d.hidden==='1';
document.getElementById('f-title').textContent='Change '+d.name;
document.getElementById('dlg').showModal()}});run()})()</script>"""


def _row_data(d: dict[str, Any]) -> str:
    e = html.escape
    text = " ".join(str(x or "") for x in (d["name"], d.get("firewalla_name"), d.get("type_title"),
                                            d.get("owner_name"), d.get("room"), d.get("maker"), d.get("network")))
    return (f"data-id='{e(d['id'])}' data-name='{e(str(d['name']))}' data-type='{e(d['type'])}' "
            f"data-owner='{e(d.get('owner') or '')}' data-room='{e(str(d.get('room') or ''))}' "
            f"data-hidden='{1 if d.get('hidden') else 0}' data-online='{1 if d.get('online') else 0}' "
            f"data-new='{1 if d.get('new') else 0}' data-q='{e(text.lower())}'")


def _body(h: Hub, claims: dict[str, Any], msg: str | None) -> str:
    from .netview_web import subnav

    e = html.escape
    csrf = _csrf(claims)
    nd = h.netdevices
    data = nd.listing()
    devices = data["devices"]
    people = [p for p in h.db.people() if p.get("role") in ("admin", "adult", "child")]
    last = data.get("last") or {}
    ai = last.get("ai") or {}
    flash = f"<p class=flash>{e(msg)}</p>" if msg else ""
    head = (f"<div class=nv-head><div><h1>Devices</h1><div class=lede style='margin-bottom:0'>Every device on the "
            f"Thomas Creek Firewalla, with a clear name, what it is and whose it is.</div></div></div>{subnav(PATH)}")
    if not h.firewalla.enabled:
        return f"{_nav(PATH, h)}{head}<p class=flash>The Firewalla isn't connected to the hub.</p>"
    if not devices and h.firewalla.limited_until:
        return (f"{_nav(PATH, h)}{head}{flash}<p class=dim>{e(str(RateLimited(h.firewalla.limited_until)))}."
                f" The list comes back by itself after that.</p>")
    if not devices:
        return (f"{_nav(PATH, h)}{head}{flash}<p class=dim>The hub hasn't read the Firewalla yet."
                f"</p><form method=post action={PATH}/sweep><input type=hidden name=csrf value={csrf}>"
                f"<button>Read it now</button></form>")

    shown = [d for d in devices if not d["hidden"]]
    owned = sum(1 for d in shown if d.get("owner"))
    sugg = [d for d in devices if d.get("suggestion")]
    new = [d for d in devices if d.get("new")]
    hidden = [d for d in devices if d["hidden"]]
    ai_line = ""
    if ai:
        ai_line = (f" The AI last looked {ago(ai.get('at'))}: {ai.get('answered', 0)} of {ai.get('asked', 0)} answered"
                   + (f" ({e(_ai_why(str(ai['error'])))})" if ai.get("error") else "") + ".")

    tiles = [("Devices", str(len(shown)), f"{sum(1 for d in shown if d['online'])} online now", ""),
             ("With an owner", f"{owned}", f"{len(shown) - owned} the house's or nobody's", "nobody"),
             ("New this week", str(len(new)), "Joined in the last 3 days", "new"),
             ("Suggestions", str(len(sugg)), "Waiting for you below", "#sugg"),
             ("Put away", str(len(hidden)), "Old or duplicate entries", "hidden")]
    tile_html = "".join(
        f"<a class=nv-stat href='{(PATH + '?f=' + f) if f and not f.startswith('#') else (f or PATH)}'>"
        f"<small>{e(k)}</small><b>{e(v)}</b><span>{e(sub)}</span></a>" for k, v, sub, f in tiles)

    sugg_html = "<div class=nv-card><div class=nv-empty>Nothing to suggest right now.</div></div>"
    if sugg:
        rows = "".join(
            f"<div class=item><label style='display:flex;gap:10px;align-items:flex-start;flex:1'>"
            f"<input type=checkbox name=id value='{e(d['id'])}' checked>"
            f"<div>{_device_label(d)}<div style='margin-top:4px'>Suggest: {_suggestion_cells(d)}</div></div>"
            f"</label></div>" for d in sugg)
        sugg_html = (f"{SELECT_ALL}<form method=post action={PATH}/decide><input type=hidden name=csrf value={csrf}>"
                     f"<div class=nv-card><div class=nv-filter style='justify-content:space-between'><label>"
                     f"<input type=checkbox checked onclick=\"tcAll(this,'id')\"> Select all</label><div>"
                     f"<button name=act value=accept>Accept selected</button> "
                     f"<button class='btn light' name=act value=dismiss>Dismiss selected</button></div></div>"
                     f"<div class=list>{rows}</div></div></form>")

    counts: dict[str, int] = {}
    for d in shown:
        if d.get("owner"):
            counts[d["owner"]] = counts.get(d["owner"], 0) + 1
    chips = [("", "All", len(shown)), ("online", "Online", sum(1 for d in shown if d["online"])),
             ("new", "New", len(new)), ("nobody", "No owner", len(shown) - owned)]
    chips += [(p["id"], p["name"].split()[0], counts[p["id"]]) for p in people if counts.get(p["id"])]
    chips.append(("hidden", "Put away", len(hidden)))
    chip_html = "".join(f"<button type=button data-f='{e(k)}'>{e(lbl)}<span class=c>{n}</span></button>"
                        for k, lbl, n in chips)
    dev_rows = []
    for d in devices:
        tags = ("<span class='nv-tag new'>new</span>" if d.get("new") else "") + \
            (f"<span class=nv-tag>was {e(str(d['was']))}</span>" if d.get("was") else "") + \
            ("<span class=nv-tag>suggestion</span>" if d.get("suggestion") else "")
        owner = e(str(d.get("owner_name") or ""))
        dev_rows.append(
            f"<tr {_row_data(d)}><td><span class='nv-dot{' on' if d['online'] else ''}'></span><b>{e(str(d['name']))}"
            f"</b>{tags}<div class=s>{e(' · '.join(x for x in (d.get('maker'), d.get('network')) if x))}</div></td>"
            f"<td>{e(d['type_title'])}</td><td>{owner or '<span class=s>–</span>'}</td>"
            f"<td class=wide>{e(str(d.get('room') or ''))}</td><td class='s wide'>{e(_seen(d))}</td>"
            f"<td class=num><button type=button class='light small' data-edit>Change</button></td></tr>")
    table = (f"<div class=nv-card style='margin-bottom:14px'><div class=nv-filter><input type=search id=dq "
             f"placeholder='Search names, makers, rooms, owners'><div class=nv-chips id=fchips>{chip_html}</div>"
             f"</div><div class=dim style='margin-bottom:6px'><span id=shown>{len(shown)}</span> shown</div>"
             f"<div class=scroll style='max-height:640px;overflow:auto'><table class=nv-t><thead><tr><th>Device</th>"
             f"<th>Kind</th><th>Whose</th><th class=wide>Room</th><th class=wide>Seen</th><th></th></tr></thead>"
             f"<tbody id=devs>{''.join(dev_rows)}</tbody></table><div class=nv-empty id=none style='display:none'>"
             f"No devices match.</div></div></div>")

    names = {d["id"]: d["name"] for d in devices}
    hist = [c for c in reversed(nd.history()) if not c.get("undone")][:40]
    hrows = []
    for c in hist:
        what = ", ".join(f"{k} {e(str(c['before'].get(k) or '(none)'))} → {e(str(v if v is not None else '(none)'))}"
                         for k, v in c["after"].items() if k != "owner")
        if "owner" in c["after"]:
            p = next((p for p in people if p["id"] == c["after"]["owner"]), None)
            what = ", ".join(x for x in (what, f"owner {e(p['name']) if p else '(none)'}") if x)
        note = f" ({e(str(c['before']['_note']))})" if c["before"].get("_note") else ""
        who = "the hub" if c.get("by") == "hub" else "by hand"
        hrows.append(f"<div class=item><div class=grow><b>{e(str(names.get(c['mac'], c['mac'][-5:])))}</b>: {what}"
                     f"{note}<div class=s>{who} {ago(c.get('at'))} · {e(str(c.get('why') or ''))}</div></div>"
                     f"<form method=post action={PATH}/undo class=inline><input type=hidden name=csrf value={csrf}>"
                     f"<input type=hidden name=change value={e(c['id'])}><button class='light small'>Undo</button>"
                     f"</form></div>")
    hist_html = (f"<details class=nv-card><summary><b>Recent changes</b> <span class=dim>({len(hrows)})</span>"
                 f"</summary><div class=list style='margin-top:8px'>{''.join(hrows)}</div>"
                 f"<form method=post action={PATH}/undo-hub style='margin-top:10px'><input type=hidden name=csrf "
                 f"value={csrf}><button class='light small'>Undo everything the hub did</button></form></details>"
                 ) if hrows else "<p class=dim>No changes yet.</p>"

    return f"""{_nav(PATH, h)}{head}
{flash}
<div class=nv-stats>{tile_html}</div>
<div class=nv-filter style='justify-content:space-between'>
<span class=dim>Read {ago(data.get('read_at'))}.{ai_line}</span>
<form method=post action={PATH}/sweep class=inline><input type=hidden name=csrf value={csrf}>
<button class='light small'>Look again now (asks the AI)</button></form></div>
<h2 id=sugg>Suggestions</h2>{sugg_html}
<h2>All devices</h2>{table}
{hist_html}
<p class=dim>The hub names a device by itself only when it's sure: a grown-up's phone their Thomas Creek app uses,
a hub TV at the same address, the name and area Home Assistant has for the same device, or a grown-up's name already
in the device name. Only names that say nothing ("iPhone", "espressif", a model number) are replaced, and names are
written back to the Firewalla app so its lists match. Everything else, and anything about the children, is a
suggestion for you.</p>
{_dialog(csrf, people)}{SCRIPT}"""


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
