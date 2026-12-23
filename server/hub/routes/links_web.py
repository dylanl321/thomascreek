"""How it connects: one card for any thing the hub knows, opened from any admin page, and a page that lines them up.

- GET /admin/links/card?ref=tv:abc   the card as an HTML fragment, for the side panel (PANEL below)
- GET /admin/links?ref=tv:abc        the same card as a full page (a thing with no page of its own links here)
- GET /admin/links?tab=tvs|people|rooms|playlists|loose   every TV, person, room or provider with its joins
- GET /admin/links/card.json?ref=... the node as data, for a page that draws its own

Any admin page opens the panel for a thing by marking a link with `data-ref` (see `ref_link`). The shared page
shell (admin_web._page, owned by the side-menu work) is to add PANEL to every page with the left menu, so a page
only has to mark its links; until then a page can append PANEL to its own body.
"""

from __future__ import annotations

import html
import time
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .. import links
from ..state import Hub
from .admin_web import _headers, _home_only, _login_page, _nav, _page, _session
from .deps import hub

pages = APIRouter(tags=["admin-web"], include_in_schema=False)
PATH = "/admin/links"
ICON = ('<circle cx="6" cy="6" r="2.5"/><circle cx="18" cy="8" r="2.5"/><circle cx="9" cy="18" r="2.5"/>'
        '<path d="M8 7.5l7.5 1M7 8.5l1.5 7M16.5 10l-6 6"/>')


def _badge(h: Hub) -> tuple[int, str]:
    ends = links.loose_ends(h)
    return len(ends), "bad" if any(e["level"] == "bad" for e in ends) else "warn"


def _register() -> None:
    """Put the page in the side menu, with a loose-ends badge, where the menu takes registrations (PR #589)."""
    from . import admin_web

    add_page, add_badge = getattr(admin_web, "add_page", None), getattr(admin_web, "add_badge", None)
    if add_page is not None:
        add_page(PATH, "How it connects", group="Hub", after="/admin/connections", icon=ICON,
                 words="loose ends links rooms")
    if add_badge is not None:
        add_badge(PATH, _badge)
LEVEL = {"ok": "ok", "warn": "warn", "bad": "bad", "off": "off"}
TABS = (("loose", "Loose ends"), ("tvs", "TVs"), ("people", "People"), ("rooms", "Rooms"), ("playlists", "Playlists"))


def ref_link(ref: str, label: str | None = None, *, page: str | None = None, cls: str = "lk") -> str:
    """A link that opens the shared side panel for `ref`, and still goes to the thing's page in a new tab or
    without JavaScript. Use it on any admin page: ref_link("tv:" + install_id, "Living room")."""
    href = page or links.page_of(ref)
    return (f"<a class={cls} href='{html.escape(href, quote=True)}' data-ref='{html.escape(ref, quote=True)}'>"
            f"{html.escape(label if label is not None else ref)}</a>")


def _dot(state: str) -> str:
    return f"<span class='sig {LEVEL.get(state, 'na')}'><i></i></span>"


def _chip(n: dict[str, Any], why: str = "") -> str:
    sub = f"<small>{html.escape(why or n.get('sub') or '')}</small>" if (why or n.get("sub")) else ""
    return (f"<a class=lkc href='{html.escape(n['page'], quote=True)}' data-ref='{html.escape(n['ref'], quote=True)}'>"
            f"{_dot(n['state'])}<span>{html.escape(str(n['name']))}</span>{sub}</a>")


