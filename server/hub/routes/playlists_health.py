"""The pictures on the Playlists page: the Health view, the provider cards and the Who carries what view (Dec 23 2026).

Draws what hub/playlistsview.py and hub/pipeline.py work out; it reads nothing itself. Every chart is plain HTML and
inline SVG (no script, no outside files), every state has a word next to its colour, and nothing drawn here holds a
username, a password or an address with a login in it (hub/playlistsview.py keeps host names only).
"""

from __future__ import annotations

import html
from typing import Any

from . import admin_ui as ui
from .admin_health import ago

e = html.escape

STYLE = """<style>
.pl-att{list-style:none;margin:0 0 18px;padding:0;background:var(--card);border:1px solid var(--line);
border-radius:12px}
.pl-att li{display:flex;gap:10px;align-items:flex-start;padding:10px 14px;border-top:1px solid var(--line)}
.pl-att li:first-child{border-top:0}.pl-att li a{margin-left:auto;white-space:nowrap}
.pl-dot{flex:none;width:9px;height:9px;margin-top:6px;border-radius:50%;background:var(--ok)}
.pl-dot.warn{background:var(--warn);border-radius:1px;transform:rotate(45deg)}.pl-dot.bad{background:var(--bad);border-radius:1px}
.pl-dot.info{background:var(--acc)}.pl-dot.off{background:var(--off)}
.pl-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px;margin:0 0 18px}
.pl-card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px;display:flex;
flex-direction:column;gap:12px}
.pl-card header{display:flex;align-items:center;gap:12px}
.pl-card h3{margin:0;font-size:16px;text-transform:none;letter-spacing:0;color:var(--fg)}
.pl-sub{font-size:12px;color:var(--dim)}.pl-card header .s{display:block}
.pl-grade{margin-left:auto;width:42px;height:42px;border-radius:10px;display:grid;place-items:center;
font:700 20px/1 system-ui;
background:var(--off-soft);color:var(--off)}
.pl-grade.A,.pl-grade.B{background:var(--ok-soft);color:var(--ok)}.pl-grade.C,.pl-grade.D{background:var(--warn-soft);color:var(--warn)}
.pl-grade.F{background:var(--bad-soft);color:var(--bad)}
.pl-k{font-size:12px;color:var(--dim);margin-bottom:4px;display:flex;justify-content:space-between;gap:8px}
.pl-slots{display:flex;gap:3px;flex-wrap:wrap}
.pl-slot{width:18px;height:10px;border-radius:3px;background:var(--off-soft);border:1px solid var(--line)}
.pl-slot.on{background:var(--acc);border-color:var(--acc)}.pl-slot.x{background:var(--bad-soft);border-color:var(--bad)}
.pl-gap{width:6px}
.pl-bars{display:grid;grid-template-columns:auto 1fr auto;gap:5px 10px;align-items:center;font-size:12.5px}
.pl-bar{height:7px;border-radius:99px;background:var(--off-soft);overflow:hidden}
.pl-bar i{display:block;height:100%;background:var(--acc);border-radius:99px}
.pl-bar.warn i{background:var(--warn)}.pl-bar.bad i{background:var(--bad)}
.pl-meters{display:flex;flex-direction:column;gap:6px}
.pl-num{font-variant-numeric:tabular-nums;color:var(--dim);text-align:right}
.pl-counts{display:flex;gap:16px}.pl-counts b{display:block;font-size:17px;font-variant-numeric:tabular-nums}
.pl-counts span{font-size:12px;color:var(--dim)}
.pl-addr{display:flex;gap:10px;flex-wrap:wrap;font-size:12.5px;color:var(--dim)}
.pl-addr span{display:inline-flex;gap:6px;align-items:center}
.pl-spark{display:block;width:100%;height:34px}
.pl-stack{display:flex;height:26px;border-radius:8px;overflow:hidden;border:1px solid var(--line);margin:6px 0 8px}
.pl-stack i{display:block;height:100%;min-width:2px}
.pl-legend{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:12.5px;color:var(--dim);margin-bottom:16px}
.pl-legend span{display:inline-flex;align-items:center;gap:6px}
.pl-legend i{width:11px;height:11px;border-radius:3px;display:inline-block}
.pl-funnel{display:grid;grid-template-columns:120px 1fr 92px;gap:6px 12px;align-items:center;font-size:13px}
.pl-funnel .pl-bar{height:16px;border-radius:5px}.pl-funnel .pl-bar i{border-radius:5px}
.pl-funnel .pl-note{grid-column:2/4;margin:-4px 0 4px}
.pl-grid.wide{grid-template-columns:repeat(auto-fill,minmax(440px,1fr))}
.pl-h{margin:16px 0 4px;font-size:14.5px}.pl-h b{margin-right:6px}
.pl-meters .meter{padding:1px 0;gap:3px}
.pl-filter{display:flex;gap:8px;align-items:center;margin:0 0 12px}.pl-filter input{max-width:320px}
@media (max-width:700px){.pl-funnel{grid-template-columns:90px 1fr 70px}}
</style>"""

