"""The kids online in plain words (hub/netsense.py): for the app, Ask, and the admin page's Network area.

GET  /v1/network/activity          the facts: categories, devices, busiest sites, what stands out
GET  /v1/network/activity/summary  the same, plus a few AI sentences about it (slower the first time)
POST /v1/network/ask               a question about it, answered in plain words

Kids only (Dylan, Dec 23 2026: "Just kids for now. No adults anything"). `view` is "kids" (the default, every
child) or one child's id, for parents (admin or adult). `period` is 1h, 24h or 7d.
"""

from __future__ import annotations

import html
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from .. import netsense
from ..adapters.base import AdapterError
from ..state import Hub
from .deps import Caller, caller, error, hub

router = APIRouter(prefix="/v1/network", tags=["network activity"])
pages = APIRouter(include_in_schema=False)
e = html.escape


def _scope(h: Hub, viewer: dict[str, Any], want: str | None, *, preview: bool = False) -> netsense.Scope:
    """Kids only (Dylan, Dec 23 2026): all the kids, or one child. Never a grown-up, shared or unknown device."""
    if viewer.get("role") not in ("admin", "adult"):
        raise error(403, "forbidden", "This is for parents")
    want = (want or "").strip() or "kids"
    if want == "kids":
        return netsense.Scope("kids", viewer)
    if want == "house":
        raise error(403, "kids_only", "This only covers the kids' devices")
    person = h.db.person(want)
    if person is None or person.get("role") == "pending":
        raise error(404, "not_found", "No such person")
    if person.get("role") != "child":
        raise error(403, "kids_only", "This only covers the kids' devices")
    return netsense.Scope("person", viewer, person)


def _who(h: Hub, c: Caller) -> tuple[dict[str, Any], bool]:
    s = c.subject
    if getattr(s, "tv", False) or not s.person_id:
        raise error(403, "forbidden", "Network activity opens on a signed-in phone")
    if c.viewer is not None and s.role != "child":
        # An admin previewing a grown-up: this only ever covers the kids.
        raise error(403, "kids_only", "This only covers the kids' devices")
    me = c.viewer or s
    person = h.db.person(me.person_id)
    if person is None:
        raise error(404, "not_found", "No such person")
    return person, c.viewer is not None


async def build(h: Hub, viewer: dict[str, Any], want: str | None, period: str, *,
                preview: bool = False) -> tuple[dict[str, Any], netsense.World]:
    if not h.firewalla.enabled:
        raise error(503, "not_set_up", "Firewalla isn't connected to the hub yet")
    if period not in netsense.PERIODS:
        raise error(400, "bad_period", "period is 1h, 24h or 7d")
    scope = _scope(h, viewer, want, preview=preview)
    try:
        pic = await netsense.sense(h).picture(period)
    except AdapterError as exc:
        raise error(503, "unavailable", str(exc)) from None
    w = netsense.world(h, pic)
    v = netsense.view(h, w, scope)
    v["views"] = netsense.scopes_for(h, viewer) if not preview else [{"id": scope.id, "title": scope.title}]
    return v, w


@router.get("/activity")
async def activity(view: str | None = None, period: str = "24h", c: Caller = Depends(caller),
                   h: Hub = Depends(hub)) -> dict[str, Any]:
    """What the kids' devices did on the home network (Firewalla): kinds of traffic, busiest devices and sites,
    anything unusual. Kids only. view=kids|<child id>, period=1h|24h|7d."""
    me, preview = _who(h, c)
    if preview:
        view = c.subject.person_id
    v, _ = await build(h, me, view, period, preview=preview)
    return v