def card_html(g: links.Graph, ref: str, *, full: bool = False) -> str:
    n = g.nodes.get(ref)
    if not n:
        return ("<div class=lkcard><p class=dim>The hub doesn't know this one any more. It may have been removed, "
                "or the network list hasn't been read yet.</p></div>")
    kind = links.KINDS.get(n["kind"], n["kind"])
    facts = "".join(f"<dt>{html.escape(k)}</dt><dd>{html.escape(v)}</dd>" for k, v in n["facts"] if v)
    held = n.get("held_by") or []
    if held:
        facts += f"<dt>Also held by</dt><dd>{html.escape(', '.join(held))}</dd>"
    groups = []
    rows = links.linked(g, ref)
    for k in links.ORDER:
        items = [x for x in rows if x["kind"] == k]
        if items:
            chips = "".join(_chip(x, n["links"].get(x["ref"], "")) for x in items)
            groups.append(f"<h4>{html.escape(links.KINDS[k])}{'s' if len(items) > 1 else ''}</h4>"
                          f"<div class=lkcs>{chips}</div>")
    joined = "".join(groups) or "<p class=dim>Nothing joined to it yet.</p>"
    own = "" if n["page"].startswith(PATH) else (
        f"<a class='btn small light' href='{html.escape(n['page'], quote=True)}'>Open its page</a>")
    whole = "" if full else (f"<a class='btn small light' href='{PATH}?ref={html.escape(ref, quote=True)}'>"
                             f"Full view</a>")
    return (f"<div class=lkcard><div class=lkk>{html.escape(kind)}</div>"
            f"<h3>{_dot(n['state'])}{html.escape(str(n['name']))}</h3>"
            f"{'<p class=dim>' + html.escape(n['sub']) + '</p>' if n.get('sub') else ''}"
            f"<dl class=kv>{facts}</dl><div class=lkg>{joined}</div>"
            f"<div class=lkact>{own}{whole}</div></div>")


def _cell(g: links.Graph, ref: str, kind: str) -> str:
    items = links.linked(g, ref, kind)
    return "".join(_chip(x, g.nodes[ref]["links"].get(x["ref"], "") if kind == "person" else "") for x in items) or \
        "<span class=dim>–</span>"


def _table(head: list[str], rows: list[str]) -> str:
    if not rows:
        return "<div class='card pad dim'>Nothing here yet.</div>"
    th = "".join(f"<th>{html.escape(h)}</th>" for h in head)
    return (f"<div class='card scroll'><table class=tvs><thead><tr>{th}</tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></div>")


def _end_link(e: dict[str, str]) -> str:
    if e.get("ref"):
        return ref_link(e["ref"], e["text"])
    return f"<a href='{html.escape(e.get('page') or PATH, quote=True)}'>{html.escape(e['text'])}</a>"


def _tab_body(h: Hub, g: links.Graph, tab: str) -> str:
    by = lambda kind: sorted((n for n in g.nodes.values() if n["kind"] == kind),  # noqa: E731
                             key=lambda n: str(n["name"]).lower())
    if tab == "tvs":
        rows = [f"<tr><td>{_chip(n)}</td><td>{_cell(g, n['ref'], 'room')}</td><td>{_cell(g, n['ref'], 'net')}</td>"
                f"<td>{_cell(g, n['ref'], 'person')}</td><td>{_cell(g, n['ref'], 'login')}</td>"
                f"<td class=s>{html.escape(str(n.get('playing') or ''))}</td></tr>" for n in by("tv")]
        return ("<p class=lede>Each TV with the room it's in, the network device it is, who's watching and the IPTV "
                "login it holds. Tap any of them for its card.</p>"
                + _table(["TV", "Room", "On the network", "Watching", "Login", "Playing"], rows))
    if tab == "people":
        rows = []
        for n in by("person"):
            nets = links.linked(g, n["ref"], "net")
            on = sum(1 for x in nets if x.get("online"))
            rows.append(f"<tr><td>{_chip(n)}</td><td>{_cell(g, n['ref'], 'phone')}</td>"
                        f"<td class=s>{len(nets)} device{'s' if len(nets) != 1 else ''}, {on} on now</td>"
                        f"<td>{_cell(g, n['ref'], 'tv')}</td><td>{_cell(g, n['ref'], 'room')}</td></tr>")
        return ("<p class=lede>Each person with the phones signed in to the hub, the network devices they own, the TV "
                "they're watching now and their room. What anyone does online is not shown here.</p>"
                + _table(["Person", "Hub phones", "Network devices", "Watching on", "Room"], rows))
    if tab == "rooms":
        rows = []
        for n in by("room"):
            if not n["links"]:
                continue
            nets = links.linked(g, n["ref"], "net")
            screen = _cell(g, n["ref"], "screen") if links.linked(g, n["ref"], "screen") else ""
            rows.append(f"<tr><td>{_chip(n)}</td><td>{_cell(g, n['ref'], 'tv')}</td>"
                        f"<td>{_cell(g, n['ref'], 'tablet')}{screen}</td>"
                        f"<td>{_cell(g, n['ref'], 'person')}</td>"
                        f"<td class=s>{len(nets)} device{'s' if len(nets) != 1 else ''}, "
                        f"{sum(1 for x in nets if x.get('online'))} on now</td></tr>")
        return ("<p class=lede>Rooms that something is joined to: their TVs, who sleeps there, and the network devices "
                "placed in them.</p>"
                + _table(["Room", "TVs", "Wall tablets and screens", "People", "Network devices"], rows))
    if tab == "playlists":
        rows = []
        for p in by("provider"):
            for lg in links.linked(g, p["ref"], "login"):
                holders = [x for x in links.linked(g, lg["ref"]) if x["kind"] in ("tv", "phone")]
                nets = []
                for x in holders:
                    nets += links.linked(g, x["ref"], "net")
                extra = ", ".join(lg.get("held_by") or [])
                held = html.escape(extra) or ("" if holders else "<span class=dim>Free</span>")
                rows.append(f"<tr><td>{_chip(p)}</td><td>{_chip(lg)}</td>"
                            f"<td>{''.join(_chip(x) for x in holders)}{held}</td>"
                            f"<td>{''.join(_chip(x) for x in nets) or '<span class=dim>–</span>'}</td></tr>")
        return ("<p class=lede>Every IPTV login, who holds it now, and that holder's place on the network: "
                "a login held by a TV the network has offline is a slot nobody can use.</p>"
                + _table(["Provider", "Login", "Held by", "Holder on the network"], rows))
    ends = links.loose_ends(h)
    if not ends:
        return "<div class='card pad'>Every TV, phone, login and network device joins up. Nothing to tidy.</div>"
    items = "".join(
        f"<div class=item><span class='sev {e['level']}'></span><div class=grow>"
        f"<div class=t>{_end_link(e)}</div><div class=s>{html.escape(e['next'])}</div></div></div>"
        for e in ends)
    return ("<p class=lede>Places where two pages disagree or something isn't joined up: a TV the network can't "
            "see, a login held by a TV that's off, a phone with no owner.</p>"
            f"<div class='card pad list'>{items}</div>")


