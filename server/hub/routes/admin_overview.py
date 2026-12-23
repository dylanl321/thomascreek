"""The admin Overview page: draws hub/overview.py's body. Every graphic is a link to the page that explains it.

Plain HTML and inline SVG (the admin pages allow inline styles and scripts only), no outside fonts or libraries.
"""

from __future__ import annotations

import html
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .. import overview
from ..state import Hub

CSS = (Path(__file__).with_name("admin_overview.css")).read_text()
e = html.escape

STATE_WORDS = {"ok": "All good", "warn": "Check soon", "bad": "Needs you"}
TV_WORDS = {"ok": "working", "warn": "need a look", "bad": "broken", "off": "off"}
STEP_CLASS = {"ok": "ok", "off": "off", "unknown": "off", "slow": "warn", "stuck": "bad"}


def span(s: float) -> str:
    s = int(s)
    if s < 3600:
        return f"{max(1, s // 60)} min"
    if s < 86400:
        return f"{s // 3600} h {s % 3600 // 60} min"
    return f"{s // 86400} d {s % 86400 // 3600} h"


def _chip(level: str, text: str) -> str:
    return f"<span class='chip {e(level)}'>{e(text)}</span>"


# -- the status band --------------------------------------------------------------------------------------------------
def _glyph(level: str) -> str:
    """A shape as well as a colour: a tick in a ring, a diamond, a square."""
    if level == "ok":
        inner = ("<path d='M15 24.5l6 6 12-13' fill=none stroke=currentColor stroke-width=3.2 stroke-linecap=round "
                 "stroke-linejoin=round/>")
    elif level == "warn":
        inner = ("<path d='M24 13v13' stroke=currentColor stroke-width=3.4 stroke-linecap=round/>"
                 "<circle cx=24 cy=33 r=2.2 fill=currentColor />")
    else:
        inner = "<path d='M17 17l14 14M31 17L17 31' stroke=currentColor stroke-width=3.4 stroke-linecap=round/>"
    return (f"<svg class='glyph {level}' viewBox='0 0 48 48' aria-hidden=true><circle cx=24 cy=24 r=21 fill=none "
            f"stroke=currentColor stroke-width=3 opacity=.25 /><circle cx=24 cy=24 r=21 fill=none stroke=currentColor "
            f"stroke-width=3 /> {inner}</svg>")


def _stat(href: str, n: int, label: str, level: str) -> str:
    cls = level if n else "zero"
    return f"<a class='stat {cls}' href='{href}'><b>{n}</b><span>{e(label)}</span></a>"


def _band(b: dict[str, Any], csrf: str) -> str:
    c = b["counts"]
    stats = "".join([
        _stat("#needs", c["needs"], "Needs you", "bad" if c["bad"] else "warn"),
        _stat("#fixing", c["fixing"], "Fixing now", "acc"),
        _stat("#upkeep", c["upkeep"], "House upkeep", "warn"),
        _stat("#fixes", c["fixed"], "Fixed by itself this week", "ok"),
    ])
    return f"""<section class='band {b['level']}'>
<div class=verdict>{_glyph(b['level'])}<div><div class=word>{e(STATE_WORDS[b['level']])}</div>
<h2 class=sentence>{e(b['sentence'])}</h2>
<div class=dim>Same list as the Home card on the iPhone. Checked at {e(b['checked'])}.</div></div>
<form method=post action=/admin/services/check class=recheck><input type=hidden name=csrf value={csrf}>
<button class=light>Check every service now</button></form></div>
<div class=stats>{stats}</div></section>"""


# -- needs you, fixing now, upkeep ------------------------------------------------------------------------------------
def _needs(b: dict[str, Any]) -> str:
    from ..needsyou import NO_WHY

    if not b["needs"]:
        return ("<section id=needs class=sec><h2>Needs you</h2><div class='card empty'>Nothing needs you. "
                "Anything that breaks shows here first, and on the iPhone's Home card.</div></section>")
    rows = []
    for i in b["needs"]:
        why_btn = ""
        if i["kind"] not in NO_WHY and not str(i.get("link") or "").startswith("/admin/why"):
            why_btn = f"<a class='btn light small' href='/admin/why?key={quote(i['key'])}'>Why?</a>"
        tried = f"<div class=tried>The hub tried first: {e(i['tried'])}</div>" if i.get("tried") else ""
        rows.append(f"<div class=item><span class='sev {e(i['level'])}'></span><div class=grow>"
                    f"<div class=t>{e(i['title'])}</div><div class=s>{e(i.get('why') or '')}</div>{tried}</div>"
                    f"{why_btn}<a class='btn small' href='{e(i['link'])}'>{e(i['action'])}</a></div>")
    return f"<section id=needs class=sec><h2>Needs you</h2><div class='card list'>{''.join(rows)}</div></section>"


