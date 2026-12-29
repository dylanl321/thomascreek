"""The glance line: the one thing worth knowing on the way past a wall tablet (Dec 2026).

Rules, not a model: a line on a wall has to be right at a glance and there at once. Each rule answers a row or nothing;
the first few that answer are shown, the most pressing first. What `heads_up` says (open doors, storm warnings) isn't
said twice. Only what the hub already knows is read, but for the forecast and the calendar, which are kept.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from . import kidbedtime
from .forecast import wear
from .home import iso
from .policy import Subject
from .smart import clock, hm
from .wallkids import is_for_school

if TYPE_CHECKING:
    from .wallcards import WallCards

log = logging.getLogger("hub.wallglance")

MAX_LINES = 3
SOON_MIN = 120              # an event this close is worth a line
DOOR_MIN = 75               # and the school run from this long before
Row = dict[str, Any]


def _left(minutes: int) -> str:
    if minutes < 60:
        return f"in {minutes} min"
    hours, rest = divmod(minutes, 60)
    return f"in {hours} h {rest} min" if rest else f"in {hours} h"


async def glance(cards: "WallCards", s: Subject, tile: Row) -> Row:
    hub, now = cards.hub, cards._now()
    fc: Row = {}
    try:
        fc = await cards._forecast()
    except Exception as exc:  # noqa: BLE001  the other lines still stand without the forecast
        log.info("glance without the forecast: %s", type(exc).__name__)
    events: list[Row] = []
    if hub.family_board.enabled:
        try:
            got = await cards._kept("calendar", 300, 3600,
                                    lambda: hub.family_board.calendar(8, hub.config.hub.timezone), "")
            events = got.get("events") or []
        except Exception as exc:  # noqa: BLE001
            log.info("glance without the calendar: %s", type(exc).__name__)
    rows: list[Row] = []
    for rule in (_out_the_door, _next_event, _rain, _finished, _bedtime, _dinner, _holiday, _sky):
        try:
            row = rule(hub, s, now, fc, events)
        except Exception as exc:  # noqa: BLE001  one rule failing never costs the line
            log.warning("glance rule %s failed: %s", rule.__name__, type(exc).__name__)
            continue
        if row:
            ref = row.pop("open", None)     # the full page behind it, when this caller has one (hub/wallpages)
            rows.append({**row, "open": ref} if hub.wall_pages.may_open(s, ref) else row)
        if len(rows) == MAX_LINES:
            break
    out: Row = {"title": "", "hide": not rows, "card": {"rows": rows}}
    return {**out, "open": rows[0]["open"]} if rows and "open" in rows[0] else out


def _out_the_door(hub: Any, s: Subject, now: datetime, fc: Row, events: list[Row]) -> Row | None:
    c = hub.wall_tiles.countdown(None, {"params": {"target": "school_bus"}})
    if not c.get("at"):
        return None
    left = round((datetime.fromisoformat(c["at"].replace("Z", "+00:00")) - now).total_seconds() / 60)
    if not 0 < left <= DOOR_MIN:
        return None
    on = " and ".join(w["words"].lower() for w in wear(fc)[:2]) if fc.get("daily") else ""
    return {"icon": "🎒", "name": f"Out the door {_left(left)}", "value": on or None,
            "tone": "alert" if left <= c["alert_min"] else "warn" if left <= c["warn_min"] else None}


def _next_event(hub: Any, s: Subject, now: datetime, fc: Row, events: list[Row]) -> Row | None:
    best: tuple[datetime, Row] | None = None
    school, _ = hub.housemode.school_day(now.date())
    names = [str(p["name"]) for p in hub.db.people()]
    for e in events:
        if e.get("all_day") or e.get("done") or not e.get("title") or not school and is_for_school(e, names):
            continue
        try:
            at = datetime.fromisoformat(str(e.get("start")).replace("Z", "+00:00"))
        except ValueError:
            continue
        at = at.astimezone(now.tzinfo) if at.tzinfo else at.replace(tzinfo=now.tzinfo)
        if now < at <= now + timedelta(minutes=SOON_MIN) and (best is None or at < best[0]):
            best = (at, e)
    if best is None:
        return None
    at, e = best
    return {"icon": "📅", "name": f"{e['title']} at {clock(at.hour * 60 + at.minute)}",
            "value": _left(max(1, round((at - now).total_seconds() / 60))), "open": "calendar:"}


def _rain(hub: Any, s: Subject, now: datetime, fc: Row, events: list[Row]) -> Row | None:
    words = str(fc.get("next_hour") or "")
    if not words or words.startswith("No rain"):
        return None
    return {"icon": "❄️" if "snow" in words.lower() else "🌧️", "name": words.rstrip("."), "open": "weather:rain"}


def _finished(hub: Any, s: Subject, now: datetime, fc: Row, events: list[Row]) -> Row | None:
    if s.is_child_like:
        return None
    for a in hub.home.appliances():
        words = str(a["status"]).lower()
        if a["available"] and a["type"] in ("washer", "dryer", "dishwasher") and \
                ("finish" in words or "complete" in words):
            return {"icon": "🧺" if a["type"] != "dishwasher" else "🍽️", "name": f"{a['name']} is done", "tone": "ok",
                    "open": "devices:appliances"}
    return None


def _bedtime(hub: Any, s: Subject, now: datetime, fc: Row, events: list[Row]) -> Row | None:
    rows = [r for r in kidbedtime.kids(hub, now) if r["phase"] == "wind_down" and r.get("minutes_left")]
    if not rows:
        return None
    r = min(rows, key=lambda r: r["minutes_left"])
    return {"icon": "🛏️", "name": f"{r['name']}'s bedtime" if r.get("name") else "Bedtime",
            "value": _left(r["minutes_left"]), "at": iso((now + timedelta(minutes=r["minutes_left"])).timestamp())}


def _dinner(hub: Any, s: Subject, now: datetime, fc: Row, events: list[Row]) -> Row | None:
    d, at = hub.home.dinner, hm(hub.config.smart.dinner_time, 1095)
    m = now.hour * 60 + now.minute
    if not d or not d.get("title") or not at - 240 <= m <= at + 30:
        return None
    return {"icon": "🍽️", "name": f"Dinner: {d['title']}", "value": clock(at), "open": "meals:"}


def _holiday(hub: Any, s: Subject, now: datetime, fc: Row, events: list[Row]) -> Row | None:
    from .wallcards import next_holiday

    name, pic, day = next_holiday(now.date())
    n = (day - now.date()).days
    if n > 7:
        return None
    return {"icon": pic, "name": f"{name} is {'today' if n == 0 else 'tomorrow' if n == 1 else f'in {n} days'}"}


def _sky(hub: Any, s: Subject, now: datetime, fc: Row, events: list[Row]) -> Row | None:
    """Today's weather until the afternoon is over, then tomorrow's."""
    from .wallcards import icon

    days = fc.get("daily") or []
    i = 1 if now.hour >= 17 else 0
    if len(days) <= i or not days[i].get("condition") or days[i].get("high") is None:
        return None
    d = days[i]
    return {"icon": icon(d.get("symbol")), "name": f"{'Tomorrow' if i else 'Today'}: {str(d['condition']).lower()}, "
            f"up to {round(d['high'])}°", "open": "weather:days"}