def _body(h: Hub, request: Request) -> str:
    started = time.monotonic()
    g = links.house(h)
    ref = request.query_params.get("ref")
    head = "<div class=head><div><h1>How it connects</h1></div></div>"
    if ref:
        body = card_html(g, ref, full=True)
        return f"{_nav(PATH, h)}{head}<p><a href={PATH}>&larr; Everything</a></p><div class='card pad'>{body}</div>"
    tab = request.query_params.get("tab") or "loose"
    tab = tab if tab in dict(TABS) else "loose"
    counts = {"loose": len(links.loose_ends(h))}
    tabs = "".join(
        f"<a href='{PATH}?tab={k}'{' class=on' if k == tab else ''}>{html.escape(label)}"
        f"{' (' + str(counts[k]) + ')' if counts.get(k) else ''}</a>" for k, label in TABS)
    ms = int((time.monotonic() - started) * 1000)
    return (f"{_nav(PATH, h)}{head}<p class=lede>TVs, network devices, people, rooms and IPTV logins, joined up. "
            f"Tap anything to open its card; the card shows what it's joined to.</p>"
            f"<nav class=tabs>{tabs}</nav>{_tab_body(h, g, tab)}"
            f"<p class=dim style='font-size:12px'>Built in {ms} ms.</p>")


def _signed(request: Request, h: Hub) -> dict[str, Any] | None:
    _home_only(request, h)
    return _session(request, h)


@pages.get(PATH)
async def links_page(request: Request, h: Hub = Depends(hub)) -> Response:
    if not _signed(request, h):
        return HTMLResponse(_login_page(), headers=_headers())
    # The panel rides on this page itself until the shared page shell (admin_web._page) adds it for every page.
    page = _page("How it connects", _body(h, request))
    if "id=lk " not in page:  # the shared shell (admin_web._panel, PR #589) adds it once merged
        page = page.replace("</body>", PANEL + "</body>", 1)
    return HTMLResponse(page, headers=_headers())


@pages.get(PATH + "/card")
async def links_card(ref: str, request: Request, h: Hub = Depends(hub)) -> Response:
    if not _signed(request, h):
        return HTMLResponse("", status_code=401, headers=_headers())
    return HTMLResponse(card_html(links.house(h), ref), headers=_headers())


