"""The Network area of the hub web page: the overview (/admin/network) and Security (/admin/network/security).

Draws hub/netview.py. Also holds the pieces every Network page shares (the tab strip, the style, small charts), so
Kids online (routes/netsense.py) and Devices (routes/netdevices_web.py) look like one area. Read only: nothing here
changes a Firewalla rule.
"""

from __future__ import annotations

import html
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import netview
from ..adapters.firewalla import DAY_MAX
from ..state import Hub
from .admin_health import ago
from .deps import hub

pages = APIRouter(tags=["admin-web"], include_in_schema=False)
e = html.escape
STYLE = "<style>" + (Path(__file__).parent / "netview.css").read_text() + "</style>"

TABS = (("/admin/network", "Overview"), ("/admin/network/kids", "Kids online"),
        ("/admin/network/devices", "Devices"), ("/admin/network/security", "Security and rules"))
GROUP_COLOURS = {"security": "var(--bad)", "internet": "var(--warn)", "devices": "var(--acc)",
                 "data": "var(--off)", "kids": "#8b6fd6"}


def _shell_menu() -> bool:
    """True once the shared menu lists the Network pages itself (admin_web.add_subpage): then no tab strip."""
    from . import admin_web

    return hasattr(admin_web, "add_subpage")


def _register() -> None:
    from . import admin_web

    add = getattr(admin_web, "add_subpage", None)
    if add is None:
        return
    for path, title in TABS[1:]:
        if path != "/admin/network/devices":
            try:
                add("/admin/network", path, title)
            except Exception:  # noqa: BLE001 - the pages still work without a menu line
                pass


def subnav(here: str) -> str:
    """The tab strip across the Network pages, until the shared menu shows them."""
    if _shell_menu():
        return STYLE
    return STYLE + "<nav class='tabs nv-tabs'>" + "".join(
        f"<a href={p}{' class=on' if p == here else ''}>{e(t)}</a>" for p, t in TABS) + "</nav>"


def bars(rows: list[tuple[str, float, float | None, str]], *, total: float | None = None) -> str:
    """Horizontal bars: (label, value, part of it to draw strong or None, number text)."""
    if not rows:
        return "<div class=nv-empty>Nothing yet.</div>"
    top = total or max(r[1] for r in rows) or 1
    out = []
    for label, value, strong, text in rows:
        w = max(0.0, min(100.0, value / top * 100))
        if strong is None:
            fill = f"<i style='width:{w:.1f}%'></i>"
        else:
            s = max(0.0, min(w, strong / top * 100))
            fill = f"<i style='width:{s:.1f}%'></i><i style='width:{w - s:.1f}%'></i>"
        out.append(f"<div class=nv-bar><span class=lb title='{e(label)}'>{e(label)}</span>"
                   f"<span class=tr>{fill}</span><span class=nb>{e(text)}</span></div>")
    return "<div class=nv-bars>" + "".join(out) + "</div>"


def stacked(days: list[dict[str, Any]], keys: list[tuple[str, str, str]], *, height: int = 120,
            unit: str = "") -> str:
    """A stacked column chart, one column per day. keys: (field, label, colour)."""
    if not days:
        return "<div class=nv-empty>Nothing yet.</div>"
    n = len(days)
    width, left, bottom = 560, 30, 18
    plot_h = height - bottom - 6
    top = max((sum(float(d.get(k) or 0) for k, _, _ in keys) for d in days), default=0) or 1
    step = (width - left) / n
    bw = max(4.0, step * 0.62)
    parts = [f"<svg class=nv-chart viewBox='0 0 {width} {height}' role=img aria-label='per day'>"]
    for frac in (0.5, 1.0):
        y = 6 + plot_h * (1 - frac)
        parts.append(f"<line class=grid x1={left} x2={width} y1={y:.1f} y2={y:.1f} stroke-width=1 />"
                     f"<text x=0 y={y + 3:.1f}>{_short(top * frac)}{unit}</text>")
    for i, d in enumerate(days):
        x = left + i * step + (step - bw) / 2
        y = 6 + plot_h
        tip = [d.get("label") or d.get("day") or ""]
        for k, label, colour in keys:
            v = float(d.get(k) or 0)
            if v <= 0:
                continue
            h = plot_h * v / top
            y -= h
            parts.append(f"<rect x={x:.1f} y={y:.1f} width={bw:.1f} height={max(h, 1):.1f} rx=2 "
                         f"style='fill:{colour}'><title>{e(str(tip[0]))}: {e(label)} {_short(v)}{unit}</title></rect>")
        if n <= 16 or i % 2 == n % 2:
            parts.append(f"<text x={x + bw / 2:.1f} y={height - 4} text-anchor=middle>"
                         f"{e(str(d.get('label') or '')[:6])}</text>")
    parts.append("</svg>")
    legend = "<div class=nv-legend>" + "".join(
        f"<span><i style='background:{c}'></i>{e(lbl)}</span>" for _, lbl, c in keys) + "</div>"
    return "".join(parts) + legend


