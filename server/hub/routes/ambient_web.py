"""The Ambiance page of the hub web page: the shelves the hub planned, search, favorites and schedules.

The same data the TVs and phones read from `/v1/ambient/...`; nothing here is drawn differently. Favorites made
here are the signed-in person's own.
"""

from __future__ import annotations

import html
import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ..ambient_schedule import ScheduleError
from ..ambient_scenes import CATEGORIES, SceneError
from ..state import Hub
from .admin_health import ago
from .admin_web import _csrf, _form_session, _headers, _home_only, _login_page, _nav, _page, _session
from .deps import hub

pages = APIRouter(tags=["admin-web"], include_in_schema=False)
PATH = "/admin/ambiance"
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
STATE_WORDS = {"ready": "Saved on the hub", "saving": "Saving", "queued": "Saving soon", "failed": "Opens in YouTube",
               "online": "Opens in YouTube"}


def _go(msg: str, q: str | None = None) -> RedirectResponse:
    return RedirectResponse(f"{PATH}?m={quote(msg)}" + (f"&q={quote(q)}" if q else ""), status_code=303)


def _owner(claims: dict[str, Any]) -> str | None:
    return f"person:{claims['per']}" if claims.get("per") else None


def _scene_row(h: Hub, csrf: str, item: dict[str, Any], stars: set[str], q: str = "") -> str:
    e = html.escape
    vid = e(item["id"])
    sub = " · ".join(x for x in (item.get("channel"), _length(item.get("duration_s")),
                                 STATE_WORDS.get(item.get("state") or "", "")) if x)
    starred = item["id"] in stars
    star = (f"<form method=post action={PATH}/favorite class=inline><input type=hidden name=csrf value={csrf}>"
            f"<input type=hidden name=id value={vid}><input type=hidden name=q value='{e(q)}'>"
            f"<input type=hidden name=on value={'0' if starred else '1'}>"
            f"<button class='btn light small'>{'&#9733; Favorite' if starred else '&#9734; Favorite'}</button></form>")
    return (f"<div class=row><div><a href='https://www.youtube.com/watch?v={vid}' target=_blank rel=noopener>"
            f"{e(item.get('title') or item['id'])}</a><div class=dim>{e(sub)}</div></div>{star}</div>")


