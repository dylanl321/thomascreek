"""Wall tablet screens: what each Android wall tablet shows, kept on the hub as data (Dec 2026).

The wall tablets (Kitchen, Master, Basement) used to show Home Assistant in Fully Kiosk. Our own app draws a
screen the hub sends: a grid of tiles from a fixed set, a theme made of tokens, and an idle layout shown after a
while without a touch. A change saved here reaches every tablet at once (a `wall_screen` event on /v1/events),
so a new look never needs a new app build.

The hub decides, the tablet draws (AGENTS.md rule 1): which screen a tablet gets, which tiles a caller may see,
and how much a tile may do with nobody signed in. Tiles read the hub's existing bodies (`/v1/home`, presence,
weather, dinner, tree); this module only says where they go and how they look.

Contract: /mnt/project-files/api/wall-screen-contract.md (shared with the design thread) and server/docs/wall.md.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from collections.abc import Collection
from datetime import datetime
from pathlib import Path
from typing import Any

from . import wallidle, wallphotos, wallsleep
from .db import new_id
from .policy import WALL_PLATFORM, Subject
from .wallcards import CARDS

KV_SCREENS = "wall.screens"     # {id: screen}
KV_THEMES = "wall.themes"       # {id: theme}
KV_ASSIGN = "wall.assign"       # {device_id: screen id}
KV_VERSIONS = "wall.versions:"  # + screen id: [{id, at, by, screen}], newest first; screen null is the hub's starter

COLS = 12
ROWS = 8
MAX_TILES = 24
MAX_SCREENS = 40
MAX_VERSIONS = 10
MAX_ICON = 8                    # one emoji, some of which are several characters
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

# The fixed tile set. A tablet that doesn't know a tile (an older build) draws an empty card with the tile's
# label, never a crash; the hub only lets these ids be saved.
TILES: dict[str, str] = {
    "summary": "Right now",      # the hub's one-line house sentence (the phone's Now line)
    "rooms_bar": "Rooms",        # room chips with a short state; a tap opens that room's panel
    "countdown": "Countdown",    # the hub's next deadline (the school bus), with warn/alert minutes
    "steam": "Steam shower",     # status_and_start or settings (the basement steam shower)
    "clock": "Clock",
    "weather": "Weather",
    "floor": "Floor plan",       # each room lit as it is; a tap brings its controls in, a finger up or down dims it
    "room": "Room",              # lights, climate and scenes for one area (params.area)
    "scenes": "Scenes",
    "people": "Who's home",
    "doors": "Doors and locks",
    "cameras": "Cameras",
    "now_playing": "Now playing",
    "media": "Watch",            # films and shows, played on the room's TV (hub/wallmedia.py)
    "today": "Today",
    "dinner": "Dinner",
    "chores": "Chores",
    "alerts": "Alerts",
    "tree": "Christmas tree",
    "energy": "Energy",
    "ask": "Ask Thomas Creek",
    **{k: v[0] for k, v in CARDS.items()},  # drawn by one plain card (hub/wallcards.py)
}

# How much a tile may do follows the caller's own rights (hub/policy.py): `doors` without the doors capability comes
# back "look" (state only), `cameras` without the cameras capability "doorbell" (the doorbell picture while it rings).
# Dylan chose full control on our wall tablets (Dec 23 2026), which policy.WALL_EXTRA gives them.
NARROWED: dict[str, tuple[str, str]] = {"doors": ("doors", "look"), "cameras": ("cameras", "doorbell")}
# Roles that see a screen at all. Guests and phones nobody was given to get nothing.
VIEWERS = ("admin", "adult", "child", "tablet")
# The tiles a child-like caller gets (rule 9: kids first). A list of what is allowed, so a new tile stays off the
# tablets in the children's rooms until somebody decides whether it belongs there: put it here, or in CHILD_NOT.
CHILD_TILES = frozenset((
    "clock", "weather", "outside", "rain", "hourly", "forecast", "warnings", "wear", "sun", "moon", "outlook",
    "today", "calendar", "chores", "countdown", "days_until", "trips", "bedtimes", "people", "games", "note", "notes",
    "photo", "question", "dinner", "tonight", "recipe", "meals", "shopping", "bins", "summary", "heads_up", "alerts",
    "room", "scenes",
    "now_playing", "tree", "ask",
    "my_day", "my_lights", "my_colors", "my_week", "sleep", "call_grownup",
    "kid_stars", "kid_timer", "kid_quiz", "kid_joke", "kid_fact", "kid_move"))
CHILD_NOT = frozenset((
    "doors", "cameras", "energy", "steam", "open_things", "activity", "systems", "thermostats", "lights_on", "ovens",
    "radar", "batteries", "appliances", "console", "fridge", "house_mode", "media", "printer", "room_temps",
    "rooms_bar", "music", "timers", "glance", "house_3d", "media_lights",
    "floor", "coming_up", "goodnight", "plans", "dinners", "week", "day_board"))
# The first wall app that draws cards and pages. An older one gets the screen without them, not a row of apologies.
CARDS_FROM = (0, 3, 0)
SKY_FROM = (0, 8, 0)            # and the first that draws the weather behind the tiles without painting them again
PLAN_FROM = (0, 9, 0)           # and the first that draws the floor plan
STAGE_FROM = (0, 9, 4)          # and the first with a console's own page, its controller on it
FULL_FROM = (0, 9, 5)           # and the first that has the clock and the lights inside the page of what is on
DAY_FROM = (0, 9, 13)           # and the first that draws the overview beside the house and the day on its standby page
PLAN_TILES = ("floor", "coming_up")
MEDIA_FROM = (0, 4, 0)          # and the first that draws Watch
MAX_PAGES = 8                   # besides the first

# What may lie behind the tiles, for a screen, one of its pages or its screensaver. Without one, the theme's own.
BACKGROUNDS: dict[str, str] = {
    "color": "One colour", "gradient": "Blended colours", "sky": "Sky, following the time of day and the weather",
    "house": "The house by the creek, by season and time of day",
    "photo": "A photo", "album": "Photos, one after another",
}
MOTIONS: dict[str, str] = {
    "none": "Nothing", "weather": "Follow the weather", "snow": "Snow", "rain": "Rain", "stars": "Stars",
    "leaves": "Falling leaves", "bubbles": "Bubbles", "fireflies": "Fireflies",
}
# The screensaver's ready-made looks and what may be on it, arranged by compose_idle().
IDLE_STYLES: dict[str, str] = {
    "clock": "Big clock", "scene": "Clock in the sky, the picture clear below",
    "photo": "Photo frame", "dashboard": "Dashboard", "blank": "Only the background",
    "day": "The day: the kids' plans in the morning, dinner and tomorrow in the evening",
}
IDLE_SHOWS = ("heads_up", "glance", "weather", "hourly", "forecast", "calendar", "now_playing", "summary", "days_until",
              "trips", "meals", "games", "bins", "appliances", "bedtimes", "sun", "people", "note", "photo",
              "wear", "rain", "chores", "moon", "question")
# An app from before 0.7.0 draws the last two as Digital.
FACES = {"digital": "Digital", "bold": "Bold", "stacked": "Stacked", "analog": "Hands", "words": "In words",
         "ring": "Ring", "arc": "The sun's path"}

THEME_COLORS = ("bg", "surface", "text", "muted", "accent", "ok", "warn", "alert")

DEFAULT_THEME: dict[str, Any] = {
    "id": "creek",
    "name": "Creek",
    "colors": {"bg": "#0F1A17", "surface": "#1B2A25", "text": "#F2F5F3", "muted": "#9DB0A8",
               "accent": "#6FCF97", "ok": "#6FCF97", "warn": "#F2C94C", "alert": "#EB5757"},
    "radius": 20,
    "type": {"scale": 1.0, "family": "rounded"},
    "background": {"image": None, "dim": 0.0},
    "night": {"colors": {"bg": "#000000", "surface": "#0B0F0E", "text": "#C9D1CD", "muted": "#5F6E68",
                         "accent": "#3E8E63"}},
}


# Starter screens and themes, shipped as data so a new design is a file swap (hub/wall_starters.json). A screen or
# theme saved on the hub with the same id replaces its starter.
STARTER_FILE = Path(__file__).with_name("wall_starters.json")


def _load_starters() -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    raw = json.loads(STARTER_FILE.read_text())
    themes = {tid: {"id": tid, **t} for tid, t in raw.get("themes", {}).items()}
    screens = {sid: {**s, "id": sid} for sid, s in raw.get("screens", {}).items()}
    return screens, themes


STARTERS, STARTER_THEMES = _load_starters()
# Every tile no room uses yet, to look at on a test device (?id=all_tiles). No moment, rule or model picks it.
HOME = "Home"                   # what a tablet's own first page is called on every wall's bar
TEST_SCREEN = "all_tiles"
# How the app behaves around the screen, from the design (walk-up brightness by proximity, the moment-switch strip and
# cross-fade) and the tablet RGB colour per moment (read by house mode's `light`). Sent as they are; the app ignores
# what it doesn't know.
_STARTER_RAW = json.loads(STARTER_FILE.read_text())
BEHAVIOUR: dict[str, Any] = _STARTER_RAW.get("behaviour") or {}
LIGHT_LANGUAGE: dict[str, Any] = _STARTER_RAW.get("light_language") or {}


def _slug(name: str) -> str:
    """"Basement Main Room" and "basement_main_room" are the same room."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def is_kids(screen: dict[str, Any]) -> bool:
    """One of the kids' screens: no shared room gets it by itself. A saved one keeps its starter's word."""
    return bool(screen.get("kids") or STARTERS.get(str(screen.get("id")), {}).get("kids"))


