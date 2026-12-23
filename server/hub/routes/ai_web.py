"""Web admin: the AI settings card on /admin/ai and the "Why is this broken?" page (/admin/why?key=...)."""

from __future__ import annotations

import html
import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import aiusage, whybroken
from ..state import Hub
from .deps import hub

pages = APIRouter(include_in_schema=False)
e = html.escape


def _when(ts: float | None) -> str:
    if not ts:
        return "not this month"
    s = int(time.time() - ts)
    return "just now" if s < 60 else f"{s // 60} min ago" if s < 3600 else f"{s // 3600} h ago" if s < 86400 \
        else f"{s // 86400} d ago"


def settings_html(h: Hub, csrf: str) -> str:
    """Limit, spend, suggestion, and one row per feature with its switch."""
    s = aiusage.summary(h)
    cap = s["cap_usd"]
    sug = s["suggested"]
    if cap:
        pct = min(100, int(s["spend_usd"] / cap * 100)) if cap else 0
        pill_cls = {"capped": "miss", "warn": "warn"}.get(s["status"], "ok")
        head = f"<span class=pill-{pill_cls}>${s['spend_usd']:.2f} of ${cap:.2f}</span>"
        line = (f"{pct}% of this month's limit used. " +
                ("Every AI feature is stopped until the 1st and uses its plain fallback." if s["status"] == "capped"
                 else f"${s['left_usd']:.2f} left. At the limit every AI feature stops until the 1st."))
    else:
        head = f"<span class=pill-warn>${s['spend_usd']:.2f} · no limit</span>"
        line = "No monthly limit is set, so nothing stops AI spending."
    value = f"{cap:.0f}" if cap else f"{sug['usd']:.0f}"
    remove = (f"<form method=post action=/admin/ai/cap style='margin:0'><input type=hidden name=csrf value={csrf}>"
              "<input type=hidden name=usd value=0><button class=ghost2>Remove limit</button></form>" if cap else "")
    has_key = h.vault.has(h.config.brain.key_secret)
    groups: dict[str, list[dict[str, Any]]] = {}
    for f in sorted(s["features"], key=lambda x: (x["area_title"], -x["cost_usd"], x["title"])):
        groups.setdefault(f["area_title"], []).append(f)
    rows = []
    for area, feats in groups.items():
        body = []
        for f in feats:
            if f.get("unregistered"):
                switch = "<span class=dim>counted</span>"
            else:
                switch = (f"<form method=post action=/admin/ai/feature style='margin:0'><input type=hidden name=csrf "
                          f"value={csrf}><input type=hidden name=id value='{e(f['id'])}'>"
                          f"<input type=hidden name=on value={'0' if f['on'] else '1'}>"
                          f"<button class=ghost2>{'Turn off' if f['on'] else 'Turn on'}</button></form>")
            state = (" <span class=pill-warn>Off</span>" if not f["on"]
                     else " <span class=pill-warn>Waiting for the key</span>" if not has_key else "")
            body.append(f"<div class=row><div>{e(f['title'])}{state}<div class=dim>{e(f['about'])}</div></div>"
                        f"<div style='display:flex;gap:10px;align-items:center;white-space:nowrap'>"
                        f"<span class=dim>${f['cost_usd']:.2f} · {f['runs']} runs · {_when(f['last_run'])}</span>"
                        f"{switch}</div></div>")
        off = sum(1 for f in feats if not f["on"])
        cost = sum(f["cost_usd"] for f in feats)
        bits = [f"{len(feats)} feature{'s' if len(feats) != 1 else ''}", f"${cost:.2f} this month"]
        if off:
            bits.append(f"{off} off")
        rows.append(f"<details class=key><summary><span>{e(area)}</span><span class=dim>{e(' · '.join(bits))}</span>"
                    f"</summary><div class=kbody>{''.join(body)}</div></details>")
    banner = ("" if has_key else
              "<div class='card' style='margin:0 0 14px;border-left:4px solid var(--warn)'><div class='row warn'>"
              "<div><span class=dot></span><b>AI is off: there is no Claude API key.</b><div class=dim>Every feature "
              "below runs its plain fallback until a key is added. Nothing is spent.</div></div>"
              "<a class='btn small' href='/admin/connections#c-ai'>Add the key</a></div></div>")
    return f"""{banner}<h2 style="display:flex;justify-content:space-between;align-items:center">AI spending {head}</h2>
<div class=card><div class=row><div>{e(line)}
<div class=dim>Suggested limit: ${sug['usd']:.0f} a month. {e(sug['why'])}</div></div></div>
<div class=row><form method=post action=/admin/ai/cap style="display:flex;gap:8px;align-items:center;margin:0">
<input type=hidden name=csrf value={csrf}><span>Monthly limit $</span>
<input name=usd inputmode=decimal value="{e(value)}" style="width:90px">
<button class=ghost2>Save limit</button></form>
{remove}
</div></div>
<h2>Features <span class=dim style="font-weight:400;font-size:14px">by area: open one to switch it on or off</span></h2>
<div class=card>{''.join(rows)}</div>"""