def _short(v: float) -> str:
    if v >= 100:
        return f"{v:.0f}"
    if v >= 10:
        return f"{v:.0f}"
    return f"{v:.1f}".rstrip("0").rstrip(".") or "0"


def when(h: Hub, ts: float | None) -> str:
    """A time in the house's zone: 'Today 7:42 PM', 'Mon 9:05 AM' or 'Dec 3'."""
    if not ts:
        return ""
    tz = getattr(getattr(h, "policy", None), "tz", None)
    d = datetime.fromtimestamp(ts, tz)
    now = datetime.now(tz)
    clock = d.strftime("%-I:%M %p")
    if d.date() == now.date():
        return f"Today {clock}"
    if (now.date() - d.date()).days < 7:
        return f"{d.strftime('%a')} {clock}"
    return d.strftime("%b %-d")


def chip(level: str, text: str) -> str:
    return f"<span class='chip {level}'>{e(text)}</span>"


def _session(request: Request, h: Hub) -> dict[str, Any] | None:
    from .admin_web import _home_only, _session as sess

    _home_only(request, h)
    return sess(request, h)


def _wrap(h: Hub, here: str, title: str, body: str) -> Response:
    from .admin_web import _headers, _nav, _page

    return HTMLResponse(_page(title, _nav(here, h) + body), headers=_headers())


# -- the overview ------------------------------------------------------------------------------------------------

def _needs_html(items: list[dict[str, Any]]) -> str:
    if not items:
        return ("<div class=nv-card style='margin-bottom:14px'><div class='list'><div class=item>"
                f"{chip('ok', 'All clear')}<div class=grow>Nothing on the network needs you.</div></div></div></div>")
    rows = "".join(
        f"<a class=item href='{e(n['href'])}' style='color:inherit;text-decoration:none'>"
        f"<span class='sev {'bad' if n['level'] == 'bad' else ''}' "
        f"style='{'background:var(--acc)' if n['level'] == 'note' else ''}'></span>"
        f"<div class=grow><div>{e(n['text'])}</div></div><span class=dim>Open ›</span></a>" for n in items)
    return f"<div class=nv-card style='margin-bottom:14px'><h2>Needs you</h2><div class=list>{rows}</div></div>"


def _kids_html(kids: list[dict[str, Any]]) -> str:
    if not kids:
        return "<div class=nv-empty>No children on the hub's People page yet.</div>"
    out = []
    for k in kids:
        if k["paused"] is True:
            state = chip("warn", "Internet paused")
        elif k["paused"] is False:
            state = chip("ok", "Internet on")
        elif k["managed"]:
            state = chip("off", "Pause state unknown")
        else:
            state = chip("off", "No pause rule")
        devs = "".join(f"<span class='nv-dev{' on' if d['online'] else ''}' title='{e(d.get('type') or '')}'>"
                       f"<i></i>{e(d['name'])}</span>" for d in k["devices"]) or \
            "<span class=dim>No devices assigned yet.</span>"
        out.append(f"<div class=nv-kid><div class=top><b>{e(k['name'])}</b>{state}"
                   f"<span class=dim>{k['online']} of {len(k['devices'])} online</span>"
                   f"<span class=acts><a class='btn light small' "
                   f"href='/admin/network/kids?{urlencode({'view': k['id']})}'>"
                   f"What they did</a><a class='btn light small' href='/admin/network/devices?f={e(k['id'])}'>"
                   f"Devices</a></span></div><div class=nv-devs>{devs}</div></div>")
    return "".join(out) + ("<div class=dim style='margin-top:8px'>Pause or allow a child's internet from the house app "
                           "(Family); this page only shows it.</div>")


