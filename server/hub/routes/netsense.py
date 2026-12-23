"""The home network in plain words (hub/netsense.py): for the app, Ask, and the admin page's Network area.

GET  /v1/network/activity          the facts: categories, devices, busiest sites, what stands out
GET  /v1/network/activity/summary  the same, plus a few AI sentences about it (slower the first time)
POST /v1/network/ask               a question about it, answered in plain words

`view` is "house" (admins only), a person's id (yourself, or a child if you are a parent), or empty for the
default (house for an admin, your own devices for an adult). `period` is 1h, 24h or 7d.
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
    role = viewer.get("role")
    if role not in ("admin", "adult"):
        raise error(403, "forbidden", "Network activity is for grown-ups")
    want = (want or "").strip() or ("house" if role == "admin" and not preview else viewer["id"])
    if want == "house":
        if role != "admin" or preview:
            raise error(403, "forbidden", "Only an admin sees the whole house")
        return netsense.Scope("house", viewer)
    if want == viewer["id"]:
        return netsense.Scope("person", viewer, viewer)
    person = h.db.person(want)
    if person is None or person.get("role") == "pending":
        raise error(404, "not_found", "No such person")
    if person.get("role") != "child":
        raise error(403, "private", "Each grown-up's network activity is only theirs")
    return netsense.Scope("person", viewer, person)


def _who(h: Hub, c: Caller) -> tuple[dict[str, Any], bool]:
    s = c.subject
    if getattr(s, "tv", False) or not s.person_id:
        raise error(403, "forbidden", "Network activity opens on a signed-in phone")
    if c.viewer is not None and s.role != "child":
        # An admin previewing someone: a grown-up's activity stays theirs.
        raise error(403, "private", "Each grown-up's network activity is only theirs")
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
    v["views"] = netsense.scopes_for(h, viewer) if not preview else [{"id": scope.person["id"],  # type: ignore[index]
                                                                       "title": scope.title}]
    return v, w


@router.get("/activity")
async def activity(view: str | None = None, period: str = "24h", c: Caller = Depends(caller),
                   h: Hub = Depends(hub)) -> dict[str, Any]:
    """What used the home network (Firewalla): kinds of traffic, busiest devices and sites, anything unusual.
    view=house|<person id>, period=1h|24h|7d."""
    me, preview = _who(h, c)
    if preview:
        view = c.subject.person_id
    v, _ = await build(h, me, view, period, preview=preview)
    return v


@router.get("/activity/summary")
async def activity_summary(view: str | None = None, period: str = "24h", fresh: bool = False,
                           c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """The same facts with a short plain-words summary of the home network written by the hub's AI."""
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
    """Answer a question about the home network's activity in plain words."""
    me, preview = _who(h, c)
    view = c.subject.person_id if preview else body.view
    if not netsense.sense(h).may_ask(me["id"]):
        raise error(429, "slow_down", "That's a lot of questions this hour. Try again a bit later.")
    v, _ = await build(h, me, view, body.period, preview=preview)
    out = await netsense.answer(h, v, body.question)
    return {**out, "scope": v["scope"], "period": v["period"]}


# -- admin page: Network ---------------------------------------------------------
LEVEL_PILL = {"bad": "miss", "warn": "warn", "note": "ok"}


def _bar(share: float) -> str:
    pct = max(1, min(100, int(round(share * 100))))
    return (f"<div style='height:6px;border-radius:3px;background:rgba(127,127,127,.18);margin-top:4px'>"
            f"<div style='height:6px;border-radius:3px;width:{pct}%;background:currentColor;opacity:.55'></div></div>")