def _fixing(b: dict[str, Any]) -> str:
    if not b["fixing"]:
        return ""
    rows = "".join(
        f"<div class=item><span class='spin' aria-hidden=true></span><div class=grow><div class=t>{e(f['title'])}"
        f"</div><div class=s>{e(f['label'])} · since {e(f['when'])}. It stays off Needs you until the hub knows "
        f"whether that worked.</div></div></div>" for f in b["fixing"])
    return f"<section id=fixing class=sec><h2>Fixing now</h2><div class='card list'>{rows}</div></section>"


def _upkeep(b: dict[str, Any]) -> str:
    jobs = b["upkeep"]
    head = (f"<div class=sechead><h2>House upkeep</h2><span class=dim>{e(b['upkeep_summary'])} "
            f"The iPhone has the whole list in Systems, House upkeep.</span></div>")
    if not jobs:
        return f"<section id=upkeep class=sec>{head}<div class='card empty'>No chores waiting.</div></section>"
    rows = "".join(
        f"<div class=item><span class='sev {e(j['level'])}'></span><div class=grow><div class=t>{e(j['title'])}</div>"
        f"<div class=s>{e(j.get('why') or '')}</div></div>"
        + (f"<a class='btn light small' href='{e(str(j['link']))}'>Open</a>"
           if str(j.get("link") or "").startswith("/admin") else "")
        + "</div>" for j in jobs)
    return f"<section id=upkeep class=sec>{head}<div class='card list'>{rows}</div></section>"


def _loose(b: dict[str, Any]) -> str:
    """Joins between pages that look wrong (a TV on but off the network, a phone with no owner): hub/links.py."""
    lo = b.get("loose")
    if not lo or not lo["n"]:
        return ""
    rows = "".join(
        f"<div class=item><span class='sev {e(r['level'])}'></span><div class=grow><div class=t>{e(r['text'])}</div>"
        f"<div class=s>{e(r['next'])}</div></div>"
        + (f"<a class='btn light small' href='{e(r['page'])}'>Open</a>"
           if r.get("page", "").startswith("/admin") else "")
        + "</div>" for r in lo["top"])
    more = lo["n"] - len(lo["top"])  # the same count as How it connects
    return (f"<section id=loose class=sec><div class=sechead><h2>Loose ends</h2><span class=dim>Things that don't line "
            f"up between pages.</span></div><div class='card list'>{rows}<div class=item><div class=grow></div>"
            f"<a class='btn light small' href='/admin/links'>{'See all ' + str(lo['n']) if more > 0 else 'Open'}"
            f"</a></div></div></section>")


# -- the area cards ---------------------------------------------------------------------------------------------------
def _card(href: str, title: str, graphic: str, line: str, chips: list[str]) -> str:
    return (f"<a class=acard href={href}><div class=ahead><b>{e(title)}</b><span class=go aria-hidden=true>&rsaquo;"
            f"</span></div><div class=viz>{graphic}</div><div class=aline>{line}</div>"
            f"<div class=chips>{''.join(chips)}</div></a>")


def _tv_card(t: dict[str, Any] | None) -> str:
    if t is None:
        return _card("/admin/devices", "TVs", "", "Couldn't read the TVs just now.", [])
    dots = "".join(f"<i class='dot {e(d['state'])}' title='{e(d['name'])}: {e(d['label'])}'></i>" for d in t["dots"])
    n = t["counts"]
    total = len(t["dots"])
    line = f"{total} TV{'s' if total != 1 else ''} · {total - n['off']} on now"
    if t["playing"]:
        p = t["playing"][0]
        line += f" · <span class=now>{e(p['name'])}: {e(str(p['what']))}</span>"
    chips = [_chip(k, f"{n[k]} {w}") for k, w in TV_WORDS.items() if n[k]]
    return _card("/admin/devices", "TVs", f"<div class=dots>{dots or '<span class=dim>No TVs yet</span>'}</div>",
                 line, chips)


