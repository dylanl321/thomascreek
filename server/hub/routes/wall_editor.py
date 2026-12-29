"""The screen editor on the Wall tablets page: pages, tiles you drag and stretch, backgrounds and the screensaver.

The page holds the whole screen as one object and draws it as the tablet lays it out; Save sends that object back and
`wallscreens.check_screen` decides whether it stands. What a tile can be set to is TILE_OPTIONS here, so a new tile gets
its controls without touching the script. The screensaver's ready-made looks are arranged by the hub
(`wallscreens.compose_idle`), and can be moved about by hand afterwards.
"""

from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .. import wallidle, wallphotos
from .. import wallscreens as ws
from ..state import Hub
from ..wallcards import CARDS

PATH = "/admin/wall"

# Tiles in the order a person looks for them; anything not named here is listed under More.
GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Time and weather", ("clock", "weather", "outside", "radar", "rain", "hourly", "forecast", "warnings",
                          "wear", "sun", "moon", "outlook")),
    ("Family", ("plans", "week", "today", "calendar", "coming_up", "chores", "countdown", "days_until", "trips",
                "bedtimes", "people", "games", "note", "notes", "photo", "question")),
    ("For a child's room", ("my_day", "my_week", "my_lights", "my_colors", "sleep", "call_grownup", "kid_stars",
                              "kid_timer", "kid_quiz", "kid_joke", "kid_fact", "kid_move")),
    ("Kitchen", ("dinners", "dinner", "tonight", "recipe", "meals", "shopping", "timers", "ovens", "appliances",
                 "fridge", "bins")),
    ("The house", ("floor", "summary", "house_3d", "heads_up", "day_board", "alerts", "room", "rooms_bar", "scenes",
                   "thermostats", "room_temps", "lights_on", "open_things", "glance", "doors", "cameras", "activity",
                   "house_mode", "systems", "energy", "batteries", "goodnight", "printer", "console", "media_lights")),
    ("Fun and more", ("media", "music", "now_playing", "tree", "steam", "ask")),
)
SIZES = {"clock": (4, 2), "weather": (4, 2), "cameras": (8, 4), "alerts": (12, 1), "rooms_bar": (8, 1),
         "summary": (4, 1), "chores": (4, 4), "room": (4, 4), "today": (4, 3), "steam": (6, 4), "now_playing": (6, 2),
         "media": (12, 8), "floor": (12, 6), "ask": (3, 1), "scenes": (6, 2),
         "people": (4, 2), "doors": (4, 3), "energy": (4, 3),
         "tree": (4, 3)}

# (key, label, kind, choices): kind is select, text, area (a longer text), number, date, check, room or photos.
Option = tuple[str, str, str, Any]
TILE_OPTIONS: dict[str, tuple[Option, ...]] = {
    "clock": (("face", "Clock face", "select", ws.FACES),),
    "room": (("area", "Room", "room", None),),
    "scenes": (("area", "Room", "room", None),),
    "media_lights": (("area", "Room", "room", None),),
    "countdown": (("target", "Counts down to", "select",
                   {"school_bus": "Out the door on school days", "first_kid_bedtime": "The first bedtime",
                    "my_bedtime": "This child's bedtime (in their room)"}),),
    "chores": (("person", "Only for (first name, or me in a child's room)", "text", None),),
    "my_lights": (("area", "Room", "room", None),),
    "my_colors": (("area", "Room", "room", None),),
    "kid_stars": (("style", "Shows", "select", {"": "The week", "today": "Today's stars, for a little one"}),),
    "call_grownup": (("reasons", "A button for each reason (night)", "check", None),),
    "cameras": (("style", "Looks like", "select",
                 {"grid": "All in a grid", "one_big": "One big, the rest small", "single": "One camera"}),
                ("cameras", "Which cameras", "cameras", None)),
    "recipe": (("part", "Shows", "select", {"steps": "The steps", "ingredients": "The ingredients"}),),
    "radar": (("view", "Starts with", "select", {"near": "Around home", "region": "The whole region"}),),
    "media": (("style", "Shows", "select", {"": "What to watch", "now": "What is on, with its buttons"}),
              ("player", "Plays on (its name in Home Assistant)", "text", None),
              ("name", "What the room calls it", "text", None)),
    "music": (("player", "This tablet's speaker (its name; empty: the one in the room)", "text", None),),
    "hourly": (("step", "Every", "select", {"1": "Hour", "2": "Two hours"}),),
    "shopping": (("list", "Only this list", "text", None),),
    "days_until": (("title", "What it is", "text", None), ("date", "The day (empty: next holiday)", "date", None),
                   ("yearly", "Every year", "check", None), ("icon", "Emoji", "text", None)),
    "note": (("text", "Your words", "area", None),),
    "photo": (("every_s", "Seconds per photo", "number", None), ("photos", "Which photos (none: all)", "photos", None)),
}

