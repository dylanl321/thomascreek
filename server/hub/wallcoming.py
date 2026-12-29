"""The one line on the wall tablets' main page that is there only when it matters (Dec 2026).

"That is incredibly way too much going on", then "tame it back" (Dylan, Dec 24 2026): the page is the time and the
house, so this says one thing at a time, and mostly nothing. What can't wait comes first: a timer, a storm warning, a
door left open, then when to leave for school, the minute to start cooking and the next thing on the calendar when it is
close. Rules, not a model, and only what the hub already keeps for its other tiles.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from .policy import Subject
from .smart import clock, hm
from .wallglance import _out_the_door
from .wallkids import is_for_school

if TYPE_CHECKING:
    from .wallcards import WallCards

log = logging.getLogger("hub.wallcoming")

COOK_MIN = 60               # said this long before it is time to start, or to eat where no recipe says how long
EVENT_MIN = 90
Row = dict[str, Any]
Rule = Callable[["WallCards", Subject, datetime], Awaitable["Row | None"]]


async def coming_up(cards: "WallCards", s: Subject, tile: Row) -> Row:
    now = cards._now()
    rules: tuple[Rule, ...] = (_timer, _warning, _door, _dinner, _event)
    for rule in rules:
        try:
            row = await rule(cards, s, now)
        except Exception as exc:  # noqa: BLE001  one service that doesn't answer never costs the others
            log.info("coming up without %s: %s", rule.__name__.strip("_"), type(exc).__name__)
            continue
        if row:
            ref = row.pop("open", None)
            opens = {"open": ref} if ref and cards.hub.wall_pages.may_open(s, ref) else {}
            return {"title": "", "card": {"rows": [{**row, **opens}]}, **opens}
    return {"title": "", "hide": True, "card": {"rows": []}}


async def _timer(cards: "WallCards", s: Subject, now: datetime) -> Row | None:
    row = next(iter(cards.hub.wall_timers.card(s)["card"].get("rows") or []), None)
    return {**{k: row[k] for k in ("name", "value", "at", "tone")}, "open": "timers:"} if row else None


async def _warning(cards: "WallCards", s: Subject, now: datetime) -> Row | None:
    row = next(iter(cards.heads_up(s, {})["card"]["rows"]), None)
    return {"name": row["name"], "tone": row["tone"], "open": row.get("open")} if row else None


async def _door(cards: "WallCards", s: Subject, now: datetime) -> Row | None:
    row = _out_the_door(cards.hub, s, now, {}, [])
    return {k: row[k] for k in ("name", "tone")} if row else None


async def _dinner(cards: "WallCards", s: Subject, now: datetime) -> Row | None:
    dinner, at = cards.hub.home.dinner or {}, hm(cards.hub.config.smart.dinner_time, 1095)
    minute = now.hour * 60 + now.minute
    if not dinner.get("title") or minute > at:
        return None
    ref = f"recipe:{dinner['slug']}" if dinner.get("slug") else "meals:"
    begin = await cards._begin(dinner, at)
    if begin is not None and begin - COOK_MIN <= minute <= begin:
        return {"name": f"Start dinner at {clock(begin)}: {dinner['title']}", "open": ref}
    return {"name": f"{dinner['title']} at {clock(at)}", "open": ref} if at - COOK_MIN <= minute else None


async def _event(cards: "WallCards", s: Subject, now: datetime) -> Row | None:
    """The next thing on the calendar with a time, when it is close."""
    if not cards.hub.family_board.enabled:
        return None
    tz = cards.hub.config.hub.timezone
    got = await cards._kept("calendar", 300, 3600, lambda: cards.hub.family_board.calendar(8, tz), "")
    school, _ = cards.hub.housemode.school_day(now.date())
    names = [str(p["name"]) for p in cards.hub.db.people()]
    close: list[tuple[datetime, str]] = []
    for e in got.get("events") or []:
        if e.get("done") or e.get("all_day") or not e.get("title") or not school and is_for_school(e, names):
            continue
        try:
            at = datetime.fromisoformat(str(e.get("start")).replace("Z", "+00:00"))
        except ValueError:
            continue
        at = at.astimezone(now.tzinfo) if at.tzinfo else at.replace(tzinfo=now.tzinfo)
        if now < at <= now + timedelta(minutes=EVENT_MIN):
            close.append((at, str(e["title"])))
    if not close:
        return None
    at, title = min(close)
    return {"name": f"{title} at {clock(at.hour * 60 + at.minute)}", "open": "calendar:"}