def overview_body(h: Hub, snap: dict[str, Any]) -> str:
    net, d, rules = snap["internet"], snap["devices"], snap.get("rules")
    month = sum(n for _, n in snap["alarm_kinds"])
    sec_day = sum(1 for a in snap["alarms"] if a["group"] == "security" and a["at"] > snap["at"] - netview.DAY)
    online = net["online"]
    inet = ("Online" if online else "Offline") if online is not None else "Unknown"
    inet_sub = " · ".join(x for x in (net.get("box"), (net.get("model") or "").replace("goldpro", "Gold Pro")
                                      .replace("gse", "Gold SE"), net.get("version") and f"v{net['version']}") if x)
    if net.get("last_change"):
        inet_sub += f" · line changed {ago(net['last_change'])}"
    read = d.get("read_at") is not None          # False: the hub hasn't had the device list since it started
    kid_devs = sum(len(k["devices"]) for k in snap["kids"])
    kid_on = sum(k["online"] for k in snap["kids"])
    stats = [
        ("/admin/network/security", "Internet", inet, inet_sub or "The 140Thomas Firewalla",
         "color:var(--bad)" if online is False else ""),
        ("/admin/network/devices?f=online", "Devices online", f"{d['online']} of {d['total']}" if read else "–",
         f"{d['put_away']} put away · {d['old']} not seen for a month" if read else "Not read yet", ""),
        ("/admin/network/devices?f=new", "New this week", str(len(d["new"])) if read else "–",
         "Not read yet" if not read else (
          f"{d['unowned_personal']} phones, tablets or computers have no owner" if d["unowned_personal"] != 1
          else "1 phone, tablet or computer has no owner"), ""),
        ("/admin/network/kids", "Kids' devices", f"{kid_on} of {kid_devs} online" if read else "–",
         ", ".join(k["name"].split()[0] for k in snap["kids"]) or "No children yet", ""),
        ("/admin/network/security", "Security alarms", str(sec_day) + " today" if snap["alarms_read"] else "–",
         # The Firewalla sends only its newest alarms; when they stop short of 30 days, say how far back they go.
         "Couldn't read the alarms" if not snap["alarms_read"] else (
          f"{month} since {when(h, snap['alarms_since'])}" if snap.get("alarms_since")
          else f"{month} in the last 30 days"),
         "color:var(--bad)" if sec_day else ""),
        ("/admin/network/security#rules", "Rules", str(rules["active"]) if rules else "–",
         f"{rules['paused']} paused · {rules['kids']} for the kids" if rules else "Couldn't read the rules", ""),
    ]
    tiles = "".join(f"<a class=nv-stat href='{href}'><small>{e(k)}</small><b style='{style}'>{e(v)}</b>"
                    f"<span>{e(s)}</span></a>" for href, k, v, s, style in stats)
    keys = [(g, netview.GROUPS[g], GROUP_COLOURS[g]) for g in ("security", "internet", "devices", "data", "kids")
            if any(day[g] for day in snap["days"])] or [("security", "Security", GROUP_COLOURS["security"])]
    kinds = bars([(k, n, on, f"{on}/{n}") for k, n, on in d["kinds"][:12]])
    nets = bars([(k, n, on, f"{on}/{n}") for k, n, on in d["networks"][:8]])
    whose = " ".join(f"<span class=nv-dev>{e(name)} <b>{n}</b></span>" for name, n, _ in d["people"]) or \
        "<span class=dim>No owners yet.</span>"
    rules_html = "<div class=nv-empty>The Firewalla didn't send its rules.</div>"
    if rules:
        rules_html = bars([(netview.ACTION_WORDS.get(a, a.title()), n, None, str(n)) for a, n in rules["by_action"]])
    line = "".join(f"<div class=item><div class=grow><div>{e(a['detail'] or a['words'])}</div>"
                   f"<div class=s>{e(when(h, a['at']))}</div></div></div>" for a in net["changes"][:5]) or \
        ("<div class=item><div class='grow dim'>"
         + ("No changes to the internet line in the Firewalla's alarms." if snap["alarms_read"]
            else "The Firewalla didn't send its alarms.") + "</div></div>")
    return f"""{_head("Network", "The house's internet, every device on it, the kids' internet and what the Firewalla "
                      "caught, in one place.", snap)}
{subnav("/admin/network")}
{_needs_html(snap["needs"])}
<div class=nv-stats>{tiles}</div>
<div class=nv-grid>
<div class=nv-card><h2>Kids' internet <a href=/admin/network/kids>Kids online ›</a></h2>{_kids_html(snap["kids"])}</div>
<div class=nv-card><h2>Firewalla alarms, last 14 days <a href=/admin/network/security>All alarms ›</a></h2>
{stacked(snap["days"], keys)}
<div class=dim style='margin-top:6px'>{e(_since(h, snap))}Video, gaming and adult-site alarms count only for a
child's device.</div></div>
</div>
<div class=nv-grid>
<div class=nv-card><h2>Devices by kind <a href=/admin/network/devices>All devices ›</a></h2>{kinds}
<div class=nv-legend><span><i style='background:var(--acc)'></i>online</span>
<span><i style='background:color-mix(in srgb,var(--acc) 35%,transparent)'></i>offline</span></div></div>
<div class=nv-card><h2>Networks</h2>{nets}<h2 style='margin-top:14px'>Whose devices</h2>
<div class=nv-devs>{whose}</div></div>
</div>
<div class=nv-grid>
<div class=nv-card id=rules><h2>Rules on the Firewalla <a href=/admin/network/security#rules>Details ›</a></h2>
{rules_html}</div>
<div class=nv-card><h2>Internet line</h2><div class=list>{line}</div></div>
</div>"""