PRESETS: dict[str, dict[str, Any]] = {
    "The house": {"kind": "house", "motion": "weather", "glass": 0.6},
    "Sky and weather": {"kind": "sky", "motion": "weather", "glass": 0.55},
    "Creek at dusk": {"kind": "gradient", "colors": ["#0b1d2a", "#14424a", "#c9805a"], "angle": 200,
                      "motion": "fireflies", "glass": 0.6},
    "Snowy night": {"kind": "gradient", "colors": ["#0b1430", "#27406b", "#8fa9c9"], "angle": 180, "motion": "snow",
                    "glass": 0.6},
    "Christmas": {"kind": "gradient", "colors": ["#0d2b1d", "#17462f", "#5a1620"], "angle": 160, "motion": "snow",
                  "glass": 0.6},
    "Autumn": {"kind": "gradient", "colors": ["#2a160d", "#7a3b16", "#c98a2e"], "angle": 170, "motion": "leaves",
               "glass": 0.6},
    "Ocean": {"kind": "gradient", "colors": ["#04212f", "#0b5a74", "#3fa7a5"], "angle": 0, "motion": "bubbles",
              "glass": 0.55},
    "Starry": {"kind": "gradient", "colors": ["#05060f", "#141433"], "angle": 180, "motion": "stars", "glass": 0.5},
    "Spring": {"kind": "gradient", "colors": ["#dfeee0", "#b7dcc6", "#f3d9d3"], "angle": 150, "glass": 0.75},
}

_HERE = Path(__file__).parent
STYLE = f"<style>{(_HERE / 'wall_editor.css').read_text()}</style>"
SCRIPT = (_HERE / "wall_editor.js").read_text()
PHOTO_SCRIPT = (_HERE / "wall_photos.js").read_text()


def _js(v: Any) -> str:
    """JSON that can sit inside a script element."""
    return json.dumps(v).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _when(h: Hub, at: float) -> str:
    return datetime.fromtimestamp(at, h.policy.tz).strftime("%a %b %-d, %-I:%M %p")


def editor(h: Hub, sid: str, csrf: str, screens: dict[str, dict[str, Any]], room_list: list[tuple[str, str]],
           cameras: list[tuple[str, str]]) -> str:
    e = html.escape
    sc = screens.get(sid)
    if sc is None:
        return f"<p class=werr>No screen called {e(sid)}.</p>"
    saved = h.db.kv_get(ws.KV_SCREENS) or {}
    themes = h.wall.themes()
    grid = sc.get("grid") or {"cols": ws.COLS, "rows": ws.ROWS}
    placed = {k for _, ks in GROUPS for k in ks}
    groups = [*GROUPS, ("More", tuple(k for k in ws.TILES if k not in placed))]
    data = {
        "id": sid, "csrf": csrf, "path": PATH, "cols": int(grid["cols"]), "rows": int(grid["rows"]),
        "doc": {k: sc.get(k) for k in ("name", "room", "theme", "page_name", "page_icon", "background", "layout",
                                       "pages", "night", "idle")},
        "tiles": ws.TILES, "about": {k: v[1] for k, v in CARDS.items()},
        "sizes": {**{k: list(v) for k, v in SIZES.items()}, **{k: [v[2], v[3]] for k, v in CARDS.items()}},
        "groups": [[name, list(ks)] for name, ks in groups if ks],
        "options": {k: [list(o) for o in v] for k, v in TILE_OPTIONS.items()}, "cards": list(CARDS),
        "themes": {tid: {"name": t.get("name") or tid, "colors": t["colors"]} for tid, t in themes.items()},
        "rooms": room_list, "cameras": cameras, "photos": list(wallphotos.files(h)),
        "backgrounds": ws.BACKGROUNDS, "motions": ws.MOTIONS, "presets": PRESETS,
        "styles": ws.IDLE_STYLES, "shows": {k: ws.TILES[k] for k in ws.IDLE_SHOWS}, "faces": ws.FACES,
        "atNight": wallidle.AT_NIGHT, "scene": wallidle.scene(h, int(grid["rows"]) > int(grid["cols"])),
        "maxPages": ws.MAX_PAGES + 1,
    }
    remove = ""
    if sid in saved:
        word = "Put the starter back" if sid in ws.STARTERS else "Remove this screen"
        remove = (f"<form method=post action={PATH}/remove><input type=hidden name=csrf value={csrf}>"
                  f"<input type=hidden name=id value='{e(sid)}'><button class=ghost>{word}</button></form>")
    versions = "".join(
        f"<li><form method=post action={PATH}/restore><input type=hidden name=csrf value={csrf}>"
        f"<input type=hidden name=id value='{e(sid)}'><input type=hidden name=version value='{e(v['id'])}'>"
        f"Until {_when(h, v['at'])}, changed {'on ' + e(str(v['by'])) if v.get('by') else 'here'} "
        f"<button class=ghost2>Put this back</button></form></li>" for v in h.wall.versions(sid))
    if versions:
        remove += f"<details><summary>Earlier versions</summary><ul>{versions}</ul></details>"
    note = ("Starter screen: saving keeps your version over it, and you can put the starter back any time."
            if sid not in saved else "Saved on the hub.")
    return f"""{STYLE}
<section class=card id=editor><h2>Edit {e(str(sc.get('name') or sid))} <span class=dim>{e(sid)}</span></h2>
<p class=dim>{note} Drag a tile to move it, pull its corner to stretch it, tap a name below to add one. Every tablet
showing this screen changes within seconds of saving.</p>
<div class=we><div>
<div class=wetabs id=wetabs></div><div id=wecanvas></div>
<p class=werr id=webad></p><div class=wepal id=wepal></div></div>
<div class=wef><div id=weside></div>
<p><button type=button id=wesave>Save screen</button> <a href={PATH}>Close</a></p>
<p id=wesay role=status></p>
<details><summary>Save a copy instead</summary><label>Its id <input id=wecopy maxlength=40
placeholder='kitchen-2'></label><button type=button class=ghost2 id=wesaveas>Save the copy</button></details>
{remove}</div></div></section>
<script>const W={_js(data)};
{SCRIPT}</script>"""


