"""Shared pieces for the hub admin pages, so every page looks and behaves the same.

Each function returns an HTML string, escapes everything it is given, and never raises on odd data (a missing
number shows as a dash). The styles live in admin_suite.css, which every page with the menu already carries
(admin_web._page), so a page needs no style block of its own for these.

    from .admin_ui import head, stats, Stat, spark, bars, meter, table, Col, filters, empty, failed, loading

Shapes keep their meaning everywhere: round = fine, diamond = look soon, square = broken, grey = off.
Levels are "ok", "warn", "bad", "off" (anything else shows as plain).
"""

from __future__ import annotations

import html
import math
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

LEVELS = ("ok", "warn", "bad", "off")


def _e(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def _lvl(level: str | None) -> str:
    return level if level in LEVELS else ""


# -- words and numbers --------------------------------------------------------


def num(v: Any, digits: int = 0) -> str:
    """1234 -> "1,234", 1234567 -> "1.2M", None -> "–"."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "–"
    if math.isnan(x):
        return "–"
    if abs(x) >= 1_000_000:
        return f"{x / 1_000_000:.1f}M".replace(".0M", "M")
    if abs(x) >= 100_000:
        return f"{x / 1000:.0f}k"
    return f"{x:,.{digits}f}"


def size(n: Any) -> str:
    """Bytes in plain words: "4.2 GB"."""
    try:
        x = float(n)
    except (TypeError, ValueError):
        return "–"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(x) < 1024 or unit == "TB":
            return f"{x:.0f} {unit}" if unit == "B" or x >= 100 else f"{x:.1f} {unit}"
        x /= 1024
    return "–"


def ms(v: Any) -> str:
    """A duration in ms: "240 ms", "1.8 s"."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "–"
    return f"{x:.0f} ms" if x < 1000 else f"{x / 1000:.1f} s"


def ago(ts: float | None, now: float | None = None) -> str:
    """A time as "just now", "5 min ago", "3 h ago", "2 d ago", or "never"."""
    if not ts:
        return "never"
    s = int((now or time.time()) - ts)
    if s < 0:
        return "soon"
    return ("just now" if s < 60 else f"{s // 60} min ago" if s < 3600 else f"{s // 3600} h ago" if s < 86400
            else f"{s // 86400} d ago")


def chip(level: str, text: str) -> str:
    """A small state pill with its shape (the same as admin_web._chip)."""
    return f"<span class='chip {_lvl(level) or 'off'}'>{_e(text)}</span>"


# -- page header --------------------------------------------------------------


def head(title: str, lede: str = "", *, actions: str = "", crumbs: Sequence[tuple[str, str]] = (),
         flash: str | None = None, level: str | None = None) -> str:
    """The top of a page: optional breadcrumbs [(href, label)], the title, one line on what the page is for,
    buttons on the right (`actions` is trusted HTML: forms or links), and the message a form came back with."""
    crumb = ""
    if crumbs:
        crumb = ("<nav class=crumbs aria-label=Breadcrumb>" + "".join(
            f"<a href='{_e(href)}'>{_e(label)}</a><span aria-hidden=true>›</span>" for href, label in crumbs)
            + f"<span aria-current=page>{_e(title)}</span></nav>")
    badge = f" {chip(level, {'ok': 'All good', 'warn': 'Check soon', 'bad': 'Needs you', 'off': 'Off'}[level])}" \
        if level in LEVELS else ""
    out = (f"{crumb}<header class=phead><div class=ptitle><h1>{_e(title)}{badge}</h1>"
           + (f"<p class=lede>{_e(lede)}</p>" if lede else "") + "</div>"
           + (f"<div class=pactions>{actions}</div>" if actions else "") + "</header>")
    if flash:
        out += f"<div class=flash role=status>{_e(flash)}</div>"
    return out


def section(title: str, note: str = "", *, actions: str = "", id: str = "") -> str:
    """A heading inside a page, with an optional note and a link or button on the right."""
    anchor = f" id='{_e(id)}'" if id else ""
    return (f"<div class=shead{anchor}><div><h2>{_e(title)}</h2>"
            + (f"<span class=dim>{_e(note)}</span>" if note else "") + "</div>"
            + (f"<div>{actions}</div>" if actions else "") + "</div>")


# -- stat tiles ---------------------------------------------------------------


@dataclass
class Stat:
    """One number on a tile: label, the value (already worded, or a number), a small line under it, a level that
    colours the edge, an optional href that makes the tile a link, and optional values for a sparkline."""

    label: str
    value: Any
    sub: str = ""
    level: str = ""
    href: str = ""
    trend: Sequence[float | None] = field(default_factory=tuple)
    delta: float | None = None  # change against the last period, in %; colour follows `good_up`
    good_up: bool = True


def stats(items: Iterable[Stat]) -> str:
    """A row of stat tiles that wraps on narrow screens."""
    out = []
    for s in items:
        value = num(s.value) if isinstance(s.value, (int, float)) and not isinstance(s.value, bool) else _e(s.value)
        delta = ""
        if s.delta is not None and not math.isnan(s.delta):
            good = (s.delta >= 0) == s.good_up
            arrow = "▲" if s.delta > 0 else "▼" if s.delta < 0 else "•"
            delta = f"<span class='delta {'up' if good else 'down'}'>{arrow} {abs(s.delta):.0f}%</span>"
        trend = spark(s.trend, level=s.level) if s.trend else ""
        inner = (f"<span class=sl>{_e(s.label)}</span><span class=sv>{value}{delta}</span>"
                 + (f"<span class=ss>{_e(s.sub)}</span>" if s.sub else "") + trend)
        cls = f"stat {_lvl(s.level)}".strip()
        out.append(f"<a class='{cls}' href='{_e(s.href)}'>{inner}</a>" if s.href
                   else f"<div class='{cls}'>{inner}</div>")
    return f"<div class=stats>{''.join(out)}</div>"


# -- charts (inline SVG, no script) --------------------------------------------


def spark(values: Sequence[float | None], *, level: str = "", w: int = 120, h: int = 28, label: str = "") -> str:
    """A small line with a soft fill. Gaps (None) break the line. Scales to its box."""
    pts = [(i, float(v)) for i, v in enumerate(values) if isinstance(v, (int, float))]
    if len(pts) < 2:
        return ""
    lo, hi = min(v for _, v in pts), max(v for _, v in pts)
    span = (hi - lo) or 1.0
    n = max(len(values) - 1, 1)

    def xy(i: int, v: float) -> str:
        return f"{i / n * w:.1f},{h - 2 - (v - lo) / span * (h - 4):.1f}"

    segs: list[list[str]] = [[]]
    for i, v in enumerate(values):
        if isinstance(v, (int, float)):
            segs[-1].append(xy(i, float(v)))
        elif segs[-1]:
            segs.append([])
    lines = "".join(f"<polyline points='{' '.join(s)}'/>" for s in segs if len(s) > 1)
    first, last = pts[0], pts[-1]
    area = f"<path class=fill d='M{xy(*first)} L{' L'.join(xy(i, v) for i, v in pts)} L{last[0] / n * w:.1f},{h} " \
           f"L{first[0] / n * w:.1f},{h} Z'/>"
    title = f"<title>{_e(label)}</title>" if label else ""
    return (f"<svg class='spark {_lvl(level)}' viewBox='0 0 {w} {h}' preserveAspectRatio=none role=img"
            f" aria-label='{_e(label or 'trend')}'>{title}{area}{lines}</svg>")


def bars(points: Sequence[tuple[str, float | None]], *, level: str = "", height: int = 96, unit: str = "",
         every: int = 0) -> str:
    """A column chart: [(label, value)]. Hover shows each value. Labels under the axis every `every` columns
    (0 = pick so about 6 show)."""
    vals = [v for _, v in points if isinstance(v, (int, float))]
    if not vals:
        return empty("Nothing to chart yet", compact=True)
    top = max(vals) or 1.0
    every = every or max(1, math.ceil(len(points) / 6))
    cols = []
    for i, (label, v) in enumerate(points):
        pct = 0.0 if not isinstance(v, (int, float)) else max(1.5, v / top * 100)
        tip = f"{label}: {num(v) if v is not None else 'no data'}{(' ' + unit) if unit and v is not None else ''}"
        lab = f"<em>{_e(label)}</em>" if i % every == 0 else ""
        cols.append(f"<span title='{_e(tip)}'><i style='height:{pct:.1f}%'{' class=nil' if v is None else ''}></i>"
                    f"{lab}</span>")
    return (f"<div class='barchart {_lvl(level)}' style='--h:{int(height)}px' role=img "
            f"aria-label='{_e(f'{len(points)} columns, top {num(top)} {unit}'.strip())}'>"
            f"<div class=cols>{''.join(cols)}</div><span class=top>{num(top)}{(' ' + _e(unit)) if unit else ''}</span>"
            "</div>")


def meter(value: float | None, total: float | None, *, label: str = "", level: str = "", words: str = "") -> str:
    """A horizontal bar for "used of total" (storage, logins in use, quota). Turns warn at 80%, bad at 95%
    unless a level is given."""
    try:
        frac = max(0.0, min(1.0, float(value or 0) / float(total))) if total else 0.0
    except (TypeError, ValueError):
        frac = 0.0
    lv = _lvl(level) or ("bad" if frac >= .95 else "warn" if frac >= .8 else "ok")
    text = words or (f"{num(value)} of {num(total)}" if total else "–")
    return (f"<div class='meter {lv}'><div class=mtop><span>{_e(label)}</span><span class=dim>{_e(text)}</span></div>"
            f"<div class=mbar role=meter aria-valuemin=0 aria-valuemax=100 aria-valuenow={frac * 100:.0f}"
            f" aria-label='{_e(label)}'><i style='width:{frac * 100:.1f}%'></i></div></div>")


def split(parts: Sequence[tuple[str, float, str]]) -> str:
    """One stacked bar with a legend: [(label, value, level)], e.g. TVs by state."""
    total = sum(max(0.0, float(v or 0)) for _, v, _ in parts) or 1.0
    segs = "".join(f"<i class='{_lvl(lv) or 'acc'}' style='width:{max(0.0, float(v or 0)) / total * 100:.2f}%' "
                   f"title='{_e(label)}: {num(v)}'></i>" for label, v, lv in parts if v)
    legend = "".join(f"<span class='sig {_lvl(lv)}'><i></i>{_e(label)} {num(v)}</span>" for label, v, lv in parts)
    return f"<div class=split><div class=sbar>{segs}</div><div class=slegend>{legend}</div></div>"


# -- tables, filters, search ----------------------------------------------------


@dataclass
class Col:
    """A table column: its heading, how to get the cell from a row (key or function returning trusted HTML),
    a sort value (key or function; leave empty for no sorting), and `wide` to hide it on phones."""

    title: str
    cell: str | Callable[[dict[str, Any]], str]
    sort: str | Callable[[dict[str, Any]], Any] | None = None
    wide: bool = False
    num: bool = False


def table(cols: Sequence[Col], rows: Sequence[dict[str, Any]], *, id: str = "", empty_text: str = "Nothing here yet",
          search: Callable[[dict[str, Any]], str] | None = None, group: Callable[[dict[str, Any]], str] | None = None,
          row_level: Callable[[dict[str, Any]], str] | None = None) -> str:
    """A table that sorts by any column with a sort value (click the heading), and that a filters() bar with the
    same `id` narrows by text and by group. A string `cell` is a key, escaped; a function returns trusted HTML."""
    if not rows:
        return empty(empty_text)
    tid = _e(id or f"t{abs(hash(tuple(c.title for c in cols))) % 10**6}")
    ths = []
    for i, c in enumerate(cols):
        cls = " ".join(x for x in ("wide" if c.wide else "", "num" if c.num else "") if x)
        attr = f" class='{cls}'" if cls else ""
        if c.sort is not None:
            ths.append(f"<th{attr} aria-sort=none><button type=button class=sorter data-col={i}>{_e(c.title)}"
                       "</button></th>")
        else:
            ths.append(f"<th{attr}>{_e(c.title)}</th>")
    trs = []
    for r in rows:
        tds = []
        for c in cols:
            cell = c.cell(r) if callable(c.cell) else _e(r.get(c.cell))
            sort_attr = ""
            if c.sort is not None:
                sv = c.sort(r) if callable(c.sort) else r.get(c.sort)
                sort_attr = f" data-v='{_e('' if sv is None else sv)}'"
            cls = " ".join(x for x in ("wide" if c.wide else "", "num" if c.num else "") if x)
            tds.append(f"<td{sort_attr}{f' class={cls!r}' if cls else ''}>{cell}</td>")
        extra = ""
        if search:
            extra += f" data-text='{_e(search(r).lower())}'"
        if group:
            extra += f" data-group='{_e(group(r))}'"
        lv = _lvl(row_level(r)) if row_level else ""
        trs.append(f"<tr{f' class=lv-{lv}' if lv else ''}{extra}>{''.join(tds)}</tr>")
    return (f"<div class='card scroll tablecard'><table class='tvs kit' id='{tid}'>"
            f"<thead><tr>{''.join(ths)}</tr></thead>"
            f"<tbody>{''.join(trs)}</tbody></table><p class='dim nomatch' hidden>Nothing matches.</p></div>"
            f"<script>{TABLE_JS}</script>")


def filters(target: str, *, placeholder: str = "Filter", groups: Sequence[tuple[str, str, int | None]] = (),
            right: str = "") -> str:
    """A filter bar for the table with id `target`: a text box (matches each row's search text) and chips
    [(group value, label, count)] that show one group at a time; the first chip should be ("", "All", n).
    `right` is trusted HTML for the end of the bar (a button, a period picker)."""
    chips = "".join(
        f"<button type=button class='fchip{' on' if i == 0 else ''}' data-group='{_e(g)}'>{_e(label)}"
        + (f"<b>{num(n)}</b>" if n is not None else "") + "</button>" for i, (g, label, n) in enumerate(groups))
    return (f"<div class=filters data-for='{_e(target)}'><label class=fsearch>"
            "<svg viewBox='0 0 24 24' fill=none stroke=currentColor stroke-width=2 aria-hidden=true>"
            "<circle cx=11 cy=11 r=6.5 /><path d='m16 16 4.5 4.5'/></svg>"
            f"<input type=search placeholder='{_e(placeholder)}' aria-label='{_e(placeholder)}'></label>"
            f"{f'<div class=fchips>{chips}</div>' if chips else ''}"
            f"{f'<div class=fright>{right}</div>' if right else ''}</div>")


def tabs(items: Sequence[tuple[str, str]], current: str, *, counts: dict[str, int] | None = None) -> str:
    """Page tabs as links: [(href, label)]; `current` is the href that is open."""
    counts = counts or {}
    return "<nav class=tabs>" + "".join(
        f"<a href='{_e(href)}'{' class=on aria-current=page' if href == current else ''}>{_e(label)}"
        + (f" <span class=tn>{num(counts[href])}</span>" if counts.get(href) else "") + "</a>"
        for href, label in items) + "</nav>"


# -- empty, loading and error states --------------------------------------------


def empty(title: str, note: str = "", *, action: str = "", compact: bool = False) -> str:
    """Nothing to show yet, and what makes something appear. `action` is trusted HTML (a link or a form)."""
    return (f"<div class='state empty{' compact' if compact else ''}'><span class=sicon aria-hidden=true>○</span>"
            f"<b>{_e(title)}</b>" + (f"<span class=dim>{_e(note)}</span>" if note else "")
            + (f"<div>{action}</div>" if action else "") + "</div>")


def failed(what: str, why: str = "", *, retry: str = "", detail: str = "") -> str:
    """Something couldn't be read: what, the short reason, and what to do next (a retry href). Never a stack."""
    btn = f"<a class='btn light small' href='{_e(retry)}'>Try again</a>" if retry else ""
    more = f"<details><summary>Details</summary><code>{_e(detail[:400])}</code></details>" if detail else ""
    return (f"<div class='state failed' role=alert><span class=sicon aria-hidden=true>■</span><b>{_e(what)}</b>"
            + (f"<span class=dim>{_e(why)}</span>" if why else "") + btn + more + "</div>")


def loading(src: str, *, lines: int = 3, label: str = "Loading") -> str:
    """A placeholder that fills itself from `src` (a same-site address that returns an HTML fragment), so a slow
    part never holds up the page. If the fetch fails it says so with a Try again."""
    bars_html = "".join(f"<i style='width:{90 - (i * 17) % 40}%'></i>" for i in range(max(1, lines)))
    return (f"<div class=lazy data-src='{_e(src)}' aria-busy=true aria-label='{_e(label)}'>"
            f"<div class=skel>{bars_html}</div></div><script>{LAZY_JS}</script>")


# -- the small scripts (each guards against running twice) -----------------------

TABLE_JS = (Path(__file__).parent / "admin_table.js").read_text()

LAZY_JS = (Path(__file__).parent / "admin_lazy.js").read_text()
