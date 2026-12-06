"""The Playlists page of the hub web page: every provider side by side, and what the hub's cleaners make of them.

Read-only. It draws the report `hub/playlists.py` counted at the end of the last provider read (never the lists
themselves), so it opens at once however big the library is. Hiding, renaming and regrouping come later, as
rules; this page is where a grown-up sees what there is to fix first.
"""

from __future__ import annotations

import html
from typing import Any

import asyncio

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import iptvplay, pipeline, provgrade, streamtest, titlelab
from ..state import Hub
from .admin_health import ago
from . import iptvread_html
from .admin_web import _csrf, _form_session, _headers, _home_only, _login_page, _nav, _page, _session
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
    return _table(["Provider", "Channels shown with a tag", "Films shown with a tag", "Series shown with a tag",
                   "Films named differently for matching", "Series named differently for matching"], rows)


def _overlap(report: dict[str, Any], names: dict[str, str]) -> str:
    e = html.escape
    out = []
    for kind, word in KIND_WORDS.items():
        rows = []
        for row in (report.get("overlap") or {}).get(kind) or []:
            who = " + ".join(e(names.get(pid, pid)) for pid in row.get("providers") or [])
            only = " only" if len(row.get("providers") or []) == 1 else ""
            rows.append([f"{who}{only}", _n(row.get("count"))])
        by = "by folded name" if kind == "live" else "by TMDB id (rows without one aren't counted)"
        out.append(f"<h3>{word} <span class=dim style='font-weight:400'>{by}</span></h3>"
                   + _table(["Carried by", word], rows))
    return "".join(out)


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


def _body(h: Hub, building: bool) -> str:
    report = h.tv_catalog.playlist_report()
    names = {p["id"]: p["name"] for p in iptvplay.providers(h)}
    if not report:
        wait = ("The hub counts the playlists in the background, about a minute after a provider is first read. "
                "Reload the page shortly. With no provider added yet under Watching there is nothing to count.")
        return f"<div class=card style='padding:18px 16px'><p class=dim style='margin:0'>{wait}</p></div>"
    note = " A newer count is being made now; reload in a minute." if building else ""
    took = html.escape(str(report.get("took_s")))
    return f"""<p class=dim>Counted {ago(report.get('built_at'))} in {took} s, from the lists the hub last read.
Nothing on this page changes what the TVs or phones show.{note}</p>
<h2>Providers</h2>{_providers(report, names)}
<h2>How well names are cleaned</h2>
<p class=dim>A tag is what a provider writes in front of a name ("EN - ", "[US] ", "TOP | "). "Shown with a tag"
counts rows where it is still there after the hub cleaned the name. "Named differently for matching" counts titles
where the name used to match copies together isn't the name on the card.</p>{_cleaning(report, names)}
<h2>Tags</h2><p class=dim>The tags left in the most names come first.</p>{_tags(report, names)}
<h2>Who carries what</h2>{_overlap(report, names)}
<h2>Categories</h2>{_categories(report, names)}
<h2>Shown name and matched name</h2>{_examples(report, names)}"""


TABS = (("overview", "Overview"), ("pipeline", "How lists are processed"), ("find", "One title everywhere"),
        ("test", "Stream test"), ("grades", "Provider grades"))


def _tabs(active: str, q: str = "") -> str:
    from urllib.parse import quote

    out = []
    for tab, word in TABS:
        href = "/admin/playlists" + ("" if tab == "overview" else f"?tab={tab}" + (f"&q={quote(q)}" if q else ""))
        cls = "btn small" if tab == active else "btn light small"
        out.append(f"<a class='{cls}' href='{href}'{' aria-current=page' if tab == active else ''}>{word}</a>")
    return f"<div style='display:flex;gap:6px;flex-wrap:wrap;margin:14px 0'>{''.join(out)}</div>"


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


def _find_html(found: dict[str, Any], kind: str, csrf: str) -> str:
    e = html.escape
    q = found.get("query") or ""
    opts = "".join(f"<option value='{k}'{' selected' if k == kind else ''}>{w}</option>"
                   for k, w in (("", "Everything"), ("movie", "Films"), ("series", "Series"), ("live", "Channels")))
    form = (f"<form method=get action=/admin/playlists class=fform style='margin:0 0 14px'>"
            f"<input type=hidden name=tab value=find><label for=labq class=dim>Find a film, series or channel</label>"
            f"<input id=labq name=q value='{e(q)}' placeholder='Gladiator, ESPN, The Office…' autofocus "
            f"minlength=2>"
            f"<select name=kind aria-label=Kind>{opts}</select><button>Find</button></form>")
    if len(q) < 2:
        return form + ("<p class=dim>Type at least two letters. Every provider is shown for each title, "
                       "carrying it or not.</p>")
    if not found["results"]:
        return form + f"<p class=dim>Nothing in the folded catalog matches {e(q)}.</p>"
    out = [form]
    n = len(found["providers"])
    for r in found["results"]:
        live = r["kind"] == "live"
        head = ["Provider", "Copies", "As they write it", "Category", "Quality, language",
                "Guide id" if live else "TMDB id", "Programmes now" if live else "Artwork"]
        rows = [[f"<b>{e(p['name'])}</b>" + (" <span class=tag>Main</span>" if p["main"] else "")]
                + _copy_cells(r["kind"], p["copies"]) for p in r["providers"]]
        year = f" ({e(str(r['year']))})" if r.get("year") else ""
        test = (f"<form method=post action=/admin/playlists/test class=inline style='margin-left:8px'>"
                f"<input type=hidden name=csrf value={csrf}><input type=hidden name=id value='{e(r['id'])}'>"
                f"<button class=ghost2>Test on every provider</button></form>")
        out.append(f"<h3>{e(str(r['title']))}{year} <span class=dim style='font-weight:400'>{e(r['kind_word'])} · "
                   f"carried by {r['carried_by']} of {n} providers · {r['copies']} "
                   f"{'copy' if r['copies'] == 1 else 'copies'} folded into one card</span>{test}</h3>"
                   + _table(head, rows))
    if found.get("more"):
        out.append(f"<p class=dim>And {found['more']} more. Type more of the name to narrow it.</p>")
    return "".join(out)