# Segment colours for "only this provider" in the Who carries what bars; shared rows use the accent.
PALETTE = ("#3f7fbf", "#c27a2c", "#8a5cb8", "#2f9c8a", "#b8506c", "#6d8b2f")


def _level(state: str) -> str:
    return {"bad": "bad", "warn": "warn", "info": "info"}.get(state, "ok")


def _n(value: Any) -> str:
    try:
        return f"{int(value or 0):,}"
    except (TypeError, ValueError):
        return "0"


def bar(ratio: float | None, *, low: float = 0.0, warn_below: float | None = None) -> str:
    """A thin bar for a share (0..1), amber under `warn_below`."""
    if ratio is None:
        return "<div class=pl-bar title='not carried'></div>"
    cls = " warn" if warn_below is not None and ratio < warn_below else ""
    width = max(low, min(1.0, ratio)) * 100
    return (f"<div class='pl-bar{cls}' role=img aria-label='{round(ratio * 100)}%'>"
            f"<i style='width:{width:.1f}%'></i></div>")


def pct(ratio: float | None) -> str:
    return "none" if ratio is None else f"{round(ratio * 100)}%"


def spark(values: list[int | None], *, width: int = 280, height: int = 34) -> str:
    """The grade trend: a line over the days with a score, grey dots on days with too few plays to grade."""
    pts = [(i, v) for i, v in enumerate(values) if v is not None]
    n = max(1, len(values) - 1)

    def xy(i: int, v: float) -> tuple[float, float]:
        return 4 + i * (width - 8) / n, height - 4 - (v / 100) * (height - 8)

    bands = (f"<line x1=0 x2={width} y1={xy(0, 70)[1]:.1f} y2={xy(0, 70)[1]:.1f} stroke='var(--line)' "
             f"stroke-dasharray='3 3'/>")
    if not pts:
        return (f"<svg class=pl-spark viewBox='0 0 {width} {height}' role=img aria-label='No graded plays in the last "
                f"{len(values)} days'>{bands}<text x=4 y={height - 10} fill='var(--faint)' font-size=11>"
                f"No graded plays in {len(values)} days</text></svg>")
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in (xy(i, v) for i, v in pts))
    last_x, last_y = xy(*pts[-1])
    empty = "".join(f"<circle cx={xy(i, 0)[0]:.1f} cy={height - 4} r=1.6 fill='var(--line)'/>"
                    for i, v in enumerate(values) if v is None)
    label = f"Score over {len(values)} days, now {pts[-1][1]}"
    return (f"<svg class=pl-spark viewBox='0 0 {width} {height}' preserveAspectRatio=none role=img "
            f"aria-label='{label}'>"
            f"{bands}{empty}<polyline points='{line}' fill=none stroke='var(--acc)' stroke-width=2 "
            f"stroke-linejoin=round stroke-linecap=round vector-effect=non-scaling-stroke/>"
            f"<circle cx={last_x:.1f} cy={last_y:.1f} r=3 fill='var(--acc)'/></svg>")


def tiles(view: dict[str, Any]) -> str:
    t = view["totals"]
    cards = t["cards"]
    down = t["providers"] - t["answering"]
    bad_logins = t["logins"] - t["logins_ok"]
    nxt = t.get("next_expiry")
    items = [
        ui.Stat("Providers answering", f"{t['answering']} of {t['providers']}", level="bad" if down else "ok",
                href="/admin/playlists?tab=providers"),
        ui.Stat("Logins working", f"{t['logins_ok']} of {t['logins']}", level="bad" if bad_logins else "ok",
                href="/admin/playlists?tab=providers"),
        ui.Stat("Streams playing now", f"{t['playing']} of {t['slots']}",
                sub=f"{max(0, t['slots'] - t['playing'])} free",
                level="warn" if t["slots"] and t["playing"] >= t["slots"] else ""),
        ui.Stat("Channel cards on the TVs", int(cards["channels"]),
                sub=f"{_n(cards['films'])} film and {_n(cards['series'])} series cards, copies folded into one",
                href="/admin/playlists?tab=coverage"),
        (ui.Stat("Until a login runs out", f"{nxt['days']} {'day' if nxt['days'] == 1 else 'days'}",
                 sub=f"{nxt['provider']} {nxt['login'].lower()}, {nxt['day']}",
                 level="warn" if nxt["days"] <= 14 else "")
         if nxt else ui.Stat("Until a login runs out", "–", sub="no end date given")),
    ]
    return ui.stats(items)