def photos(h: Hub, csrf: str) -> str:
    """The family's pictures: add and remove."""
    have = wallphotos.files(h)
    cells = "".join(
        f"<form method=post action={PATH}/photos/remove class=wephoto><input type=hidden name=csrf value={csrf}>"
        f"<input type=hidden name=id value={pid}><img loading=lazy alt='' src='{PATH}/photo/{pid}'>"
        f"<button class=ghost>Remove</button></form>" for pid in have)
    return f"""<style>.wephotos{{display:flex;flex-wrap:wrap;gap:12px}}.wephoto img{{width:150px;height:100px;
object-fit:cover;border-radius:8px;display:block;margin-bottom:4px}}</style>
<p class=dim>For backgrounds, photo tiles and the screensaver. They stay on the hub and only the house's own devices
read them. {len(have)} of {wallphotos.MAX_PHOTOS}.</p>
<form method=post action={PATH}/photos enctype=multipart/form-data id=wpform>
<input type=hidden name=csrf value={csrf}>
<input type=file name=photo accept='image/*' multiple required aria-label='Photos to add'> <button>Add photos</button>
<span id=wpsay class=dim role=status></span></form>
<div class=wephotos style='margin-top:12px'>{cells}</div>
<script>{PHOTO_SCRIPT}</script>"""


def idle_layout(q: dict[str, str]) -> list[dict[str, Any]]:
    cols, rows = int(q.get("cols") or ws.COLS), int(q.get("rows") or ws.ROWS)
    if not 4 <= cols <= 16 or not 4 <= rows <= 16:
        raise ValueError("grid")
    return ws.compose_idle(q.get("style") or "clock", (q.get("shows") or "").split(","), cols, rows,
                           q.get("face") or "digital")


def screen_from_doc(raw: str, base: dict[str, Any]) -> dict[str, Any]:
    """What the editor sent over the screen as it was: moments, links and the grid stay."""
    try:
        doc = json.loads(raw)
    except ValueError:
        doc = None
    if not isinstance(doc, dict):
        raise ws.WallError(400, "bad_screen", "The page sent something the hub can't read. Reload it and try again.")
    out = {k: v for k, v in base.items() if k not in ("id", "updated_at")}
    for k in ("name", "room", "theme", "page_name", "page_icon", "background", "layout", "pages", "night", "idle"):
        v = doc.get(k)
        if v in (None, "", []):
            out.pop(k, None)
        else:
            out[k] = v
    return out


def query(sid: str) -> str:
    return f"edit={quote(sid)}"