def _service_card(s: dict[str, Any] | None) -> str:
    """The Connections page's own cards and states: one segment each."""
    if s is None:
        return _card("/admin/connections", "Connections", "", "Couldn't read the connections just now.", [])
    segs = "".join(f"<i class='{e(x['level'])}' title='{e(x['name'])}: {e(x['pill'] or x['level'])}'></i>"
                   for x in s["bars"])
    line = f"{s['ok']} of {s['total']} connections working"
    if s["bad"]:
        line += (" · <b class=badtxt>" + e(", ".join(s["bad"][:3])) + (" …" if len(s["bad"]) > 3 else "")
                 + " not working</b>")
    chips = []
    if s["needs_you"]:
        n = s["needs_you"]
        chips.append(_chip("bad" if s["bad"] else "warn", f"{n} need{'s' if n == 1 else ''} you"))
    else:
        chips.append(_chip("ok", "All working"))
    return _card("/admin/connections", "Connections", f"<div class=segs>{segs}</div>", line, chips)


# Whole words that fit under a step on the small card, instead of names cut at nine letters ("Downloadi").
SHORT_STEP = {"ask": "Asked", "find": "Finding", "fetch": "Download", "bring": "Home", "file": "Filing",
              "library": "Plex", "watch": "Ready"}


def _short(s: dict[str, Any]) -> str:
    return SHORT_STEP.get(str(s.get("id")), str(s.get("name") or "")[:9])


def _pipe_card(p: dict[str, Any] | None) -> str:
    if p is None:
        return _card("/admin/media", "Media pipeline", "", "The pipeline map hasn't been read yet.", [])
    steps = p["steps"]
    w = max(1, len(steps))
    nodes = []
    for i, s in enumerate(steps):
        x = 12 + i * (276 / max(1, w - 1)) if w > 1 else 150
        cls = STEP_CLASS.get(s["status"], "off")
        nodes.append(f"<g class='{cls}'><title>{e(s['name'] or '')}: {e(s['headline'])}</title>"
                     f"<circle cx='{x:.1f}' cy=14 r=7 /><text x='{x:.1f}' y=38>{e(_short(s))}</text></g>")
    svg = (f"<svg class=pipe viewBox='0 0 300 44' preserveAspectRatio='xMidYMid meet' role=img "
           f"aria-label='Media pipeline steps'><line x1=12 y1=14 x2=288 y2=14 />{''.join(nodes)}</svg>")
    c = p["counts"]
    chips = []
    if c.get("stuck"):
        chips.append(_chip("bad", f"{c['stuck']} stuck"))
    if c.get("slow"):
        chips.append(_chip("warn", f"{c['slow']} slow"))
    if c.get("moving"):
        chips.append(_chip("ok", f"{c['moving']} on the way"))
    if c.get("done_24h"):
        chips.append(_chip("ok", f"{c['done_24h']} arrived today"))
    return _card("/admin/media", "Media pipeline", svg, e(p["headline"]), chips)


def _people_card(p: dict[str, Any] | None) -> str:
    if p is None:
        return _card("/admin/people", "People", "", "Couldn't read people just now.", [])
    big = (f"<div class=bignums><span><b>{p['people']}</b> people</span><span><b>{p['devices']}</b> phones and "
           f"iPads</span></div>")
    chips = [_chip("warn", f"{p['waiting']} waiting to be let in")] if p["waiting"] else [_chip("ok", "Nobody waiting")]
    return _card("/admin/people", "People", big, "Roles, devices and who may see what.", chips)


def _ai_card(a: dict[str, Any] | None) -> str:
    if a is None:
        return _card("/admin/ai", "AI", "", "Couldn't read AI spend just now.", [])
    cap = a.get("cap")
    pct = min(100.0, 100.0 * a["spent"] / cap) if cap else 0.0
    level = "bad" if pct >= 95 else "warn" if pct >= 75 else "ok"
    meter = (f"<div class='meter {level}' title='{pct:.0f}% of the monthly limit'><i style='width:{pct:.1f}%'></i>"
             f"</div>" if cap else "<div class=dim>No monthly limit set</div>")
    words = {"on": "On", "off": "Off", "paused": "Paused", "needs_key": "Needs the Claude key",
             "capped": "Monthly limit reached"}
    st = a["status"]
    chip = _chip("ok" if st == "on" else "bad" if st in ("capped", "needs_key") else "warn", words.get(st, st))
    line = f"${a['spent']:.2f} this month" + (f" of ${cap:.0f}" if cap else "")
    return _card("/admin/ai", "AI", meter, line, [chip])


