"""The weather cards of the wall tablets that go beyond the forecast (Dec 2026): radar, rain in the next two hours, now
outside, what to wear, official warnings, the weeks ahead and the moon. Part of `WallCards` (hub/wallcards.py), which
makes every card; the words and numbers come from the Weather page's own forecast (hub/forecast.py).
"""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from . import wallradar
from .forecast import wear
from .policy import Subject
from .smart import alert_when

log = logging.getLogger("hub.wallweather")

DRY = 0.005                                                 # inches in 15 minutes
RAIN = ((0.025, "Light"), (0.075, "Steady"), (9e9, "Heavy"))
FALLING = {"Light": ("drizzle", "snow"), "Steady": ("rain", "snow"), "Heavy": ("extreme-rain", "extreme-snow")}
LIKELY = 50                                                 # percent: worth naming the hour
J2000 = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)
PHASES = ("🌑", "🌒", "🌓", "🌔", "🌕", "🌖", "🌗", "🌘")
PHASE_NAMES = ("New moon", "Waxing crescent", "First quarter", "Waxing gibbous", "Full moon", "Waning gibbous",
               "Last quarter", "Waning crescent")
AHEAD = {"warm": "🔥", "cold": "❄️", "wet": "🌧️", "dry": "🌵"}


def moon_angle(at: datetime) -> float:
    """How far the moon is past the new moon, in degrees: 0 new, 90 first quarter, 180 full. The largest terms of
    Meeus, Astronomical Algorithms, chapter 48: a full moon comes out within about an hour."""
    t = (at - J2000).total_seconds() / 86400 / 36525
    d = 297.8501921 + 445267.1114034 * t        # the moon's mean distance from the sun
    sun = math.radians(357.5291092 + 35999.0502909 * t)
    moon = math.radians(134.9633964 + 477198.8675055 * t)
    e = math.radians(d)
    return (d + 6.289 * math.sin(moon) - 2.100 * math.sin(sun) + 1.274 * math.sin(2 * e - moon)
            + 0.658 * math.sin(2 * e) + 0.214 * math.sin(2 * moon) + 0.110 * math.sin(e)) % 360


def next_full_moon(at: datetime) -> datetime:
    was = moon_angle(at)
    for hour in range(1, 31 * 24):
        then = at + timedelta(hours=hour)
        now = moon_angle(then)
        if was < 180 <= now:
            return then
        was = now
    return at  # not reached: the moon is full every 29 to 30 days


def hour_words(t: str, now: datetime) -> str:
    at = datetime.fromisoformat(t)
    hour = f"{at.hour % 12 or 12} {'am' if at.hour < 12 else 'pm'}"
    days = (at.date() - now.date()).days
    return hour if days <= 0 else f"{hour} tomorrow" if days == 1 else f"{hour} on {at:%A}"


def seen_card(seen: dict[str, Any]) -> dict[str, Any]:
    """Rain the radar shows over the house and the forecast missed."""
    return {"icon": "❄️" if seen["snow"] else "🌧️", "art": seen["art"], "big": seen["words"],
            "tone": "warn" if seen["words"].startswith("Heavy") else None,
            "sub": f"On the radar at {seen['at']}. The forecast missed it, so it can't say when it ends."}