@pages.get(PATH + "/card.json")
async def links_card_json(ref: str, request: Request, h: Hub = Depends(hub)) -> Response:
    if not _signed(request, h):
        return JSONResponse({"error": "sign in"}, status_code=401, headers=_headers())
    g = links.house(h)
    n = g.nodes.get(ref)
    if not n:
        return JSONResponse({"error": "not found"}, status_code=404, headers=_headers())
    out = {k: v for k, v in n.items() if k != "links"}
    out["facts"] = [list(f) for f in n["facts"]]
    out["links"] = [{"ref": x["ref"], "kind": x["kind"], "name": x["name"], "state": x["state"],
                     "why": n["links"].get(x["ref"]), "page": x["page"]} for x in links.linked(g, ref)]
    return JSONResponse(out, headers=_headers())


# The side panel every admin page with the menu carries (added by admin_web._page). Inline because the admin
# pages' CSP allows inline script only.
PANEL = """<div id=lk hidden><div class=lkbg></div><aside class=lkp role=dialog aria-label=Details>
<div class=lkbar><button type=button class='light small lkback' hidden>&larr; Back</button>
<button type=button class='light small lkx' aria-label=Close>Close</button></div><div class=lkb></div></aside></div>
<style>
#lk{position:fixed;inset:0;z-index:50}#lk[hidden]{display:none}.lkbg{position:absolute;inset:0;
background:rgba(0,0,0,.25)}
.lkp{position:absolute;top:0;right:0;bottom:0;width:min(420px,100%);background:var(--card);
border-left:1px solid var(--line);
overflow:auto;padding:14px 18px 40px;box-shadow:-8px 0 24px rgba(0,0,0,.12)}
.lkbar{display:flex;justify-content:space-between;margin-bottom:8px}.lkbar .lkx{margin-left:auto}
.lkk{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--dim)}
.lkcard h3{margin:2px 0 4px;font-size:19px;text-transform:none;letter-spacing:0;color:var(--fg);display:flex;
align-items:center;gap:2px}.lkcard h4{margin:14px 0 6px;font-size:12px;color:var(--dim)}
.lkcard dl.kv{margin-top:10px}.lkcs{display:flex;flex-wrap:wrap;gap:6px}
a.lkc{display:inline-flex;align-items:center;gap:2px;padding:4px 9px 4px 6px;border:1px solid var(--line);
border-radius:99px;
color:var(--fg);text-decoration:none;font-size:12.5px;background:var(--card);margin:1px 2px 1px 0}
a.lkc:hover{border-color:var(--acc)}
a.lkc small{color:var(--dim);margin-left:5px}a.lkc .sig{margin-right:4px}.lkact{display:flex;gap:8px;margin-top:16px}
a.lk{color:inherit;}.sev.na{background:var(--off)}a.lk{text-decoration:underline dotted;text-underline-offset:3px}
</style>
<script>(function(){var w=document.getElementById('lk');if(!w)return;
var b=w.querySelector('.lkb'),bk=w.querySelector('.lkback'),st=[];
function show(ref,back){fetch('/admin/links/card?ref='+encodeURIComponent(ref),{credentials:'same-origin'})
.then(function(r){if(!r.ok)throw r.status;return r.text()}).then(function(t){b.innerHTML=t;w.hidden=false;
if(!back)st.push(ref);bk.hidden=st.length<2}
).catch(function(){location.href='/admin/links?ref='+encodeURIComponent(ref)})}
function close(){w.hidden=true;st=[]}
document.addEventListener('click',function(e){var a=e.target.closest&&e.target.closest('[data-ref]');
if(!a||e.metaKey||e.ctrlKey||e.shiftKey||e.altKey||e.button)return;e.preventDefault();
show(a.getAttribute('data-ref'))});
bk.onclick=function(){st.pop();if(st.length)show(st[st.length-1],true)};
w.querySelector('.lkbg').onclick=close;w.querySelector('.lkx').onclick=close;
document.addEventListener('keydown',function(e){if(e.key==='Escape'&&!w.hidden)close()});window.tcOpen=show})();
</script>"""


_register()

__all__ = ["PANEL", "card_html", "pages", "ref_link"]