def attention(view: dict[str, Any]) -> str:
    items = view["attention"]
    if not items:
        return ("<ul class=pl-att><li><span class=pl-dot></span><div>Every provider answers, every login works and "
                "nothing runs out in the next two weeks.</div></li></ul>")
    rows = "".join(f"<li><span class='pl-dot {_level(a['level'])}' aria-hidden=true></span><div>{e(a['text'])}</div>"
                   f"<a class='btn light small' href='/admin/playlists?tab=providers#iptv-{e(a['provider'])}'>"
                   "Open</a></li>"
                   for a in items)
    return f"{ui.section('Needs attention', f'{len(items)} to look at')}<ul class=pl-att>{rows}</ul>"


def _slots(p: dict[str, Any]) -> str:
    cells = []
    for i, lg in enumerate(p["logins"]):
        if i:
            cells.append("<span class=pl-gap></span>")
        dead = lg["status"] in ("expired", "disabled", "down")
        for k in range(lg["max"]):
            cls = "x" if dead else ("on" if k < lg["active"] else "")
            cells.append(f"<span class='pl-slot {cls}' title='{e(lg['label'])}: "
                         + (f"not working ({e(lg['status'])})" if dead else ("playing" if cls else "free"))
                         + "'></span>")
    words = []
    for lg in p["logins"]:
        bit = f"{lg['label']} {lg['active']}/{lg['max']}"
        if lg["status"] in ("expired", "disabled", "down"):
            bit += f" ({lg['status']})"
        elif lg["days_left"] is not None:
            bit += f" · {lg['days_left']} d left"
        words.append(bit)
    return (f"<div><div class=pl-k><span>Streams</span><span>{p['slots_used']} of {p['slots']} in use</span></div>"
            f"<div class=pl-slots role=img aria-label='{p['slots_used']} of {p['slots']} streams in use'>"
            f"{''.join(cells)}</div>"
            f"<div class=pl-sub style='margin-top:5px'>{e(' · '.join(words)) or 'No logins yet'}</div></div>")


def _addresses(p: dict[str, Any]) -> str:
    if not p["addresses"]:
        return ""
    spans = []
    for a in p["addresses"]:
        dot = {"down": "bad", "ok": ""}.get(a["state"], "off")
        word = {"down": "down", "ok": "answering"}.get(a["state"], "not checked")
        role = "main" if a["main"] else "backup"
        use = ", in use" if a["in_use"] and len(p["addresses"]) > 1 else ""
        spans.append(f"<span><span class='pl-dot {dot}' style='margin:0'></span>{e(a['host'] or role)} "
                     f"<span class=pl-sub>{role}, {word}{use}</span></span>")
    return f"<div class=pl-addr>{''.join(spans)}</div>"


def provider_card(p: dict[str, Any]) -> str:
    cov = p["coverage"]
    grade = p.get("grade") or "–"
    why = p.get("grade_why") or (f"score {p['score']}" if p.get("score") is not None else "")
    tag = " <span class=tag>Main</span>" if p["main"] else ""
    read = ("<span class='chip warn'>reading now</span>" if p["read_state"] == "reading"
            else f"<span class=pl-sub>read {ago(p.get('read_at'))}</span>")
    if p["read_problem"]:
        read = "<span class='chip bad'>last read failed</span>"
    if not p["answering"]:
        read = "<span class='chip bad'>not answering</span>"
    c = p["count"]
    start = f"{p['median_start_ms'] / 1000:.1f} s median start" if p.get("median_start_ms") is not None else ""
    bars = [("Guide id", cov["guide"]), ("Programmes now", cov["programmes"]), ("Films with TMDB", cov["films_tmdb"]),
            ("Series with TMDB", cov["series_tmdb"])]
    rows = "".join(ui.meter(r, 1, label=word, level="warn" if r < 0.5 else "ok", words=pct(r))
                   for word, r in bars if r is not None)
    plays = f"{p['plays']} plays in 7 days" if p["plays"] else "no stream tests in 7 days"
    return f"""<article class=pl-card id='card-{e(p['id'])}'>
<header><div><h3>{e(p['name'])}{tag}</h3>{read}</div>
<div class='pl-grade {e(grade)}' title='{e(why)}' aria-label='Grade {e(grade)}'>{e(grade)}</div></header>
<div class=pl-counts><div><b>{_n(c['channels'])}</b><span>channels</span></div>
<div><b>{_n(c['films'])}</b><span>films</span></div>
<div><b>{_n(c['series'])}</b><span>series</span></div></div>
{_slots(p)}
{f"<div class=pl-meters>{rows}</div>" if rows else "<div class=pl-sub>No playlist counts yet.</div>"}
<div><div class=pl-k><span>Grade, last {len(p['trend'])} days</span><span>{e(start or plays)}</span></div>
{spark(p['trend'])}</div>
{_addresses(p)}
</article>"""