def _updates_card(u: dict[str, Any] | None) -> str:
    if u is None:
        return _card("/admin/updates", "App updates", "", "Couldn't read the builds just now.", [])
    big = (f"<div class=bignums><span><b>{e(str(u['iphone'] or '?'))}</b> iPhone build</span>"
           f"<span><b>{e(str(u['tv'] or '?'))}</b> TV app</span></div>")
    return _card("/admin/updates", "App updates", big, "What the apps update to.", [])


def _areas(b: dict[str, Any]) -> str:
    a = b["areas"]
    cards = [_tv_card(a["tvs"]), _service_card(a["services"]), _pipe_card(a["pipeline"]), _people_card(a["people"]),
             _ai_card(a["ai"]), _updates_card(a["updates"])]
    return f"<section class=sec><h2>The house at a glance</h2><div class=agrid>{''.join(cards)}</div></section>"


# -- fixed by itself --------------------------------------------------------------------------------------------------
def _chart(days: list[dict[str, Any]]) -> str:
    top = max([d["fixed"] + d["tried"] for d in days] + [d["restarts"] for d in days] + [1])
    h, bw, gap, pad = 84.0, 30.0, 14.0, 16.0  # pad: room above the tallest bar for its number
    width = len(days) * (bw + gap)
    bars = []
    for i, d in enumerate(days):
        x = i * (bw + gap) + gap / 2
        hf = (h - pad) * d["fixed"] / top
        ht = (h - pad) * d["tried"] / top
        tip = (f"{d['day']}: {d['fixed']} fixed, {d['tried']} tried without luck"
               + (f", {d['restarts']} automatic restart{'s' if d['restarts'] != 1 else ''}" if d["restarts"] else ""))
        g = [f"<title>{e(tip)}</title>", f"<rect class=track x={x} y=4 width={bw} height={h} rx=5 />"]
        if hf:
            g.append(f"<rect class=okb x={x} y={4 + h - hf:.1f} width={bw} height={hf:.1f} rx=5 />")
        if ht:
            g.append(f"<rect class=warnb x={x} y={4 + h - hf - ht:.1f} width={bw} height={ht:.1f} rx=5 />")
        if d["restarts"]:
            g.append(f"<circle class=rs cx={x + bw / 2} cy={4 + h + 13} r=4 /><text class=rn x={x + bw / 2 + 7} "
                     f"y={4 + h + 17}>{d['restarts']}</text>")
        n = d["fixed"] + d["tried"]
        if n:
            g.append(f"<text class=val x={x + bw / 2} y={4 + h - hf - ht - 4:.1f}>{n}</text>")
        g.append(f"<text class=lab x={x + bw / 2} y={4 + h + 32}>{e(d['day'])}</text>")
        bars.append(f"<g>{''.join(g)}</g>")
    return (f"<svg class=chart viewBox='0 0 {width:.0f} {h + 42:.0f}' role=img aria-label='Fixes by day, last "
            f"{len(days)} days'>{''.join(bars)}</svg>")


def _fixes(b: dict[str, Any]) -> str:
    f = b["fixes"]
    legend = ("<div class=legend><span><i class=okb></i>Fixed</span><span><i class=warnb></i>Tried, didn't help"
              "</span><span><i class=rs></i>Automatic restarts</span></div>")
    restarts = b["restarts"]
    if restarts:
        rl = "".join(
            f"<div class=ritem><span class=rwhen>{e(r['when'])}</span>"
            f"<span class='rmark {'ok' if r['ok'] else 'warn'}'></span>"
            f"<div class=grow><div class=t>{e(r['what'])}</div>"
            f"<div class=s>{e(r['words'])}</div></div></div>"
            for r in restarts)
    else:
        rl = "<div class=dim style='padding:10px 0'>No automatic restarts this week.</div>"
    recent = "".join(
        f"<div class=ritem><span class=rwhen>{e(r['when'])}</span><span class='rmark {'ok' if r['ok'] else 'warn'}'>"
        f"</span><div class=grow><div class=t>{e(r['title'] or r['label'])}</div><div class=s>{e(r['words'])}"
        f"{' · by an admin' if r['by'] != 'hub' else ''}</div></div></div>"
        for r in f["recent"] if not r["restart"])
    sub = (f"{f['fixed']} fixed by the hub alone, {f['tried']} tried without luck"
           + (f", {f['by_admin']} by an admin" if f["by_admin"] else "") + ", last 7 days.")
    others = (f"<div class='card pad' style='margin-top:12px'><h3>Other fixes</h3><div class=rlist>{recent}</div></div>"
              if recent else "")
    return f"""<section id=fixes class=sec><div class=sechead><h2>Fixed by itself</h2>
<span class=dim>{e(sub)}</span></div>
<div class=grid2x><div class='card pad'>{_chart(f['days'])}{legend}</div>
<div class='card pad'><h3>Automatic restarts</h3><div class=rlist>{rl}</div></div></div>
{others}
</section>"""


