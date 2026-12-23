"""App metrics: every app sends its events here, admins read trends and problems (hub/metrics.py).

- `POST /v1/metrics` takes a batch from any signed-in app (a TV, a phone, the house iPhone app). Who sent it comes
  from the sign-in, never from the body.
- `GET /v1/diagnostics/metrics` is the summary (tiles, apps, a 30-day trend, top problems, slow steps, screens,
  devices) plus the AI summary. Admins only; an AI connection over the hub's MCP reads it like any hub read.
- `GET /v1/diagnostics/metrics/events` lists events (filter by kind, app, problem, device or words), with stacks.
- `/admin/metrics` is the same on the hub web page.
"""

from __future__ import annotations

import html
import json
import time
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from ..metrics import APPS, MAX_BATCH
from ..state import Hub
from .deps import Caller, caller, error, hub

router = APIRouter(tags=["metrics"])
pages = APIRouter(tags=["admin-web"], include_in_schema=False)
e = html.escape


class Batch(BaseModel):
    app: str = Field(max_length=20)
    version: str | None = Field(default=None, max_length=40)
    build: str | None = Field(default=None, max_length=20)
    os: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=60)
    session: str | None = Field(default=None, max_length=40)
    events: list[dict[str, Any]] = Field(default_factory=list, max_length=MAX_BATCH)


def _device(c: Caller) -> str | None:
    if c.subject.tv and c.subject.tv_id:
        return c.subject.tv_id
    return (c.device or {}).get("id")


