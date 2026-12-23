"""The Wall tablets page of the hub web page (/admin/wall): every wall tablet, what it shows and why, and the tools to
change how the walls look.

Draws hub/wallscreens.py and nothing else decides here: which screen a tablet gets, the house mode's swap and the
tiles a caller may see all come from `h.wall`. The page shows

- each tablet running our wall app: its room, app version, when it last called, problems it reported, the screen it
  shows right now with the reason (house mode, AI or its own), and a drawing of that screen in its theme;
- the tablets still on Fully Kiosk, read from Home Assistant, so the switch can be planned (Fully Kiosk stays until
  Dylan agrees to switch);
- setup steps while no tablet runs our app;
- every screen as a drawing, with an editor (tiles, theme, night and idle) that previews as you type, and the themes.

"Live view" is the hub drawing the layout it sends. Tablet cameras never record or send pictures anywhere.
"""

from __future__ import annotations

import html
import importlib
import json
import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import wallscreens as ws
from ..policy import WALL_PLATFORM
from ..state import Hub
from . import admin_web
from .admin_web import _csrf, _form_session, _headers, _home_only, _login_page, _nav, _page, _session
from .deps import hub

pages = APIRouter(tags=["admin-web"], include_in_schema=False)
PATH = "/admin/wall"
ICON = '<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 8h8M8 12h3m2 0h3M8 16h8"/>'


def _menu() -> None:
    """Put Wall tablets in the left menu right after TVs. The grouped menu (admin_web.add_page) takes it when it is
    there; the plain area list gets it otherwise. Only this file names the page, so the menu shows it only when the
    page exists."""
    add = getattr(admin_web, "add_page", None)
    if callable(add):
        add(PATH, "Wall tablets", group="Watching", after="/admin/devices", icon=ICON, words="screens kiosk tablets")
        return
    if PATH in admin_web.AREA_PATHS:
        return
    areas = list(admin_web.AREAS)
    at = next((i + 1 for i, (p, _) in enumerate(areas) if p == "/admin/devices"), len(areas))
    areas.insert(at, (PATH, "Wall tablets"))
    setattr(admin_web, "AREAS", tuple(areas))  # noqa: B010 - the tuple grows by one; mypy pins its length
    admin_web.AREA_PATHS.add(PATH)
    admin_web.ICONS[PATH] = ICON



def _links() -> None:
    """Point the shared link cards (hub/links.py, when present) at this page's tablet and screen cards."""
    try:
        links = importlib.import_module("hub.links")
    except ImportError:
        return
    pages_map = getattr(links, "PAGES", None)
    if isinstance(pages_map, dict):
        pages_map["tablet"] = PATH + "#t-{key}"
        pages_map["screen"] = PATH + "?edit={key}#editor"


_menu()
_links()

ONLINE_S = 10 * 60          # a tablet that called in the last 10 minutes is up
STALE_S = 24 * 3600         # after a day without a call it is down
FULLY_TTL_S = 60            # Home Assistant's Fully Kiosk read is kept a minute
ADD_ROWS = 3                # empty tile rows in the editor

# One template: each Fully Kiosk device in Home Assistant with its model, room, battery and screen state.
FULLY_TEMPLATE = """{%- set ns = namespace(rows=[]) -%}
{%- for d in integration_entities('fully_kiosk') | map('device_id') | reject('none') | unique -%}
{%- set ents = device_entities(d) | list -%}
{%- set bat = ents | select('match', 'sensor\\..*battery') | list -%}
{%- set scr = ents | select('match', '(switch|light)\\..*screen') | list -%}
{%- set ns.rows = ns.rows + [{
  'name': device_attr(d, 'name_by_user') or device_attr(d, 'name'),
  'model': device_attr(d, 'model'), 'area': area_name(d),
  'battery': states(bat[0]) if bat else none,
  'screen': states(scr[0]) if scr else none}] -%}
{%- endfor -%}{{ ns.rows | tojson }}"""
_fully: dict[str, Any] = {"at": 0.0, "rows": None, "error": None}


def _go(msg: str, query: str = "", anchor: str = "") -> RedirectResponse:
    q = f"m={quote(msg)}" + (f"&{query}" if query else "")
    return RedirectResponse(f"{PATH}?{q}{anchor}", status_code=303)


def _ago(ts: float | None) -> str:
    if not ts:
        return "never"
    s = int(time.time() - ts)
    if s < 90:
        return "just now"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    return f"{s // 86400} d ago"


# ------------------------------------------------------------------ data


def tablets(h: Hub) -> list[dict[str, Any]]:
    """Devices that are wall tablets: our wall app, or any device given to a Shared tablet person."""
    out = []
    for d in h.db.all("SELECT id, name, model, platform, app_version, person_id, status, last_seen_at, created_at "
                      "FROM devices WHERE status='active'"):
        person = h.db.person(d["person_id"]) if d.get("person_id") else None
        ours = d.get("platform") == WALL_PLATFORM
        if not ours and not (person and person.get("role") == "tablet"):
            continue
        seen = d.get("last_seen_at") or 0
        age = time.time() - seen if seen else None
        state = ("bad" if d["status"] != "active" or person is None or age is None or age > STALE_S
                 else "ok" if age <= ONLINE_S else "warn")
        out.append({**d, "person": person, "ours": ours, "state": state,
                    "areas": list((person or {}).get("areas") or []) + list((person or {}).get("shared_areas") or [])})
    out.sort(key=lambda t: (not t["ours"], str(t["name"]).lower()))
    return out


def problems(h: Hub, device_id: str, days: int = 7) -> dict[str, int]:
    """Errors, crashes and freezes the tablet reported to the hub's metrics in the last week."""
    try:
        row = h.metrics.store.all(
            "SELECT SUM(kind='error') AS errors, SUM(kind IN ('crash','anr')) AS crashes FROM events "
            "WHERE device=? AND ts>=?", [device_id, time.time() - days * 86400])[0]
        return {"errors": int(row.get("errors") or 0), "crashes": int(row.get("crashes") or 0)}
    except Exception:  # noqa: BLE001 - a missing count never breaks the page
        return {"errors": 0, "crashes": 0}