@router.get("/activity/summary")
async def activity_summary(view: str | None = None, period: str = "24h", fresh: bool = False,
                           c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """The same facts about the kids' devices with a short plain-words summary written by the hub's AI."""
    me, preview = _who(h, c)
    if preview:
        view = c.subject.person_id
    v, _ = await build(h, me, view, period, preview=preview)
    v["summary"] = await netsense.summary(h, v, fresh=fresh)
    return v


class AskBody(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    view: str | None = Field(default=None, max_length=80)
    period: str = "24h"


@router.post("/ask")
async def ask(body: AskBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Answer a parent's question about the kids' network activity in plain words."""
    me, preview = _who(h, c)
    view = c.subject.person_id if preview else body.view
    if not netsense.sense(h).may_ask(me["id"]):
        raise error(429, "slow_down", "That's a lot of questions this hour. Try again a bit later.")
    v, _ = await build(h, me, view, body.period, preview=preview)
    out = await netsense.answer(h, v, body.question)
    return {**out, "scope": v["scope"], "period": v["period"]}


# -- admin page: Network › Kids online ----------------------------------------------
LEVEL_CHIP = {"bad": ("bad", "Check"), "warn": ("warn", "Look"), "note": ("off", "Note")}
KID_COLOURS = ("var(--acc)", "var(--warn)", "var(--ok)", "var(--bad)", "var(--off)")
PAGE = "/admin/network/kids"
PERIOD_LABELS = (("1h", "Last hour"), ("24h", "Last day"), ("7d", "Last week"))


def page_body(v: dict[str, Any], csrf: str, flash: str | None, answer: dict[str, Any] | None,
              question: str, h: Hub | None = None, viewer: dict[str, Any] | None = None) -> str:
    from .netview_web import bars, chip, stacked, subnav

    s = v.get("summary") or {}
    period, scope = v["period"], v["scope"]["id"]

    def link(p: str | None = None, view: str | None = None) -> str:
        return f"{PAGE}?period={quote(p or period)}&view={quote(view or scope)}"

    periods = "".join(f"<button type=button class='{'on' if p == period else ''}' onclick=\"location='{link(p=p)}'\">"
                      f"{label}</button>" for p, label in PERIOD_LABELS)
    views = "".join(f"<button type=button class='{'on' if x['id'] == scope else ''}' "
                    f"onclick=\"location='{link(view=x['id'])}'\">{e(x['title'])}</button>"
                    for x in v.get("views") or [])
    by = ("Written by AI (Claude Haiku) from Firewalla's flows." if s.get("by") == "ai"
          else "Written by the hub's plain rules.") + (f" {s['note']}" if s.get("note") else "")
    points = "".join(f"<li>{e(p)}</li>" for p in s.get("points") or [])
    t = v["totals"]
    flags = "".join(f"<div class=item>{chip(LEVEL_CHIP[f['level']][0], LEVEL_CHIP[f['level']][1])}"
                    f"<div class=grow>{e(f['text'])}</div></div>" for f in v["flags"]) or \
        f"<div class=item>{chip('ok', 'Fine')}<div class=grow>Nothing stands out.</div></div>"
    cats = bars([(c["label"], c["total"], None, c["size"]) for c in v["categories"][:10]])
    devs = []
    for d in v["devices"][:20]:
        top = ", ".join(c["label"] for c in d.get("categories") or [])
        sites = ", ".join(x["domain"] for x in (d.get("sites") or [])[:3])
        out = f" · {netsense.size(d['up'])} out" if d["up"] > d["down"] else ""
        devs.append(f"<tr><td><b>{e(d['name'])}</b><div class=s>{e(d.get('owner') or '')}</div></td>"
                    f"<td class='s wide'>{e(top)}</td><td class='s wide'>{e(sites)}</td>"
                    f"<td class=num>{e(d['size'])}{e(out)}</td></tr>")
    dev_html = (f"<table class=nv-t><thead><tr><th>Device</th><th class=wide>Mostly</th><th class=wide>Top sites</th>"
                f"<th style='text-align:right'>Used</th></tr></thead><tbody>{''.join(devs)}</tbody></table>"
                if devs else "<div class=nv-empty>No traffic from the kids' devices in this period.</div>")
    sites = bars([(x["domain"], x["total"], None, x["size"]) for x in v["sites"][:12]])
    chart = ""
    if h is not None:
        sc = netsense.Scope("kids", viewer or {}) if v["scope"]["kind"] == "kids" else \
            netsense.Scope("person", viewer or {}, h.db.person(scope))
        days, who = netsense.daily(h, sc)
        if who:
            keys = [(pid, name, KID_COLOURS[i % len(KID_COLOURS)]) for i, (pid, name) in enumerate(who)]
            chart = stacked(days, keys, unit=" GB")
        else:
            chart = ("<div class=nv-empty>The hub keeps each day's use from the first day a child's device is "
                     "assigned. Check back tomorrow.</div>")
    ans = ""
    if answer:
        ans = (f"<div class=nv-answer><b>{e(question)}</b><div style='margin-top:4px'>{e(answer['answer'])}</div>"
               f"<div class=dim style='margin-top:4px'>{'AI answer' if answer.get('by') == 'ai' else 'Plain rules'}"
               f"</div></div>")
    flash_html = f"<div class=flash>{e(flash)}</div>" if flash else ""
    partial = ("<div class=dim>Part of Firewalla's answer didn't arrive, so categories or sites may be missing."
               "</div>" if v.get("partial") else "")
    stats = [("Used", t["size"], f"{netsense.size(t['down'])} in · {netsense.size(t['up'])} out"),
             ("Devices", str(t["devices"]), f"{v.get('known_kid_devices', t['devices'])} assigned to a child"),
             ("Connections", f"{t['flows']:,}", f"{t.get('blocked') or 0:,} blocked"),
             ("Stands out", str(len(v["flags"])), "Checks, looks and notes")]
    tiles = "".join(f"<div class=nv-stat><small>{e(k)}</small><b>{e(val)}</b><span>{e(sub)}</span></div>"
                    for k, val, sub in stats)
    return f"""{flash_html}<div class=nv-head><div><h1>Kids online</h1><div class=lede style='margin-bottom:0'>What the
children's devices did on the home network, in plain words.</div></div>
<a class='btn light small' href='{link()}&fresh=1'>Refresh</a></div>
{subnav(PAGE)}
<div class=nv-filter><div class=nv-chips>{views}</div><span style="flex:1"></span>
<div class=nv-chips>{periods}</div></div>
<div class='nv-card nv-sum' style='margin-bottom:14px'><b>{e(s.get('headline') or '')}</b>
<div style="margin-top:4px">{e(s.get('text') or '')}</div>
{f"<ul>{points}</ul>" if points else ''}
<div class=dim style="margin-top:8px">{e(by)}</div>{partial}
<form method=post action=/admin/network/ask class=nv-ask style="margin-top:12px">
<input type=hidden name=csrf value={csrf}>
<input type=hidden name=view value="{e(scope)}"><input type=hidden name=period value="{e(period)}">
<input name=q placeholder="Ask about the kids, e.g. What did they use most last night?" value="{e(question)}"
 maxlength=500><button>Ask</button></form>{ans}</div>
<div class=nv-stats>{tiles}</div>
<div class=nv-grid>
<div class=nv-card><h2>Each day, last 14 days</h2>{chart}</div>
<div class=nv-card><h2>What stands out</h2><div class=list>{flags}</div></div>
</div>
<div class=nv-grid>
<div class=nv-card><h2>Kinds of traffic</h2>{cats}</div>
<div class=nv-card><h2>Busiest sites</h2>{sites}</div>
</div>
<div class=nv-card style='margin-bottom:14px'><h2>Busiest devices
<a href=/admin/network/devices>Name and assign devices ›</a></h2>
<div class=scroll>{dev_html}</div></div>
<p class=dim>Only devices assigned to a child are shown; grown-ups', shared and unassigned devices are left out.
A child's tablet or phone shows here once it's assigned to them on Devices. From the 140Thomas Firewalla's largest
flows, so small ones may be left out.</p>"""


async def _admin(request: Request, h: Hub) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    from . import admin_web as w

    w._home_only(request, h)
    claims = w._session(request, h)
    if not claims:
        return None, None
    person = h.db.person(claims.get("per")) if claims.get("per") else None
    return claims, person or {"id": claims.get("per") or "admin", "role": "admin", "name": "Admin"}


async def _render(request: Request, h: Hub, claims: dict[str, Any], person: dict[str, Any], *, view: str | None,
                  period: str, fresh: bool, flash: str | None, question: str = "",
                  answer: dict[str, Any] | None = None) -> Response:
    from . import admin_web as w

    try:
        v, _ = await build(h, person, view, period)
        v["summary"] = await netsense.summary(h, v, fresh=fresh)
        body = page_body(v, w._csrf(claims), flash, answer, question, h, person)
    except Exception as exc:  # noqa: BLE001 - the page says what went wrong instead of a 500
        msg = getattr(exc, "detail", None) or str(exc) or type(exc).__name__
        if isinstance(msg, dict):
            msg = msg.get("message") or msg.get("error")
        from .netview_web import _error

        body = _error("Kids online", PAGE, f"The hub couldn't show this: {msg}")
    return HTMLResponse(w._page("Kids online", w._nav(PAGE, h) + body), headers=w._headers())


@pages.get(PAGE)
async def network_page(request: Request, h: Hub = Depends(hub)) -> Response:
    from . import admin_web as w

    claims, person = await _admin(request, h)
    if not claims or not person:
        return HTMLResponse(w._login_page(), headers=w._headers())
    q = request.query_params
    period = q.get("period") or "24h"
    return await _render(request, h, claims, person, view=q.get("view"), period=period if period in
                         netsense.PERIODS else "24h", fresh=bool(q.get("fresh")), flash=q.get("m"))


@pages.post("/admin/network/ask")
async def network_ask(request: Request, h: Hub = Depends(hub)) -> Response:
    from . import admin_web as w

    claims, form = await w._form_session(request, h)
    person = h.db.person(claims.get("per")) if claims.get("per") else None
    person = person or {"id": claims.get("per") or "admin", "role": "admin", "name": "Admin"}
    question = " ".join(str(form.get("q") or "").split())[:500]
    period = str(form.get("period") or "24h")
    period = period if period in netsense.PERIODS else "24h"
    view = str(form.get("view") or "")[:80] or None
    if len(question) < 2:
        return RedirectResponse(f"{PAGE}?period={period}&view={quote(view or '')}&m=Type+a+question",
                                status_code=303)
    if not netsense.sense(h).may_ask(person["id"]):
        return RedirectResponse(f"{PAGE}?period={period}&m=That%27s+a+lot+of+questions+this+hour",
                                status_code=303)
    try:
        v, _ = await build(h, person, view, period)
        answer = await netsense.answer(h, v, question)
    except Exception as exc:  # noqa: BLE001
        answer = {"answer": f"The hub couldn't answer: {getattr(exc, 'detail', None) or exc}", "by": "rules"}
    return await _render(request, h, claims, person, view=view, period=period, fresh=False, flash=None,
                         question=question, answer=answer)
