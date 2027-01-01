"""What a wall tablet shows while nobody uses it: the screensaver through the day, the house behind it, and the night.

Dylan, Dec 23 2026, wants to choose what is on the screensaver, "like weather, alerts ect". The look itself is arranged
by `wallscreens.compose_idle`; this is what changes by the hour, so a tablet with an old app gets most of it too:

- `through_day`: the look stays, what is on it follows the hour (coats in the morning, dinner and bedtimes later on).
- The `house` background: pictures of the house drawn for each season and time of day (tools/wall_scenes.py), sent to
  the tablet as a photo it already knows how to show.
- `night`: a dim clock on black, more of it only when somebody stands there. `at_night` picks it: `clock`, `same` or
  `dark`.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

FOLDER = Path(__file__).with_name("wall_scenes")
SCENE_RE = re.compile(r"^([a-z]+-[a-z]+-(?:wide|tall))\.([0-9a-f]{10})\.webp$")
AT_NIGHT = {"clock": "A dim clock", "same": "The same as by day", "dark": "Nothing, a dark screen"}
NIGHT_BRIGHTNESS = 0.05
SUNRISE, SUNSET = 7 * 60, 18 * 60 + 30      # until the forecast says better
TWILIGHT = 45                               # minutes either side of the sun coming up or going down

# What is worth a look when, for the looks that follow the day. In order: a look with room for two takes the first two.
BY_PART: dict[str, tuple[str, ...]] = {
    "morning": ("heads_up", "glance", "weather", "wear", "calendar"),
    "day": ("heads_up", "glance", "weather", "calendar", "days_until"),
    "evening": ("heads_up", "glance", "meals", "bedtimes", "forecast"),
}


def part_of_day(now: datetime) -> str:
    return "morning" if 4 <= now.hour < 11 else "day" if 11 <= now.hour < 16 else "evening"


# ---------------------------------------------------------------- the house, by season and light

def season(now: datetime, festive: bool = True) -> str:
    """`festive` is false while Christmas is put away (hub/holidays.py)."""
    if now.month == 12 and festive:
        return "christmas"
    return ("winter", "spring", "summer", "autumn")[now.month % 12 // 3]


def light(minute: int, sunrise: int = SUNRISE, sunset: int = SUNSET) -> str:
    if abs(minute - sunrise) <= TWILIGHT:
        return "dawn"
    if abs(minute - sunset) <= TWILIGHT:
        return "dusk"
    return "day" if sunrise < minute < sunset else "night"


def _sun(h: Any, key: str, default: int) -> int:
    """Today's sunrise or sunset as minutes after midnight, from the forecast the hub already has."""
    try:
        at = datetime.fromisoformat(str((h.smart.weather.data or {}).get(key)))
    except (AttributeError, ValueError):
        return default
    if at.tzinfo is not None:
        at = at.astimezone(h.policy.tz)
    return at.hour * 60 + at.minute


@lru_cache(maxsize=64)
def _path(name: str) -> str | None:
    f = FOLDER / f"{name}.webp"
    if not f.is_file():
        return None
    # The tablet keeps a picture for good under its address, so a redrawn one gets a new address.
    return f"/v1/wall/scenes/{name}.{hashlib.sha256(f.read_bytes()).hexdigest()[:10]}.webp"


_AS_IF: ContextVar[datetime | None] = ContextVar("wall_as_if", default=None)
AS_IF_RE = re.compile(r"^(.+)--([01]\d|2[0-3])([0-5]\d)?$")


def clock(h: Any) -> datetime:
    """The time the screensaver is drawn for: now, or the hour an admin's test device asked to see (`as_if`)."""
    return _AS_IF.get() or h.policy.now()


def asked() -> datetime | None:
    """The other hour this answer is drawn for, if any."""
    return _AS_IF.get()


@contextmanager
def as_if(when: datetime | None) -> Iterator[None]:
    """Draws the screensaver for another hour. Only the picture, its words and its night follow it, for this one answer:
    the house's mode, the other tablets and what the tiles say stay as they are."""
    token = _AS_IF.set(when)
    try:
        yield
    finally:
        _AS_IF.reset(token)


def asked_hour(h: Any, want: str | None) -> tuple[str | None, datetime | None]:
    """`basement--13` or `basement--1330`: the screen, and the hour of today to show it at."""
    m = AS_IF_RE.match(want or "")
    if not m:
        return want, None
    return m[1], h.policy.now().replace(hour=int(m[2]), minute=int(m[3] or 0), second=0, microsecond=0)


def covers(window: dict[str, Any], now: datetime) -> bool:
    a, b, at = str(window["from"]), str(window["to"]), now.strftime("%H:%M")
    return a <= at < b if a <= b else at >= a or at < b


def hold_hour(screen: dict[str, Any]) -> None:
    """The tablet goes by its own clock for the night, so for another hour its night is either all day or never."""
    when = _AS_IF.get()
    if when is None:
        return
    for part in (screen, screen.get("idle") or {}):
        if part.get("night"):
            if covers(part["night"], when):
                part["night"] = {**part["night"], "from": "00:00", "to": "23:59"}
            else:
                part.pop("night")


def scene(h: Any, tall: bool) -> str | None:
    now = clock(h)
    lit = light(now.hour * 60 + now.minute, _sun(h, "sunrise", SUNRISE), _sun(h, "sunset", SUNSET))
    return _path(f"{season(now, h.holidays.on())}-{lit}-{'tall' if tall else 'wide'}")