class WallError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ---------------------------------------------------------------- checking a saved screen or theme

def _int(v: Any, lo: int, hi: int, what: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise WallError(400, "bad_screen", f"{what} must be a whole number from {lo} to {hi}")
    return v


def _layout(raw: Any, where: str, cols: int = COLS, rows: int = ROWS) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise WallError(400, "bad_screen", f"{where} needs at least one tile")
    if len(raw) > MAX_TILES:
        raise WallError(400, "bad_screen", f"{where} has more than {MAX_TILES} tiles")
    out: list[dict[str, Any]] = []
    taken: set[tuple[int, int]] = set()
    for i, t in enumerate(raw):
        if not isinstance(t, dict) or t.get("tile") not in TILES:
            raise WallError(400, "bad_screen", f"{where}: tile {i + 1} isn't one of {', '.join(TILES)}")
        x = _int(t.get("x"), 0, cols - 1, f"{where}: tile {i + 1} x")
        y = _int(t.get("y"), 0, rows - 1, f"{where}: tile {i + 1} y")
        w = _int(t.get("w"), 1, cols - x, f"{where}: tile {i + 1} width")
        h = _int(t.get("h"), 1, rows - y, f"{where}: tile {i + 1} height")
        cells = {(cx, cy) for cx in range(x, x + w) for cy in range(y, y + h)}
        if cells & taken:
            raise WallError(400, "bad_screen", f"{where}: tile {i + 1} ({t['tile']}) overlaps another tile")
        taken |= cells
        clean: dict[str, Any] = {"tile": t["tile"], "x": x, "y": y, "w": w, "h": h}
        params = t.get("params")
        if params is not None:
            if not isinstance(params, dict) or len(json.dumps(params)) > 2000:
                raise WallError(400, "bad_screen", f"{where}: tile {i + 1} params must be a small object")
            clean["params"] = params
        if isinstance(t.get("source"), str):
            clean["source"] = t["source"][:200]
        out.append(clean)
    return out


def check_background(raw: Any, where: str) -> dict[str, Any] | None:
    """A background as the tablet draws it, or None for the theme's own."""
    if raw is None or isinstance(raw, str):  # the starters' old name for one ("creek_dusk") was never drawn
        return None
    if not isinstance(raw, dict):
        raise WallError(400, "bad_screen", f"{where}: a background is an object")
    kind = raw.get("kind")
    if kind in (None, "", "theme"):
        return None
    if kind not in BACKGROUNDS:
        raise WallError(400, "bad_screen", f"{where}: a background is one of {', '.join(BACKGROUNDS)}")

    def num(key: str, lo: float, hi: float, default: float) -> float:
        v = raw.get(key, default)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise WallError(400, "bad_screen", f"{where}: background {key} is from {lo:g} to {hi:g}")
        return v

    out: dict[str, Any] = {"kind": kind}
    if kind in ("color", "gradient"):
        colors = raw.get("colors")
        if not isinstance(colors, list) or not 1 <= len(colors) <= 4 or \
                not all(isinstance(c, str) and COLOR_RE.match(c) for c in colors):
            raise WallError(400, "bad_screen", f"{where}: pick one to four colours like #1B2A25")
        out["colors"] = colors[:1] if kind == "color" else colors
        if kind == "gradient":
            out["angle"] = int(num("angle", 0, 360, 160))
    if kind in ("photo", "album"):
        photos = raw.get("photos") or []
        if not isinstance(photos, list) or not all(isinstance(p, str) and wallphotos.ID_RE.match(p) for p in photos):
            raise WallError(400, "bad_screen", f"{where}: photos is a list of picture ids")
        out["photos"] = photos[:1] if kind == "photo" else photos[:wallphotos.MAX_PHOTOS]
        if kind == "album":
            out["every_s"] = int(num("every_s", 5, 3600, 30))
    motion = raw.get("motion") or "none"
    if motion not in MOTIONS:
        raise WallError(400, "bad_screen", f"{where}: background motion is one of {', '.join(MOTIONS)}")
    out.update(motion=motion, dim=float(num("dim", 0, 0.9, 0.0)), blur=int(num("blur", 0, 25, 0)),
               glass=float(num("glass", 0, 1, 0.75)))
    return out


def _controller(page: dict[str, Any]) -> bool:
    """A page that is a console's buttons and nothing else."""
    return bool(page["layout"]) and all(
        t["tile"] == "console" and (t.get("params") or {}).get("style") == "remote" for t in page["layout"])


def _live_sky(bg: Any) -> bool:
    return isinstance(bg, dict) and bg.get("kind") == "sky" and bg.get("motion") == "weather"


def compose_idle(style: str, shows: list[str], cols: int = COLS, rows: int = ROWS, face: str = "digital",
                 middle: bool = False) -> list[dict[str, Any]]:
    """The screensaver's tiles for a ready-made look: the clock where the look puts it, the rest shared out evenly.
    `middle`: the house stands in the middle of the picture (hub/wallhouse.py), so the words keep to sky and lawn."""
    if style not in IDLE_STYLES:
        raise WallError(400, "bad_screen", f"The screensaver is one of {', '.join(IDLE_STYLES)}")
    face = face if face in FACES else "digital"
    shows = [k for k in IDLE_SHOWS if k in shows]
    out: list[dict[str, Any]] = []

    def put(tile: str, x: int, y: int, w: int, h: int, **params: Any) -> None:
        out.append({"tile": tile, "x": x, "y": y, "w": w, "h": h, "params": {"bare": True, **params}})

    if "heads_up" in shows:
        put("heads_up", 0, 0, cols, 1)
        shows.remove("heads_up")
    if style == "blank":
        return out
    tall = rows > cols
    if style == "day":  # its cards say what the rest would (hub/wallday.py), so only the weather is beside them
        put("clock", 0, 1, cols if tall else cols // 2, 3, style="hero", face=face)
        put("weather", 0 if tall else cols // 2, 4 if tall else 1, cols if tall else cols - cols // 2, 1 if tall else 3)
        top = rows - (6 if tall else 4)
        put("day_board", 0, top, cols, rows - top)
        return out
    glance = "glance" in shows          # one line of its own, never squeezed in beside the rest
    shows = [k for k in shows if k != "glance"][:12]    # more than that is wallpaper
    clock: tuple[int, int, int, int]
    if style == "photo":  # everything low, so the picture stays clear
        half = cols if tall else cols // 2
        clock = (0, rows - (6 if tall and (shows or glance) else 3), half, 3)
        area = (0, rows - 3, cols, 3) if tall else (half, rows - 3, cols - half, 3)
        shows = shows[:2]
    elif style == "scene" and middle:
        beside = glance and not tall
        clock = (0, 1, cols // 2 if beside else cols, 2)
        if beside:
            put("glance", cols // 2, 1, cols - cols // 2, 2)
            glance = False
        area = (0, 3, cols, rows - 3) if glance else (0, rows - 2, cols, 2)
        shows = shows[:2 if tall else 3]
    elif style == "scene":  # everything high: the house stands in the lowest quarter
        clock = (0, 1, cols, 3 if tall or not glance else 2)
        top = clock[1] + clock[3]
        area = (0, top, cols, rows - rows // 4 - top)
        shows = shows[:4 if tall else 3]
    elif style == "dashboard" and not tall:
        side = cols // 3
        clock = (0, 1, side, 3)
        area = (side, 1, cols - side, rows - 1)
        if "weather" in shows:
            put("weather", 0, 4, side, rows - 4)
            shows.remove("weather")
    else:
        edge = cols // 6
        full = shows or glance
        clock = (edge, 1, cols - 2 * edge, 3) if full else (edge, rows // 2 - 2, cols - 2 * edge, 4)
        area = (0, 4, cols, rows - 4)
    put("clock", *clock, style="hero", face=face)
    ax, ay, aw, ah = area
    if glance:
        put("glance", ax, ay, aw, 1)
        ay, ah = (rows - 2, 2) if style == "scene" and middle else (ay + 1, ah - 1)
    lines = max(1, min(ah // 2, -(-len(shows) // max(1, aw // 4))))
    for n in range(lines):
        row = shows[n::lines]
        top, bottom = ah * n // lines, ah * (n + 1) // lines
        for i, k in enumerate(row):
            left, right = aw * i // len(row), aw * (i + 1) // len(row)
            put(k, ax + left, ay + top, right - left, bottom - top)
    return out


def _activities(raw: Any) -> list[dict[str, Any]]:
    """Which screen shows while something goes on in the room (hub/wallactivity.py), the most important first."""
    names = {"playing": "player", "console": "console", "oven": None, "steam": None}
    if not isinstance(raw, list) or len(raw) > 6:
        raise WallError(400, "bad_screen", "activities is a list of at most 6")
    out = []
    for a in raw:
        when = str(a.get("when")) if isinstance(a, dict) else ""
        kind = names.get(when)
        named = when in names and (kind is None or isinstance(a.get(kind), str))
        if not named or not ID_RE.match(str(a.get("screen") or "")):
            raise WallError(400, "bad_screen", "An activity is {when: playing, player, screen}, "
                                               "{when: console, console, screen} or {when: oven or steam, screen}")
        out.append({"when": when, **({kind: a[kind][:80]} if kind else {}), "screen": a["screen"]})
    return out


def check_screen(sid: str, raw: Any) -> dict[str, Any]:
    if not ID_RE.match(sid):
        raise WallError(400, "bad_screen", "A screen id is lower-case letters, digits, - or _")
    if not isinstance(raw, dict):
        raise WallError(400, "bad_screen", "A screen is an object")
    name = str(raw.get("name") or sid)[:60]
    room = raw.get("room")
    if room is not None and not isinstance(room, str):
        raise WallError(400, "bad_screen", "room is an area id or null")
    theme = raw.get("theme") or DEFAULT_THEME["id"]
    if not isinstance(theme, str):
        raise WallError(400, "bad_screen", "theme is a theme id")
    # 12 x 8 landscape by default; a panel hung upright (800 x 1280) takes a screen that says 8 x 12.
    grid = raw.get("grid") or {"cols": COLS, "rows": ROWS}
    if not isinstance(grid, dict):
        raise WallError(400, "bad_screen", "grid is {cols, rows}")
    cols = _int(grid.get("cols", COLS), 4, 16, "grid cols")
    rows = _int(grid.get("rows", ROWS), 4, 16, "grid rows")
    screen: dict[str, Any] = {"id": sid, "name": name, "room": room, "theme": theme,
                              "grid": {"cols": cols, "rows": rows},
                              "layout": _layout(raw.get("layout"), "layout", cols, rows)}
    glow = raw.get("glow")
    if glow is not None and glow is not False:
        level = glow.get("level", 0.5) if isinstance(glow, dict) else None
        if not isinstance(glow, dict) or not COLOR_RE.match(str(glow.get("color"))) or isinstance(level, bool) \
                or not isinstance(level, (int, float)) or not 0 < level <= 1:
            raise WallError(400, "bad_screen", "glow is {color, level from 0 to 1}, or false for off")
        screen["glow"] = {"color": glow["color"], "level": float(level)}
    elif glow is False:
        screen["glow"] = False
    background = check_background(raw.get("background"), "The screen")
    if background:
        screen["background"] = background
    elif STARTERS.get(sid, {}).get("background"):
        screen["background"] = None  # plain on purpose, where the starter isn't
    if raw.get("kids") is True:
        screen["kids"] = True
    if raw.get("bar") == "pictures":
        screen["bar"] = "pictures"  # large picture buttons for the pages, for children
    if raw.get("page_name"):
        screen["page_name"] = str(raw["page_name"])[:30]
    if raw.get("page_icon"):
        screen["page_icon"] = str(raw["page_icon"])[:MAX_ICON]
    pages = raw.get("pages")
    if pages:
        if not isinstance(pages, list) or len(pages) > MAX_PAGES:
            raise WallError(400, "bad_screen", f"A screen has at most {MAX_PAGES} pages after its first")
        screen["pages"] = []
        for i, p in enumerate(pages):
            if not isinstance(p, dict):
                raise WallError(400, "bad_screen", f"Page {i + 2} is an object")
            called = str(p.get("name") or f"Page {i + 2}")[:30]
            page: dict[str, Any] = {"name": called, "layout": _layout(p.get("layout"), called, cols, rows)}
            if p.get("icon"):
                page["icon"] = str(p["icon"])[:MAX_ICON]
            own = check_background(p.get("background"), called)
            if own:
                page["background"] = own
            screen["pages"].append(page)
    moments = raw.get("moments")
    if moments is not None:
        if not isinstance(moments, dict) or not all(isinstance(k, str) and isinstance(v, str) and ID_RE.match(v)
                                                    for k, v in moments.items()):
            raise WallError(400, "bad_screen", "moments maps a house mode to a screen id")
        screen["moments"] = dict(moments)
    beside = raw.get("moment_pages")
    if beside is not None:
        if not isinstance(beside, dict) or not all(isinstance(k, str) and isinstance(v, str) and ID_RE.match(v)
                                                   for k, v in beside.items()):
            raise WallError(400, "bad_screen", "moment_pages maps a house mode to a screen id")
        screen["moment_pages"] = dict(beside)
    links = raw.get("links")
    if links is not None:
        if not isinstance(links, list) or len(links) > 4 or \
                not all(isinstance(v, str) and ID_RE.match(v) for v in links):
            raise WallError(400, "bad_screen", "links is up to four screen ids")
        screen["links"] = list(links)
    activities = raw.get("activities")
    if activities is not None:
        screen["activities"] = _activities(activities)
    if raw.get("lights_with") is not None:
        rooms = raw["lights_with"]
        if not isinstance(rooms, list) or len(rooms) > 8 or not all(isinstance(x, str) and x.strip() for x in rooms):
            raise WallError(400, "bad_screen", "lights_with is up to eight rooms")
        screen["lights_with"] = [x.strip()[:60] for x in rooms]
    if raw.get("bed_scene") is not None:
        screen["bed_scene"] = wallsleep.check_scene(raw["bed_scene"])
    idle = raw.get("idle")
    if idle is not None:
        if not isinstance(idle, dict):
            raise WallError(400, "bad_screen", "idle is an object")
        after = _int(idle.get("after_s", 90), 15, 3600, "idle after_s")
        dim = idle.get("dim", 0.0)
        if not isinstance(dim, (int, float)) or not 0 <= dim <= 0.9:
            raise WallError(400, "bad_screen", "idle dim is from 0 to 0.9")
        style = idle.get("style")
        shows = idle.get("shows")
        shows = [str(k) for k in shows if k in IDLE_SHOWS] if isinstance(shows, list) else []
        tiles = idle.get("layout")
        if style and tiles is None:
            tiles = compose_idle(style, shows, cols, rows, str(idle.get("face") or "digital"))
        behind = check_background(idle.get("background"), "The screensaver")
        # Only a background and nothing on it is a fair screensaver.
        screen["idle"] = {"after_s": after, "dim": float(dim),
                          "layout": [] if behind and tiles == [] else _layout(tiles, "The screensaver", cols, rows)}
        if behind:
            screen["idle"]["background"] = behind
        if style in IDLE_STYLES:
            screen["idle"].update(style=style, shows=shows, face=str(idle.get("face") or "digital")[:20])
            if idle.get("through_day") is True:
                screen["idle"]["through_day"] = True
        at_night = idle.get("at_night")
        if at_night is not None:
            if at_night not in wallidle.AT_NIGHT:
                raise WallError(400, "bad_screen", f"At night is one of {', '.join(wallidle.AT_NIGHT)}")
            screen["idle"]["at_night"] = at_night
    night = raw.get("night")
    if night is not None:
        if not isinstance(night, dict) or not TIME_RE.match(str(night.get("from"))) \
                or not TIME_RE.match(str(night.get("to"))):
            raise WallError(400, "bad_screen", "night needs from and to as HH:MM")
        bright = night.get("brightness", 0.15)
        if not isinstance(bright, (int, float)) or not 0.01 <= bright <= 1:
            raise WallError(400, "bad_screen", "night brightness is from 0.01 to 1")
        screen["night"] = {"from": night["from"], "to": night["to"], "brightness": float(bright)}
    return screen


def check_theme(tid: str, raw: Any) -> dict[str, Any]:
    if not ID_RE.match(tid):
        raise WallError(400, "bad_theme", "A theme id is lower-case letters, digits, - or _")
    if not isinstance(raw, dict):
        raise WallError(400, "bad_theme", "A theme is an object")

    def colors(c: Any, need_all: bool) -> dict[str, str]:
        if not isinstance(c, dict):
            raise WallError(400, "bad_theme", "colors is an object of #RRGGBB values")
        out = {}
        for k in THEME_COLORS:
            v = c.get(k)
            if v is None:
                if need_all:
                    raise WallError(400, "bad_theme", f"colors.{k} is missing")
                continue
            if not isinstance(v, str) or not COLOR_RE.match(v):
                raise WallError(400, "bad_theme", f"colors.{k} must look like #1B2A25")
            out[k] = v
        return out

    t = raw.get("type") or {}
    scale = t.get("scale", 1.0) if isinstance(t, dict) else 1.0
    family = t.get("family", "system") if isinstance(t, dict) else "system"
    if not isinstance(scale, (int, float)) or not 0.6 <= scale <= 2.0 or family not in ("system", "rounded", "serif"):
        raise WallError(400, "bad_theme", "type.scale is 0.6 to 2.0 and type.family is system, rounded or serif")
    bg = raw.get("background") or {}
    image = bg.get("image") if isinstance(bg, dict) else None
    if image is not None and (not isinstance(image, str) or not image.startswith(("/v1/", "https://"))):
        raise WallError(400, "bad_theme", "background.image is a hub path (/v1/...) or an https address")
    dim = bg.get("dim", 0.0) if isinstance(bg, dict) else 0.0
    if not isinstance(dim, (int, float)) or not 0 <= dim <= 0.9:
        raise WallError(400, "bad_theme", "background.dim is from 0 to 0.9")
    theme: dict[str, Any] = {
        "id": tid, "name": str(raw.get("name") or tid)[:60], "colors": colors(raw.get("colors"), True),
        "radius": _int(raw.get("radius", 16), 0, 48, "radius"),
        "type": {"scale": float(scale), "family": family},
        "background": {"image": image, "dim": float(dim)},
    }
    night = raw.get("night")
    if isinstance(night, dict) and night.get("colors") is not None:
        theme["night"] = {"colors": colors(night["colors"], False)}
    return theme


# ---------------------------------------------------------------- the store

class WallScreens:
    def __init__(self, hub: Any):
        self.hub = hub
        self.hours = wallidle.WallHours(hub)

    # Screens and themes: the saved ones over the starters (a saved one with a starter's id replaces it).
    def screens(self) -> dict[str, dict[str, Any]]:
        out = copy.deepcopy(STARTERS)
        for sid, saved in (self.hub.db.kv_get(KV_SCREENS) or {}).items():
            behind = out.get(sid, {}).get("background")
            # Saved before its starter had a sky behind it: it gets that too. One saved as plain since says so (None).
            out[sid] = {**saved, "background": behind} if behind and "background" not in saved else saved
        return out

    def themes(self) -> dict[str, dict[str, Any]]:
        out = {DEFAULT_THEME["id"]: copy.deepcopy(DEFAULT_THEME)}
        out.update(copy.deepcopy(STARTER_THEMES))
        out.update(self.hub.db.kv_get(KV_THEMES) or {})
        return out

    def assignments(self) -> dict[str, str]:
        return dict(self.hub.db.kv_get(KV_ASSIGN) or {})

    def versions(self, sid: str) -> list[dict[str, Any]]:
        """How this screen was before each of its last changes, newest first."""
        return list(self.hub.db.kv_get(KV_VERSIONS + sid) or [])

    def _keep(self, sid: str, new: dict[str, Any] | None, by: str | None) -> None:
        """Before a change: keep the screen as it is. `by` is where the change was made, never a person."""
        old = (self.hub.db.kv_get(KV_SCREENS) or {}).get(sid)
        if old is None and sid not in STARTERS:
            return  # a new screen has nothing before it

        def content(screen: dict[str, Any] | None) -> dict[str, Any] | None:
            return {k: v for k, v in screen.items() if k != "updated_at"} if screen else None

        if content(old) != content(new):
            row = {"id": new_id("wsv"), "at": time.time(), "by": by, "screen": old}
            self.hub.db.kv_set(KV_VERSIONS + sid, [row, *self.versions(sid)][:MAX_VERSIONS])

    def restore(self, sid: str, version: str, by: str | None = None) -> None:
        row = next((v for v in self.versions(sid) if v["id"] == version), None)
        if row is None:
            raise WallError(404, "not_found", "The hub doesn't keep that version any more")
        if row["screen"] is not None:
            self.save_screen(sid, row["screen"], by)
        elif sid in (self.hub.db.kv_get(KV_SCREENS) or {}):
            self.delete_screen(sid, by)

    def save_screen(self, sid: str, raw: Any, by: str | None = None) -> dict[str, Any]:
        screen = check_screen(sid, raw)
        saved = dict(self.hub.db.kv_get(KV_SCREENS) or {})
        if sid not in saved and len(saved) >= MAX_SCREENS:
            raise WallError(400, "too_many", f"The hub keeps at most {MAX_SCREENS} wall screens")
        self._keep(sid, screen, by)
        screen["updated_at"] = time.time()
        saved[sid] = screen
        self.hub.db.kv_set(KV_SCREENS, saved)
        self._changed(sid)
        return screen

    def delete_screen(self, sid: str, by: str | None = None) -> None:
        saved = dict(self.hub.db.kv_get(KV_SCREENS) or {})
        if sid not in saved:
            raise WallError(404, "not_found", "Only a saved screen can be removed (a starter comes back as it was)")
        self._keep(sid, None, by)
        del saved[sid]
        self.hub.db.kv_set(KV_SCREENS, saved)
        self._changed(sid)

    def save_theme(self, tid: str, raw: Any) -> dict[str, Any]:
        theme = check_theme(tid, raw)
        saved = dict(self.hub.db.kv_get(KV_THEMES) or {})
        saved[tid] = theme
        self.hub.db.kv_set(KV_THEMES, saved)
        self._changed(None)
        return theme

    def assign(self, device_id: str, sid: str | None) -> None:
        if sid is not None and sid not in self.screens():
            raise WallError(404, "not_found", "No such wall screen")
        a = self.assignments()
        if sid is None:
            a.pop(device_id, None)
        else:
            a[device_id] = sid
        self.hub.db.kv_set(KV_ASSIGN, a)
        self._changed(sid)

    def _changed(self, sid: str | None) -> None:
        try:
            self.hub.bus.publish({"type": "wall_screen", "data": {"id": sid, "at": time.time()}})
        except Exception:  # noqa: BLE001  a missed nudge only means the tablet picks it up on its next poll
            pass

    # ------------------------------------------------------------ what one caller gets

    def pick(self, s: Subject, device_id: str | None, want: str | None = None) -> dict[str, Any]:
        """The screen for this caller: an admin may ask for any by id (previewing); a tablet gets the one assigned to
        it, else the one for its room, else the default. A tablet may ask for its own home screen by id ("Stay on
        home" while a moment would swap it), or one its own screen links to (the basement's steam shower)."""
        screens = self.screens()
        want, when = wallidle.asked_hour(self.hub, want) if want not in screens else (want, None)
        if when and s.role != "admin":
            raise WallError(403, "forbidden", "Only an admin's own device can look at another hour")
        if want:
            own = self._home_screen(s, device_id, screens)
            if self.hub.wall_kids.on(s) and want == own.get("id"):
                return self.hub.wall_kids.screen(s, screens, own)  # asking for the day's screen never beats bedtime
            if s.role != "admin" and want != own.get("id") and want not in self._links(own):
                raise WallError(403, "forbidden", "Only an admin can preview another screen")
            if want not in screens:
                raise WallError(404, "not_found", "No such wall screen")
            return screens[want]  # a preview shows the screen asked for, never a moment's swap
        home = self._home_screen(s, device_id, screens)
        if self.hub.wall_kids.on(s):
            # In a child's room the child's own bedtime and school morning swap the screen, not the house's moments.
            return self.hub.wall_kids.screen(s, screens, home)
        return self._active(s, screens, home, self._moment(screens, home))

    @staticmethod
    def _activities_of(screen: dict[str, Any]) -> list[dict[str, Any]]:
        """A saved screen that says nothing about them keeps its starter's."""
        rows = screen.get("activities")
        return list((STARTERS.get(screen["id"], {}).get("activities") if rows is None else rows) or [])

    def _active(self, s: Subject, screens: dict[str, dict[str, Any]], home: dict[str, Any],
                moment: dict[str, Any]) -> dict[str, Any]:
        """What goes on in the room comes before the house's moment: a film at bedtime keeps its film view."""
        rows = [a for a in self._activities_of(home) if a["screen"] in screens]
        act = self.hub.wall_activity.now(s, home, rows) if rows else None
        if act is None:
            return moment
        extra = {**moment["_extra"], "picked": {"screen": act["screen"], "why": act["why"], "by": "activity"}}
        view = screens[act["screen"]]
        return {**view, "pages": [*(view.get("pages") or []), *self._home_pages(view, home)], "room": home.get("room"),
                "moment": act["when"], "home_screen": home["id"], "_extra": extra}

    @staticmethod
    def _home_pages(view: dict[str, Any], home: dict[str, Any]) -> list[dict[str, Any]]:
        """The tablet's own pages, all of them, after the page of what is on: one wall with one more button on its bar.
        Dylan, Dec 26 2026: ""main screen" is confusing i didnt realize that was like the "exit"". Not where the two
        are laid out for different panels: there a link leads home."""
        grid = {"cols": COLS, "rows": ROWS}
        if (view.get("grid") or grid) != (home.get("grid") or grid):
            return []
        first = {"name": HOME, "layout": home["layout"], "background": home.get("background"),
                 "icon": home.get("page_icon"), "before": home.get("before"), "before_day": home.get("before_day")}
        own = {"background": home.get("background")}     # else they would take the film's black
        return [first, *({**own, **p} for p in home.get("pages") or [])]

    @staticmethod
    def _links(screen: dict[str, Any]) -> list[str]:
        """The screens this one opens. A saved screen that says nothing keeps its starter's."""
        links = screen.get("links")
        if links is None:
            links = STARTERS.get(screen["id"], {}).get("links")
        return list(links or [])

    def _home_screen(self, s: Subject, device_id: str | None, screens: dict[str, dict[str, Any]]) -> dict[str, Any]:
        sid = self.assignments().get(device_id or "")
        if sid in screens:
            return screens[sid]
        for area in list(s.areas) + list(s.shared_areas):
            for screen in screens.values():
                if screen.get("room") and _slug(screen["room"]) == _slug(area):
                    return screen
        if self.hub.wall_kids.on(s):
            return screens[self.hub.wall_kids.screen_id(s, "day")]
        return screens["default"] if "default" in screens else next(iter(screens.values()))

    def _stays(self, home: dict[str, Any]) -> bool:
        """A screen whose `moments` name itself for this mode, or for every mode ("*"), stays up through it, whatever
        the rules or the AI say. "The basement should stay basement" (Dylan, Dec 23 2026)."""
        moments = home.get("moments")
        if moments is None:
            moments = STARTERS.get(home["id"], {}).get("moments")
        return home["id"] in ((moments or {}).get(self.mode() or ""), (moments or {}).get("*"))

    def _moment(self, screens: dict[str, dict[str, Any]], home: dict[str, Any]) -> dict[str, Any]:
        """The house's moment can swap a tablet's screen: getting ready for school shows the family day, dinner shows
        dinner (Dylan, Dec 23 2026). House mode decides (hub/housemode.py `wall_for`: rules first, then the AI picks
        once per mode change among the saved screens by their names and tiles). Without `wall_for`, a screen's own
        `moments` map ({mode: screen id}) is the plain fallback. The swapped screen keeps the tablet's own room. Any
        failure keeps the tablet's own screen."""
        extra: dict[str, Any] = {}
        pick_id: str | None = None
        hm = getattr(self.hub, "housemode", None)
        wall_for = getattr(hm, "wall_for", None)
        if callable(wall_for):
            views = {a["screen"] for sc in screens.values() for a in self._activities_of(sc)}
            listing = [{"id": sid, "name": sc.get("name"), "room": sc.get("room"),
                        "tiles": sorted({t["tile"] for t in sc.get("layout", [])})} for sid, sc in screens.items()
                       if sid != TEST_SCREEN and sid not in views and not is_kids(sc)]
            try:
                ans = wall_for(home.get("room"), listing, own=home["id"])
            except Exception:  # noqa: BLE001  house mode failing never blanks a wall
                ans = None
            if isinstance(ans, dict):
                pick_id = ans.get("screen") if isinstance(ans.get("screen"), str) else None
                if pick_id != home["id"] and self._stays(home):
                    pick_id = None
                    ans = {**ans, "why": None, "by": "moments"}
                if pick_id and not self._fits_room(screens.get(pick_id), home):
                    pick_id = None
                    ans = {**ans, "why": None, "by": "rules"}
                extra["picked"] = {"screen": pick_id or home["id"], "why": ans.get("why"), "by": ans.get("by")}
                if ans.get("house_mode") is not None:
                    extra["house_mode"] = ans["house_mode"]
                light = ans.get("light")
                if isinstance(light, dict) and COLOR_RE.match(str(light.get("color", ""))):
                    extra["light"] = {"color": light["color"], "level": float(light.get("level") or 1.0),
                                      "pulse": bool(light.get("pulse"))}
        else:
            mode = self.mode()
            pick_id = (home.get("moments") or {}).get(mode or "")
            if pick_id:
                extra["picked"] = {"screen": pick_id, "why": None, "by": "moments"}
        other = screens.get(pick_id or "")
        landscape = {"cols": COLS, "rows": ROWS}
        if other and (other.get("grid") or landscape) != (home.get("grid") or landscape):
            other = None  # a landscape screen never lands on an upright panel, or the other way round
        if not other or other["id"] == home["id"]:
            return {**self._with_moment(screens, home), "_extra": extra}
        hm_body = extra.get("house_mode")
        mode_id = hm_body.get("id") if isinstance(hm_body, dict) else self.mode()
        # The tablet's own pages stay a touch away: at dinner that is Cook (Dec 24 2026).
        pages = {"pages": home["pages"]} if home.get("pages") and not other.get("pages") else {}
        return {**other, **pages, "room": home.get("room") or other.get("room"), "moment": mode_id,
                "home_screen": home["id"], "_extra": extra}

    def _with_moment(self, screens: dict[str, dict[str, Any]], home: dict[str, Any]) -> dict[str, Any]:
        """The tablet's own screen with this mode's page right after its first (`moment_pages`): on a school morning the
        kitchen keeps its overview, and "Get ready" is one press away."""
        beside = home.get("moment_pages")
        if beside is None:
            beside = STARTERS.get(home["id"], {}).get("moment_pages")
        view = screens.get((beside or {}).get(self.mode() or "", ""))
        grid = {"cols": COLS, "rows": ROWS}
        if view is None or (view.get("grid") or grid) != (home.get("grid") or grid):
            return home
        page = {"name": view.get("page_name") or view.get("name"), "icon": view.get("page_icon"),
                "layout": view["layout"], "background": view.get("background"), "before": view.get("before")}
        return {**home, "pages": [page, *(home.get("pages") or [])]}

    @staticmethod
    def _fits_room(screen: dict[str, Any] | None, home: dict[str, Any]) -> bool:
        """A moment may bring in a screen for everyone (the family day, dinner), never another room's own, nor the
        whole-house one: that is what a tablet without a screen of its own shows."""
        if screen is None or screen["id"] == home["id"]:
            return screen is not None
        if screen["id"] == "default":
            return False
        return not screen.get("room") or _slug(screen["room"]) == _slug(home.get("room") or "")

    def glow(self, s: Subject, device_id: str | None) -> dict[str, Any] | None:
        """The everyday colour of this tablet's edge light, from its room's own screen whatever is up now. A screen
        saved before there was one takes its starter's."""
        home = self._home_screen(s, device_id, self.screens())
        got = home.get("glow", STARTERS.get(home["id"], {}).get("glow"))
        return {**got, "pulse": False, "why": "Everyday light"} if got else None

    def film_idle(self, s: Subject, device_id: str | None) -> dict[str, Any] | None:
        """The screensaver of this tablet's film view, for while something plays and another of its screens is up
        ("Stay on home")."""
        if self.hub.wall_kids.on(s):
            return None
        screens = self.screens()
        home = self._home_screen(s, device_id, screens)
        view = next((screens[a["screen"]] for a in self._activities_of(home)
                     if a["when"] == "playing" and a["screen"] in screens), None)
        grid = {"cols": COLS, "rows": ROWS}
        if not view or not view.get("idle") or (view.get("grid") or grid) != (home.get("grid") or grid):
            return None
        idle = copy.deepcopy(view["idle"])
        if not self._draws(device_id, FULL_FROM):
            idle["layout"] = self.hub.wall_on.beside(s, idle["layout"], idle=True)
        self._pictures(idle, (home.get("grid") or grid)["rows"] > (home.get("grid") or grid)["cols"])
        return {"after_s": idle.get("after_s"), "dim": idle.get("dim") or 0, "background": idle.get("background"),
                "layout": self._for(s, idle["layout"])}

    def mode(self) -> str | None:
        hm = getattr(self.hub, "housemode", None)
        if hm is None:
            return None
        try:
            cur = hm.current()
        except Exception:  # noqa: BLE001  house mode failing never blanks a wall
            return None
        return cur.get("id") if isinstance(cur, dict) else None

    def hour(self, want: str | None) -> datetime | None:
        """The hour a preview asked for (`basement--13`), or None. `pick` lets only an admin's device ask."""
        if not want:
            return None
        return None if want in self.screens() else wallidle.asked_hour(self.hub, want)[1]

    def body(self, s: Subject, device_id: str | None, want: str | None = None) -> dict[str, Any]:
        with wallidle.as_if(self.hour(want)):
            return self._body(s, device_id, want)

    def _body(self, s: Subject, device_id: str | None, want: str | None) -> dict[str, Any]:
        if s.role not in VIEWERS:
            raise WallError(403, "forbidden", "Wall screens are for the household's own devices")
        screen = copy.deepcopy(self.pick(s, device_id, want))
        extra = screen.pop("_extra", None) or {}
        themes = self.themes()
        theme = self.hub.wall_kids.theme(s, themes.get(screen.get("theme") or "") or themes[DEFAULT_THEME["id"]])
        day = self._draws(device_id, DAY_FROM)
        if not day and (screen.get("idle") or {}).get("style") == "day":
            screen["idle"].update(style="scene", through_day=True)     # what the screensaver was until then
        wallidle.dress(self.hub, screen)
        if not self.hub.wall_kids.on(s) and self._draws(device_id, PLAN_FROM):
            theme = self.hub.wall_on.dress(s, screen, theme, STARTERS.get(screen["id"]))
        screen.pop("kids", None)
        screen.pop("bed_scene", None)
        screen.pop("lights_with", None)
        screen.pop("moment_pages", None)
        screen.pop("glow", None)  # it reaches the tablet as the light of /now
        cards = self._draws(device_id, CARDS_FROM)
        for part in (screen, *(screen.get("pages") or [])):
            before, plain = part.pop("before", None), part.pop("before_day", None)
            if plain and not day:
                part["layout"] = plain
            if before and not self._draws(device_id, PLAN_FROM):
                part["layout"] = before  # the main page as it was, for an app that can't draw the new one
        if self._draws(device_id, STAGE_FROM):  # the controller is on the console's own page there
            screen["pages"] = [p for p in screen.get("pages") or [] if not _controller(p)]
        if not self._draws(device_id, FULL_FROM):
            screen["layout"] = self.hub.wall_on.beside(s, screen["layout"])
            if screen.get("idle"):
                screen["idle"]["layout"] = self.hub.wall_on.beside(s, screen["idle"]["layout"], idle=True)
        hidden = {k for k, since in {**dict.fromkeys(CARDS, CARDS_FROM), "media": MEDIA_FROM,
                                     **dict.fromkeys(PLAN_TILES, PLAN_FROM)}.items()
                  if not self._draws(device_id, since)}
        if not self.hub.playstation.ready():    # nothing to press until it is linked (hub/playstation.py)
            for part in (screen, *(screen.get("pages") or [])):
                part["layout"] = [t for t in part["layout"] if t["tile"] != "console" or
                                  (t.get("params") or {}).get("style") not in ("power", "remote")]
        if self.hub.holidays.away():    # the saved screen keeps its tree tile for next year (hub/holidays.py)
            hidden.add("tree")
        screen["layout"] = self._for(s, screen["layout"], hidden)
        tall = (screen.get("grid") or {}).get("rows", ROWS) > (screen.get("grid") or {}).get("cols", COLS)
        if not self._draws(device_id, SKY_FROM):
            for part in (screen, *(screen.get("pages") or [])):
                if _live_sky(part.get("background")):
                    part.pop("background")
        self._pictures(screen, tall)
        if screen.get("idle"):
            night = screen["idle"].get("night") or {"layout": []}
            for part in (screen["idle"], night):
                part["layout"] = self._for(s, part["layout"], hidden)
            self._pictures(screen["idle"], tall)
            for k in ("style", "shows", "face"):  # the page's own notes, not the tablet's
                screen["idle"].pop(k, None)
        pages = [{**p, "layout": self._for(s, p["layout"], hidden)} for p in screen.pop("pages", None) or []]
        for p in pages:
            self._pictures(p, tall)
        if cards and any(p["layout"] for p in pages):
            screen["pages"] = [p for p in pages if p["layout"]]
        self._data_keys([screen["layout"], (screen.get("idle") or {}).get("layout") or [],
                         ((screen.get("idle") or {}).get("night") or {}).get("layout") or [],
                         *(p["layout"] for p in screen.get("pages") or [])])
        self.hours.seen(device_id if not want else None, screen, theme["colors"].get("accent"))
        screen.pop("updated_at", None)
        # What this screen opens (a pill on the top strip); a screen opened that way links nowhere, it goes back.
        names = self.screens()
        home = self._home_screen(s, device_id, names)
        links = [] if want else self._links(home)
        view = (extra.get("picked") or {}).get("by") == "activity"
        if view and not self._home_pages(screen, home):
            links.insert(0, home["id"])     # the room's own screen stays one tap away
        elif home["id"] == screen["id"] and screen.get("pages"):
            screen.setdefault("page_name", HOME)
        screen["links"] = [{"id": i, "name": HOME if i == home["id"] else names[i].get("name") or i}
                           for i in links
                           if i in names and i != screen["id"]]
        if self.hub.wall_edit.can_ask(s):
            screen["edit"] = True  # a press and hold may ask to change it here (hub/walledit.py)
        grid = screen.get("grid") or {"cols": COLS, "rows": ROWS}
        body: dict[str, Any] = {"screen": screen, "theme": theme, "grid": grid,
                                "tiles": {k: {"label": v} for k, v in TILES.items()}, "behaviour": BEHAVIOUR,
                                # The house's time zone: the wall's clock, night window and Today times use it, not the
                                # tablet's own setting (the first tablet came set to a European zone).
                                "tz": self.hub.config.hub.timezone,
                                # For what the tablet lists by itself from /v1/home: rooms, lamps.
                                "opens": self.hub.wall_pages.kinds_for(s),
                                **extra}
        if sleep := self.hub.wall_sleep.body(s, device_id, home):
            body["sleep"] = sleep  # the hours its screen is off, whichever screen is up (hub/wallsleep.py)
        body["rev"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]
        return body

    def runs(self, device: dict[str, Any], version: str | None) -> None:
        """The wall app says which version it is with every screen it asks for: it updates itself, so what it said when
        it joined goes stale, and with it which tiles it can draw."""
        v = str(version or "").strip()
        if device.get("platform") != WALL_PLATFORM or v == device.get("app_version"):
            return
        if re.fullmatch(r"\d[\w.\-]{0,39}", v):
            self.hub.db.update("devices", "id", device["id"], {"app_version": v})

    def _draws(self, device_id: str | None, since: tuple[int, int, int]) -> bool:
        d = self.hub.db.device(device_id) if device_id else None
        if d is None or d.get("platform") != WALL_PLATFORM:
            return True
        got = [int(n) for n in re.findall(r"\d+", str(d.get("app_version") or ""))[:3]]
        return not got or tuple(got) >= since

    @staticmethod
    def _data_keys(layouts: list[list[dict[str, Any]]]) -> None:
        """Two pages may hold the same kind of tile in the same place, set up differently (a note, a photo frame). The
        second says where its own data is (`data`); every other tile's is at `tile@x,y`."""
        seen: dict[str, Any] = {}
        for n, layout in enumerate(layouts):
            for t in layout:
                k = f"{t['tile']}@{t['x']},{t['y']}"
                if seen.setdefault(k, t.get("params") or {}) != (t.get("params") or {}):
                    t["data"] = f"{k}#{n}"

    def _pictures(self, part: dict[str, Any], tall: bool = False) -> None:
        """Where the tablet reads a background's photos. An album with none chosen is every photo."""
        bg = part.get("background")
        if not isinstance(bg, dict):
            part.pop("background", None)
            return
        if bg.get("kind") in ("photo", "album"):
            got = wallphotos.paths(self.hub, bg.pop("photos", None))
            bg["images"] = got[:1] if bg["kind"] == "photo" else got
        part["background"] = wallidle.behind(self.hub, bg, tall)

    def _for(self, s: Subject, layout: list[dict[str, Any]], hidden: Collection[str] = ()) -> list[dict[str, Any]]:
        out = []
        for t in layout:
            kind = t["tile"]
            if kind in hidden:
                continue
            if s.is_child_like and kind not in CHILD_TILES:
                continue  # its cells stay empty: the tablet draws the theme's background there
            cap, narrowed = NARROWED.get(kind, (None, "full"))
            t = {**t, "access": "full" if cap is None or self.hub.policy.has(s, cap) else narrowed}
            if ref := self.hub.wall_pages.opens(s, t):
                t["open"] = ref
            out.append(t)
        return out
