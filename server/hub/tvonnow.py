"""What a TV plays right now, or nothing (Dec 2026).

A TV app says what it plays about once a minute, and nothing says "I am being switched off". What it said last stayed on
record: a TV that had been off for days was still listed with its episode in the house app (Dylan, Dec 27 2026), and its
device report, sent with the app closed, made that word look fresh. So everybody who shows what is on asks here.

An Apple TV says so every minute for films and episodes only: of a live channel or a recording it tells the start and
the end. tvOS stops an app that isn't in front, so there its calls to the hub (one every 20 s or so) keep that word
true, until they pause: an app that comes back after a break says anew what it plays.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

FRESH_S = 120       # two reports missed: it doesn't play any more
LATE_S = 90         # a last report may still arrive after the box went off
AWAY = ("off", "standby")


def seen(tv: dict[str, Any], now: float) -> None:
    """The TV called: `last_seen_at`, and `away_at` when that ends a silence."""
    if now - float(tv.get("last_seen_at") or 0) >= FRESH_S:
        tv["away_at"] = now
    tv["last_seen_at"] = now


def _said(tv: dict[str, Any], playing: dict[str, Any]) -> float:
    """When the app last stood by what it said."""
    from .tvstate import is_apple

    said = float(tv.get("state_at") or 0)
    if playing.get("movie_id") or playing.get("episode_id") or not is_apple(tv, {}) \
            or said < float(tv.get("away_at") or 0):
        return said
    return max(said, float(tv.get("last_seen_at") or 0))


def on_now(h: Any, tv: dict[str, Any], now: float | None = None) -> dict[str, Any] | None:
    """The app's `playing`, while that is still true."""
    playing = tv.get("playing")
    now = time.time() if now is None else now
    if not isinstance(playing, dict):
        return None
    said = _said(tv, playing)
    return None if now - said >= FRESH_S or _off(h, tv, said) else playing


def _off(h: Any, tv: dict[str, Any], said: float) -> bool:
    """Home Assistant saw it go off, and the app hasn't gone on playing in front since. One that keeps reporting is
    believed: Home Assistant also says "off" of a box it lost its connection to."""
    st = (getattr(getattr(h, "home", None), "states", None) or {}).get(tv.get("media_entity") or "") or {}
    if st.get("state") not in AWAY:
        return False
    try:
        since = datetime.fromisoformat(str(st.get("last_changed")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return False
    return tv.get("foreground") is False or said - since < LATE_S
