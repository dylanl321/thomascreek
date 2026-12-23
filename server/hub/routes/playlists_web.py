"""The Playlists page of the hub web page: every provider side by side, and what the hub's cleaners make of them.

Read-only. It draws the report `hub/playlists.py` counted at the end of the last provider read (never the lists
themselves), so it opens at once however big the library is. Hiding, renaming and regrouping come later, as
rules; this page is where a grown-up sees what there is to fix first.
"""

from __future__ import annotations

import html
from typing import Any

import asyncio
import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import iptvcanon, iptvplay, pipeline, playlistsview, provgrade, streamtest, titlelab
from ..state import Hub
from .admin_health import ago
from . import admin_ui as ui, iptvread_html, playlists_health as draw
from .admin_web import (_csrf, _form_session, _headers, _home_only, _iptv_section_html, _login_page, _nav, _page,
                        _session)
from .deps import hub

pages = APIRouter(tags=["admin-web"], include_in_schema=False)

KIND_WORDS = {"live": "Channels", "films": "Films", "series": "Series"}
MAX_TAG_ROWS = 30
MAX_CATEGORY_ROWS = 60


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _n(value: Any) -> str:
    return f"{_int(value):,}"


def _share(part: Any, whole: Any) -> str:
    """"1,812 (10%)", or "none" when the provider's list doesn't carry the field at all."""
    have, total = _int(part), _int(whole)
    if not total or not have:
        return "<span class=s>none</span>"
    return f"{have:,} <span class=s>({round(have * 100 / total)}%)</span>"


def _with(block: dict[str, Any], field: str) -> str:
    return _share((block.get("with") or {}).get(field), block.get("rows"))


