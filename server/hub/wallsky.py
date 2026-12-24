"""The weather behind a wall tablet's tiles and at the top of the iPhone's Home: how much of each thing the app draws
there. The hub reads the forecast, the screen only draws. Sent as `weather.sky` of `/v1/home` (docs/wall.md,
Backgrounds)."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any

from .wallweather import moon_angle

# WMO code -> how hard it comes down, 0 to 1.
RAIN = {51: 0.15, 53: 0.25, 55: 0.35, 56: 0.2, 57: 0.35, 61: 0.35, 63: 0.6, 65: 1.0, 66: 0.35, 67: 0.8, 80: 0.4,
        81: 0.6, 82: 1.0, 95: 0.8, 96: 0.8, 99: 1.0}
SNOW = {71: 0.3, 73: 0.6, 75: 1.0, 77: 0.3, 85: 0.5, 86: 1.0}
FOG = {45: 0.7, 48: 0.8}
THUNDER = (95, 96, 99)
COVER = {0: 0.0, 1: 0.2, 2: 0.45, 3: 0.95}      # where the forecast gives no cloud cover
COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
HAZE_MILES = 3


def sky(now: dict[str, Any], at: datetime) -> dict[str, Any]:
    """`{clouds, rain, snow, fog: 0-1, wind: mph, below zero to the left, thunder, moon: degrees past the new moon,
    zone: minutes ahead of UTC at the house}`, so a phone far away shows the house's hour."""
    known = now.get("code")
    code = -1 if known is None else int(known)
    rain, snow = RAIN.get(code, 0.0), SNOW.get(code, 0.0)
    fog = FOG.get(code, 0.0)
    miles = now.get("visibility")
    if miles is not None and miles < HAZE_MILES and not (rain or snow):
        fog = max(fog, 0.7 * (1 - miles / HAZE_MILES))
    cover = now.get("cloud")
    clouds = cover / 100 if cover is not None else COVER.get(code, 0.9)
    if rain or snow:
        clouds = max(clouds, 0.6 + 0.4 * max(rain, snow))  # nothing falls from a clear sky, whatever the cover says
    return {"clouds": round(min(1.0, clouds), 2), "rain": rain, "snow": snow, "fog": round(fog, 2),
            "wind": _across(now), "thunder": code in THUNDER, "moon": round(moon_angle(at)),
            "zone": round((at.utcoffset() or timedelta()).total_seconds() / 60)}


def _across(now: dict[str, Any]) -> int:
    """The wind as it crosses a map, and the radar tile, in mph: a west wind blows to the right. One from the north or
    the south still moves the clouds a little."""
    speed = max(now.get("wind") or 0, 0.6 * (now.get("gust") or 0))
    came = now.get("wind_dir")
    east = -math.sin(math.radians(45 * COMPASS.index(came))) if came in COMPASS else 1.0
    return round(speed * (east if abs(east) > 0.3 else 0.3))