def showing(h: Hub, device: dict[str, Any]) -> dict[str, Any] | None:
    """What this tablet shows right now and why: the same pick its own call to /v1/wall/screen gets (at home)."""
    try:
        s = h.subject_for(h.db.device(device["id"]) or device, True)
        if s.role not in ws.VIEWERS:
            return None
        return h.wall.pick(s, device["id"])
    except Exception:  # noqa: BLE001
        return None


def home_screens(screens: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Screens a room shows of its own: not one a house moment swaps in."""
    from ..housemode import WALL_PREFS

    moments = {sid for rooms in WALL_PREFS.values() for ids in rooms.values() for sid in ids}
    for sc in screens.values():
        moments |= set((sc.get("moments") or {}).values())
    return [sc for sid, sc in screens.items() if sid not in moments]


def room_now(h: Hub, home: dict[str, Any]) -> dict[str, Any]:
    """What a tablet whose own screen is `home` would show right now (the house mode's swap)."""
    try:
        return h.wall._moment(h.wall.screens(), home)
    except Exception:  # noqa: BLE001
        return {**home, "_extra": {}}


async def fully_tablets(h: Hub) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Tablets still running Fully Kiosk, from Home Assistant. Cached a minute; never raises."""
    if time.time() - _fully["at"] < FULLY_TTL_S:
        return _fully["rows"], _fully["error"]
    rows, err = None, None
    if not getattr(h.ha, "enabled", False):
        err = "Home Assistant isn't connected, so the hub can't list the Fully Kiosk tablets."
    else:
        try:
            raw = json.loads(await h.ha.render(FULLY_TEMPLATE))
            rows = [r for r in raw if isinstance(r, dict) and r.get("name")] if isinstance(raw, list) else []
        except Exception:  # noqa: BLE001
            err = "Home Assistant didn't answer about the Fully Kiosk tablets just now."
    _fully.update(at=time.time(), rows=rows, error=err)
    return rows, err


KV_ROOM_RECORDS = "wall.room_records"   # {area id: people row id}: the house's own record for a room's tablets
_areas: dict[str, Any] = {"at": 0.0, "rows": None}


def room_records(h: Hub) -> dict[str, str]:
    """A tablet belongs to the house and a room, not to a person (Dylan, Dec 23 2026). Underneath, policy still reads a
    people row with role "tablet" and the room as its area; these rows are the house's own, one per room, and no
    person list shows them."""
    return dict(h.db.kv_get(KV_ROOM_RECORDS) or {})


def house_record_ids(h: Hub) -> set[str]:
    return set(room_records(h).values())


def room_record(h: Hub, area: str, name: str) -> dict[str, Any]:
    """The house's record for tablets in `area`, made the first time a tablet goes there."""
    recs = room_records(h)
    person = h.db.person(recs.get(area)) if recs.get(area) else None
    if person is None or person.get("role") != "tablet":
        person = h.db.add_person(f"{name} wall tablet"[:60], "tablet", areas=[area])
        recs[area] = person["id"]
        h.db.kv_set(KV_ROOM_RECORDS, recs)
    return person


def waiting(h: Hub) -> list[dict[str, Any]]:
    """Wall tablets that joined and wait for a room."""
    return h.db.all("SELECT * FROM devices WHERE status='pending' AND platform=? ORDER BY created_at", [WALL_PLATFORM])


async def rooms(h: Hub) -> list[tuple[str, str]]:
    """Rooms a tablet can go in: Home Assistant's areas (id, name), else the rooms the screens name."""
    if time.time() - _areas["at"] > FULLY_TTL_S or _areas["rows"] is None:
        rows: list[tuple[str, str]] = []
        try:
            if getattr(h.ha, "enabled", False):
                rows = [(str(a["id"]), str(a.get("name") or a["id"])) for a in await h.ha.areas()
                        if isinstance(a, dict) and a.get("id")]
        except Exception:  # noqa: BLE001 - the screens' rooms stand in
            rows = []
        _areas.update(at=time.time(), rows=rows)
    out = list(_areas["rows"] or [])
    known = {ws._slug(i) for i, _ in out} | {ws._slug(n) for _, n in out}
    for sc in h.wall.screens().values():
        r = sc.get("room")
        if r and ws._slug(r) not in known:
            out.append((ws._slug(r), str(r)))
            known.add(ws._slug(r))
    return sorted(out, key=lambda x: x[1].lower())


def place(h: Hub, device: dict[str, Any], area: str, name: str) -> dict[str, Any]:
    """Approve a waiting tablet, or move one: it joins the house's record for that room and reloads its screen."""
    person = room_record(h, area, name)
    h.db.update("devices", "id", device["id"], {"person_id": person["id"], "status": "active"})
    h.db.execute("UPDATE inbox SET acked_at=? WHERE group_key=? AND acked_at IS NULL",
                 [time.time(), f"device:{device['id']}"])
    try:
        h.bus.publish({"type": "snapshot", "data": {"reason": "role_changed"}})
    except Exception:  # noqa: BLE001
        pass
    h.wall._changed(None)
    return person


# ------------------------------------------------------------------ drawing


def _theme(h: Hub, screen: dict[str, Any]) -> dict[str, Any]:
    themes = h.wall.themes()
    return themes.get(screen.get("theme") or "") or themes[ws.DEFAULT_THEME["id"]]


def _hint(t: dict[str, Any]) -> str:
    p = t.get("params") or {}
    for key in ("area", "style", "scope", "player"):
        if isinstance(p.get(key), str):
            return p[key].replace("_", " ")
    if isinstance(p.get("areas"), list):
        return ", ".join(str(a).replace("_", " ") for a in p["areas"][:3])
    return ""


def draw(screen: dict[str, Any], theme: dict[str, Any], *, width: int = 320, night: bool = False,
         layout: list[dict[str, Any]] | None = None, dom_id: str = "") -> str:
    """The screen as the tablet lays it out: the grid, each tile in its cells, in the theme's colours."""
    e = html.escape
    grid = screen.get("grid") or {"cols": ws.COLS, "rows": ws.ROWS}
    cols, rows = int(grid.get("cols") or ws.COLS), int(grid.get("rows") or ws.ROWS)
    c = dict(theme.get("colors") or ws.DEFAULT_THEME["colors"])
    if night:
        c.update((theme.get("night") or {}).get("colors") or {})
    radius = max(2, int(theme.get("radius") or 12) * width // 1280)
    tiles = []
    for t in layout if layout is not None else screen.get("layout") or []:
        label = ws.TILES.get(t.get("tile", ""), t.get("tile", ""))
        hint = _hint(t) if int(t.get("h") or 1) > 1 else ""
        look = " · look only" if t.get("access") in ("look", "doorbell") else ""
        tiles.append(
            f"<div class=wtile style='grid-column:{int(t['x']) + 1}/span {int(t['w'])};grid-row:{int(t['y']) + 1}/span "
            f"{int(t['h'])};background:{e(c['surface'])};border-radius:{radius}px' title='{e(label)} "
            f"({int(t['x'])},{int(t['y'])} {int(t['w'])}x{int(t['h'])}){e(look)}'>"
            f"<b style='color:{e(c['text'])}'>{e(label)}</b>"
            + (f"<small style='color:{e(c['muted'])}'>{e(hint)}</small>" if hint else "") + "</div>")
    attr = f" id={dom_id}" if dom_id else ""
    return (f"<div class=wscreen{attr} data-cols={cols} data-rows={rows} style='width:{width}px;aspect-ratio:"
            f"{cols * 106}/{rows * 100};grid-template-columns:repeat({cols},1fr);grid-template-rows:repeat({rows},1fr);"
            f"background:{e(c['bg'])};border-color:{e(c['accent'])}'>{''.join(tiles)}</div>")


def swatches(theme: dict[str, Any]) -> str:
    e = html.escape
    return "".join(f"<i class=sw title='{e(k)} {e(v)}' style='background:{e(v)}'></i>"
                   for k, v in (theme.get("colors") or {}).items())


# ------------------------------------------------------------------ page parts

STYLE = """<style>
.wscreen{display:grid;gap:3px;padding:4px;border:2px solid;border-radius:12px;box-sizing:border-box;overflow:hidden}
.wtile{display:flex;flex-direction:column;justify-content:center;align-items:center;text-align:center;overflow:hidden;
padding:2px;min-width:0}
.wtile b,.wtile small{max-width:100%;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.wtile b{font-size:11px;font-weight:600;line-height:1.15}.wtile small{font-size:9px;line-height:1.1}
.wrow{display:flex;gap:18px;flex-wrap:wrap;align-items:flex-start}
.wcard{flex:1 1 340px;min-width:300px}
.wgal{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px}
.wgal .card{margin:0}
.sw{display:inline-block;width:16px;height:16px;border-radius:4px;margin-right:3px;border:1px solid var(--line)}
.why{font-size:13px;color:var(--dim)}
.steps li{margin:6px 0}
.tilegrid{display:grid;grid-template-columns:minmax(120px,1.4fr) repeat(4,48px) minmax(90px,1fr) auto;gap:6px;
align-items:center}.tilegrid>*{min-width:0}.tilegrid select,.tilegrid input{width:100%;box-sizing:border-box}
.tilegrid input.p{font:12px ui-monospace,Menlo,monospace}
.wform label{display:inline-flex;gap:6px;align-items:center;margin:4px 12px 4px 0}
.werr{color:var(--bad)}
.colors label{display:inline-flex;flex-direction:column;font-size:12px;margin:4px 8px 4px 0}
ul.plain{list-style:none;padding:0;margin:6px 0}ul.plain li{margin:8px 0}
.kstate{display:inline-flex;gap:5px;align-items:center;font-size:12px;font-weight:400}
.kstate .dot{width:8px;height:8px;border-radius:50%;display:inline-block}
.colors input[type=color]{width:56px;height:32px;padding:0;border:1px solid var(--line);border-radius:6px}
</style>"""


def label(screens: dict[str, dict[str, Any]], sid: str | None) -> str:
    """A screen's name, with its id when another screen has the same name (the moment screens share room names)."""
    sc = screens.get(sid or "") or {}
    name = str(sc.get("name") or sid or "")
    twins = [k for k, v in screens.items() if str(v.get("name") or k) == name]
    return f"{name} ({str(sid).replace('_', ' ').capitalize()})" if len(twins) > 1 else name


def _state_dot(state: str) -> str:
    word = {"ok": "up", "warn": "quiet", "bad": "down"}[state]
    return f"<span class='kstate {state}'><span class=dot></span>{word}</span>"


def _screen_options(screens: dict[str, dict[str, Any]], current: str | None, *, auto: str) -> str:
    e = html.escape
    out = [f"<option value=''{'' if current else ' selected'}>{e(auto)}</option>"]
    for sid, sc in sorted(screens.items(), key=lambda kv: str(kv[1].get("name") or kv[0]).lower()):
        out.append(f"<option value={e(sid)}{' selected' if sid == current else ''}>{e(label(screens, sid))}"
                   f"{' · ' + e(str(sc['room'])) if sc.get('room') else ''}</option>")
    return "".join(out)


def _why(picked: dict[str, Any] | None, home: str | None, shown: str, mode_name: str | None) -> str:
    e = html.escape
    if not picked or picked.get("screen") in (None, home) and shown == home:
        return "Its own screen" + (f" (house mode: {e(mode_name)})" if mode_name else "")
    by = {"ai": "the hub's AI picked it", "rules": "house mode rule", "moments": "the screen's own moment"}.get(
        str(picked.get("by")), "house mode")
    why = picked.get("why")
    return f"{e(str(why)) + ' · ' if why else ''}{by}"


def _room_form(csrf: str, device_id: str, room_list: list[tuple[str, str]], current: str | None, *,
               action: str, button: str) -> str:
    e = html.escape
    opts = "".join(f"<option value='{e(i)}'{' selected' if current and ws._slug(i) == ws._slug(current) else ''}>"
                   f"{e(n)}</option>" for i, n in room_list)
    pick = "" if current else "<option value='' selected disabled>Which room?</option>"
    return (f"<form method=post action={PATH}/{action} class=fform style='margin:6px 0'>"
            f"<input type=hidden name=csrf value={csrf}><input type=hidden name=device value='{e(device_id)}'>"
            f"<select name=room required>{pick}{opts}</select><button>{e(button)}</button></form>")


def _waiting_html(h: Hub, csrf: str, room_list: list[tuple[str, str]]) -> str:
    e = html.escape
    rows = []
    for d in waiting(h):
        where = f" from {e(str(d['enrolled_ip']))}" if d.get("enrolled_ip") else ""
        rows.append(
            f"<div class=row style='flex-wrap:wrap;gap:10px'><div><b>{e(str(d['name']))}</b> <span class=dim>"
            f"{e(str(d.get('model') or ''))} · app {e(str(d.get('app_version') or 'unknown'))} · joined "
            f"{_ago(d.get('created_at'))}{where}</span></div><div class=factions style='margin:0'>"
            f"{_room_form(csrf, d['id'], room_list, None, action='approve', button='Approve for this room')}"
            f"<form method=post action={PATH}/forget class=inline><input type=hidden name=csrf value={csrf}>"
            f"<input type=hidden name=device value='{e(d['id'])}'><button class=ghost>Not ours</button></form>"
            f"</div></div>")
    if not rows:
        return ""
    return (f"<section class=card id=waiting><h2>Waiting to join <span class=pill-warn>{len(rows)}</span></h2>"
            f"<p class=dim>A wall tablet belongs to the house and its room, not to a person. Pick its room; it shows "
            f"that room's screen straight away.</p>{''.join(rows)}</section>")


def _tablet_card(h: Hub, t: dict[str, Any], csrf: str, screens: dict[str, dict[str, Any]],
                 mode_name: str | None, room_list: list[tuple[str, str]]) -> str:
    e = html.escape
    assign = h.wall.assignments().get(t["id"])
    now = showing(h, t)
    person = t["person"]
    if person is None:
        return (f"<div class='card wcard'><h3>{e(str(t['name']))} {_state_dot('bad')}</h3>"
                f"<p>Not in a room yet.</p>"
                f"{_room_form(csrf, t['id'], room_list, None, action='move', button='Put it in this room')}</div>")
    extra = (now or {}).get("_extra") or {}
    shown = (now or {}).get("id")
    home = (now or {}).get("home_screen") or shown
    rooms = ", ".join(a.replace("_", " ") for a in t["areas"]) or "no room set"
    room_move = ""
    owned = t["ours"] and person["id"] not in house_record_ids(h) and person.get("role") != "tablet"
    if owned:
        # A wall tablet approved as someone's device carries that person's rights (an admin's, even). It belongs to
        # the house and a room (Dylan, Dec 23 2026): one step moves it there and drops the person's rights at once.
        rooms = "not in a room"
        room_move = (f"<div class=pill-warn style='display:inline-block;margin-top:8px'>Approved as "
                     f"{e(str(person.get('name')))}'s device, so it has their {e(str(person.get('role')))} rights. "
                     f"Move it to a room to make it the house's.</div>"
                     + _room_form(csrf, t["id"], room_list, None, action="move", button="Move to this room"))
    elif t["ours"]:
        room_move = "<div class=dim style='margin-top:6px'>Move to another room</div>" + _room_form(
            csrf, t["id"], room_list, (t["areas"] or [None])[0], action="move", button="Move")
    pr = problems(h, t["id"])
    bits = [f"room {e(rooms)}", f"app {e(str(t.get('app_version') or 'unknown'))}",
            f"last call {_ago(t.get('last_seen_at'))}"]
    if pr["crashes"] or pr["errors"]:
        bits.append(f"<a href='/admin/metrics?device={quote(t['id'])}'>{pr['crashes']} crashes, {pr['errors']} "
                    f"errors this week</a>")
    else:
        bits.append("no problems reported this week")
    if not t["ours"]:
        bits.append("<span class=pill-warn>not our wall app: plain tablet rights, no locks or cameras</span>")
    light = extra.get("light")
    light_html = (f" · tablet light <i class=sw style='background:{e(light['color'])}'></i>"
                  if isinstance(light, dict) and light.get("color") else "")
    drawing = ""
    if now:
        sc = {k: v for k, v in now.items() if k != "_extra"}
        sc["layout"] = h.wall._for(h.subject_for(h.db.device(t["id"]) or t, True), sc.get("layout") or [])
        drawing = (f"<p><b>Showing now: {e(label(screens, shown))}</b>"
                   f"{' instead of ' + e(label(screens, home)) if home != shown else ''}"
                   f"<br><span class=why>{_why(extra.get('picked'), home, str(shown), mode_name)}"
                   f"{light_html}</span></p>"
                   f"{draw(sc, _theme(h, sc), width=360)}")
    return (f"<div class='card wcard' id='t-{e(t['id'])}'><h3>{e(str(t['name']))} {_state_dot(t['state'])}</h3>"
            f"<p class=dim>{' · '.join(bits)}</p>{drawing}"
            f"<form method=post action={PATH}/assign class=fform style='margin-top:10px'>"
            f"<input type=hidden name=csrf value={csrf}><input type=hidden name=device value='{e(t['id'])}'>"
            f"<label>Its own screen <select name=screen>"
            f"{_screen_options(screens, assign, auto='Automatic: the screen for its room')}</select></label>"
            f"<button>Save</button> <a href='{PATH}?edit={quote(str(home or 'default'))}#editor'>Edit this screen</a>"
            f"</form>{room_move}</div>")


def _fully_section(rows: list[dict[str, Any]] | None, err: str | None, ours: list[dict[str, Any]]) -> str:
    e = html.escape
    if err:
        return f"<p class=dim>{e(err)}</p>"
    if not rows:
        return "<p class=dim>Home Assistant lists no Fully Kiosk tablets.</p>"
    our_rooms = {ws._slug(a) for t in ours if t["ours"] for a in t["areas"]}
    out = []
    for r in rows:
        screen = str(r.get("screen") or "")
        up = screen not in ("", "unavailable", "unknown")
        bat = r.get("battery")
        bat_txt = f"battery {e(str(bat))}%" if bat not in (None, "unavailable", "unknown") else ""
        both = r.get("area") and ws._slug(str(r["area"])) in our_rooms
        state = (f"screen {e(screen)}" if up else "not answering in Home Assistant")
        note = " · <span class=tag>our app is in this room too</span>" if both else ""
        sub = " · ".join(x for x in (e(str(r.get("model") or "")), e(str(r.get("area") or "no room")), bat_txt,
                                     state) if x)
        out.append(f"<li><b>{e(str(r['name']))}</b> {_state_dot('ok' if up else 'bad')}"
                   f"<div class=dim>{sub}{note}</div></li>")
    return f"<ul class=plain>{''.join(out)}</ul>"


SETUP = """<ol class=steps>
<li><b>Install the wall app</b> on the tablet next to Fully Kiosk (Fully Kiosk stays until you choose to switch).</li>
<li><b>Open it once.</b> It finds the hub on the home Wi-Fi and asks to join. It shows up at the top of this page
under Waiting to join.</li>
<li><b>Pick its room and approve.</b> A wall tablet belongs to the house and its room, not to a person. Our wall
app at home gets locks, garage and cameras.</li>
<li><b>It shows the screen for its room</b> by itself. Pick a different one below if you like, or edit the room's
screen; every tablet showing it changes within seconds, no new app build needed.</li>
</ol>
<p class=dim>Tablet cameras are never used to record or send pictures. The drawings on this page are the layout the hub
sends, not a photo of the room.</p>"""


def _right_now(h: Hub, screens: dict[str, dict[str, Any]], mode: dict[str, Any] | None) -> str:
    e = html.escape
    head = ""
    if mode:
        head = (f"<p><b>House mode: {e(str(mode.get('name') or mode.get('id')))}</b>"
                f"<br><span class=why>{e(str(mode.get('why') or ''))}</span></p>")
    rows = []
    for home in home_screens(screens):
        now = room_now(h, home)
        extra = now.get("_extra") or {}
        if now.get("id") == home["id"]:
            what = "its own screen"
        else:
            why = _why(extra.get("picked"), home["id"], now["id"], None)
            what = f"<b>{e(label(screens, now.get('id')))}</b> ({why})"
        rows.append(f"<li><b>{e(str(home.get('room') or home.get('name')))}</b>: {what}</li>")
    return (f"{head}<p class=dim>A tablet in each room would show:</p><ul class=plain>{''.join(rows)}</ul>"
            f"<p class=dim>House mode rules decide first; the hub's AI may pick among the saved screens once per mode "
            f"change. A landscape screen never lands on the portrait Master panel.</p>")


def _gallery(h: Hub, screens: dict[str, dict[str, Any]], used: dict[str, list[str]]) -> str:
    e = html.escape
    saved = h.db.kv_get(ws.KV_SCREENS) or {}
    cards = []
    for sid, sc in sorted(screens.items(), key=lambda kv: (kv[0] != "default", str(kv[1].get("room") or "~"), kv[0])):
        theme = _theme(h, sc)
        kind = ("saved over the starter" if sid in saved and sid in ws.STARTERS else "saved" if sid in saved
                else "starter")
        grid = sc.get("grid") or {"cols": ws.COLS, "rows": ws.ROWS}
        shape = "portrait" if grid.get("rows", 8) > grid.get("cols", 12) else "landscape"
        who = ", ".join(e(n) for n in used.get(sid, [])) or "no tablet"
        moments = ", ".join(f"{e(k)} → {e(v)}" for k, v in (sc.get("moments") or {}).items())
        night = sc.get("night") or {}
        meta = [f"id {e(sid)}", f"{e(str(sc.get('room') or 'any room'))}", shape,
                f"theme {e(str(theme.get('name') or theme['id']))}",
                f"{len(sc.get('layout') or [])} tiles", f"<span class=tag>{kind}</span>"]
        cards.append(
            f"<div class=card id='s-{e(sid)}'><h3>{e(label(screens, sid))}</h3>"
            f"{draw(sc, theme, width=280)}<p class=dim>{' · '.join(meta)}<br>On: {who}"
            f"{'<br>Moments: ' + moments if moments else ''}"
            f"{'<br>Night ' + e(str(night.get('from'))) + '–' + e(str(night.get('to'))) if night.get('from') else ''}"
            f"</p><p><a class=btn href='{PATH}?edit={quote(sid)}#editor'>Edit</a> "
            f"<a href='{PATH}?edit={quote(sid)}&night=1#editor'>See at night</a></p></div>")
    return f"<div class=wgal>{''.join(cards)}</div>"


def _editor(h: Hub, sid: str, csrf: str, screens: dict[str, dict[str, Any]], night: bool) -> str:
    e = html.escape
    sc = screens.get(sid)
    if sc is None:
        return f"<p class=werr>No screen called {e(sid)}.</p>"
    saved = h.db.kv_get(ws.KV_SCREENS) or {}
    themes = h.wall.themes()
    theme = _theme(h, sc)
    grid = sc.get("grid") or {"cols": ws.COLS, "rows": ws.ROWS}
    tile_opts = "".join(f"<option value={k}>{e(v)}</option>" for k, v in ws.TILES.items())

    def row(i: int, t: dict[str, Any] | None) -> str:
        t = t or {}
        sel = tile_opts.replace(f"value={t.get('tile')}>", f"value={t.get('tile')} selected>") if t else \
            "<option value=''>Add a tile…</option>" + tile_opts
        params = json.dumps(t.get("params") or {}, separators=(",", ":")) if t.get("params") else ""
        return (f"<select name=tile_{i}>{sel}</select>"
                + "".join(f"<input type=number name={k}_{i} value='{e(str(t.get(k, '')))}' min=0 "
                          f"max={grid['cols'] if k in ('x', 'w') else grid['rows']} placeholder={k}>"
                          for k in ("x", "y", "w", "h"))
                + f"<input class=p name=params_{i} value='{e(params)}' placeholder='settings (JSON), optional'>"
                + (f"<label class=dim title='Remove this tile'><input type=checkbox name=drop_{i} value=1></label>" if t
                   else "<span></span>"))

    layout = sc.get("layout") or []
    rows = [row(i, t) for i, t in enumerate(layout)] + [row(len(layout) + j, None) for j in range(ADD_ROWS)]
    theme_opts = "".join(f"<option value={e(tid)}{' selected' if tid == theme['id'] else ''}>"
                         f"{e(str(t.get('name') or tid))}"
                         f"</option>" for tid, t in themes.items())
    idle = sc.get("idle") or {}
    nt = sc.get("night") or {}
    remove = ""
    if sid in saved:
        word = "Put the starter back" if sid in ws.STARTERS else "Remove this screen"
        remove = (f"<form method=post action={PATH}/remove style='display:inline'><input type=hidden name=csrf "
                  f"value={csrf}><input type=hidden name=id value='{e(sid)}'>"
                  f"<button class=ghost2>{word}</button></form>")
    colors = {k: theme["colors"][k] for k in ("bg", "surface", "text", "muted", "accent")}
    if night:
        colors.update({k: v for k, v in ((theme.get("night") or {}).get("colors") or {}).items() if k in colors})
    labels = dict(ws.TILES)
    starter_note = ("Starter screen: saving keeps your version over it, and you can put the starter back any time."
                    if sid not in saved else "Saved on the hub.")
    gc, gr = int(grid["cols"]), int(grid["rows"])
    prev_style = (f"width:420px;aspect-ratio:{gc * 106}/{gr * 100};grid-template-columns:repeat({gc},1fr);"
                  f"grid-template-rows:repeat({gr},1fr);background:{e(colors['bg'])};border-color:{e(colors['accent'])}")
    here = f"{PATH}?edit={quote(sid)}"
    day_night = (f'Night colours. <a href="{here}#editor">Day</a>' if night
                 else f'<a href="{here}&night=1#editor">See it at night</a>')
    idle_dim = str(idle.get("dim")) if idle.get("dim") is not None else ""
    script = f"""<script>
(function(){{const f=document.getElementById('wedit'),box=document.getElementById('wprev'),
C={json.dumps(colors)},L={json.dumps(labels)},cols={int(grid['cols'])},rows={int(grid['rows'])},n={len(rows)};
function draw(){{box.textContent='';const used={{}};let bad='';
for(let i=0;i<n;i++){{const k=f['tile_'+i].value;if(!k||(f['drop_'+i]&&f['drop_'+i].checked))continue;
const v=['x','y','w','h'].map(a=>parseInt(f[a+'_'+i].value,10));if(v.some(isNaN))continue;
const [x,y,w,h]=v;if(w<1||h<1||x+w>cols||y+h>rows)bad=bad||(L[k]+' goes outside the grid');
for(let a=x;a<x+w;a++)for(let b=y;b<y+h;b++){{const c=a+','+b;
if(used[c])bad=bad||(L[k]+' overlaps '+used[c]);used[c]=L[k]}}
const d=document.createElement('div');d.className='wtile';
d.style.gridColumn=(x+1)+'/span '+w;d.style.gridRow=(y+1)+'/span '+h;
d.style.background=C.surface;d.style.borderRadius='6px';
const t=document.createElement('b');t.style.color=C.text;t.textContent=L[k];
d.appendChild(t);box.appendChild(d)}}
document.getElementById('wbad').textContent=bad;}}
f.addEventListener('input',draw);f.addEventListener('change',draw);draw();}})();
</script>"""
    return f"""
<section class=card id=editor><h2>Edit {e(str(sc.get('name') or sid))} <span class=dim>{e(sid)}</span></h2>
<p class=dim>{starter_note}
Grid {gc} x {gr}: x counts columns from the left (0 to {gc - 1}), y rows from
the top (0 to {gr - 1}); w and h are how many cells a tile covers. Tiles may not overlap. Every tablet
showing this screen changes within seconds of saving.</p>
<div class=wrow><div>
<div id=wprev class=wscreen style="{prev_style}"></div>
<p class=werr id=wbad></p>
<p class=dim>{day_night}</p>
</div>
<form id=wedit method=post action={PATH}/save class="wform fform" style="flex:1 1 460px;min-width:0;display:block">
<input type=hidden name=csrf value={csrf}><input type=hidden name=id value='{e(sid)}'>
<label>Name <input name=name value='{e(str(sc.get('name') or ''))}' maxlength=60></label>
<label>Room <input name=room value='{e(str(sc.get('room') or ''))}' maxlength=60 placeholder='any room'></label>
<label>Theme <select name=theme>{theme_opts}</select></label>
<h3>Tiles</h3><div class=tilegrid>
<b>Tile</b><b>x</b><b>y</b><b>w</b><b>h</b><b>Settings</b><b title='Remove'>✕</b>{''.join(rows)}</div>
<h3>Night</h3>
<label>From <input name=night_from value='{e(str(nt.get('from') or ''))}' placeholder='22:00' size=5></label>
<label>To <input name=night_to value='{e(str(nt.get('to') or ''))}' placeholder='06:30' size=5></label>
<label>Brightness <input type=number step=0.05 min=0.01 max=1 name=night_brightness
value='{e(str(nt.get('brightness') or ''))}'></label>
<h3>When nobody touches it</h3>
<label>After seconds <input type=number min=15 max=3600 name=idle_after
value='{e(str(idle.get('after_s') or ''))}'></label>
<label>Dim <input type=number step=0.05 min=0 max=0.9 name=idle_dim value='{e(idle_dim)}'></label>
<span class=dim>{len(idle.get('layout') or [])} idle tiles kept as they are.</span>
<h3>Save</h3>
<label>Save as <input name=new_id value='{e(sid)}' maxlength=40 pattern='[a-z0-9][a-z0-9_-]*'></label>
<span class=dim>Change the id to save a copy instead.</span>
<p><button>Save screen</button> <a href={PATH}>Close</a></p>
</form></div>
<p>{remove}</p>
</section>{script}"""


def _themes(h: Hub, csrf: str, edit_theme: str | None) -> str:
    e = html.escape
    themes = h.wall.themes()
    cards = []
    for tid, t in themes.items():
        cards.append(f"<li><b>{e(str(t.get('name') or tid))}</b> <span class=dim>{e(tid)}</span> {swatches(t)} "
                     f"<a href='{PATH}?theme={quote(tid)}#themes'>Change colours</a></li>")
    form = ""
    t = themes.get(edit_theme or "") or {}
    if t:
        inputs = "".join(f"<label>{k}<input type=color name=c_{k} value='{e(str(t['colors'][k])[:7])}'></label>"
                         for k in ws.THEME_COLORS)
        night = (t.get("night") or {}).get("colors") or {}
        ninputs = "".join(
            f"<label>{k}<input type=color name=n_{k} value='{e(str(night.get(k) or t['colors'][k])[:7])}'></label>"
            for k in ("bg", "surface", "text", "muted", "accent"))
        form = f"""<form method=post action={PATH}/theme class="wform fform" style="display:block;margin-top:12px">
<input type=hidden name=csrf value={csrf}><input type=hidden name=id value='{e(edit_theme or '')}'>
<h3>{e(str(t.get('name') or edit_theme))}</h3>
<label>Name <input name=name value='{e(str(t.get('name') or ''))}' maxlength=60></label>
<label>Corner radius <input type=number name=radius min=0 max=48 value='{int(t.get('radius') or 0)}'></label>
<label>Text size <input type=number step=0.05 name=scale min=0.6 max=2
value='{float((t.get('type') or {}).get('scale') or 1)}'></label>
<div class=colors><b>Day</b><br>{inputs}</div><div class=colors><b>Night</b><br>{ninputs}</div>
<p><button>Save theme</button> <a href={PATH}#themes>Close</a></p></form>"""
    return f"<ul class=plain>{''.join(cards)}</ul>{form}"


async def _body(h: Hub, claims: dict[str, Any], q: dict[str, str]) -> str:
    e = html.escape
    csrf = _csrf(claims)
    screens = h.wall.screens()
    tabs = tablets(h)
    try:
        mode = h.housemode.current()
    except Exception:  # noqa: BLE001
        mode = None
    mode_name = str(mode.get("name")) if isinstance(mode, dict) and mode.get("name") else None
    ours = [t for t in tabs if t["ours"]]
    up = [t for t in ours if t["state"] == "ok"]
    fully, fully_err = await fully_tablets(h)
    used: dict[str, list[str]] = {}
    for t in tabs:
        now = showing(h, t)
        if now:
            used.setdefault(str(now.get("home_screen") or now.get("id")), []).append(str(t["name"]))

    summary = (f"{len(ours)} tablet{'s' if len(ours) != 1 else ''} on our wall app, {len(up)} up"
               + (f" · {len(fully)} still on Fully Kiosk" if fully else "")
               + (f" · house mode {e(mode_name)}" if mode_name else ""))
    msg = q.get("m")
    flash = f"<p class=card style='padding:10px 14px'>{e(msg)}</p>" if msg else ""
    room_list = await rooms(h)
    if tabs:
        tablet_html = ("<div class=wrow>" + "".join(_tablet_card(h, t, csrf, screens, mode_name, room_list)
                                                    for t in tabs)
                       + "</div>")
    else:
        tablet_html = ("<p><b>No tablet runs our wall app yet.</b> The screens below are ready; a tablet shows the one "
                       "for its room as soon as it joins.</p>" + SETUP)
    editor = _editor(h, q["edit"], csrf, screens, q.get("night") == "1") if q.get("edit") else ""
    return f"""{_nav(PATH, h)}{STYLE}
<h1>Wall tablets</h1><p class=dim>{summary}</p>{flash}
{_waiting_html(h, csrf, room_list)}
<section class=card><h2>Tablets</h2>{tablet_html}</section>
<div class=wrow>
<section class="card wcard"><h2>Right now</h2>{_right_now(h, screens, mode)}</section>
<section class="card wcard"><h2>Still on Fully Kiosk</h2>
<p class=dim>Read from Home Assistant. Fully Kiosk stays installed until you choose to switch a tablet to our app.
Find a tablet's address on the <a href=/admin/network/devices>Network devices</a> page.</p>
{_fully_section(fully, fully_err, tabs)}</section>
</div>
{editor}
<section class=card id=screens><h2>Screens</h2>
<p class=dim>Every screen the hub can send, drawn as the tablet lays it out in its theme. Starters come with the hub;
a screen you save with the same id replaces its starter. Moment screens (school morning, dinner, wind down, night)
are swapped in by house mode.</p>{_gallery(h, screens, used)}</section>
<section class=card id=themes><h2>Themes</h2>{_themes(h, csrf, q.get('theme'))}</section>"""


# ------------------------------------------------------------------ routes


@pages.get(PATH)
async def wall_page(request: Request, h: Hub = Depends(hub)) -> Response:
    _home_only(request, h)
    claims = _session(request, h)
    if not claims:
        return HTMLResponse(_login_page(), headers=_headers())
    q = {k: str(v) for k, v in request.query_params.items()}
    return HTMLResponse(_page("Wall tablets", await _body(h, claims, q)), headers=_headers())


def _who(claims: dict[str, Any]) -> str | None:
    return claims.get("per")


@pages.post(PATH + "/assign")
async def assign(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    did = str(form.get("device") or "")
    sid = str(form.get("screen") or "") or None
    if h.db.device(did) is None:
        return _go("That tablet isn't on the hub any more.")
    try:
        h.wall.assign(did, sid)
    except ws.WallError as exc:
        return _go(exc.message)
    h.db.log("wall.screen", "assigned", person_id=_who(claims), target=f"{did}:{sid or 'auto'}")
    name = (h.db.device(did) or {}).get("name") or "The tablet"
    return _go(f"{name} now shows {'the screen for its room' if not sid else sid}.", anchor=f"#t-{did}")


def _num(v: Any) -> float | None:
    try:
        return float(str(v)) if str(v).strip() != "" else None
    except ValueError:
        return None


def screen_from_form(form: Any, base: dict[str, Any]) -> dict[str, Any]:
    """The editor's fields as a screen body; what the form doesn't show (idle tiles, moments, grid) is kept."""
    layout = []
    i = 0
    while f"tile_{i}" in form:
        kind = str(form.get(f"tile_{i}") or "")
        if kind and form.get(f"drop_{i}") != "1":
            got = [_num(form.get(f"{k}_{i}")) for k in ("x", "y", "w", "h")]
            nums = [n for n in got if n is not None]
            if len(nums) != 4:
                raise ws.WallError(400, "bad_tile", f"{ws.TILES.get(kind, kind)} needs x, y, w and h")
            raw = str(form.get(f"params_{i}") or "").strip()
            try:
                params = json.loads(raw) if raw else {}
            except ValueError:
                raise ws.WallError(400, "bad_tile", f"{ws.TILES.get(kind, kind)}: settings aren't valid JSON") from None
            tile: dict[str, Any] = {"tile": kind, "x": int(nums[0]), "y": int(nums[1]), "w": int(nums[2]),
                                    "h": int(nums[3])}
            if params:
                tile["params"] = params
            layout.append(tile)
        i += 1
    out = {k: v for k, v in base.items() if k not in ("id", "updated_at")}
    out.update(name=str(form.get("name") or base.get("name") or "").strip() or base.get("name"),
               room=str(form.get("room") or "").strip() or None, theme=str(form.get("theme") or base.get("theme")),
               layout=layout)
    nf, nt, nb = str(form.get("night_from") or "").strip(), str(form.get("night_to") or "").strip(), \
        _num(form.get("night_brightness"))
    if nf or nt:
        out["night"] = {"from": nf, "to": nt, "brightness": nb if nb is not None else 0.15}
    else:
        out.pop("night", None)
    after, dim = _num(form.get("idle_after")), _num(form.get("idle_dim"))
    if base.get("idle") or after is not None:
        calm = [t for t in layout if t["tile"] in ("clock", "weather")] or layout[:1]
        idle = dict(base.get("idle") or {"layout": calm})
        if after is not None:
            idle["after_s"] = int(after)
        if dim is not None:
            idle["dim"] = dim
        out["idle"] = idle
    return out


@pages.post(PATH + "/save")
async def save(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    sid = str(form.get("id") or "")
    new_id = str(form.get("new_id") or sid).strip()
    screens = h.wall.screens()
    if sid not in screens:
        return _go("That screen isn't on the hub any more.")
    try:
        body = screen_from_form(form, screens[sid])
        h.wall.save_screen(new_id, body)
    except ws.WallError as exc:
        return _go(f"Not saved: {exc.message}", query=f"edit={quote(sid)}", anchor="#editor")
    h.db.log("wall.screen", "saved", person_id=_who(claims), target=new_id)
    return _go(f"Saved {body.get('name') or new_id}. Tablets showing it change within seconds.",
               query=f"edit={quote(new_id)}", anchor="#editor")


@pages.post(PATH + "/remove")
async def remove(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    sid = str(form.get("id") or "")
    try:
        h.wall.delete_screen(sid)
    except ws.WallError as exc:
        return _go(exc.message)
    h.db.log("wall.screen", "removed", person_id=_who(claims), target=sid)
    if sid in ws.STARTERS:
        return _go(f"Put the starter {sid} back.", query=f"edit={quote(sid)}", anchor="#editor")
    for did, a in h.wall.assignments().items():
        if a == sid:
            h.wall.assign(did, None)
    return _go(f"Removed {sid}. Tablets that showed it went back to the screen for their room.")


@pages.post(PATH + "/theme")
async def theme(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    tid = str(form.get("id") or "")
    base = h.wall.themes().get(tid)
    if base is None:
        return _go("That theme isn't on the hub any more.")
    body = {k: v for k, v in base.items() if k != "id"}
    body["name"] = str(form.get("name") or base.get("name") or tid)
    body["colors"] = {k: str(form.get(f"c_{k}") or base["colors"][k]) for k in ws.THEME_COLORS}
    night = dict((base.get("night") or {}).get("colors") or {})
    for k in ("bg", "surface", "text", "muted", "accent"):
        v = str(form.get(f"n_{k}") or "")
        if v:
            night[k] = v
    body["night"] = {**(base.get("night") or {}), "colors": night}
    r, s = _num(form.get("radius")), _num(form.get("scale"))
    if r is not None:
        body["radius"] = int(r)
    if s is not None:
        body["type"] = {**(base.get("type") or {}), "scale": s}
    try:
        h.wall.save_theme(tid, body)
    except ws.WallError as exc:
        return _go(f"Not saved: {exc.message}", query=f"theme={quote(tid)}", anchor="#themes")
    h.db.log("wall.theme", "saved", person_id=_who(claims), target=tid)
    return _go(f"Saved the {body['name']} theme. Tablets using it change within seconds.", anchor="#themes")


@pages.post(PATH + "/approve")
async def approve(request: Request, h: Hub = Depends(hub)) -> Response:
    """Approve a waiting wall tablet for a room: one step, no person."""
    claims, form = await _form_session(request, h)
    d = h.db.device(str(form.get("device") or ""))
    area = str(form.get("room") or "")
    if d is None or d["status"] == "revoked":
        return _go("That tablet isn't waiting any more; open the app on it again from home Wi-Fi.")
    if d.get("platform") != WALL_PLATFORM:
        return _go("Only our wall app is approved here; approve other devices on the People page.")
    names = dict(await rooms(h))
    if area not in names:
        return _go("Pick the room it hangs in.", anchor="#waiting")
    place(h, d, area, names[area])
    h.db.log("device.assign", "ok", person_id=_who(claims), device_id=claims.get("dev"), target=d["id"],
             params={"room": area}, source="web")
    return _go(f"Approved {d['name']} for {names[area]}. It shows that room's screen now.", anchor=f"#t-{d['id']}")


@pages.post(PATH + "/move")
async def move(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    d = h.db.device(str(form.get("device") or ""))
    area = str(form.get("room") or "")
    if d is None or d["status"] != "active" or d.get("platform") != WALL_PLATFORM:
        return _go("That tablet isn't on the hub any more.")
    if d["id"] == claims.get("dev"):
        return _go("That's the device this page is signed in with, so it stays as it is.")
    names = dict(await rooms(h))
    if area not in names:
        return _go("Pick a room.")
    was = h.db.person(d.get("person_id")) if d.get("person_id") else None
    place(h, d, area, names[area])
    h.db.log("device.assign", "moved", person_id=_who(claims), device_id=claims.get("dev"), target=d["id"],
             params={"room": area}, source="web")
    if was and was["id"] not in house_record_ids(h) and was.get("role") != "tablet":
        return _go(f"{d['name']} is the house's now, in {names[area]}. It no longer has {was['name']}'s rights.",
                   anchor=f"#t-{d['id']}")
    return _go(f"{d['name']} is in {names[area]} now.", anchor=f"#t-{d['id']}")


@pages.post(PATH + "/forget")
async def forget(request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    d = h.db.device(str(form.get("device") or ""))
    if d is None or d["status"] == "revoked":
        return _go("That tablet is already gone.")
    who = h.db.person(claims.get("per")) or {}
    h.revoke_device(d, reason=f"by {who.get('name') or 'admin'} on the wall tablets page")
    h.db.execute("UPDATE inbox SET acked_at=? WHERE group_key=? AND acked_at IS NULL",
                 [time.time(), f"device:{d['id']}"])
    return _go(f"Removed {d['name']}.")