def _table(head: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return "<p class=dim>Nothing to show.</p>"
    ths = "".join(f"<th>{h}</th>" for h in head)
    trs = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return ("<div class=card style='overflow-x:auto'><table class=tvs>"
            f"<thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table></div>")


def _providers(report: dict[str, Any], names: dict[str, str]) -> str:
    e = html.escape
    rows = []
    for p in report.get("providers") or []:
        live, films, series = p.get("live") or {}, p.get("films") or {}, p.get("series") or {}
        name = e(names.get(p["id"], p["id"])) + (" <span class=tag>Main</span>" if p.get("main") else "")
        noise = f"{_n(live.get('events'))} events, {_n(live.get('dividers'))} headers"
        rows.append([
            f"<b>{name}</b><div class=s>read {ago(p.get('fetched_at'))}</div>",
            f"{_n(live.get('rows'))}<div class=s>{noise}</div>",
            _with(live, "guide_id"),
            _with(live, "programmes"),
            f"{_n(films.get('rows'))}<div class=s>{_with(films, 'tmdb')} with a TMDB id</div>",
            f"{_n(series.get('rows'))}<div class=s>{_with(series, 'tmdb')} with a TMDB id</div>",
            _share(sum(_int(((p.get(k) or {}).get("with") or {}).get("category")) for k in KIND_WORDS),
                   sum(_int((p.get(k) or {}).get("rows")) for k in KIND_WORDS)),
        ])
    return _table(["Provider", "Channels", "With a guide id", "With programmes", "Films", "Series",
                   "Rows with a category"], rows)


def _cleaning(report: dict[str, Any], names: dict[str, str]) -> str:
    e = html.escape
    rows = []
    for p in report.get("providers") or []:
        cells = [f"<b>{e(names.get(p['id'], p['id']))}</b>"]
        for kind in KIND_WORDS:
            block = p.get(kind) or {}
            cells.append(_share(block.get("tag_left"), block.get("rows")))
        for kind in ("films", "series"):
            block = p.get(kind) or {}
            cells.append(_share(block.get("cleaners_differ"), block.get("rows")))
        rows.append(cells)
    # Short headings: the long ones made this table scroll sideways on a wide screen (Dec 23 2026 walk).
    return _table(["Provider", "Channels still tagged", "Films still tagged", "Series still tagged",
                   "Films matched by another name", "Series matched by another name"], rows)


def _tags(report: dict[str, Any], names: dict[str, str]) -> str:
    e = html.escape
    out = []
    for kind, word in KIND_WORDS.items():
        rows = []
        for row in ((report.get("tags") or {}).get(kind) or [])[:MAX_TAG_ROWS]:
            left = sum(int(v) for v in (row.get("left") or {}).values())
            total = sum(int(v) for v in (row.get("rows") or {}).values())
            where = ", ".join(f"{e(names.get(pid, pid))} {_n(n)}"
                              for pid, n in sorted((row.get("rows") or {}).items()))
            if left * 2 > total:
                state = "<span class=tag style='white-space:nowrap'>Left in names</span>"
            else:
                state = "Cleaned" if not left else "Partly cleaned"
            rows.append([f"<b>{e(str(row.get('tag')))}</b>", _n(total), _n(left), state,
                         f"<span class=s>{where}</span>", f"<span class=s>{e(str(row.get('example') or ''))}</span>"])
        count = len((report.get("tags") or {}).get(kind) or [])
        out.append(f"<details class=key{' open' if kind == 'films' else ''}><summary><span>{word}</span>"
                   f"<span class=dim>{count} tags</span></summary><div class=kbody>"
                   + _table(["Tag", "Rows", "Still shown", "", "Where", "Example"], rows) + "</div></details>")
    return "<div class=card>" + "".join(out) + "</div>"


def _categories(report: dict[str, Any], names: dict[str, str]) -> str:
    e = html.escape
    out = []
    for pid, kinds in (report.get("categories") or {}).items():
        for kind, word in KIND_WORDS.items():
            table = (kinds or {}).get(kind) or []
            if not table:
                continue
            rows = [[e(str(r.get("raw"))), f"<b>{e(str(r.get('label')))}</b>", e(str(r.get("country") or "")),
                     _n(r.get("rows"))] for r in table[:MAX_CATEGORY_ROWS]]
            extra = len(table) - MAX_CATEGORY_ROWS
            more = f"<p class=dim>And {extra} smaller ones.</p>" if extra > 0 else ""
            out.append(f"<details class=key><summary><span>{e(names.get(pid, pid))}: {word.lower()}</span>"
                       f"<span class=dim>{len(table)} categories</span></summary><div class=kbody>"
                       + _table(["As the provider writes it", "Shown as", "Country", "Rows"], rows) + more
                       + "</div></details>")
    if not out:
        return "<p class=dim>No categories stored yet.</p>"
    return "<div class=card>" + "".join(out) + "</div>"


def _examples(report: dict[str, Any], names: dict[str, str]) -> str:
    e = html.escape
    rows = [[e(names.get(x.get("provider", ""), x.get("provider", ""))), e(x.get("raw", "")),
             f"<b>{e(x.get('shown', ''))}</b>", e(x.get("folded", ""))] for x in (report.get("examples") or [])[:16]]
    return _table(["Provider", "As the provider writes it", "Shown as", "Matched as"], rows)


_WAIT = ("The hub counts the playlists in the background, about a minute after a provider is first read. "
         "Reload the page shortly. With no provider added yet there is nothing to count.")

_FILTER = """<div class=pl-filter><label for=plq class=dim>Filter</label><input id=plq type=search
placeholder='A tag, category or country' autocomplete=off><span class=s id=plqn></span></div>
<script>(function(){var q=document.getElementById('plq'),n=document.getElementById('plqn');
q.addEventListener('input',function(){
var t=q.value.trim().toLowerCase(),shown=0;document.querySelectorAll('#plnames tbody tr').forEach(function(r){
var on=!t||r.textContent.toLowerCase().indexOf(t)>=0;r.hidden=!on;if(on)shown++});
document.querySelectorAll('#plnames details').forEach(function(d){
if(t)d.open=!!d.querySelector('tbody tr:not([hidden])')});
n.textContent=t?shown+' rows':''})})()</script>"""


def _empty(text: str = _WAIT, title: str = "No playlist counts yet") -> str:
    return ui.empty(title, text)


def _body(h: Hub, building: bool) -> str:
    """The Names and categories view: how well names are cleaned, the tags, the categories, shown vs matched."""
    report = h.tv_catalog.playlist_report()
    names = {p["id"]: p["name"] for p in iptvplay.providers(h)}
    if not report:
        return _empty()
    note = " A newer count is being made now; reload in a minute." if building else ""
    took = html.escape(str(report.get("took_s")))
    return f"""<p class=dim>Counted {ago(report.get('built_at'))} in {took} s, from the lists the hub last read.
Nothing on this page changes what the TVs or phones show.{note}</p>{_FILTER}<div id=plnames>
<h2>How well names are cleaned</h2>
<p class=dim>A tag is what a provider writes in front of a name ("EN - ", "[US] ", "TOP | "). "Still tagged"
counts rows where it is still there after the hub cleaned the name. "Matched by another name" counts titles where
the name used to match copies together isn't the name on the card. A tag left in a name is only how it reads: adult
titles are dropped from every row by their raw name and category (hub/adultcontent.py), tag or not.</p>
{_cleaning(report, names)}
<h2>Tags</h2><p class=dim>The tags left in the most names come first.</p>{_tags(report, names)}
<h2>Categories</h2>{_categories(report, names)}
<h2>Shown name and matched name</h2>{_examples(report, names)}</div>"""


def _health_html(h: Hub, csrf: str) -> str:
    view = playlistsview.health(h)
    if not view["providers"]:
        return _empty("Add one under Providers and logins: its name, its address and a login.", "No IPTV provider yet")
    card = iptvread_html.card(h, csrf)
    cards = "".join(draw.provider_card(p) for p in view["providers"])
    return (f"{draw.tiles(view)}{draw.attention(view)}"
            f"{ui.section('Providers', 'grade, streams, coverage and addresses for each')}"
            f"<div class=pl-grid>{cards}</div>"
            f"{draw.playing(view)}{ui.section('Lists and guide', 'read every provider again now')}"
            f"<div class=card>{card}</div>")


def _level(h: Hub) -> str | None:
    """The chip next to the page title: the same answer as the menu badge."""
    got = playlistsview.badge(h)
    return got[1] if got else ("ok" if iptvplay.providers(h) else None)


def _coverage_html(h: Hub) -> str:
    report = h.tv_catalog.playlist_report()
    if not report:
        return _empty()
    providers = iptvplay.providers(h)
    names = {p["id"]: p["name"] for p in providers}
    order = [p["id"] for p in providers]
    return (f"<p class=dim>Every title the providers carry, and who carries it, from the last read of each list. A "
            f"provider with few titles of its own adds little; one with many is worth keeping.</p>"
            f"<h2>Who carries what</h2>"
            f"<div class=card style='padding:14px 16px'>{draw.overlap(report, names, order)}</div>"
            f"<h2>Providers side by side</h2>{_providers(report, names)}"
            f"<h2>How each list is processed</h2><p class=dim>Each provider's rows go through the same steps; each bar "
            f"is the count after that step against what was read.</p>"
            f"{draw.funnel(pipeline.view(h.db, report), names)}")


def _providers_tab(h: Hub, csrf: str) -> str:
    return ("<p class=dim>One provider is one IPTV service: its name, its addresses and every login you have with it. "
            "Open one to change it. Passwords are saved in the hub's vault and never shown again.</p>"
            f"<div class=card>{_iptv_section_html(h, csrf)}</div>")


TABS = (("health", "Health"), ("providers", "Providers and logins"), ("coverage", "Who carries what"),
        ("names", "Names and categories"), ("find", "Find and test"), ("grades", "Grades"))
# Tab names from before Dec 23 2026, kept so old links and bookmarks still open the right view.
OLD_TABS = {"overview": "names", "pipeline": "coverage", "test": "find"}


def _href(tab: str, q: str = "") -> str:
    from urllib.parse import quote

    if tab == "health":
        return "/admin/playlists"
    return f"/admin/playlists?tab={tab}" + (f"&q={quote(q)}" if q and tab == "find" else "")


def _tabs(active: str, q: str = "") -> str:
    return ui.tabs([(_href(tab, q), word) for tab, word in TABS], _href(active, q))


def _copy_cells(kind: str, copies: list[dict[str, Any]]) -> list[str]:
    e = html.escape

    def lines(values: list[str]) -> str:
        return "<br>".join(values)

    if not copies:
        return ["<span class=s>Not carried</span>"] + [""] * 5
    written = lines([e(str(c.get("name") or "")) for c in copies])
    category = lines([e(str(c.get("category") or "–")) for c in copies])
    quality = lines([e(" ".join(str(x) for x in (c.get("quality"), c.get("language")) if x) or "–") for c in copies])
    if kind == "live":
        guide = lines([e(str(c.get("guide_id") or "none")) for c in copies])
        programmes = lines([(f"{_n(c.get('programmes'))}" if c.get("programmes") else "<span class=s>none</span>")
                            + (f" <span class=s>· catch-up {c['catchup_days']} d</span>"
                               if c.get("catchup_days") else "")
                            for c in copies])
        return [f"{len(copies)}", written, category, quality, guide, programmes]
    tmdb = lines([e(str(c.get("tmdb") or "none"))
                  + (f" <span class=s>{e(str(c['year']))}</span>" if c.get("year") else "") for c in copies])
    art = lines([e(", ".join(c.get("art") or []) or "none") for c in copies])
    return [f"{len(copies)}", written, category, quality, tmdb, art]


def _auto_html(stats: dict[str, Any], csrf: str) -> str:
    """The sure rule's tally above the Find box: how many look-alikes the hub combined itself, and how many wait."""
    e = html.escape
    auto, left = int(stats.get("auto") or 0), stats.get("left")
    latest = ", ".join(e(str(r.get("title") or "")) + (f" ({e(str(r['year']))})" if r.get("year") else "")
                       for r in stats.get("latest") or [])
    words = (f"<b>{auto:,}</b> look-alike {'title' if auto == 1 else 'titles'} combined by the hub on its own (same "
             f"name and year, nothing contradicting it)" + (f", latest {latest}" if latest else "") + ". ")
    if left is not None:
        words += (f"<b>{left:,}</b> {'pair is' if left == 1 else 'pairs are'} left to decide: the model looks at "
                  "them after each list read, and the doubtful ones show a Combine button below. ")
    button = (f"<form method=post action=/admin/playlists/settle class=inline>{_hidden(csrf, '', '')}"
              f"<button class=ghost2>Combine the sure ones now</button></form>")
    return (f"<div class=pl-auto>{words}<span class=s>Each one can be undone with Separate.</span> {button}</div>")


def _find_html(found: dict[str, Any], kind: str, csrf: str, auto: dict[str, Any] | None = None) -> str:
    e = html.escape
    q = found.get("query") or ""
    opts = "".join(f"<option value='{k}'{' selected' if k == kind else ''}>{w}</option>"
                   for k, w in (("", "Everything"), ("movie", "Films"), ("series", "Series"), ("live", "Channels")))
    form = (f"<form method=get action=/admin/playlists class=fform style='margin:0 0 14px'>"
            f"<input type=hidden name=tab value=find><label for=labq class=dim>Find a film, series or channel</label>"
            f"<input id=labq name=q value='{e(q)}' placeholder='Gladiator, ESPN, The Office…' autofocus "
            f"minlength=2>"
            f"<select name=kind aria-label=Kind>{opts}</select><button>Find</button></form>")
    if auto is not None:
        form = _auto_html(auto, csrf) + form
    if len(q) < 2:
        return form + ("<p class=dim>Type at least two letters. Every provider is shown for each title, "
                       "carrying it or not.</p>")
    if not found["results"]:
        return form + f"<p class=dim>Nothing in the folded catalog matches {e(q)}.</p>"
    out = [form]
    if found.get("plex") is False:
        out.append("<p class=dim>Plex didn't answer in time, so only the IPTV providers are shown.</p>")
    ids = {r["id"]: r for r in found["results"]}
    order = {r["id"]: i for i, r in enumerate(found["results"])}
    for r in found["results"]:
        out.append(_result_html(r, ids, order, q, kind, csrf))
    if found.get("more"):
        out.append(f"<p class=dim>And {found['more']} more. Type more of the name to narrow it.</p>")
    return "".join(out)


def _hidden(csrf: str, q: str, kind: str, **values: Any) -> str:
    e = html.escape
    fields = {"csrf": csrf, "q": q, "kind": kind, **values}
    return "".join(f"<input type=hidden name={k} value='{e(str(v))}'>" for k, v in fields.items() if v is not None)


def _result_html(r: dict[str, Any], ids: dict[str, dict[str, Any]], order: dict[str, int], q: str, kind: str,
                 csrf: str) -> str:
    """One title: a line per source (each provider and Plex), its copies summed up and opened on a click."""
    e = html.escape
    live = r["kind"] == "live"
    plex_only = str(r["id"]).startswith(titlelab.PLEX + ":")
    sources = [p for p in r["providers"] if p["copies"]]
    missing = [p for p in r["providers"] if not p["copies"]]
    year = f" ({e(str(r['year']))})" if r.get("year") else ""
    n = len(r["providers"])
    test = "" if plex_only else (
        f"<form method=post action=/admin/playlists/test class=inline style='margin-left:8px'>"
        f"{_hidden(csrf, '', '', id=r['id'])}<button class=ghost2>Test on every provider</button></form>")
    folded = sum(max(0, len(p["copies"]) - 1) for p in sources)
    fold_word = f" · {folded} extra {'copy' if folded == 1 else 'copies'} folded in" if folded else ""
    head = (f"<h3>{e(str(r['title']))}{year} <span class=dim style='font-weight:400'>{e(r['kind_word'])} · "
            f"in {r['carried_by']} of {n} sources{fold_word}</span>{test}</h3>")
    rows = []
    for p in sources:
        summ = titlelab.summary(p["copies"])
        label = f"<b>{e(p['name'])}</b>" + (" <span class=tag>Main</span>" if p.get("main") else "") + (
            " <span class=tag>Library</span>" if p.get("plex") else "")
        ident = ""
        if live:
            gids = sorted({str(c.get("guide_id")) for c in p["copies"] if c.get("guide_id")})
            ident = e(", ".join(gids) or "no guide id")
        else:
            tmdbs = sorted({str(c.get("tmdb")) for c in p["copies"] if c.get("tmdb")})
            ident = e(", ".join(tmdbs) or "no TMDB id")
        cats = sorted({str(c.get("category")) for c in p["copies"] if c.get("category")})
        lines = []
        for c in p["copies"]:
            bits = " · ".join(e(str(x)) for x in (c.get("quality"), c.get("language"),
                                                    c.get("year") if not live else None) if x)
            sep = ""
            if not p.get("plex") and not plex_only and c.get("stream_id") is not None and r["copies"] > 1:
                sep = (f"<form method=post action=/admin/playlists/separate class=inline>"
                       f"{_hidden(csrf, q, kind, id=r['id'], provider=p['id'], stream_id=c['stream_id'])}"
                       f"<button class=ghost2 title='This copy is a different title'>Separate</button></form>")
            lines.append(f"<li>{e(str(c.get('name') or ''))} <span class=s>{bits}</span> {sep}</li>")
        count = len(p["copies"])
        what = (f"<details><summary>{count} copies</summary><ul class=pl-copies>{''.join(lines)}</ul></details>"
                if count > 1 else f"<ul class=pl-copies>{''.join(lines)}</ul>")
        rows.append([label, what, e(", ".join(summ["qualities"]) or "–"), e(", ".join(summ["languages"]) or "–"),
                     ident, e(", ".join(cats[:3]) + (" …" if len(cats) > 3 else "") or "–")])
    table = _table(["Source", "Copies", "Quality", "Language", "Guide id" if live else "TMDB id", "Category"], rows)
    not_in = (f"<p class=dim>Not in {e(', '.join(p['name'] for p in missing))}.</p>" if missing else "")
    twins = []
    for other_id in r.get("twins") or []:
        other = ids.get(other_id)
        if not other or order.get(other_id, 0) < order.get(r["id"], 0):
            continue  # each pair once, on the first of the two on the page
        oyear = f" ({e(str(other['year']))})" if other.get("year") else ""
        # The title with more copies keeps its id and name; the other folds into it.
        keep, drop = (r["id"], other_id) if r["copies"] >= other["copies"] else (other_id, r["id"])
        twins.append(f"<div class=pl-twin>Looks like the same {e(r['kind_word'].lower())} as <b>"
                     f"{e(str(other['title']))}{oyear}</b> ({other['copies']} "
                     f"{'copy' if other['copies'] == 1 else 'copies'}). "
                     f"<form method=post action=/admin/playlists/combine class=inline>"
                     f"{_hidden(csrf, q, kind, keep=keep, other=drop)}"
                     f"<button>Combine into one</button></form> <span class=s>Nothing is deleted; Separate undoes "
                     f"it, and the TVs and phones show one card.</span></div>")
    return head + "".join(twins) + table + not_in


_FIND_STYLE = """<style>
.pl-copies{margin:0;padding-left:16px}.pl-copies li{margin:2px 0}.pl-copies form{display:inline;margin-left:6px}
.pl-copies button{padding:1px 8px;font-size:12px;min-height:0}
details summary{cursor:pointer;color:var(--accent,#7aa7ff)}
.pl-auto{margin:0 0 14px;padding:10px 14px;border-radius:10px;background:rgba(60,160,120,.08);
border:1px solid rgba(60,160,120,.30)}.pl-auto form{display:inline;margin-left:6px}
.pl-twin{margin:6px 0 10px;padding:8px 12px;border-radius:10px;background:rgba(255,190,60,.10);
border:1px solid rgba(255,190,60,.35)}.pl-twin form{display:inline;margin:0 6px}
</style>"""


def _ms(value: Any) -> str:
    return f"{_int(value) / 1000:.1f} s" if value is not None else ""


def _test_html(h: Hub, item_id: str) -> str:
    """The results of the last stream test of one title, wrapped in a div the page refreshes while it runs."""
    e = html.escape
    got = streamtest.last(h, item_id) if item_id else None
    running = streamtest.running() == item_id and bool(item_id)
    if not item_id:
        return ("<div class=card style='padding:16px'><p class=dim style='margin:0'>Find a title above and press Test "
                "on every provider. The hub plays each provider's copy for 10 seconds "
                "(15 for a channel) on a free login, one at a time, and measures it. A login someone is using is "
                "never taken.</p></div>")
    if not got:
        return "<div class=card style='padding:16px'><p class=dim style='margin:0'>No test of this title yet.</p></div>"
    rows = []
    for r in got.get("results") or []:
        state = r.get("state")
        if state == "waiting":
            verdict = "<span class=s>waiting</span>"
        elif state == "playing":
            verdict = "<span class=pill-warn>playing…</span>"
        elif r.get("ok"):
            slow = _int(r.get("first_ms")) > 3000 or (r.get("stalls") or 0) > 1 or (r.get("speed") or 9) < 0.95
            verdict = "<span class=pill-warn>Plays, slowly</span>" if slow else "<span class=pill-ok>Plays</span>"
        elif state == "busy":
            verdict = f"<span class=s>{e(str(r.get('why') or 'busy'))}</span>"
        else:
            verdict = f"<span class=pill-miss>{e(str(r.get('why') or 'failed'))}</span>"
        pic = " ".join(str(x) for x in (
            f"{r['width']}x{r['height']}" if r.get("height") else "", r.get("codec") or "",
            f"{r['fps']} fps" if r.get("fps") else "", r.get("audio") or "") if x)
        label = f"<div class=s>{e(str(r['label']))}</div>" if r.get("label") else ""
        login = f"login {e(str(r['login']))}" if r.get("login") else ""
        rate = f"{_int(r.get('kbps')) / 1000:.1f} Mb/s" if r.get("kbps") else ""
        speed = f"{r['speed']}x" if r.get("speed") else ""
        stalls = "" if r.get("stalls") is None else str(r["stalls"])
        rows.append([f"<b>{e(str(r.get('provider_name') or r.get('provider')))}</b><div class=s>{login}</div>",
                     f"{e(str(r.get('name') or ''))}{label}", _ms(r.get("opened_ms")), _ms(r.get("first_ms")),
                     e(pic), rate, speed, stalls, verdict])
    when = "Testing now…" if running else f"Tested {ago(got.get('at'))}"
    head = ["Provider", "Copy", "Opened", "First picture", "Picture", "Bitrate", "Read speed",
            "Stalls" if got.get("kind") == "live" else "", "Result"]
    return (f"<div id=streamtest data-running={1 if running else 0}><p class=dim>{e(str(got.get('title') or ''))} · "
            f"{when}. Opened: the provider answered and the stream could be read. First picture: what a person "
            f"waits for. Read speed under 1x means a live channel falls behind.</p>{_table(head, rows)}</div>")


_POLL = """<script>(function(){var el=document.getElementById('streamtest');
if(!el||el.getAttribute('data-running')!=='1')return;
var t=setInterval(function(){fetch('/admin/playlists/test?id='+encodeURIComponent(%s),{credentials:'same-origin'})
.then(function(r){if(!r.ok){clearInterval(t);return null}return r.text()}).then(function(x){if(!x)return;
var d=document.createElement('div');d.innerHTML=x;var n=d.querySelector('#streamtest');if(!n)return;
el.innerHTML=n.innerHTML;if(n.getAttribute('data-running')!=='1')clearInterval(t)}).catch(function(){})},2500)})()</script>"""


def _share_pct(v: Any) -> str:
    return f"{round(v * 100)}%" if v is not None else ""


def _grades_html(h: Hub, csrf: str) -> str:
    e = html.escape
    busy = provgrade.sampling() or bool(streamtest.running())
    off = " disabled" if busy else ""
    head = (f"<div class=row style='border:0'><div class=dim>Grades come from real plays in the last 7 days: every "
            f"stream test adds to them, and each night at 4 AM, when nobody is watching, the hub plays a few titles "
            f"that several providers carry ({provgrade.SAMPLE_LIVE} channels, {provgrade.SAMPLE_FILMS} films). A "
            f"login in use is never taken.{' A sample check is running now.' if busy else ''}</div>"
            f"<form method=post action=/admin/playlists/sample class=inline><input type=hidden name=csrf value={csrf}>"
            f"<button{off} style='white-space:nowrap'>Run a sample check now</button></form></div>")
    rows = []
    hist = h.db.kv_get(streamtest.KV_HISTORY) or {}
    hist = hist if isinstance(hist, dict) else {}
    now = time.time()
    for g in provgrade.grades(h, now=now):
        letter = g.get("grade") or "–"
        cls = {"A": "pill-ok", "B": "pill-ok", "C": "pill-warn", "D": "pill-warn", "F": "pill-miss"}.get(letter, "dim")
        why = e(str(g.get("why") or (f"score {g['score']}" if g.get("score") is not None else "")))
        if not g["reachable"] and g.get("address_why"):
            why = f"no address answering: {e(str(g['address_why']))}"
        start = f"{g['median_start_ms'] / 1000:.1f} s" if g.get("median_start_ms") is not None else ""
        tag = " <span class=tag>Main</span>" if g["main"] else ""
        rows.append([f"<b>{e(g['name'])}</b>{tag}<div class=s>last test {ago(g.get('last_at'))}</div>",
                     f"<span class={cls} style='font-size:15px'>{letter}</span><div class=s>{why}</div>",
                     f"<div style='min-width:150px'>"
                     f"{draw.spark(playlistsview.trend(list(hist.get(g['id']) or []), now=now), width=160)}</div>",
                     f"{g['played']} of {g['plays']}", start, _share_pct(g.get("hd_share")),
                     str(g.get("mislabelled") or 0), _share_pct(g.get("steady_share"))])
    legend = ("<p class=dim>The line is the score at the end of each of the last 14 days (dashed: a B). A grade needs "
              f"{provgrade.MIN_PLAYS} plays in 7 days.</p>")
    return head + _table(["Provider", "Grade", "14 days", "Played", "Median start", "1080p or better", "Mislabelled",
                          "Live without a stall"], rows) + legend


@pages.post("/admin/playlists/sample")
async def start_sample_check(request: Request, h: Hub = Depends(hub)) -> Response:
    from urllib.parse import quote

    claims, _form = await _form_session(request, h)
    if provgrade.sampling() or streamtest.running():
        msg = "A test is already running."
    else:
        asyncio.get_running_loop().create_task(provgrade.sample_check(h))
        msg = "Sample check started. It takes a few minutes; the grades update as each title is played."
    h.db.log("admin.stream_sample", "ok", person_id=claims.get("per"), device_id=claims.get("dev"), source="web")
    return RedirectResponse(f"/admin/playlists?tab=grades&m={quote(msg)}", status_code=303)


@pages.post("/admin/playlists/test")
async def start_stream_test(request: Request, h: Hub = Depends(hub)) -> Response:
    from urllib.parse import quote

    claims, form = await _form_session(request, h)
    item_id = str(form.get("id") or "")[:120]
    if streamtest.running():
        msg = "A stream test is already running. Its results show here as they come."
        item_id = streamtest.running() or item_id
    else:
        asyncio.get_running_loop().create_task(streamtest.run(h, item_id))
        await asyncio.sleep(0.05)  # the first result row is written before the page opens
        msg = "Testing each provider's copy now, one at a time."
    h.db.log("admin.stream_test", "ok", person_id=claims.get("per"), device_id=claims.get("dev"),
             target=item_id, source="web")
    return RedirectResponse(f"/admin/playlists?tab=test&id={quote(item_id)}&m={quote(msg)}", status_code=303)


PLEX_WAIT_S = 1.5


async def _plex_rows(h: Hub, q: str, kind: str) -> list[dict[str, Any]] | None | bool:
    """Plex's films and shows for the Find tab: None when Plex is off or not asked, False when it didn't answer in
    time (the page says so), else its rows."""
    if len(q) < 2 or kind == "live" or not getattr(h.plex, "enabled", False):
        return None
    try:
        return await asyncio.wait_for(h.plex.search_with_ids(q, limit=30), PLEX_WAIT_S)
    except Exception:  # noqa: BLE001 - a slow or broken Plex leaves the providers on the page
        return False


def _back(form: Any, msg: str) -> RedirectResponse:
    from urllib.parse import quote

    q = str(form.get("q") or "")[:80]
    kind = str(form.get("kind") or "")
    kind = kind if kind in titlelab.KIND_WORDS else ""
    return RedirectResponse(f"/admin/playlists?tab=find&q={quote(q)}&kind={kind}&m={quote(msg)}", status_code=303)


@pages.post("/admin/playlists/combine")
async def combine_titles(request: Request, h: Hub = Depends(hub)) -> Response:
    """Fold a title the matcher kept apart into another (iptvcanon.merge: saved as an override, nothing deleted)."""
    claims, form = await _form_session(request, h)
    keep, other = str(form.get("keep") or "")[:120], str(form.get("other") or "")[:120]
    done = await asyncio.to_thread(iptvcanon.merge, h.db, [keep, other]) if keep and other and keep != other else {}
    h.db.log("admin.catalog_combine", "ok" if done else "error", person_id=claims.get("per"),
             device_id=claims.get("dev"), target=f"{keep}+{other}", source="web")
    ok = ("Combined into one title. It shows as one here within a minute, and on the TVs and phones from their "
          "next catalog read.")
    return _back(form, ok if done else "Couldn't combine those: one of them has changed since the page opened.")


@pages.post("/admin/playlists/settle")
async def settle_sure_now(request: Request, h: Hub = Depends(hub)) -> Response:
    """Run the sure rule now instead of after the next list read."""
    claims, form = await _form_session(request, h)
    n = await asyncio.to_thread(iptvcanon.settle_sure, h.db)
    h.db.log("admin.catalog_settle", "ok", person_id=claims.get("per"), device_id=claims.get("dev"),
             target=str(n), source="web")
    return _back(form, f"Combined {n} more look-alike {'title' if n == 1 else 'titles'}." if n
                 else "Nothing more is sure enough to combine on its own.")


@pages.post("/admin/playlists/separate")
async def separate_copy(request: Request, h: Hub = Depends(hub)) -> Response:
    """Take one provider copy out of a folded title (iptvcanon.split), for a copy that is a different film."""
    claims, form = await _form_session(request, h)
    item_id = str(form.get("id") or "")[:120]
    provider, stream_id = str(form.get("provider") or "")[:80], str(form.get("stream_id") or "")[:80]
    done = (await asyncio.to_thread(iptvcanon.split, h.db, item_id, provider, stream_id)
            if item_id and provider and stream_id else {})
    h.db.log("admin.catalog_separate", "ok" if done else "error", person_id=claims.get("per"),
             device_id=claims.get("dev"), target=f"{item_id}:{provider}", source="web")
    return _back(form, "Separated. That copy is its own title now." if done
                 else "Couldn't separate that copy: the title has changed since the page opened.")


@pages.get("/admin/playlists/test")
async def stream_test_results(request: Request, h: Hub = Depends(hub)) -> Response:
    _home_only(request, h)
    if not _session(request, h):
        return HTMLResponse("", status_code=401, headers=_headers())
    body = await asyncio.to_thread(_test_html, h, (request.query_params.get("id") or "")[:120])
    return HTMLResponse(body, headers=_headers())


@pages.get("/admin/playlists")
async def playlists_page(request: Request, h: Hub = Depends(hub)) -> Response:
    _home_only(request, h)
    claims = _session(request, h)
    if not claims:
        return HTMLResponse(_login_page(), headers=_headers())
    tab = request.query_params.get("tab") or "health"
    tab = OLD_TABS.get(tab, tab)
    tab = tab if tab in dict(TABS) else "health"
    q = (request.query_params.get("q") or "").strip()[:80]
    m = request.query_params.get("m")
    csrf = _csrf(claims)
    if tab == "find":
        import json

        kind = request.query_params.get("kind") or ""
        kind = kind if kind in titlelab.KIND_WORDS else ""
        item_id = (request.query_params.get("id") or streamtest.running() or "")[:120]
        found, plex = await asyncio.gather(asyncio.to_thread(titlelab.find, h, q, kind=kind or None),
                                           _plex_rows(h, q, kind))
        if plex is False:
            found["plex"] = False
        else:
            titlelab.add_plex(found, plex, kind=kind or None)
        titlelab.pair_twins(found)
        auto = await asyncio.to_thread(iptvcanon.auto_stats, h.db)
        body = _FIND_STYLE + _find_html(found, kind, csrf, auto)
        if item_id:
            results = await asyncio.to_thread(_test_html, h, item_id)
            body = (f"<h2>Stream test</h2>{results}" + _POLL % json.dumps(item_id).replace("<", "\\u003c")
                    + f"<h2>Find another title</h2>{body}")
        else:
            body += await asyncio.to_thread(_test_html, h, "")
    elif tab == "coverage":
        body = await asyncio.to_thread(_coverage_html, h)
    elif tab == "grades":
        body = await asyncio.to_thread(_grades_html, h, csrf)
    elif tab == "providers":
        body = await asyncio.to_thread(_providers_tab, h, csrf)
    elif tab == "names":
        building = h.tv_catalog.playlist_report_soon()
        body = await asyncio.to_thread(_body, h, building)
    else:
        body = await asyncio.to_thread(_health_html, h, csrf)
    level = await asyncio.to_thread(_level, h)
    return HTMLResponse(_page("Playlists", f"""
{_nav("/admin/playlists", h)}{draw.STYLE}
{ui.head("Playlists", "Every IPTV provider: is it working, who is watching, what it carries, and how the hub "
         "cleans and matches it.", flash=m, level=level)}
{_tabs(tab, q)}{body}"""), headers=_headers())