def why_body(h: Hub, d: dict[str, Any], csrf: str, flash: str | None) -> str:
    fix = d.get("fix")
    link = d.get("link") or "/admin"
    others = d.get("other_fixes") or []

    def button(f: dict[str, Any], main: bool) -> str:
        return (f"<form method=post action=/admin/why/fix style='margin:0'><input type=hidden name=csrf value={csrf}>"
                f"<input type=hidden name=key value='{e(d['key'])}'><input type=hidden name=fix value='{e(f['id'])}'>"
                f"<button class='{'btn small' if main else 'ghost2'}'>{e(f['label'])}</button></form>")

    steps = "".join(f"<li>{e(x)}</li>" for x in d.get("by_hand") or [])
    steps_html = (f"<div class=row><div><b>By hand</b><ol style='margin:6px 0 0 18px;padding:0'>{steps}</ol></div>"
                  "</div>" if steps else "")
    page = link if link.startswith("/admin") and not link.startswith("/admin/why") else "/admin"
    fix_html = (f"<div class=row><div>Suggested fix: <b>{e(fix['label'])}</b><div class=dim>{e(fix['detail'])}</div>"
                f"</div>{button(fix, True)}</div>" if fix else
                "<div class=row><div class=dim>No fix the hub can do by itself; the steps above are by hand."
                "</div></div>")
    more = "".join(f"<div class=row><div class=dim>{e(o['detail'])}</div>{button(o, False)}</div>" for o in others)
    by = ("Explained by AI (Claude Haiku) from the hub's own checks." if d["by"] == "ai"
          else "Explained by the hub's plain rules.") + (f" {d['note']}" if d.get("note") else "")
    unsure = "<div class=dim>The facts don't point to one cause, so treat this as a best guess.</div>" \
        if d.get("unsure") else ""
    facts = e(_facts_text(d.get("facts") or {}))
    flash_html = f"<div class=flash>{e(flash)}</div>" if flash else ""
    return f"""{flash_html}<h1>{e(d['headline'])}</h1>
<div class=card><div class=row><div>{e(d['cause'])}{unsure}</div></div>
{steps_html}
{fix_html}{more}
<div class=row><div class=dim>{e(by)}</div><div style="display:flex;gap:8px">
<a class='btn light small' href='/admin/why?key={quote(d['key'])}&fresh=1'>Ask again</a>
<a class='btn light small' href='{e(page)}'>Open its page</a></div></div></div>
<div class=card style="margin-top:10px"><details class=key><summary><span>What the hub knows</span></summary>
<div class=kbody><pre style="white-space:pre-wrap;font-size:12px">{facts}</pre></div></details></div>"""