def _times(r: dict[str, Any]) -> str:
    n = r.get("n")
    return f" ×{n}" if n else ""


# -- what changed -----------------------------------------------------------------------------------------------------
def _changes(b: dict[str, Any]) -> str:
    rows = b["changes"]
    if not rows:
        body = "<div class='card empty'>No setup changes in the last two days.</div>"
    else:
        body = "<div class='card pad'><div class=rlist>" + "".join(
            f"<div class=ritem><span class=rwhen>{e(r['when'])}</span><span class='tag {e(r['area'])}'>"
            f"{e(r['area'])}</span><div class=grow><div class=t>{e(r['words'])}"
            f"{_times(r)}{': ' + e(r['what']) if r['what'] else ''}</div>"
            f"<div class=s>{('by ' + e(r['who'])) if r['who'] else ''}{'' if r['ok'] else ' · did not go through'}"
            f"</div></div></div>" for r in rows) + "</div></div>"
    return (f"<section id=changes class=sec><div class=sechead><h2>What changed</h2><span class=dim>Keys, devices, "
            f"people, TVs, settings and hub updates, last two days.</span></div>{body}</section>")


# -- the page ---------------------------------------------------------------------------------------------------------
def _foot(b: dict[str, Any], built_ms: float) -> str:
    s = b["speed"]
    parts = [f"Hub up {span(b['uptime_s'])}"]
    if s and s.get("calls"):
        parts.append(f"{s['calls']:,} answers in the last hour, typical {s['p50_ms']} ms")
        if s["slowest"]:
            parts.append(f"slowest {e(s['slowest']['route'])} at {s['slowest']['p95_ms']} ms")
        parts.append(f"<b class={'badtxt' if s['over_1s'] else 'oktxt'}>{s['over_1s']} over 1 s</b>")
    parts.append(f"this page took {built_ms:.0f} ms")
    return f"<a class=foot href='/admin/security'>{' · '.join(parts)}</a>"


REFRESH = """<script>
(function(){let t=null;function go(){if(document.hidden)return;fetch(location.pathname,{credentials:'same-origin'})
.then(r=>r.ok&&r.headers.get('content-type','').includes('html')?r.text():null).then(x=>{if(!x)return;
const d=new DOMParser().parseFromString(x,'text/html');const n=d.querySelector('#ov'),o=document.querySelector('#ov');
if(n&&o)o.replaceWith(n)}).catch(()=>{})}t=setInterval(go,60000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)go()})})();
</script>"""


def body(h: Hub, csrf: str, flash: str | None, version: str) -> str:
    """Everything below the menu. `#ov` is swapped in place every minute while the tab is open."""
    t0 = time.perf_counter()
    b = overview.build(h)
    parts = [_band(b, csrf), _needs(b), _fixing(b), _loose(b), _areas(b), _fixes(b), _changes(b), _upkeep(b)]
    built_ms = (time.perf_counter() - t0) * 1000
    flash_html = f"<div class=flash>{e(flash)}</div>" if flash else ""
    mode = "practice mode" if h.config.hub.dry_run else "live"
    return f"""<style>{CSS}</style>
<div class=head><div><h1>Overview</h1><div class=dim>Thomas Creek hub v{e(version)} · {mode}</div></div>
<form method=post action=/admin/logout><input type=hidden name=csrf value={csrf}>
<button class=light>Sign out</button></form></div>
{flash_html}
<div id=ov>{''.join(parts)}{_foot(b, built_ms)}</div>
{REFRESH}"""