@router.post("/v1/metrics")
async def take(body: Batch, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """{app, version, build?, os?, model?, session?, events:[{t, kind, name, ms?, ok?, code?, msg?, stack?, attrs?}]}
    -> {ok, kept, dropped}. An app that gets an error keeps its batch and tries again later."""
    if body.app not in APPS or body.app == "hub":
        raise error(400, "bad_app", "Unknown app")
    version = body.version if not body.build else f"{body.version or ''} ({body.build})".strip()
    import asyncio

    uses = [e for e in body.events if isinstance(e, dict) and e.get("kind") == "use"]
    others = [e for e in body.events if not (isinstance(e, dict) and e.get("kind") == "use")]
    learned = _learn(h, c, uses) if uses else 0
    got = await asyncio.to_thread(
        h.metrics.ingest, app=body.app, version=version, device=_device(c), person=c.subject.person_id,
        child=c.subject.is_child_like, events=others, session=body.session, os_name=body.os, model=body.model)
    return {"ok": True, **got, "kept": int(got.get("kept") or 0) + learned}


def _learn(h: Hub, c: Caller, uses: list[dict[str, Any]]) -> int:
    """`use` events go to the use log (hub/uselog.py), not to metrics: what a person taps is theirs. Whose log comes
    from the sign-in; a TV may name who is watching (attrs.person), the /explore rule. View as logs nothing."""
    if c.viewer is not None or getattr(h, "uselog", None) is None:
        return 0
    from .tvguide import tv_watcher

    by_owner: dict[str | None, list[dict[str, Any]]] = {}
    for e in uses:
        got = e.get("attrs")
        attrs: dict[str, Any] = got if isinstance(got, dict) else {}
        named = attrs.get("person") if isinstance(attrs.get("person"), str) else None
        try:
            _kids, owner, _who = tv_watcher(h, c, named if c.subject.tv else None)
        except Exception:  # noqa: BLE001 - an unknown person: log for the caller itself
            _kids, owner, _who = tv_watcher(h, c, None)
        by_owner.setdefault(owner, []).append({"key": e.get("name"), "ev": attrs.get("ev") or "press",
                                               "screen": attrs.get("screen"), "label": attrs.get("label"),
                                               "t": e.get("t")})
    now = time.time()
    return sum(h.uselog.record_many(owner, evs, now=now) for owner, evs in by_owner.items())


def _admin(c: Caller) -> None:
    if c.subject.role != "admin":
        raise error(403, "forbidden", "Only an admin can read app metrics")


@router.get("/v1/diagnostics/metrics")
async def summary(days: int = 7, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _admin(c)
    import asyncio

    out = await asyncio.to_thread(h.metrics.summary, days)
    out["digest"] = h.metrics.digest()
    return out


@router.get("/v1/diagnostics/metrics/events")
async def events(kind: str | None = None, app: str | None = None, sig: str | None = None, device: str | None = None,
                 q: str | None = None, limit: int = 100, c: Caller = Depends(caller),
                 h: Hub = Depends(hub)) -> dict[str, Any]:
    _admin(c)
    import asyncio

    rows = await asyncio.to_thread(h.metrics.events, kind=kind, app=app, sig=sig, device=device, q=q, limit=limit)
    return {"events": rows}


# -- the admin page ------------------------------------------------------------------------------------------------

def _ago(ts: float | None) -> str:
    from .admin_health import ago

    return ago(ts)


def _ms(v: float | None) -> str:
    if v is None:
        return "–"
    return f"{v / 1000:.1f} s" if v >= 1000 else f"{v:.0f} ms"


def _bars(trend: list[dict[str, Any]], key: str, fail: str | None = None) -> str:
    peak = max((d[key] for d in trend), default=0) or 1
    out = []
    for d in trend:
        hgt = max(2, int(d[key] / peak * 56)) if d[key] else 2
        bad = bool(fail and d.get(fail))
        tip = f"{d['day']}: {d[key]}" + (f", {d[fail]} failed" if fail else "")
        style = f"height:{hgt}px" + (";background:var(--bad)" if fail and bad and d[fail] / max(1, d[key]) > .1 else "")
        out.append(f"<i title='{e(tip)}' style='{style}'></i>")
    return "".join(out)


def page_html(h: Hub, claims: dict[str, Any], days: int, sig: str | None, msg: str | None) -> str:
    from .admin_web import _csrf, _nav

    s = h.metrics.summary(days)
    d = h.metrics.digest()
    t = s["tiles"]
    csrf = _csrf(claims) if claims.get("_token") is not None else ""
    note = f"<div class=callout>{e(msg)}</div>" if msg else ""
    digest_text = d.get("ai") or d.get("plain") or h.metrics.plain_digest(s)
    digest_lines = "".join(f"<p style='margin:4px 0'>{e(line)}</p>"
                           for line in digest_text.splitlines() if line.strip())
    who = "Claude" if d.get("ai") else "the hub's plain rules"
    refresh = (f"<form method=post action=/admin/metrics/digest style='display:inline'><input type=hidden name=csrf "
               f"value={csrf}><button class='light small'>Write it again</button></form>") if claims.get("dev") else ""
    tiles = [
        ("Devices today", str(t["devices"]), "sent anything in the last 24 h"),
        ("Plays today", str(t["plays"]), f"{t['play_fail_pct']}% failed" if t["plays"] else "none yet"),
        ("Crashes and freezes", str(t["crashes"]), "last 24 h"),
        ("Errors", str(t["errors"]), f"last 24 h · {t.get('hub_errors') or 0} of them from the hub"),
        ("App start", _ms(t["start_p50_ms"]), f"typical · worst {_ms(t['start_p95_ms'])}"),
        ("First picture", _ms(t["first_picture_p50_ms"]), f"typical · worst {_ms(t['first_picture_p95_ms'])}"),
    ]
    tile_html = "".join(f"<div class='card pad'><div class=dim>{e(a)}</div><b style='font-size:22px'>{e(b)}</b>"
                        f"<div class=dim style='font-size:12px'>{e(c)}</div></div>" for a, b, c in tiles)
    trend = s["trend"]
    charts = "".join(
        f"<div class='card pad'><div class=dim>{label} · 30 days</div><b>{sum(x[key] for x in trend)}</b>"
        f"<div class=bars>{_bars(trend, key, fail)}</div></div>"
        for label, key, fail in (("Plays", "plays", "play_fails"), ("Failed plays", "play_fails", None),
                                 ("Crashes and freezes", "crashes", None), ("App errors", "errors", None),
                                 ("Active devices", "devices", None)))
    app_rows = "".join(
        f"<tr><td><b>{e(a['label'])}</b>"
        f"<div class=s>{e(', '.join(v['version'] or '?' for v in a['versions']))}</div></td>"
        f"<td>{a['devices']}</td><td>{a['starts'] or 0}</td><td>{a['plays'] or 0}"
        f"{' · ' + str(a['play_fails']) + ' failed' if a['play_fails'] else ''}</td><td>{a['errors'] or 0}</td>"
        f"<td>{(a['crashes'] or 0) + (a['anrs'] or 0)}</td><td class=s>{e(_ago(a['last']))}</td></tr>"
        for a in s["apps"])
    apps = (f"<div class='card scroll' style='padding:0'><table class=tvs><thead><tr><th>App</th><th>Devices</th>"
            f"<th>Starts</th><th>Plays</th><th>Errors</th><th>Crashes</th><th>Last</th></tr></thead>"
            f"<tbody>{app_rows}</tbody></table></div>") if app_rows else \
        "<div class='card pad dim'>No app has sent anything yet. Apps send their events every minute or so.</div>"
    prob_rows = "".join(
        f"<tr><td><span class='chip {'bad' if p['kind'] in ('crash', 'anr') else 'warn'}'>{e(p['kind'])}</span>"
        f"{' <span class=chip>new</span>' if p['new'] else ''}</td>"
        f"<td><a class=name href='/admin/metrics?sig={e(p['sig'])}&days={days}'>{e(p['label'])} · {e(p['name'])}</a>"
        f"<div class=s>{e(' '.join(x for x in (p['code'], p['msg']) if x)[:160])}</div></td>"
        f"<td>{p['n']}</td><td>{p['devices']}</td><td class=s>{e(', '.join(p['versions']))}</td>"
        f"<td class=s>{e(_ago(p['last']))}</td></tr>" for p in s["problems"])
    problems = (f"<div class='card scroll' style='padding:0'><table class=tvs><thead><tr><th>Kind</th><th>Where</th>"
                f"<th>Times</th><th>Devices</th><th>Versions</th><th>Last</th></tr></thead><tbody>{prob_rows}"
                f"</tbody></table></div>") if prob_rows else \
        "<div class='card pad dim'>No errors, crashes or failed plays.</div>"
    slow_rows = "".join(
        f"<tr><td>{e(r['label'])}</td><td>{e(r['kind'])} · {e(r['name'])}</td><td>{r['n']}</td><td>{_ms(r['p50'])}</td>"
        f"<td>{'<b>' if (r['p95'] or 0) > 1000 else ''}{_ms(r['p95'])}</td></tr>" for r in s["slow"][:12])
    hub_rows = "".join(
        f"<tr><td>Hub</td><td>{e(r['name'])}</td><td>{int(r['n'] or 0)}</td><td>{_ms(r['p50'])}</td>"
        f"<td>{_ms(r['p95'])}</td></tr>" for r in s["hub_slow"][:6])
    slow = (f"<div class='card scroll' style='padding:0'><table class=tvs><thead><tr><th>App</th><th>Step</th>"
            f"<th>Times</th>"
            f"<th>Typical</th><th>Worst (p95)</th></tr></thead><tbody>{slow_rows}{hub_rows}</tbody></table></div>") \
        if slow_rows or hub_rows else "<div class='card pad dim'>No timings yet.</div>"
    screen_rows = "".join(f"<tr><td>{e(r['label'])}</td><td>{e(r['name'])}</td><td>{r['n']}</td>"
                          f"<td>{r['devices']}</td></tr>"
                          for r in s["screens"])
    screens = (f"<div class='card scroll' style='padding:0'><table class=tvs><thead><tr><th>App</th>"
               f"<th>Screen or button"
               f"</th><th>Times</th><th>Devices</th></tr></thead><tbody>{screen_rows}</tbody></table></div>") \
        if screen_rows else "<div class='card pad dim'>No usage yet.</div>"
    dev_rows = "".join(
        f"<tr><td><b>{e(str(r['name']))}</b><div class=s>{e(r['label'])} {e(r['version'] or '')}"
        f"{' · ' + e(r['model']) if r.get('model') else ''}</div></td><td>{r['events']}</td><td>{r['errors'] or 0}</td>"
        f"<td>{r['crashes'] or 0}</td><td>{r['play_fails'] or 0}</td><td class=s>{e(_ago(r['last']))}</td></tr>"
        for r in s.get("devices") or [])
    devices = (f"<div class='card scroll' style='padding:0'><table class=tvs><thead><tr><th>Device</th><th>Events</th>"
               f"<th>Errors</th><th>Crashes</th><th>Failed plays</th><th>Last</th></tr></thead><tbody>{dev_rows}"
               f"</tbody></table></div>") if dev_rows else ""
    detail = _detail_html(h, sig) if sig else ""
    written = (f"Written by {e(who)} {e(_ago(d.get('at')))}." if d.get("at")
               else "Not written yet: the hub writes it once there is something to say.")
    windows = " ".join(f"<a class='btn light small{' on' if n == days else ''}' "
                       f"href=/admin/metrics?days={n}>{label}</a>"
                       for n, label in ((1, "Today"), (7, "7 days"), (30, "30 days")))
    return f"""{_nav('/admin/metrics', h)}
<div class=head><div><h1>App metrics</h1><div class=dim>Usage, errors, crashes and timings from every Thomas Creek app
and the hub. Kept on the hub: events 30 days, crashes 90 days, daily totals a year.</div></div>
<div>{windows}</div></div>
{note}{detail}
<h2>Summary</h2><div class='card pad'>{digest_lines}<div class=dim style='margin-top:8px;font-size:12px'>{written}
{refresh}</div></div>
<div class=metrics style='margin-top:12px'>{tile_html}</div>
<h2>Trend</h2><div class=metrics>{charts}</div>
<h2>Problems · {'today' if days == 1 else f'last {days} days'}</h2>{problems}
<h2>Apps</h2>{apps}
<h2>Slowest steps</h2>{slow}
<h2>Most used</h2>{screens}
{f'<h2>Devices</h2>{devices}' if devices else ''}"""


def _detail_html(h: Hub, sig: str) -> str:
    rows = h.metrics.events(sig=sig, limit=30)
    if not rows:
        return "<div class=callout>That problem has no events left (events are kept 30 days, crashes 90).</div>"
    first = rows[0]
    items = []
    for r in rows:
        when = time.strftime("%b %d %H:%M", time.localtime(r["ts"]))
        extra = f" · {e(json.dumps(r['attrs']))}" if r["attrs"] else ""
        items.append(f"<div class=row><div>{e(when)} · {e(str(r['device_name'] or '?'))} · {e(r['version'] or '')}"
                     f"{' · child' if r['child'] else ''}<div class=dim>{e(r['msg'] or '')}{extra}</div></div></div>")
    stack = next((r["stack"] for r in rows if r.get("stack")), None)
    stack_html = (f"<details open><summary>Stack</summary><pre style='white-space:pre-wrap;font-size:12px;"
                  f"max-height:360px;overflow:auto'>{e(stack)}</pre></details>") if stack else ""
    return (f"<h2>{e(APPS.get(first['app'], first['app']))} · {e(first['kind'])} · {e(first['name'])}</h2>"
            f"<div class='card pad'><div class=dim>{e(first['code'] or '')} {e(first['msg'] or '')}</div>{stack_html}"
            f"</div><div class='card list' style='margin-top:10px'>{''.join(items)}</div>"
            f"<p><a href=/admin/metrics>Back to all</a></p>")


@pages.get("/admin/metrics")
async def metrics_page(request: Request, h: Hub = Depends(hub)) -> Response:
    from .admin_web import _headers, _home_only, _login_page, _page, _session

    _home_only(request, h)
    claims = _session(request, h)
    if not claims:
        return HTMLResponse(_login_page(), headers=_headers())
    try:
        days = max(1, min(30, int(request.query_params.get("days") or 7)))
    except ValueError:
        days = 7
    sig = request.query_params.get("sig")
    sig = sig if sig and sig.isalnum() and len(sig) <= 16 else None
    import asyncio

    body = await asyncio.to_thread(page_html, h, claims, days, sig, request.query_params.get("m"))
    return HTMLResponse(_page("App metrics · Thomas Creek Hub", body), headers=_headers())


@pages.post("/admin/metrics/digest")
async def metrics_digest(request: Request, h: Hub = Depends(hub)) -> Response:
    from urllib.parse import quote

    from .admin_web import _form_session

    await _form_session(request, h)
    d = await h.metrics.maybe_digest(force=True)
    msg = ("Summary written by Claude." if d.get("ai")
           else "No AI answer (no Claude key, or it didn't answer); the plain summary is shown.")
    return RedirectResponse(f"/admin/metrics?m={quote(msg)}", status_code=303)