def _kinds_title(h: Hub, snap: dict[str, Any]) -> str:
    if snap.get("alarms_since"):
        return f"Alarms by kind, since {when(h, snap['alarms_since'])}"
    return "Alarms by kind, last 30 days"


def _since(h: Hub, snap: dict[str, Any]) -> str:
    if not snap.get("alarms_since"):
        return ""
    return (f"Covers the Firewalla's newest {netview.ALARM_LIMIT} alarms, back to {when(h, snap['alarms_since'])}. ")


def _head(title: str, lede: str, snap: dict[str, Any] | None, *, fresh_href: str = "?fresh=1") -> str:
    took = ""
    if snap:
        took = f"Read {ago(snap['at'])}"
        if snap.get("internet", {}).get("answered_ms") is not None:
            took += f" · the Firewalla answered in {snap['internet']['answered_ms'] / 1000:.1f} s"
        if snap.get("used") is not None:
            took += f" · {snap['used']:,} of {DAY_MAX:,} Firewalla requests used in a day"
    return (f"<div class=nv-head><div><h1>{e(title)}</h1><div class=lede style='margin-bottom:0'>{e(lede)}</div></div>"
            f"<div style='display:flex;gap:10px;align-items:center'><span class=when>{e(took)}</span>"
            f"<a class='btn light small' href='{fresh_href}'>Read again</a></div></div>")


def _error(title: str, here: str, msg: str) -> str:
    return (f"<h1>{e(title)}</h1>{subnav(here)}<div class=nv-card><div class=list><div class=item>"
            f"{chip('bad', 'Not shown')}<div class=grow>{e(msg)}</div>"
            f"<a class='btn light small' href='{here}'>Try again</a></div></div></div>")


