"""The day on the kitchen's wall: what the standby page says by the hour, and the parts of the overview behind it.

Dylan, Dec 29 2026: "When we press it I want to see an overview page with all of the calendar, meals, plans, so it's
all on one page with the doll house on the side. Then each is clickable to go to the details. On the standby page I want
it to be dynamic based on time of day. Like morning show the days overview and what kids are doing. Then in evening it
shows plans and dinner. Make it clear and fun".

- `day_board`, on the screensaver: a greeting, one line, and up to four cards. By day a card for each child,
  what the others have on and dinner; in the evening dinner, tonight, bedtimes and tomorrow.
- `plans`, `dinners` and `week`, on the overview: today, dinner and the next seven days. They carry `family` in the
  shapes of the family's pages (hub/wallfamily.py), so the app reads and draws one kind of event and one kind of meal.

Every one also has a plain card, for an app that doesn't draw these yet. Rules, not a model, and a service that is away
costs its own card, never the others.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from . import kidbedtime, wallidle, wallkids
from .forecast import wear
from .policy import Subject
from .smart import clock, hm

log = logging.getLogger("hub.wallday")

Row = dict[str, Any]
CARDS_MOST = 4
ROWS_MOST = 3
DINNER_OVER_MIN = 60        # this long after dinner it is tomorrow's turn
HELLO = {"morning": "Good morning", "day": "Good afternoon", "evening": "Good evening"}
DINNER, TODAY, BED, TOMORROW = "#F2994A", "#6FA8FF", "#A08BF0", "#5FD0D6"


def _minute(now: datetime) -> int:
    return now.hour * 60 + now.minute


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


class DayCards:
    if TYPE_CHECKING:
        hub: Any

        def _now(self) -> datetime: ...
        def _clock(self, ts: Any) -> str: ...
        def _ideas(self) -> list[Row]: ...
        async def _forecast(self) -> Row: ...

    # ------------------------------------------------------------ the overview

    async def plans(self, s: Subject, tile: Row) -> Row:
        """What is still to come today, and tomorrow's once today is done."""
        family = self.hub.wall_family
        if not family.may(s):
            return {"hide": True}
        now = self._now()
        today = now.date()
        events = self._real(await family._events(today + timedelta(days=1)))
        day, rows = today, _left(events, today, _minute(now))
        if not rows and now.hour >= 16:
            later = _left(events, today + timedelta(days=1), 0)
            if later:
                day, rows = today + timedelta(days=1), later
        line = None if rows else "Nothing more today" if _on(events, today) else "Nothing planned today"
        kids = [family._board(p) for p in family._chores(s) if p["items"]]
        return {"title": "Today" if day == today else "Tomorrow", "line": line, "open": "family:",
                "card": {"rows": [family._row(e) for e in rows[:ROWS_MOST + 2]]},
                "family": {"today": {"events": rows, "line": line, "dinner": None}, "chores": kids}}

    async def dinners(self, s: Subject, tile: Row) -> Row:
        """Tonight's dinner with its photo and when to start, and the evenings after it."""
        family = self.hub.wall_family
        if not family.may(s):
            return {"hide": True}
        now = self._now()
        page = await family.meals(s)
        week = page["family"]["meals"]
        tonight = await self._supper(s, now)
        coming = [{"name": m["title"], "value": d["name"], **({"open": m["open"]} if m.get("open") else {})}
                  for d in week["days"][1:] for m in d["meals"][:1]]
        rows = [*([{"icon": "🍽️", "name": tonight["title"], "value": "Tonight"}] if tonight else []), *coming]
        line = None if tonight else "Nothing planned tonight"
        return {"title": "Dinner", "line": line, "open": "meals:", "card": {"rows": rows[:ROWS_MOST + 1]},
                "family": {"meals": week, "today": {"events": [], "dinner": tonight, "dinner_line": line}}}

    async def week(self, s: Subject, tile: Row) -> Row:
        """The next seven days side by side, today first: what is special about each, and today only what is to come.
        Getting up, the bus and bedtime are the same every day, and filled the few lines a day has."""
        family = self.hub.wall_family
        if not family.may(s):
            return {"hide": True}
        now, names = self._now(), self._names()
        today, minute = now.date().isoformat(), _minute(now)

        def keep(e: Row) -> bool:
            if wallkids.is_for_school(e, names) or wallkids.is_bedtime(e, names):
                return False
            return e["date"] != today or not e["done"] and (e["all_day"] or e["to_min"] > minute)

        page = await family.calendar(s, keep=keep)
        rows = [{**r, "group": x.get("title") if i == 0 else None} for x in page["sections"]
                for i, r in enumerate(x["card"].get("rows") or [])]
        return {"title": "This week", "line": None if rows else "Nothing on the calendar these seven days",
                "open": "calendar:", "card": {"rows": rows[:12]}, "family": page["family"]}

    def _names(self) -> list[str]:
        return [p["name"] for p in self.hub.wall_family._people()]

    def _real(self, events: list[Row]) -> list[Row]:
        """The calendar without what isn't so: the bus and getting up for it on a day without school, and a bedtime of
        its own where the house has set one (hub/kidbedtime.py), so that two times never stand beside each other."""
        names = self._names()
        school = {d: self.hub.housemode.school_day(date.fromisoformat(d))[0] for d in {e["date"] for e in events}}
        beds = {r["name"] for r in kidbedtime.kids(self.hub) if r.get("name")}

        def said(e: Row) -> bool:
            return wallkids.is_bedtime(e, names) and bool(beds) and all(w["name"] in beds for w in e["who"])
        return [e for e in events if (school[e["date"]] or not wallkids.is_for_school(e, names)) and not said(e)]

    def _few(self, events: list[Row]) -> list[Row]:
        """For a card with a few lines: where not all of it fits, getting up and the bus make room."""
        if len(events) < ROWS_MOST:
            return events
        names = self._names()
        return [e for e in events if not wallkids.is_for_school(e, names)] or events

    async def _supper(self, s: Subject, now: datetime) -> Row | None:
        """Tonight's dinner as the family's pages say it (`WallMeal` in the app), or None."""
        from .wallcards import _date

        family = self.hub.wall_family
        m = next((m for m in await family._week() if m.get("title") and _date(m.get("date")) == now.date()
                  and m.get("meal") in (None, "", "dinner")), None)
        if m is None:
            return None
        return {"title": m["title"], "line": m.get("total_time") or None, "image": m.get("image_url"),
                **family._start(m, _minute(now)), **({"open": f"recipe:{m['slug']}"} if m.get("slug") else {})}

    # ------------------------------------------------------------ the standby page

    async def day_board(self, s: Subject, tile: Row) -> Row:
        from .wallcards import Unread

        family = self.hub.wall_family
        if not family.may(s):
            return {"title": "", "hide": True}
        now = wallidle.clock(self.hub)
        part = wallidle.part_of_day(now)
        today, minute = now.date(), _minute(now)
        try:
            events: list[Row] | None = self._real(await family._events(today + timedelta(days=1)))
        except Unread:
            events = None                   # said nowhere: the board shows what it does know
        dinner_at = hm(self.hub.config.smart.dinner_time, 1095)
        supper = None
        try:
            supper = await self._supper(s, now)
        except Unread as exc:
            log.info("day board without dinner: %s", type(exc).__name__)
        school, why = self.hub.housemode.school_day(today)
        cards: list[Row] = []
        dinner = self._dinner_card(s, supper, dinner_at, part)
        if part == "evening":
            over = minute > dinner_at + DINNER_OVER_MIN
            if not over:
                cards.append(dinner)
            if tonight := _left(events or [], today, minute):
                cards.append({"kind": "plans", "icon": "📌", "color": TODAY, "title": "Tonight",
                              "rows": _rows(tonight)})
            if beds := self._beds(now):
                cards.append(beds)
            cards.append(self._tomorrow(events, today + timedelta(days=1)))
            line = f"Dinner at {clock(dinner_at)}" if not over and supper else None
        else:
            left = _left(events or [], today, minute)
            children = [p for p in family._people() if p["child"]]
            names = {p["name"] for p in children}
            for p in children[:2]:
                cards.append(self._child_card(p, left, school, part, s, known=events is not None))
            if others := [e for e in left if not e["who"] or any(w["name"] not in names for w in e["who"])]:
                cards.append({"kind": "plans", "icon": "📌", "color": TODAY,
                              "title": "Also today" if children else "Today", "rows": _rows(self._few(others))})
            cards.append(dinner)
            line = await self._morning_line(school, why, minute) if part == "morning" else _next(left, minute)
        cards = cards[:CARDS_MOST]
        rows = [{"icon": c.get("icon"), "name": c["title"], "value": c.get("line") or
                 next((r["name"] for r in c["rows"]), None)} for c in cards]
        return {"title": "", "card": {"rows": rows},
                "board": {"part": part, "title": HELLO[part], "line": line, "cards": cards}}

    async def _morning_line(self, school: bool, why: str, minute: int) -> str | None:
        """When to be out of the door and in what, or why there is no school."""
        from .wallcards import Unread

        if not school:
            return why
        out = hm(self.hub.config.house_mode.out_the_door, 495)
        if minute >= out:
            return "School day"
        try:
            fc = await self._forecast()
        except Unread:
            fc = {}
        on = _join([w["words"].lower() for w in wear(fc)[:2]]) if fc.get("daily") else ""
        return f"Out the door at {clock(out)}" + (f", with {on}" if on else "")

    def _child_card(self, p: Row, left: list[Row], school: bool, part: str,
                    s: Subject, known: bool) -> Row:
        """What one child does today: school or not, what is on for them, and the jobs still open."""
        rows = _rows(self._few([e for e in left if any(w["name"] == p["name"] for w in e["who"])]), whose=False)
        jobs = next((x for x in self.hub.wall_family._chores(s) if x["id"] == p["id"]), None)
        if jobs and jobs["items"] and len(rows) < ROWS_MOST:
            n = jobs["left"]
            rows.append({"time": None, "name": f"{n} job{'s' if n != 1 else ''} to do" if n else "All jobs done 🎉"})
        if part == "morning":
            line = "🎒 School" if school else "🎈 No school"
        else:
            line = None
        if not rows and known:
            rows = [{"time": None, "name": "Nothing after school" if school else "A free day"}]
        return {"kind": "person", "color": p["color"], "title": p["name"], "line": line, "rows": rows}

    def _dinner_card(self, s: Subject, supper: Row | None, at: int, part: str) -> Row:
        base = {"kind": "dinner", "icon": "🍽️", "color": DINNER}
        if supper is None:
            ideas = [{"time": None, "name": str(i["title"])} for i in self._ideas()[:2]]
            return {**base, "title": "Dinner", "line": "Some ideas" if ideas else "Nothing planned yet", "rows": ideas}
        rows = [{"time": None, "name": supper["start"]}] if supper.get("start") else []
        return {**base, "title": "Dinner" if part == "evening" else "For dinner", "line": supper["title"], "rows": rows,
                **({"image": supper["image"]} if supper.get("image") else {})}

    def _beds(self, now: datetime) -> Row | None:
        """Who goes to bed when, the first one first. A child who is in bed already isn't in it."""
        colors = {p["id"]: p["color"] for p in self.hub.wall_family._people()}
        kids = [r for r in kidbedtime.kids(self.hub, now) if r["phase"] != "bedtime" and r.get("name")]
        rows = []
        for r in sorted(kids, key=lambda r: kidbedtime.hm(r["bedtime"], 1230)):
            name = str(r["name"]).split()[0]
            rows.append({"time": self._clock(r["extended_until"]) if r.get("extended_until") else r["label"],
                         "name": name, "who": [{"name": name, "color": colors.get(r["person_id"])}]})
        if not rows:
            return None
        return {"kind": "bed", "icon": "🌙", "color": BED, "title": "Bedtime", "rows": rows[:ROWS_MOST]}

    def _tomorrow(self, events: list[Row] | None, day: date) -> Row:
        school, _ = self.hub.housemode.school_day(day)
        names = self._names()
        # "School" says getting up and the bus already; what is special about the day comes first.
        ahead = [e for e in _left(events or [], day, 0) if not wallkids.is_for_school(e, names)]
        rows = _rows(ahead)[:2]
        return {"kind": "tomorrow", "icon": "🎒" if school else "🎈", "color": TOMORROW, "title": "Tomorrow",
                "line": "School" if school else "No school", "rows": rows}


def _on(events: list[Row], day: date) -> list[Row]:
    return [e for e in events if e["date"] == day.isoformat()]


def _left(events: list[Row], day: date, minute: int) -> list[Row]:
    """That day's entries that aren't over: those with a time in order, then the ones for the whole day."""
    rows = [e for e in _on(events, day) if not e["done"] and (e["all_day"] or e["to_min"] > minute)]
    return sorted(rows, key=lambda e: (e["all_day"], e.get("from_min") or 0, e["title"]))


def _rows(events: list[Row], whose: bool = True) -> list[Row]:
    return [{"time": None if e["all_day"] else e["time"], "name": e["title"],
             **({"who": e["who"][:2]} if whose and e["who"] else {})} for e in events[:ROWS_MOST]]


def _next(left: list[Row], minute: int) -> str | None:
    e = next((e for e in left if not e["all_day"]), None)
    if e is None:
        return "Nothing more planned today"
    return f"{'Now' if e['from_min'] <= minute else 'Next'}: {e['title']}" + \
        ("" if e["from_min"] <= minute else f" at {e['time']}")
