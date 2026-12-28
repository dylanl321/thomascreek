"""A TV's past week from what the hub already keeps (office Hisense, Dec 11 2026: "can we see the TV's logs?").

A TV's own log reaches back about a day and its crash reports a few days, so the hub keeps the record instead:

- every heartbeat (`tvapp.state`, every 30 s while the app is open) says whether the app was on screen and what played;
- `tv.exit`: each time Android ended the app, with the reason (crash, not responding, low memory, update...), sent by
  the TV from Android's own exit history (`health.exits` in the heartbeat; newest first, the hub keeps each once);
- `tv.version`: a new app version;
- `tv.tune_fail`: a stream that would not start, as the TV told the hub.

`week()` folds those into days in the house's time zone: when the app was first and last heard, minutes on screen,
minutes playing, what played most, and the problems with their times. Admins read it at
`/v1/diagnostics/tv-week/{install_id}` and on the admin page (TVs, a TV, Past week).
"""

from __future__ import annotations

import json
import time
from collections import Counter
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from .tvapp_common import _redact

BEAT_S = 30            # a heartbeat stands for this much time
GAP_S = 5 * 60         # more than this between heartbeats is a gap (the app closed or the TV slept)
DAYS = 7
MAX_EXITS = 16
# Android's ApplicationExitInfo reasons, as the TV names them. Anything else is "other".
EXIT_REASONS = ("anr", "crash", "crash_native", "low_memory", "signaled", "exit_self", "user_requested",
                "user_stopped", "package_updated", "package_state_change", "dependency_died",
                "excessive_resource_usage",
                "initialization_failure", "permission_change", "freezer", "other", "unknown")
PROBLEMS = frozenset({"anr", "crash", "crash_native", "low_memory", "excessive_resource_usage",
                      "initialization_failure"})


def clean_exits(raw: object) -> list[dict[str, Any]]:
    """The TV's exit history, checked: [{at, reason, description?, pss_mb?, foreground?}], at most MAX_EXITS."""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for row in raw[:MAX_EXITS]:
        if not isinstance(row, dict):
            continue
        at = row.get("at")
        if not isinstance(at, (int, float)) or isinstance(at, bool) or at <= 0:
            continue
        reason = str(row.get("reason") or "unknown").lower()
        one: dict[str, Any] = {"at": float(at), "reason": reason if reason in EXIT_REASONS else "other"}
        text = _redact(row.get("description"))
        if text:
            one["description"] = text
        pss = row.get("pss_mb")
        if isinstance(pss, int) and not isinstance(pss, bool) and 0 <= pss < 100000:
            one["pss_mb"] = pss
        if isinstance(row.get("foreground"), bool):
            one["foreground"] = row["foreground"]
        out.append(one)
    return out


def note_exits(db: Any, tv: dict[str, Any], install_id: str, exits: list[dict[str, Any]]) -> None:
    """Log each exit the hub hasn't seen. `tv["exit_mark"]` is the newest one logged; the TV sends its whole list."""
    mark = float(tv.get("exit_mark") or 0)
    fresh = sorted((e for e in exits if e["at"] > mark), key=lambda e: e["at"])
    for e in fresh:
        db.log("tv.exit", "error" if e["reason"] in PROBLEMS else "ok", device_id=f"tv:{install_id}", target=install_id,
               params={k: v for k, v in e.items()}, source="tv")
    if fresh:
        tv["exit_mark"] = fresh[-1]["at"]


def week(h: Any, install_id: str, now: float | None = None, days: int = DAYS) -> dict[str, Any]:
    now = time.time() if now is None else now
    tz = ZoneInfo(h.config.hub.timezone)
    since = now - days * 86400
    device = f"tv:{install_id}"
    rows = h.db.all("SELECT ts, action, outcome, params, detail FROM activity WHERE ts > ? AND "
                    "(device_id = ? OR (target = ? AND action IN ('tv.exit', 'tv.version', 'tv.tune_fail'))) "
                    "ORDER BY ts", [since, device, install_id])
    by_day: dict[str, dict[str, Any]] = {}
    events: list[dict[str, Any]] = []
    last_beat: float | None = None

    def day_of(ts: float) -> dict[str, Any]:
        key = datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d")
        d = by_day.get(key)
        if d is None:
            d = by_day[key] = {"day": key, "first": None, "last": None, "on_screen_min": 0.0, "playing_min": 0.0,
                               "sessions": 0, "played": Counter(), "problems": 0}
        return d

    for row in rows:
        ts = float(row["ts"])
        params = row["params"]  # db.all decodes the JSON column
        if isinstance(params, str):
            try:
                params = json.loads(params or "{}")
            except ValueError:
                params = {}
        if not isinstance(params, dict):
            params = {}
        d = day_of(ts)
        action = row["action"]
        if action == "tvapp.state":
            d["first"] = d["first"] or ts
            d["last"] = ts
            if last_beat is None or ts - last_beat > GAP_S:
                d["sessions"] += 1
            last_beat = ts
            if params.get("foreground", True):
                d["on_screen_min"] += BEAT_S / 60
            playing = params.get("playing")
            if playing:
                d["playing_min"] += BEAT_S / 60
                d["played"][str(playing)] += 1
        elif action in ("tv.exit", "tv.version", "tv.tune_fail"):
            when = float(params.get("at") or ts) if action == "tv.exit" else ts
            problem = row["outcome"] == "error"
            d["problems"] += 1 if problem else 0
            events.append({"at": _iso(when, tz), "ts": when, "kind": action.split(".", 1)[1], "problem": problem,
                           **{k: v for k, v in params.items() if k in ("reason", "description", "pss_mb", "foreground",
                                                                       "version", "from", "message", "login", "next",
                                                                       "after_s", "silent")}})
    out_days = []
    for key in sorted(by_day, reverse=True):
        d = by_day[key]
        out_days.append({
            "day": key,
            "first_heard": _iso(d["first"], tz), "last_heard": _iso(d["last"], tz),
            "sessions": d["sessions"],
            "on_screen_min": round(d["on_screen_min"]), "playing_min": round(d["playing_min"]),
            "played": [{"key": k, "min": round(n * BEAT_S / 60)} for k, n in d["played"].most_common(5)],
            "problems": d["problems"],
        })
    events.sort(key=lambda e: -e["ts"])
    for e in events:
        e.pop("ts", None)
    return {"install_id": install_id, "days": out_days, "events": events[:200],
            "note": "From the TV's heartbeats, its exit history and failed plays. "
                    "Days with no row: the app wasn't open."}


def _iso(ts: float | None, tz: ZoneInfo) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, tz).isoformat(timespec="seconds")