def playing(view: dict[str, Any]) -> str:
    rows = view["playing"]
    head = ui.section("Playing now", "who holds which provider's login")
    if not rows:
        return head + ui.empty("Nobody is watching an IPTV stream", compact=True)
    kind = {"tv": "TV", "phone": "Phone", "hub": "Hub"}
    cols = [
        ui.Col("Who", lambda r: f"<b data-ref='{e(r['ref'])}'>{e(r['who'])}</b> "
                                f"<span class=pl-sub>{kind.get(r['kind'], '')}</span>",
               sort="who", wide=True),
        ui.Col("Provider", "provider", sort="provider"),
        ui.Col("Login", lambda r: f"<span data-ref='{e(r['login_ref'])}'>{e(r['login'])}</span>", sort="login"),
        ui.Col("Started", lambda r: f"<span class=pl-sub>{ago(r.get('since'))}</span>",
               sort=lambda r: -(r.get("since") or 0)),
    ]
    return head + ui.table(cols, rows, id="plplaying")


def overlap(report: dict[str, Any], names: dict[str, str], order: list[str]) -> str:
    """One stacked bar per kind: titles every provider carries, some carry, and only one carries."""
    colour = {pid: PALETTE[i % len(PALETTE)] for i, pid in enumerate(order)}
    out = []
    # Counted from the playlists report: channels by folded name, films and series only when they have a TMDB id.
    # The Health tiles count the folded catalog's cards instead, so these totals are smaller by design.
    words = {"live": ("Channels", "matched by name"),
             "films": ("Films", "with a TMDB id (titles without one aren't counted)"),
             "series": ("Series", "with a TMDB id (titles without one aren't counted)")}
    every = set(order)
    for kind, (word, by) in words.items():
        rows = (report.get("overlap") or {}).get(kind) or []
        total = sum(int(r.get("count") or 0) for r in rows)
        if not total:
            continue
        segs, legend = [], []
        rows = sorted(rows, key=lambda r: (-len(r.get("providers") or []), -int(r.get("count") or 0)))
        for r in rows:
            who = list(r.get("providers") or [])
            count = int(r.get("count") or 0)
            if not count:
                continue
            if len(who) == 1:
                fill, label = colour.get(who[0], "var(--off)"), f"Only {names.get(who[0], who[0])}"
            elif set(who) >= every and len(every) > 1:
                fill, label = "var(--acc)", "Every provider"
            else:
                fill = "color-mix(in srgb,var(--acc) 55%,var(--card))"
                label = " + ".join(names.get(x, x) for x in who)
            share = count * 100 / total
            segs.append(f"<i style='width:{share:.2f}%;background:{fill}' title='{e(label)}: {count:,}'></i>")
            legend.append(f"<span><i style='background:{fill}'></i>{e(label)} <b>{count:,}</b> "
                          f"<span class=pl-sub>({round(share)}%)</span></span>")
        out.append(f"<div class=pl-h><b>{word}</b> <span class=dim>{total:,} different titles, {by}</span></div>"
                   f"<div class=pl-stack role=img aria-label='{e(word)} by who carries them'>{''.join(segs)}</div>"
                   f"<div class=pl-legend>{''.join(legend)}</div>")
    return "".join(out) or "<p class=dim>Nothing to compare until two providers have been read.</p>"


FUNNEL = (("read", "Read"), ("cleaned", "Names cleaned"), ("matched", "Matched"), ("folded", "Cards"),
          ("shown", "Shown with"))


def funnel(view: list[dict[str, Any]], names: dict[str, str]) -> str:
    """Per provider and kind: the rows after each step, as bars against what was read."""
    out = []
    for p in view:
        blocks = []
        for k in p["kinds"]:
            top = max(1, int(k["read"] or 0))
            lines = []
            for key, word in FUNNEL:
                value = int(k[key] or 0)
                lines.append(f"<span>{word}</span>{bar(value / top)}<span class=pl-num>{value:,}</span>"
                             f"<span class='pl-sub pl-note'>{e(k[key + '_note'])}</span>")
            blocks.append(f"<div class=card style='padding:12px 14px'><div class=pl-k><b style='color:var(--fg)'>"
                          f"{e(k['word'])}</b></div><div class=pl-funnel>{''.join(lines)}</div></div>")
        tag = " <span class=tag>Main</span>" if p["main"] else ""
        out.append(f"<div class=pl-h><b>{e(names.get(p['id'], p['id']))}</b>{tag} <span class=dim>read "
                   f"{ago(p.get('fetched_at'))}</span></div><div class='pl-grid wide'>{''.join(blocks)}</div>")
    return "".join(out)