def _ms(value: Any) -> str:
    return f"{_int(value) / 1000:.1f} s" if value is not None else ""


def _test_html(h: Hub, item_id: str) -> str:
    """The results of the last stream test of one title, wrapped in a div the page refreshes while it runs."""
    e = html.escape
    got = streamtest.last(h, item_id) if item_id else None
    running = streamtest.running() == item_id and bool(item_id)
    if not item_id:
        return ("<div class=card style='padding:16px'><p class=dim style='margin:0'>Find a title under One title "
                "everywhere and press Test on every provider. The hub plays each provider's copy for 10 seconds "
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


_STEPS = (("read", "Read"), ("cleaned", "Names cleaned"), ("matched", "Matched"), ("folded", "Folded into cards"),
          ("shown", "Shown with"))


def _pipeline_html(h: Hub) -> str:
    e = html.escape
    report = h.tv_catalog.playlist_report()
    if not report:
        return _body(h, False)
    names = {p["id"]: p["name"] for p in iptvplay.providers(h)}
    out = ["<p class=dim>Every provider's rows go through the same steps. Each box is the count after that step, "
           "from the last read and the last fold; under it, what changed it. The Overview tab has the tags and "
           "categories behind the cleaning.</p>"]
    for p in pipeline.view(h.db, report):
        rows = []
        for k in p["kinds"]:
            cells = [f"<b>{k['word']}</b>"]
            for key, _word in _STEPS:
                cells.append(f"<div style='font-size:18px;font-weight:600'>{_n(k[key])}</div>"
                             f"<div class=s>{e(k[key + '_note'])}</div>")
            rows.append(cells)
        tag = " <span class=tag>Main</span>" if p["main"] else ""
        out.append(f"<h3>{e(names.get(p['id'], p['id']))}{tag} <span class=dim style='font-weight:400'>read "
                   f"{ago(p.get('fetched_at'))}</span></h3>" + _table([""] + [w for _k, w in _STEPS], rows))
    examples = _examples(report, names)
    out.append(f"<h3>Shown name and matched name</h3>{examples}")
    return "".join(out)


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
            f"<button{off}>Run a sample check now</button></form></div>")
    rows = []
    for g in provgrade.grades(h):
        letter = g.get("grade") or "–"
        cls = {"A": "pill-ok", "B": "pill-ok", "C": "pill-warn", "D": "pill-warn", "F": "pill-miss"}.get(letter, "dim")
        why = e(str(g.get("why") or (f"score {g['score']}" if g.get("score") is not None else "")))
        if not g["reachable"] and g.get("address_why"):
            why = f"no address answering: {e(str(g['address_why']))}"
        start = f"{g['median_start_ms'] / 1000:.1f} s" if g.get("median_start_ms") is not None else ""
        tag = " <span class=tag>Main</span>" if g["main"] else ""
        rows.append([f"<b>{e(g['name'])}</b>{tag}<div class=s>last test {ago(g.get('last_at'))}</div>",
                     f"<span class={cls} style='font-size:15px'>{letter}</span><div class=s>{why}</div>",
                     f"{g['played']} of {g['plays']}", start, _share_pct(g.get("hd_share")),
                     str(g.get("mislabelled") or 0), _share_pct(g.get("steady_share"))])
    return head + _table(["Provider", "Grade", "Played", "Median start", "1080p or better", "Mislabelled",
                          "Live without a stall"], rows)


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
    tab = request.query_params.get("tab") or "overview"
    tab = tab if tab in dict(TABS) else "overview"
    q = (request.query_params.get("q") or "").strip()[:80]
    m = request.query_params.get("m")
    flash = f"<div class=flash>{html.escape(m)}</div>" if m else ""
    if tab == "find":
        kind = request.query_params.get("kind") or ""
        kind = kind if kind in titlelab.KIND_WORDS else ""
        found = await asyncio.to_thread(titlelab.find, h, q, kind=kind or None)
        body = _find_html(found, kind, _csrf(claims))
    elif tab == "pipeline":
        body = await asyncio.to_thread(_pipeline_html, h)
    elif tab == "grades":
        body = await asyncio.to_thread(_grades_html, h, _csrf(claims))
    elif tab == "test":
        import json

        item_id = (request.query_params.get("id") or streamtest.running() or "")[:120]
        body = await asyncio.to_thread(_test_html, h, item_id) + _POLL % json.dumps(item_id).replace("<", "\\u003c")
    else:
        building = h.tv_catalog.playlist_report_soon()
        card = await asyncio.to_thread(iptvread_html.card, h, _csrf(claims), open_=True)
        body = f"<div class=card style='margin-top:12px'>{card}</div>{_body(h, building)}"
    return HTMLResponse(_page("Playlists", f"""
{_nav("/admin/playlists", h)}
<h1>Playlists</h1><div class=dim>Every provider side by side, and what the hub makes of their names</div>
{flash}{_tabs(tab, q)}{body}"""), headers=_headers())