async def _show(request: Request, h: Hub, here: str, title: str,
                render: Callable[[Hub, dict[str, Any]], str]) -> Response:
    """The page from the last snapshot at once; with none yet, a placeholder that fills itself from here + /part
    while the Firewalla is read behind it. Never waits on the Firewalla itself."""
    claims = _session(request, h)
    if not claims:
        from .admin_web import _headers, _login_page

        return HTMLResponse(_login_page(), headers=_headers())
    if not h.firewalla.enabled:
        return _wrap(h, here, title, _error(title, here, "The Firewalla isn't connected to the hub yet. Add its MSP "
                                                       "address and token on Connections."))
    if request.query_params.get("fresh"):
        netview.refresh(h, drop=True)
        return RedirectResponse(here, status_code=303)
    snap = netview.peek(h)
    if snap is None:
        netview.refresh(h)
        from .admin_ui import loading

        body = (f"{STYLE}<h1>{e(title)}</h1><p class=lede>Reading the Firewalla…</p>"
                + loading(here + "/part", lines=6, label=f"Loading {title}"))
        return _wrap(h, here, title, body)
    try:
        body = render(h, snap)
    except Exception as exc:  # noqa: BLE001 - the page says what went wrong instead of a 500
        body = _error(title, here, f"The hub couldn't build this page ({type(exc).__name__}).")
    return _wrap(h, here, title, body)


async def _part(request: Request, h: Hub, here: str, title: str,
                render: Callable[[Hub, dict[str, Any]], str]) -> Response:
    """The page's body once the read behind it is done: what the placeholder fills itself with."""
    from .admin_web import _headers

    if not _session(request, h):
        return HTMLResponse("Signed out. Reload the page.", status_code=401, headers=_headers())
    try:
        body = render(h, await netview.snapshot(h))
    except Exception as exc:  # noqa: BLE001
        body = _error(title, here, f"The hub couldn't build this page ({type(exc).__name__}).")
    return HTMLResponse(body, headers=_headers())


@pages.get("/admin/network")
async def overview(request: Request, h: Hub = Depends(hub)) -> Response:
    q = request.query_params
    if q.get("view") or q.get("period"):  # old Kids online links
        return RedirectResponse("/admin/network/kids?" + str(request.url.query), status_code=307)
    return await _show(request, h, "/admin/network", "Network", overview_body)


@pages.get("/admin/network/part")
async def overview_part(request: Request, h: Hub = Depends(hub)) -> Response:
    return await _part(request, h, "/admin/network", "Network", overview_body)


# -- security and rules ------------------------------------------------------------------------------------------

def _search_text(a: dict[str, Any]) -> str:
    return " ".join(str(a.get(k) or "") for k in ("words", "device", "detail")).lower()


def _kid_tag(a: dict[str, Any]) -> str:
    return f"<span class='nv-tag kid'>{e(a['owner'] or 'child')}</span>" if a["child"] else ""