def page_body(v: dict[str, Any], csrf: str, flash: str | None, answer: dict[str, Any] | None,
              question: str) -> str:
    s = v.get("summary") or {}
    period, scope = v["period"], v["scope"]["id"]

    def link(p: str | None = None, view: str | None = None) -> str:
        return f"/admin/network?period={quote(p or period)}&view={quote(view or scope)}"

    tabs = " ".join(f"<a class='btn {'small' if p == period else 'light small'}' href='{link(p=p)}'>{label}</a>"
                    for p, label in (("1h", "Last hour"), ("24h", "Last day"), ("7d", "Last week")))
    views = " ".join(f"<a class='btn {'small' if x['id'] == scope else 'light small'}' href='{link(view=x['id'])}'>"
                     f"{e(x['title'])}</a>" for x in v.get("views") or [])
    by = ("Written by AI (Claude Haiku) from Firewalla's flows." if s.get("by") == "ai"
          else "Written by the hub's plain rules.") + (f" {s['note']}" if s.get("note") else "")
    points = "".join(f"<li>{e(p)}</li>" for p in s.get("points") or [])
    t = v["totals"]
    extra = []
    if t.get("blocked"):
        extra.append(f"{t['blocked']:,} blocked connections")
    if t.get("inbound_blocked"):
        extra.append(f"{t['inbound_blocked']:,} blocked tries from outside")
    flags = "".join(f"<div class=row><div>{e(f['text'])}</div><span class=pill-{LEVEL_PILL[f['level']]}>"
                    f"{ {'bad': 'Check', 'warn': 'Look', 'note': 'Note'}[f['level']] }</span></div>"
                    for f in v["flags"]) or "<div class=row><div class=dim>Nothing stands out.</div></div>"
    cats = "".join(f"<div class=row><div style='flex:1'>{e(c['label'])}{_bar(c['share'])}</div>"
                   f"<span class=dim style='white-space:nowrap;margin-left:12px'>{e(c['size'])}</span></div>"
                   for c in v["categories"][:10])
    devs = []
    for d in v["devices"][:20]:
        sub = [d["owner"]] if d.get("owner") else []
        if d.get("private"):
            sub.append("details are theirs")
        else:
            sub += [c["label"] for c in d.get("categories") or []]
            sites = ", ".join(x["domain"] for x in (d.get("sites") or [])[:3])
            if sites:
                sub.append(sites)
        devs.append(f"<div class=row><div>{e(d['name'])}<div class=dim>{e(' · '.join(sub))}</div></div>"
                    f"<span class=dim style='white-space:nowrap'>{e(d['size'])}"
                    f"{' · ' + e(netsense.size(d['up'])) + ' out' if d['up'] > d['down'] else ''}</span></div>")
    sites = "".join(f"<div class=row><div>{e(x['domain'])}</div><span class=dim>{e(x['size'])}</span></div>"
                    for x in v["sites"][:12])
    ans = ""
    if answer:
        ans = (f"<div class=row><div><b>{e(question)}</b><div style='margin-top:4px'>{e(answer['answer'])}</div>"
               f"<div class=dim>{'AI answer' if answer.get('by') == 'ai' else 'Plain rules'}</div></div></div>")
    flash_html = f"<div class=flash>{e(flash)}</div>" if flash else ""
    more = " · " + " · ".join(extra) if extra else ""
    partial = ("<div class=dim>Part of Firewalla's answer didn't arrive, so categories or sites may be missing."
               "</div>" if v.get("partial") else "")
    return f"""{flash_html}<h1>Network</h1>
<div style="display:flex;gap:8px;flex-wrap:wrap;margin:4px 0 10px">{views}<span style="flex:1"></span>{tabs}</div>
<div class=card><div class=row><div><b>{e(s.get('headline') or '')}</b>
<div style="margin-top:4px">{e(s.get('text') or '')}</div>
{f"<ul style='margin:6px 0 0 18px;padding:0'>{points}</ul>" if points else ''}
<div class=dim style="margin-top:6px">{e(t['size'])} used · {t['devices']} devices{more}. {e(by)}</div>{partial}</div>
<a class='btn light small' href='{link()}&fresh=1'>Refresh</a></div></div>
<div class=card style="margin-top:10px"><div class=row><form method=post action=/admin/network/ask
 style="display:flex;gap:8px;align-items:center;margin:0;flex:1"><input type=hidden name=csrf value={csrf}>
<input type=hidden name=view value="{e(scope)}"><input type=hidden name=period value="{e(period)}">
<input name=q placeholder="Ask about the network, e.g. What was the big upload?" value="{e(question)}"
 style="flex:1" maxlength=500><button class=ghost2>Ask</button></form></div>{ans}</div>
<h2>What stands out</h2><div class=card>{flags}</div>
<h2>Kinds of traffic</h2><div class=card>{cats or "<div class=row><div class=dim>No traffic.</div></div>"}</div>
<h2>Busiest devices</h2><div class=card>{''.join(devs) or "<div class=row><div class=dim>No devices.</div></div>"}</div>
<h2>Busiest sites</h2><div class=card>{sites or "<div class=row><div class=dim>No sites.</div></div>"}</div>
{_devices_link()}
<p class=dim>From the 140Thomas Firewalla. Sites and kinds come from its largest flows, so small ones may be left out.
Another grown-up's own devices show only how much they used.</p>"""


def _devices_link() -> str:
    """The device clean-up page (names and owners), when this hub has it."""
    import importlib.util

    if importlib.util.find_spec("hub.routes.netdevices_web") is None:
        return ""
    return ("<div class=card style='margin-top:10px'><div class=row><div>Names and owners make these summaries "
            "clearer.</div><a class='btn light small' href=/admin/network/devices>Name and assign devices</a>"
            "</div></div>")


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
        body = page_body(v, w._csrf(claims), flash, answer, question)
    except Exception as exc:  # noqa: BLE001 - the page says what went wrong instead of a 500
        msg = getattr(exc, "detail", None) or str(exc) or type(exc).__name__
        if isinstance(msg, dict):
            msg = msg.get("message") or msg.get("error")
        body = (f"<h1>Network</h1><div class=card><div class=row><div>The hub couldn't read the network just now: "
                f"{e(str(msg))}</div><a class='btn light small' href=/admin/network>Try again</a></div></div>")
    return HTMLResponse(w._page("Network", w._nav("/admin/network", h) + body), headers=w._headers())


@pages.get("/admin/network")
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
        return RedirectResponse(f"/admin/network?period={period}&view={quote(view or '')}&m=Type+a+question",
                                status_code=303)
    if not netsense.sense(h).may_ask(person["id"]):
        return RedirectResponse(f"/admin/network?period={period}&m=That%27s+a+lot+of+questions+this+hour",
                                status_code=303)
    try:
        v, _ = await build(h, person, view, period)
        answer = await netsense.answer(h, v, question)
    except Exception as exc:  # noqa: BLE001
        answer = {"answer": f"The hub couldn't answer: {getattr(exc, 'detail', None) or exc}", "by": "rules"}
    return await _render(request, h, claims, person, view=view, period=period, fresh=False, flash=None,
                         question=question, answer=answer)