class WeatherCards:
    hub: Any

    if TYPE_CHECKING:  # WallCards' own
        async def _forecast(self) -> dict[str, Any]: ...
        def _now(self) -> datetime: ...
        def _clock(self, ts: Any) -> str: ...

    async def radar(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """`images` is the newest picture for an app that can't play a loop; one that can plays `loop`."""
        first = (tile.get("params") or {}).get("view")
        try:
            loop = await asyncio.wait_for(self.hub.wall_radar.loop(
                *wallradar.picture_size(tile), first if first in wallradar.VIEWS else "near"), 4)
        except Exception as exc:  # noqa: BLE001
            log.info("wall radar: %s", type(exc).__name__)
            return {"line": "The radar didn't answer. It is asked again shortly."}
        if loop is None:
            return {"line": "The hub doesn't know where the house is yet"}
        frames = loop["views"][0]["frames"]
        if not frames:
            return {"line": "No radar pictures right now"}
        return {"card": {"images": frames[-1:], "every_s": 60, "loop": loop}}

    async def rain(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        fc = await self._forecast()
        if fc.get("seen"):
            return {"line": None, "card": seen_card(fc["seen"])}
        soon = fc.get("minutely") or []
        if any((m.get("precip") or 0) >= DRY for m in soon):
            snowy = str(fc.get("next_hour") or "").startswith(("Snow", "Heavy snow"))
            cols = []
            for i, m in enumerate(soon):
                v = m.get("precip") or 0
                words = "Dry" if v < DRY else next(w for top, w in RAIN if v < top)
                cols.append({"top": "Now" if i == 0 else self._clock(m["t"]).removesuffix(" am").removesuffix(" pm"),
                             "icon": "▫️" if v < DRY else "❄️" if snowy else "💧",
                             "art": None if v < DRY else FALLING[words][snowy],
                             "sub": words,
                             "tone": "warn" if words == "Heavy" else None})
            return {"line": fc.get("next_hour") or None, "card": {"columns": cols}}
        now = self._now()
        hour = f"{now:%Y-%m-%dT%H}"  # a kept forecast can still list the hour before this one
        wet = next((h for h in fc.get("hourly") or []
                    if h["t"][:13] >= hour and (h.get("rain_chance") or 0) >= LIKELY), None)
        later = f"{round(wet['rain_chance'])}% chance " + (
            "this hour" if wet["t"][:13] == hour else f"around {hour_words(wet['t'], now)}") if wet else \
            "None likely in the next two days"
        return {"card": {"icon": "☂️" if wet else "🌤️", "big": "Dry for now" if wet else "Dry", "sub": later,
                         "art": "umbrella" if wet else (fc.get("now") or {}).get("art")}}

    async def outside(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        from .wallcards import _deg, icon

        n = (await self._forecast()).get("now") or {}
        if n.get("temp") is None:
            return {"line": "No reading from outside just now", "card": {}}
        parts = [str(n.get("condition") or "").capitalize()]
        if n.get("feels") is not None and abs(n["feels"] - n["temp"]) >= 3:
            parts.append(f"feels like {_deg(n['feels'])}")
        if n.get("wind") is not None:
            gust = f", gusts {n['gust']}" if (n.get("gust") or 0) >= n["wind"] + 8 else ""
            parts.append(f"wind {n.get('wind_dir') or ''} {n['wind']} mph{gust}".replace("  ", " ")
                         if n["wind"] >= 3 else "no wind")
        if n.get("humidity") is not None:
            parts.append(f"humidity {round(n['humidity'])}%")
        words = " · ".join(p for p in parts if p)
        return {"card": {"icon": icon(n.get("symbol")), "art": n.get("art"), "big": _deg(n["temp"]), "sub": words}}

    async def wear(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        fc = await self._forecast()
        if not fc.get("daily"):
            return {"line": "No forecast just now", "card": {}}
        return {"card": {"columns": [{"icon": w["emoji"], "sub": w["words"]} for w in wear(fc)]}}

    def warnings(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        rows = []
        for a in self.hub.forecasts.cached_home_alerts():
            when = alert_when(a, self._now(), self.hub.policy.tz)
            level = a.get("level")
            if s.is_child_like and level != "warning":
                continue  # the Weather page's own rule for children: warnings, by name only
            # The Weather Service's own headline repeats the name and the hours at length; the warning's page has it.
            rows.append({"icon": "🌩️", "name": a["event"], "sub": when,
                         "tone": "alert" if level == "warning" else "warn" if level == "watch" else None,
                         **({} if s.is_child_like or not a.get("id") else {"open": f"weather:warning/{a['id']}"})})
        return {"line": None if rows else "No weather warnings", "card": {"rows": rows[:6]}}

    async def outlook(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        async def read() -> list[dict[str, Any]] | None:
            fc = self.hub.forecasts
            home = await fc.home()
            if not home:
                return None
            pt = await fc.nws_point(*home)
            got: list[dict[str, Any]] = await fc.outlook(*home, "US" if pt else "other")
            return got

        try:
            got = await asyncio.wait_for(read(), 4)
        except Exception as exc:  # noqa: BLE001
            log.info("wall outlook: %s", type(exc).__name__)
            return {"line": "The outlook didn't answer. It is asked again shortly."}
        rows = []
        for r in got or []:
            t, p = r.get("temp") or {}, r.get("precip") or {}
            words = [str(x["words"]) for x in (t, p) if x.get("words") and x.get("tone") != "even"]
            rows.append({"icon": AHEAD.get(str(t.get("tone"))) or AHEAD.get(str(p.get("tone"))) or "➖",
                         "name": str(r.get("title") or ""),
                         "sub": " · ".join(words) or "About normal for the time of year"})
        return {"line": None if rows else "No outlook right now", "card": {"rows": rows}}

    def moon(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        now = self._now()
        angle = moon_angle(now)
        i = round(angle / 45) % 8
        lit = round((1 - math.cos(math.radians(angle))) / 2 * 100)
        full = next_full_moon(now)
        days = (full.date() - now.date()).days
        when = "tonight" if days == 0 else "tomorrow" if days == 1 else f"{full:%a, %b} {full.day}"
        return {"card": {"icon": PHASES[i], "big": PHASE_NAMES[i], "sub": f"{lit}% lit · full moon {when}",
                         "art": "moon-" + PHASE_NAMES[i].removesuffix(" moon").lower().replace(" ", "-")}}