def security_body(h: Hub, snap: dict[str, Any]) -> str:
    alarms = snap["alarms"]
    groups: dict[str, int] = {}
    for a in alarms:
        groups[a["group"]] = groups.get(a["group"], 0) + 1
    chips = f"<button type=button class=on data-g=''>All<span class=c>{len(alarms)}</span></button>" + "".join(
        f"<button type=button data-g='{g}'>{e(netview.GROUPS[g])}<span class=c>{n}</span></button>"
        for g, n in sorted(groups.items(), key=lambda x: -x[1]))
    rows = "".join(
        f"<tr data-g='{a['group']}' data-q='{e(_search_text(a))}'>"
        f"<td style='white-space:nowrap'>{e(when(h, a['at']))}</td>"
        f"<td><span class=nv-dot style='background:{GROUP_COLOURS[a['group']]}'></span>{e(a['words'])}</td>"
        f"<td>{e(a['device'] or '–')}{_kid_tag(a)}</td>"
        f"<td class='s wide'>{e(a['detail'] or '')}</td></tr>" for a in alarms[:300])
    table = (f"<div class=scroll style='max-height:560px;overflow:auto'><table class=nv-t><thead><tr><th>When</th>"
             f"<th>What</th><th>Device</th><th class=wide>Detail</th></tr></thead><tbody id=al>{rows}</tbody></table>"
             f"</div>") if rows else (
        "<div class=nv-empty>No alarms from the Firewalla.</div>" if snap["alarms_read"]
        else "<div class=nv-empty>The Firewalla didn't send its alarms.</div>")
    kinds = bars([(k, n, None, str(n)) for k, n in snap["alarm_kinds"]])
    ports = "".join(f"<div class=item><div class=grow><div><b>{e(p['device'])}</b></div><div class=s>"
                    f"{e(p['detail'] or '')} · {e(when(h, p['at']))}</div></div></div>" for p in snap["ports"]) or \
        (
        "<div class=item><div class='grow dim'>No open ports reported.</div></div>" if snap["alarms_read"]
        else "<div class=item><div class='grow dim'>The Firewalla didn't send its alarms.</div></div>")
    rules = snap.get("rules")
    if rules:
        rules_html = (f"<div class=nv-stats style='grid-template-columns:repeat(3,1fr)'>"
                      f"<div class=nv-stat><small>Active</small><b>{rules['active']}</b></div>"
                      f"<div class=nv-stat><small>Paused</small><b>{rules['paused']}</b></div>"
                      f"<div class=nv-stat><small>Kids' pause rules</small><b>{rules['kids']}</b></div></div>"
                      f"<h2>What the active rules do</h2>"
                      + bars([(netview.ACTION_WORDS.get(a, a.title()), n, None, str(n)) for a, n in rules["by_action"]])
                      + "<h2 style='margin-top:14px'>What they cover</h2>"
                      + bars([(netview.TARGET_WORDS.get(t, t), n, None, str(n)) for t, n in rules["by_target"]])
                      + "<div class=dim style='margin-top:10px'>Rules are changed in the Firewalla app. The hub only "
                      "pauses and allows the kids' own pause rules, from the house app.</div>")
    else:
        rules_html = "<div class=nv-empty>The Firewalla didn't send its rules.</div>"
    script = """<script>(function(){var g='',q='';
function run(){document.querySelectorAll('#al tr').forEach(function(r){
r.style.display=(!g||r.dataset.g===g)&&(!q||r.dataset.q.indexOf(q)>=0)?'':'none'})}
document.querySelectorAll('#chips button').forEach(function(b){b.onclick=function(){g=b.dataset.g;
document.querySelectorAll('#chips button').forEach(function(x){x.classList.toggle('on',x===b)});run()}});
var s=document.getElementById('aq');if(s)s.oninput=function(){q=s.value.toLowerCase().trim();run()}})()</script>"""
    lede = "What the Firewalla caught in the last 30 days, ports open to the internet, and what its rules do."
    return f"""{_head("Security and rules", lede, snap, fresh_href="?fresh=1")}
{subnav("/admin/network/security")}
<div class=nv-grid>
<div class=nv-card><h2>{e(_kinds_title(h, snap))}</h2>{kinds}
<div class=dim style='margin-top:8px'>{e(_since(h, snap))}</div></div>
<div class=nv-card id=ports><h2>Open to the internet</h2><div class=list>{ports}</div></div>
</div>
<div class=nv-card style='margin-bottom:14px'><h2>Every alarm</h2>
<div class=nv-filter><input type=search id=aq placeholder='Search alarms, devices'>
<div class=nv-chips id=chips>{chips}</div></div>
{table}
<div class=dim style='margin-top:8px'>Kids only for what someone does online: video, gaming and adult-site alarms show
only for a child's device, and a grown-up's device is never named here. Far addresses are left out.</div></div>
<div class=nv-card id=rules><h2>Rules</h2>{rules_html}</div>
{script}"""


@pages.get("/admin/network/security")
async def security(request: Request, h: Hub = Depends(hub)) -> Response:
    return await _show(request, h, "/admin/network/security", "Security and rules", security_body)


@pages.get("/admin/network/security/part")
async def security_part(request: Request, h: Hub = Depends(hub)) -> Response:
    return await _part(request, h, "/admin/network/security", "Security and rules", security_body)


_register()

__all__ = ["pages", "subnav", "bars", "stacked", "when", "chip", "STYLE"]