def _length(seconds: Any) -> str:
    if not isinstance(seconds, (int, float)) or seconds <= 0:
        return ""
    minutes = int(seconds // 60)
    return f"{(minutes + 30) // 60} hr" if minutes >= 90 else f"{minutes} min"


def _shelves(h: Hub, csrf: str, page: dict[str, Any], stars: set[str]) -> str:
    e = html.escape
    out = []
    for shelf in page["categories"]:
        if shelf.get("kind") == "favorites":
            continue
        kind = {"ai": "This week", "category": "Always there"}.get(shelf.get("kind") or "", "")
        why = f" · {e(shelf['why'])}" if shelf.get("why") else ""
        rows = "".join(_scene_row(h, csrf, i, stars) for i in shelf["items"])
        out.append(f"<details class=key><summary><span>{e(shelf['title'])}</span>"
                   f"<span class=dim>{kind}{why} · {len(shelf['items'])} scenes</span></summary>"
                   f"<div class=kbody>{rows}</div></details>")
    return "<div class=card>" + "".join(out) + "</div>" if out else "<p class=dim>No scenes yet. Is YouTube on?</p>"


def _schedules(h: Hub, csrf: str) -> str:
    e = html.escape
    tvs = {i: t for i, t in h.tv_app.tvs().items() if t.get("status") == "approved"}
    rows = []
    for s in h.ambient.schedules.rows():
        names = ", ".join(e(str((tvs.get(t) or {}).get("name") or t)) for t in s["tvs"])
        days = "Every day" if len(s["days"]) == 7 else ", ".join(DAYS[d] for d in s["days"])
        until = f" to {e(s['until'])}" if s.get("until") else ""
        scene = s["scene"] if s["scene"] in ("season", "favorites", "shuffle") else \
            (h.ambient.scenes.item(s["scene"]) or {}).get("title") or s["scene"]
        power = ("turns on" if s.get("power_on") else "") + (", off at the end" if s.get("power_off") else "")
        last = s.get("last_run") or {}
        result = ""
        if last:
            bits = [f"{e(t.get('name') or t['id'])}: {e(' '.join(t.get('steps') or []))}"
                    for t in last.get("tvs") or []]
            result = f"<div class=dim>Last run {ago(last.get('at'))}. {' '.join(bits)}</div>"
        sid = e(s["id"])
        buttons = "".join(
            f"<form method=post action={PATH}/schedule/{sid}/{act} class=inline>"
            f"<input type=hidden name=csrf value={csrf}>"
            f"<button class='btn light small'>{label}</button></form>"
            for act, label in (("run", "Start now"), ("toggle", "Turn off" if s.get("enabled") else "Turn on"),
                               ("delete", "Delete")))
        state = "" if s.get("enabled") else " <span class=tag>off</span>"
        rows.append(f"<div class=row><div><b>{e(s['name'])}</b>{state}<div class=dim>{days} at {e(s['at'])}{until} · "
                    f"{names} · {e(str(scene))}{' · ' + power if power else ''}</div>{result}</div>"
                    f"<div>{buttons}</div></div>")
    listing = "<div class=card>" + "".join(rows) + "</div>" if rows else "<p class=dim>No schedules yet.</p>"
    tv_checks = "".join(f"<label><input type=checkbox name=tvs value='{e(i)}'> {e(str(t.get('name') or i))}"
                        f"{' (kids)' if t.get('profile') == 'kids' else ''}</label>" for i, t in tvs.items())
    day_checks = "".join(f"<label><input type=checkbox name=days value={n} checked> {d}</label>"
                         for n, d in enumerate(DAYS))
    favs = h.ambient.scenes.house_favorites()
    options = ("<option value=season>The hub's pick for the season</option>"
               "<option value=favorites>One of our favorites</option><option value=shuffle>Shuffle everything</option>"
               + "".join(f"<option value='{e(str(f['id']))}'>{e(str(f.get('title') or f['id']))}</option>"
                         for f in favs))
    form = f"""<div class=card><form method=post action={PATH}/schedule class=edit>
<input type=hidden name=csrf value={csrf}>
<input name=name placeholder="Name, like Christmas evenings" maxlength=60>
<div class=dim>TVs</div>{tv_checks or '<span class=dim>No approved TVs.</span>'}
<div class=dim>Days</div>{day_checks}
<label>Start <input type=time name=at value="17:30" required></label>
<label>Stop <input type=time name=until></label>
<label>Scene <select name=scene>{options}</select></label>
<label><input type=checkbox name=power_on value=1 checked> Turn the TV on</label>
<label><input type=checkbox name=power_off value=1> Turn it off at the stop time</label>
<div><button>Add schedule</button></div></form></div>"""
    return listing + "<h3>New schedule</h3>" + form


def _body(h: Hub, claims: dict[str, Any], msg: str | None, q: str, results: list[dict[str, Any]] | None) -> str:
    e = html.escape
    csrf = _csrf(claims)
    scenes = h.ambient.scenes
    owner = _owner(claims)
    stars = scenes.favorite_ids(owner)
    page = scenes.page(None, False, True, h.ambient._now(None), owner=owner)
    planned = (scenes._saved().get("ai") or {})
    by = "the house AI (Claude)" if planned.get("by") == "ai" else "the plain list (no Claude key or it didn't answer)"
    when = f" {ago(planned.get('planned_at'))}" if planned.get("planned_at") else ""
    search = ""
    if results is not None:
        search = ("<div class=card>" + "".join(_scene_row(h, csrf, i, stars, q) for i in results) + "</div>"
                  if results else "<p class=dim>Nothing found.</p>")
    mine = scenes.favorites(owner)
    house = [v for v in scenes.house_favorites() if v.get("id") not in stars]
    fav_html = ("<div class=card>" + "".join(_scene_row(h, csrf, i, stars) for i in mine) + "</div>"
                if mine else "<p class=dim>Star a scene below, or from a TV or phone.</p>")
    if house:
        fav_html += ("<details style='margin-top:8px'><summary>Other people's and TVs' favorites "
                     f"({len(house)})</summary><div class=card>"
                     + "".join(_scene_row(h, csrf, scenes._out(v, scenes._clips()), stars) for v in house)
                     + "</div></details>")
    youtube = "" if h.youtube.enabled else \
        "<p class=flash>YouTube is turned off on the hub, so nothing can be found or saved.</p>"
    return f"""{_nav(PATH, h)}
<div class=head><div><h1>Ambiance</h1><div class=dim>Fireplaces, snowy cabins and holiday scenes on the TVs</div></div>
<form method=post action={PATH}/refresh class=inline><input type=hidden name=csrf value={csrf}>
<button class='btn light'>Plan again now</button></form></div>
{f'<p class=flash>{e(msg)}</p>' if msg else ''}{youtube}
<p class=lede>This week's shelves were planned by {by}{when}, from the date, the holidays coming up and the house's
favorites. Children and kids' TVs only see the hub's lists, never a search.</p>
<h2>Search YouTube</h2>
<div class=card><form method=get action={PATH} class=fform>
<input name=q value='{e(q)}' placeholder="snowy cabin, aquarium, a YouTube link" maxlength=100>
<label><input type=checkbox name=long value=1 checked> 15 minutes and longer</label><button>Search</button></form></div>
{search}
<h2>Your favorites</h2>{fav_html}
<h2>Schedules</h2>
<p class=dim>At the start time the hub turns the TV on (HDMI-CEC over network debugging, or Home Assistant for
Apple TVs), opens Thomas Creek TV and plays the scene. Scenes saved on the hub loop without ads.</p>
{_schedules(h, csrf)}
<h2>Shelves</h2>{_shelves(h, csrf, page, stars)}"""


@pages.get(PATH)
async def ambiance_page(request: Request, h: Hub = Depends(hub)) -> Response:
    _home_only(request, h)
    claims = _session(request, h)
    if not claims:
        return HTMLResponse(_login_page(), headers=_headers())
    q = " ".join((request.query_params.get("q") or "").split())[:100]
    results = None
    if q and h.youtube.enabled:
        try:
            results = await h.ambient.scenes.search(q, long_only=request.query_params.get("long") == "1")
        except Exception:  # noqa: BLE001
            results = []
    return HTMLResponse(_page("Ambiance", _body(h, claims, request.query_params.get("m"), q, results)),
                        headers=_headers())


@pages.post(PATH + "/favorite")
async def favorite(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    owner = _owner(claims)
    q = str(form.get("q") or "") or None
    if owner is None:
        return _go("Sign in as a person to keep favorites.", q)
    try:
        item = await h.ambient.scenes.set_favorite(owner, str(form.get("id") or ""), form.get("on") == "1")
    except SceneError as exc:
        return _go(exc.message, q)
    return _go(("Added to" if item.get("favorite") else "Taken out of") + " your favorites.", q)


@pages.post(PATH + "/refresh")
async def refresh(request: Request, h: Hub = Depends(hub)) -> Response:
    await _form_session(request, h)
    started = time.monotonic()
    filled = await h.ambient.scenes.refresh_ai(force=True)
    return _go(f"Planned again: {filled} shelves filled in {time.monotonic() - started:.0f} s.")


@pages.post(PATH + "/schedule")
async def add_schedule(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    body = {
        "name": str(form.get("name") or ""),
        "tvs": [str(t) for t in form.getlist("tvs")],
        "days": [int(d) for d in form.getlist("days") if str(d).isdigit()],
        "at": str(form.get("at") or ""),
        "until": str(form.get("until") or "") or None,
        "scene": str(form.get("scene") or "season"),
        "power_on": form.get("power_on") == "1",
        "power_off": form.get("power_off") == "1",
    }
    try:
        row = h.ambient.schedules.save(body, who=claims.get("per"))
    except ScheduleError as exc:
        return _go(exc.message)
    h.db.log("ambient.schedule_add", "ok", person_id=claims.get("per"), target=row["id"], source="web")
    return _go(f"Added {row['name']}.")


@pages.post(PATH + "/schedule/{sid}/{act}")
async def schedule_action(sid: str, act: str, request: Request, h: Hub = Depends(hub)) -> Response:
    claims, _ = await _form_session(request, h)
    schedules = h.ambient.schedules
    try:
        row = schedules.get(sid)
        if act == "run":
            result = await schedules.run(row, who="web")
            ok = sum(1 for t in result["tvs"] if t["ok"])
            return _go(f"Started on {ok} of {len(result['tvs'])} TVs. See the steps under the schedule.")
        if act == "toggle":
            schedules.save({"enabled": not row.get("enabled")}, sid)
            return _go("Turned it " + ("off." if row.get("enabled") else "on."))
        if act == "delete":
            schedules.delete(sid)
            h.db.log("ambient.schedule_remove", "ok", person_id=claims.get("per"), target=sid, source="web")
            return _go("Deleted.")
    except ScheduleError as exc:
        return _go(exc.message)
    return _go("That isn't something a schedule does.")


__all__ = ["pages", "CATEGORIES"]