def _facts_text(f: dict[str, Any], depth: int = 0) -> str:
    pad = "  " * depth
    out = []
    for k, v in f.items():
        label = str(k).replace("_", " ")
        if isinstance(v, dict):
            out.append(f"{pad}{label}:\n{_facts_text(v, depth + 1)}")
        elif isinstance(v, list):
            out.append(f"{pad}{label}:")
            for x in v:
                out.append(f"{pad}  - " + (", ".join(f"{a}: {b}" for a, b in x.items()) if isinstance(x, dict)
                                           else str(x)))
        elif v not in (None, ""):
            out.append(f"{pad}{label}: {v}")
    return "\n".join(out)


@pages.get("/admin/why")
async def why_page(request: Request, h: Hub = Depends(hub)) -> Response:
    from . import admin_web as w

    w._home_only(request, h)
    claims = w._session(request, h)
    if not claims:
        return HTMLResponse(w._login_page(), headers=w._headers())
    key = str(request.query_params.get("key") or "")[:200]
    flash = request.query_params.get("m")
    d = await whybroken.explain(h, key, fresh=bool(request.query_params.get("fresh"))) if key else None
    if d is None:
        body = (f"<h1>Looks fixed</h1><div class=card><div class=row><div>{e(flash or '')} That isn't on the Needs "
                "you list any more.</div><a class='btn light small' href=/admin>Back to Overview</a></div></div>")
    else:
        body = why_body(h, d, w._csrf(claims), flash)
    return HTMLResponse(w._page("Why is this broken?", w._nav("/admin/why", h) + body), headers=w._headers())


async def _form(request: Request, h: Hub) -> tuple[dict[str, Any], Any]:
    from . import admin_web as w

    return await w._form_session(request, h)


@pages.post("/admin/why/fix")
async def why_fix(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form(request, h)
    key, fix = str(form.get("key") or "")[:200], str(form.get("fix") or "")[:40]
    ok, msg = await whybroken.apply(h, key, fix, by=f"admin:{claims.get('per') or 'web'}")
    h.db.log("why.fix", "ok" if ok else "failed", person_id=claims.get("per"), device_id=claims.get("dev"),
             target=fix, params={"key": key}, detail=None if ok else msg, source="web")
    return RedirectResponse(f"/admin/why?key={quote(key)}&m={quote(msg)}", status_code=303)


@pages.post("/admin/ai/feature")
async def ai_feature(request: Request, h: Hub = Depends(hub)) -> Response:
    from . import admin_web as w

    claims, form = await _form(request, h)
    fid, on = str(form.get("id") or "")[:60], str(form.get("on") or "") == "1"
    aiusage.register_brain_jobs(h)
    f = aiusage.FEATURES.get(fid)
    if f is None:
        return w._back("No AI feature by that name.")
    aiusage.set_on(h, fid, on)
    h.db.log("ai.feature", "ok", person_id=claims.get("per"), device_id=claims.get("dev"), target=fid,
             params={"on": on}, source="web")
    return w._back(f"{f.title} is {'on' if on else 'off'}.")


@pages.post("/admin/ai/cap")
async def ai_cap(request: Request, h: Hub = Depends(hub)) -> Response:
    from . import admin_web as w

    claims, form = await _form(request, h)
    raw = str(form.get("usd") or "").strip().lstrip("$")
    try:
        usd = float(raw) if raw else 0.0
    except ValueError:
        return w._back("Type the limit as a number of dollars, like 20.")
    if usd < 0 or usd > 10000:
        return w._back("The limit has to be between $0 and $10,000.")
    aiusage.set_cap(h, usd or None)
    h.db.log("ai.cap", "ok", person_id=claims.get("per"), device_id=claims.get("dev"), target="ai",
             params={"usd": usd or None}, source="web")
    return w._back(f"Monthly AI limit set to ${usd:.2f}." if usd else "Monthly AI limit removed.")