def scene_file(name: str) -> Path | None:
    """The picture behind an address from `scene`, or None for anything else."""
    m = SCENE_RE.match(name)
    f = FOLDER / f"{m[1]}.webp" if m else None
    return f if f and f.is_file() else None


def behind(h: Any, bg: dict[str, Any], tall: bool) -> dict[str, Any]:
    """The house as a photo, and the sky in place of photos nobody has added yet: never an empty black screen."""
    kind = bg.get("kind")
    if kind == "house" and (path := (h.wall_house.outside() or {}).get("picture") or scene(h, tall)):
        return {**bg, "kind": "photo", "images": [path]}
    if kind == "house" or kind in ("photo", "album") and not bg.get("images"):
        return {**{k: v for k, v in bg.items() if k not in ("images", "every_s")}, "kind": "sky"}
    return bg


# ---------------------------------------------------------------- the screensaver for this hour

def night_window(h: Any, screen: dict[str, Any]) -> dict[str, Any]:
    """The screen's own night, else the house's quiet hours."""
    if screen.get("night"):
        return dict(screen["night"])
    quiet = h.home_alerts.settings()["quiet"]
    return {"from": quiet["from"], "to": quiet["to"], "brightness": NIGHT_BRIGHTNESS}


def night(h: Any, screen: dict[str, Any], face: str) -> dict[str, Any] | None:
    """The screensaver for the night, or None to keep the day's. Tiles with `near` wait until somebody stands there."""
    from .wallscreens import is_kids        # a child's tablet has a night screen of its own (hub/wallkids.py)

    idle = screen["idle"]
    choice = idle.get("at_night") or ("clock" if idle.get("style") and not is_kids(screen) else "same")
    if choice == "same":
        return None
    out = {**night_window(h, screen), "dim": 0.0, "layout": [], "background": {"kind": "color", "colors": ["#000000"]}}
    if choice == "dark":
        return {**out, "brightness": 0.01}
    grid = screen.get("grid") or {}
    cols, rows = int(grid.get("cols") or 12), int(grid.get("rows") or 8)
    edge, mid = cols // 6, rows // 2
    near = {"bare": True, "near": True}
    out["layout"] = [
        {"tile": "heads_up", "x": 0, "y": 0, "w": cols, "h": 1, "params": {"bare": True}},
        {"tile": "clock", "x": edge, "y": mid - 2, "w": cols - 2 * edge, "h": 3,
         "params": {"bare": True, "style": "hero", "face": face}},
        {"tile": "glance", "x": 0, "y": mid + 1, "w": cols, "h": 1, "params": near},
        {"tile": "weather", "x": edge, "y": mid + 2, "w": cols - 2 * edge, "h": 2, "params": near},
    ]
    return out


def dress(h: Any, screen: dict[str, Any]) -> None:
    """The screensaver of this copy of a screen, as it is at this hour."""
    from .wallscreens import COLS, ROWS, compose_idle

    idle = screen.get("idle")
    if not idle:
        return
    grid = screen.get("grid") or {}
    cols, rows = int(grid.get("cols") or COLS), int(grid.get("rows") or ROWS)
    face = str(idle.get("face") or "digital")
    middle = idle.get("style") in ("scene", "day") and (idle.get("background") or {}).get("kind") == "house" \
        and h.wall_house.outside() is not None
    if idle.get("style") == "day" or idle.get("style") and (idle.get("through_day") or middle):
        shows = list(BY_PART[part_of_day(clock(h))]) if idle.get("through_day") else idle.get("shows") or []
        idle["layout"] = compose_idle(idle["style"], shows, cols, rows, face, middle) or idle["layout"]
    if middle:                              # an app that knows how lays these tiles out by the house's own shapes
        idle["fit"] = "house"
    if own := night(h, screen, face):
        idle["night"] = own
    for k in ("through_day", "at_night"):   # the page's own notes, not the tablet's
        idle.pop(k, None)
    hold_hour(screen)


class WallHours:
    """Tells the tablets when the hour changed what they should show. They read their screen again only now and then,
    but ask for `/v1/wall/now` and the tiles all the time, and those go through the same body."""

    def __init__(self, hub: Any):
        self.hub = hub
        self._was: dict[str, str] = {}

    def seen(self, device_id: str | None, screen: dict[str, Any], accent: str | None = None) -> None:
        if not device_id or not screen.get("idle"):
            return
        idle = screen["idle"]
        now = repr((screen["id"], accent, [(t["tile"], t["x"], t["y"], t["w"]) for t in screen["layout"]],
                    [(t["tile"], t["x"], t["y"]) for t in idle["layout"]],
                    [(p.get("background") or {}).get("images") for p in (screen, idle)
                     if (p.get("background") or {}).get("kind") == "photo"]))
        was, self._was[device_id] = self._was.get(device_id), now
        if was is None or was == now or was.split(",", 1)[0] != now.split(",", 1)[0]:
            return          # the first look, nothing new, or another screen (which has its own event)
        try:
            for kind in ("wall_screen", "wall_data"):
                self.hub.bus.publish({"type": kind, "data": {"id": screen["id"], "at": time.time()}})
        except Exception:  # noqa: BLE001  a missed nudge only means the tablet picks it up on its next poll
            pass
