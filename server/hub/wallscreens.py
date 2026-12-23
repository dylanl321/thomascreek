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
from pathlib import Path
from typing import Any

from .policy import Subject

KV_SCREENS = "wall.screens"     # {id: screen}
KV_THEMES = "wall.themes"       # {id: theme}
KV_ASSIGN = "wall.assign"       # {device_id: screen id}

COLS = 12
ROWS = 8
MAX_TILES = 24
MAX_SCREENS = 40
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
    "room": "Room",              # lights, climate and scenes for one area (params.area)
    "scenes": "Scenes",
    "people": "Who's home",
    "doors": "Doors and locks",
    "cameras": "Cameras",
    "now_playing": "Now playing",
    "today": "Today",
    "dinner": "Dinner",
    "chores": "Chores",
    "alerts": "Alerts",
    "tree": "Christmas tree",
    "energy": "Energy",
    "ask": "Ask Thomas Creek",
}

# How much a tile may do follows the caller's own rights (hub/policy.py): `doors` without the doors capability comes
# back "look" (state only), `cameras` without the cameras capability "doorbell" (the doorbell picture while it rings).
# Dylan chose full control on our wall tablets (Dec 23 2026), which policy.WALL_EXTRA gives them.
NARROWED: dict[str, tuple[str, str]] = {"doors": ("doors", "look"), "cameras": ("cameras", "doorbell")}
# Roles that see a screen at all. Guests and phones nobody was given to get nothing.
VIEWERS = ("admin", "adult", "child", "tablet")
# Tiles a child-like caller never gets, whatever the screen says (rule 9: kids first).
CHILD_HIDDEN = ("doors", "cameras", "energy", "steam")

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
    # 12 x 8 landscape by default; the Master panel hangs portrait (800 x 1280), so a screen may say 8 x 12.
    grid = raw.get("grid") or {"cols": COLS, "rows": ROWS}
    if not isinstance(grid, dict):
        raise WallError(400, "bad_screen", "grid is {cols, rows}")
    cols = _int(grid.get("cols", COLS), 4, 16, "grid cols")
    rows = _int(grid.get("rows", ROWS), 4, 16, "grid rows")
    screen: dict[str, Any] = {"id": sid, "name": name, "room": room, "theme": theme,
                              "grid": {"cols": cols, "rows": rows},
                              "layout": _layout(raw.get("layout"), "layout", cols, rows)}
    moments = raw.get("moments")
    if moments is not None:
        if not isinstance(moments, dict) or not all(isinstance(k, str) and isinstance(v, str) and ID_RE.match(v)
                                                    for k, v in moments.items()):
            raise WallError(400, "bad_screen", "moments maps a house mode to a screen id")
        screen["moments"] = dict(moments)
    links = raw.get("links")
    if links is not None:
        if not isinstance(links, list) or len(links) > 4 or \
                not all(isinstance(v, str) and ID_RE.match(v) for v in links):
            raise WallError(400, "bad_screen", "links is up to four screen ids")
        screen["links"] = list(links)
    idle = raw.get("idle")
    if idle is not None:
        if not isinstance(idle, dict):
            raise WallError(400, "bad_screen", "idle is an object")
        after = _int(idle.get("after_s", 90), 15, 3600, "idle after_s")
        dim = idle.get("dim", 0.0)
        if not isinstance(dim, (int, float)) or not 0 <= dim <= 0.9:
            raise WallError(400, "bad_screen", "idle dim is from 0 to 0.9")
        screen["idle"] = {"after_s": after, "dim": float(dim),
                          "layout": _layout(idle.get("layout"), "idle layout", cols, rows)}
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

    # Screens and themes: the saved ones over the starters (a saved one with a starter's id replaces it).
    def screens(self) -> dict[str, dict[str, Any]]:
        out = copy.deepcopy(STARTERS)
        out.update(self.hub.db.kv_get(KV_SCREENS) or {})
        return out

    def themes(self) -> dict[str, dict[str, Any]]:
        out = {DEFAULT_THEME["id"]: copy.deepcopy(DEFAULT_THEME)}
        out.update(copy.deepcopy(STARTER_THEMES))
        out.update(self.hub.db.kv_get(KV_THEMES) or {})
        return out

    def assignments(self) -> dict[str, str]:
        return dict(self.hub.db.kv_get(KV_ASSIGN) or {})

    def save_screen(self, sid: str, raw: Any) -> dict[str, Any]:
        screen = check_screen(sid, raw)
        saved = dict(self.hub.db.kv_get(KV_SCREENS) or {})
        if sid not in saved and len(saved) >= MAX_SCREENS:
            raise WallError(400, "too_many", f"The hub keeps at most {MAX_SCREENS} wall screens")
        screen["updated_at"] = time.time()
        saved[sid] = screen
        self.hub.db.kv_set(KV_SCREENS, saved)
        self._changed(sid)
        return screen

    def delete_screen(self, sid: str) -> None:
        saved = dict(self.hub.db.kv_get(KV_SCREENS) or {})
        if sid not in saved:
            raise WallError(404, "not_found", "Only a saved screen can be removed (a starter comes back as it was)")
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
        if want:
            own = self._home_screen(s, device_id, screens)
            if s.role != "admin" and want != own.get("id") and want not in self._links(own):
                raise WallError(403, "forbidden", "Only an admin can preview another screen")
            if want not in screens:
                raise WallError(404, "not_found", "No such wall screen")
            return screens[want]  # a preview shows the screen asked for, never a moment's swap
        return self._moment(screens, self._home_screen(s, device_id, screens))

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
        return screens["default"] if "default" in screens else next(iter(screens.values()))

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
            listing = [{"id": sid, "name": sc.get("name"), "room": sc.get("room"),
                        "tiles": sorted({t["tile"] for t in sc.get("layout", [])})} for sid, sc in screens.items()
                       if sid != TEST_SCREEN]
            try:
                ans = wall_for(home.get("room"), listing, own=home["id"])
            except Exception:  # noqa: BLE001  house mode failing never blanks a wall
                ans = None
            if isinstance(ans, dict):
                pick_id = ans.get("screen") if isinstance(ans.get("screen"), str) else None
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
            other = None  # a landscape screen never lands on the portrait Master panel, or the other way round
        if not other or other["id"] == home["id"]:
            return {**home, "_extra": extra}
        hm_body = extra.get("house_mode")
        mode_id = hm_body.get("id") if isinstance(hm_body, dict) else self.mode()
        return {**other, "room": home.get("room") or other.get("room"), "moment": mode_id, "home_screen": home["id"],
                "_extra": extra}

    def mode(self) -> str | None:
        hm = getattr(self.hub, "housemode", None)
        if hm is None:
            return None
        try:
            cur = hm.current()
        except Exception:  # noqa: BLE001  house mode failing never blanks a wall
            return None
        return cur.get("id") if isinstance(cur, dict) else None

    def body(self, s: Subject, device_id: str | None, want: str | None = None) -> dict[str, Any]:
        if s.role not in VIEWERS:
            raise WallError(403, "forbidden", "Wall screens are for the household's own devices")
        screen = copy.deepcopy(self.pick(s, device_id, want))
        extra = screen.pop("_extra", None) or {}
        themes = self.themes()
        theme = themes.get(screen.get("theme") or "") or themes[DEFAULT_THEME["id"]]
        screen["layout"] = self._for(s, screen["layout"])
        if screen.get("idle"):
            screen["idle"]["layout"] = self._for(s, screen["idle"]["layout"])
        screen.pop("updated_at", None)
        # What this screen opens (a pill on the top strip); a screen opened that way links nowhere, it goes back.
        names = self.screens()
        links = [] if want else self._links(self._home_screen(s, device_id, names))
        screen["links"] = [{"id": i, "name": names[i].get("name") or i} for i in links
                           if i in names and i != screen["id"]]
        grid = screen.get("grid") or {"cols": COLS, "rows": ROWS}
        body: dict[str, Any] = {"screen": screen, "theme": theme, "grid": grid,
                                "tiles": {k: {"label": v} for k, v in TILES.items()}, "behaviour": BEHAVIOUR,
                                # The house's time zone: the wall's clock, night window and Today times use it, not the
                                # tablet's own setting (the first tablet came set to a European zone).
                                "tz": self.hub.config.hub.timezone,
                                **extra}
        body["rev"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]
        return body

    def _for(self, s: Subject, layout: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for t in layout:
            kind = t["tile"]
            if s.is_child_like and kind in CHILD_HIDDEN:
                continue  # its cells stay empty: the tablet draws the theme's background there
            cap, narrowed = NARROWED.get(kind, (None, "full"))
            t = {**t, "access": "full" if cap is None or self.hub.policy.has(s, cap) else narrowed}
            out.append(t)
        return out
