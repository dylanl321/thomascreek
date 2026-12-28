"""What opens on the tablet in a child's own room: a day of their week, and their stars (server/docs/wall-kids.md)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from ..policy import Subject
from ..wallplay import STAR_DAYS, WEEK_DAYS
from . import Ask, Page, PageError

CHILDREN = ("kid_day", "kid_stars")


def pages(hub: Any) -> dict[str, Page | None]:
    async def kid_day(s: Subject, ident: str, ask: Ask) -> dict[str, Any]:
        cards = hub.wall_tiles.cards
        today = hub.policy.now().date()
        days = [today + timedelta(days=i) for i in range(WEEK_DAYS)]
        day = next((d for d in days if d.isoformat() == (ask.tab or ident)), None)
        if day is None:
            raise PageError(404, "not_found", "That day isn't in this week")
        events = cards.day_events(await cards.week_events(s), day)
        rows = [cards.school_row(day), *(cards.event_row(e) for e in events)]
        return {"title": cards.day_name(day), "sub": f"{day:%B} {day.day}", "icon": "📅",
                "tabs": [{"id": d.isoformat(), "title": cards.day_name(d)} for d in days], "tab": day.isoformat(),
                "sections": [{"card": {"rows": rows}}, *([] if events else [{"line": "Nothing else planned"}])]}

    async def kid_stars(s: Subject, ident: str, ask: Ask) -> dict[str, Any]:
        child = hub.wall_kids.child(s)
        if child is None:
            raise PageError(404, "not_found", "Stars are on the tablet in a child's room")
        cards, today = hub.wall_tiles.cards, hub.policy.now().date()
        monday = today - timedelta(days=today.weekday())

        def week(first: date, mine: dict[str, int]) -> dict[str, Any]:
            days = [first + timedelta(days=i) for i in range(7)]
            return {"columns": [{"top": f"{d:%a}", "icon": "⭐" if mine.get(d.isoformat()) else "·",
                                 "big": str(mine.get(d.isoformat()) or " "),
                                 "tone": "accent" if d == today else None} for d in days]}

        kids = hub.wall_kids.together(s)
        if kids:
            return {"title": "Our stars", "icon": "⭐", "sub": "This week", "sections": [
                {"title": str(k["name"]).split()[0], "card": week(monday, cards.count_stars(k))} for k in kids]}
        mine = cards.count_stars(child)
        total = sum(mine.values())
        names = ("This week", "Last week", "Two weeks ago")
        # An older week without a star is left out: nothing here says what a child did not do.
        mondays = [monday - timedelta(days=7 * i) for i in range(STAR_DAYS // 7)]
        shown = [i for i, m in enumerate(mondays)
                 if i == 0 or any(mine.get((m + timedelta(days=d)).isoformat()) for d in range(7))]
        return {"title": "My stars", "icon": "⭐", "sub": f"{total} star{'s' if total != 1 else ''} in all",
                "sections": [{"title": names[i], "card": week(mondays[i], mine)} for i in shown]}

    return {"kid_day": kid_day, "kid_stars": kid_stars}
