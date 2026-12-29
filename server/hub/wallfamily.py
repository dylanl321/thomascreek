"""The family's pages on the wall tablets (Dec 2026): the calendar by day and week, one event, each child's chores,
dinner with its recipe, the shopping list, timers and notes.

Every page is plain sections any wall app from 0.7.0 draws (`docs/wall.md`, "What a subpage is"). Three of them also
carry `family`: the same thing in a shape made for its own drawing (a timeline, large cooking steps, a note board). An
app that doesn't know it shows the sections.

Anyone in the house can read a wall, so a page holds only what the family board and the other tiles already show: an
entry's notes stay on the board's admin page, and a trip kept from the children never shows.
"""

from __future__ import annotations

import asyncio
import re
import zlib
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from . import walltimers
from .policy import Subject
from .smart import clock, hm
from .wallcards import Unread, WallCards, _date, _day, _deg, icon

AHEAD_DAYS = 28         # as far as the calendar goes
NEAR_DAYS = 8           # the wall's calendar tile reads this much, so the first week is there already
SHORT_MIN = 30          # an event without an end is drawn this long
DAY_FROM, DAY_TO = 7, 21
TIMERS_PER_STEP = 3
COOK_HOLD_S = 1800
PALETTE = ("#6FA8FF", "#FF9E6D", "#7FD6A4", "#E58BC4", "#F2C94C", "#A08BF0", "#5FD0D6", "#F08A8A")
EVERYONE = "#9DB0A8"
KINDS = ("family", "person", "calendar", "event", "meals", "recipe", "shopping", "timers", "notes")
TABS = (("today", "Today"), ("calendar", "Calendar"), ("chores", "Chores"), ("food", "Food"), ("notes", "Notes"))
SLUG = re.compile(r"^[a-z0-9][a-z0-9\-_]{0,200}$")

_AMOUNT = r"(\d+(?:\.\d+)?|½|¼|¾|\d+\s*[½¼¾])"
_LONG = re.compile(r"(\d+)\s*(?:hours?|hrs?|h)\s*(?:and\s*)?(\d+)\s*(?:minutes?|mins?|m)\b", re.I)
_TIME = re.compile(_AMOUNT + r"\s*(?:(?:-|–|to|or)\s*" + _AMOUNT + r"\s*)?[- ]?"
                   r"(seconds?|secs?|minutes?|mins?|hours?|hrs?)\b", re.I)
_UNIT_S = {"h": 3600, "m": 60, "s": 1}
_PART = {"½": 0.5, "¼": 0.25, "¾": 0.75}


class FamilyError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _amount(text: str) -> float:
    part = _PART.get(text[-1])
    return float(text) if part is None else part + float(text[:-1].strip() or 0)


def step_timers(text: str) -> list[int]:
    """The times in a cooking step, in seconds, in order: "Simmer 20 to 25 minutes, then rest for 5 minutes" is 20 and 5
    minutes. The shorter end of a range, since looking too early costs nothing."""
    found: list[tuple[int, int]] = []
    for m in _LONG.finditer(text):
        found.append((m.start(), int(m.group(1)) * 3600 + int(m.group(2)) * 60))
    rest = _LONG.sub(lambda m: " " * len(m.group(0)), text)
    for m in _TIME.finditer(rest):
        found.append((m.start(), round(_amount(m.group(1)) * _UNIT_S[m.group(3)[0].lower()])))
    out: list[int] = []
    for _, s in sorted(found):
        if walltimers.MIN_S <= s <= walltimers.MAX_S and s not in out:
            out.append(s)
    return out[:TIMERS_PER_STEP]


def lanes(events: list[dict[str, Any]]) -> None:
    """Sets `lane` and `lanes` on a day's timed events, so those that overlap stand side by side."""
    group: list[dict[str, Any]] = []
    ends: list[int] = []

    def close() -> None:
        for e in group:
            e["lanes"] = len(ends)

    for e in sorted(events, key=lambda e: (e["from_min"], -e["to_min"])):
        if group and e["from_min"] >= max(ends):
            close()
            group, ends = [], []
        lane = next((i for i, end in enumerate(ends) if end <= e["from_min"]), len(ends))
        if lane == len(ends):
            ends.append(e["to_min"])
        else:
            ends[lane] = e["to_min"]
        e["lane"] = lane
        group.append(e)
    close()


def columns(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One day with a column per person who has something on, and one in front for what is everybody's."""
    names: dict[str | None, dict[str, Any]] = {}
    for e in events:
        for w in e["who"] or [{"name": None, "color": EVERYONE}]:
            col = names.setdefault(w["name"], {"name": w["name"] or "Everyone", "color": w["color"], "events": []})
            col["events"].append({**e, "color": w["color"]})
    out = sorted(names.items(), key=lambda kv: kv[0] is not None)
    for _, col in out:
        lanes(col["events"])
    return [col for _, col in out]


def _full(d: date) -> str:
    return f"{d.strftime('%A, %B')} {d.day}"


class FamilyPages:
    def __init__(self, hub: Any):
        self.hub = hub

    @property
    def cards(self) -> WallCards:
        return self.hub.wall_tiles.cards  # type: ignore[no-any-return]

    def may(self, s: Subject) -> bool:
        """The household's grown-ups and the shared tablets. A child's own tablet has its own day (wallkids.py)."""
        return not s.tv and s.role in ("admin", "adult", "tablet")

    async def page(self, s: Subject, kind: str, id: str = "", tab: str | None = None,
                   span: str | None = None) -> dict[str, Any]:
        if kind == "notes" and self.hub.wall_notes.may(s):
            return self.notes(s)
        if not self.may(s):
            raise FamilyError(403, "forbidden", "That page is for the shared tablets")
        if kind not in KINDS:
            raise FamilyError(404, "not_found", "The hub doesn't know that page")
        try:
            if kind == "family":
                return await self.family(s, tab or id or "today", span)
            if kind == "calendar":
                return await self.calendar(s, f"day:{id}" if id else span)
            if kind == "timers":
                return self.timers(s)
            make = {"person": self.person, "event": self.event, "recipe": self.recipe}.get(kind)
            if make:
                return await make(s, id)
            return await (self.meals(s) if kind == "meals" else self.shopping(s))
        except Unread as exc:
            raise FamilyError(503, "unavailable", str(exc)) from None

    # ------------------------------------------------------------ who, and in which colour

    def _people(self) -> list[dict[str, Any]]:
        """The family in a fixed order, each with the colour that is theirs on every page."""
        rows = [p for p in self.hub.db.people() if p["role"] in ("admin", "adult", "child")]
        rows.sort(key=lambda p: (p["role"] == "child", str(p.get("created_at") or ""), p["id"]))
        return [{"id": p["id"], "name": str(p["name"]).split()[0], "child": p["role"] == "child",
                 "color": PALETTE[i % len(PALETTE)]} for i, p in enumerate(rows)]

    def _who(self, who: Any, people: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for name in str(who or "").split(","):
            first = (name.split() or [""])[0]
            if not first or name.strip().lower() in ("everyone", "whole family", "family", "all"):
                continue
            known = next((p for p in people if p["name"].lower() == first.lower()), None)
            out.append({"name": first, "color": known["color"] if known
                        else PALETTE[zlib.crc32(first.lower().encode()) % len(PALETTE)]})
        return out

    # ------------------------------------------------------------ the calendar

    async def _events(self, until: date) -> list[dict[str, Any]]:
        """The board's entries and the trips from today, each placed on its day in home time."""
        if not self.hub.family_board.enabled:
            raise Unread("The family calendar isn't set up on the hub")
        today = self.cards._now().date()
        days = NEAR_DAYS if (until - today).days < NEAR_DAYS else AHEAD_DAYS + NEAR_DAYS - 1
        days = min(days, 31)  # the board answers for a month at most
        tz = self.hub.config.hub.timezone
        got = await self.cards._kept("calendar" if days == NEAR_DAYS else f"calendar:{days}", 300, 3600,
                                     lambda: self.hub.family_board.calendar(days, tz),
                                     "The family calendar didn't answer. It is asked again shortly.")
        people = self._people()
        out = [e for e in (self._event(x, people) for x in got.get("events") or []) if e]
        return out + self._trips(today, until)

    def _local(self, v: Any) -> datetime | None:
        """A moment in home time; the board writes its own times without a zone."""
        try:
            at = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except ValueError:
            return None
        tz = self.hub.policy.tz
        return at.replace(tzinfo=tz) if at.tzinfo is None else at.astimezone(tz)

    def _event(self, e: dict[str, Any], people: list[dict[str, Any]]) -> dict[str, Any] | None:
        start = self._local(e.get("start"))
        if start is None or not e.get("id"):
            return None
        whole = bool(e.get("all_day")) or len(str(e.get("start"))) == 10
        # Nobody was picked on the board, but the entry begins with a name of the family: it is theirs.
        first = (re.findall(r"^[^\W\d_]+", str(e.get("title") or "")) or [""])[0].lower()
        who = self._who(e.get("who") or next((p["name"] for p in people if p["name"].lower() == first), None), people)
        out: dict[str, Any] = {
            "id": str(e["id"]), "ref": f"event:{e['id']}", "title": str(e.get("title") or "Something"),
            "date": start.date().isoformat(), "all_day": whole, "who": who, "done": bool(e.get("done")),
            "color": who[0]["color"] if len(who) == 1 else EVERYONE, "place": e.get("location") or None}
        if whole:
            return {**out, "time": "All day"}
        end = self._local(e.get("end")) if e.get("end") else None
        a = start.hour * 60 + start.minute
        b = a + SHORT_MIN
        if end is not None and end > start:
            b = 24 * 60 if end.date() > start.date() else end.hour * 60 + end.minute
        words = self.cards._clock(start.isoformat())
        return {**out, "time": words, "from_min": a, "to_min": min(24 * 60, max(b, a + 15)),
                "until": self.cards._clock(end.isoformat()) if end is not None and end > start else None}

    def _trips(self, first: date, last: date) -> list[dict[str, Any]]:
        if not self.hub.trek.enabled:
            return []
        secret = set(self.hub.config.trek.hidden_from_children)
        out: list[dict[str, Any]] = []
        for t in self.hub.smart.trips:
            a, b = _date(t.get("start_date")), _date(t.get("end_date"))
            if t["id"] in secret or t["status"] not in ("now", "upcoming") or a is None:
                continue
            day, b = max(a, first), min(b or a, last)
            while day <= b:
                out.append({"id": f"trip-{t['id']}-{day}", "ref": None, "title": f"🧳 {t['title']}",
                            "date": day.isoformat(), "all_day": True, "time": "All day", "who": [], "done": False,
                            "color": EVERYONE, "place": None})
                day += timedelta(days=1)
        return out

    def _range(self, text: str | None, today: date) -> tuple[str, date]:
        view, _, day = (text or "").partition(":")
        start = _date(day) or today
        view = view if view in ("day", "week") else "week"
        last = today + timedelta(days=AHEAD_DAYS - (7 if view == "week" else 1))
        return view, min(max(start, today), last)

    async def calendar(self, s: Subject, span: str | None = None,
                       keep: Callable[[dict[str, Any]], bool] | None = None) -> dict[str, Any]:
        """`span` is `week:<first day>` or `day:<day>`. The week is the next seven days, so today always leads it.
        `keep` leaves entries out, for a card with room for a few (the whole calendar is a press away)."""
        now = self.cards._now()
        today = now.date()
        view, start = self._range(span, today)
        n = 7 if view == "week" else 1
        dates = [start + timedelta(days=i) for i in range(n)]
        # One day comes with the seven around it to turn to, counted from today like the weeks are.
        first = today + timedelta(days=(start - today).days // 7 * 7)
        around = [first + timedelta(days=i) for i in range(7)] if view == "day" else []
        events = [e for e in await self._events(dates[-1]) if keep is None or keep(e)]
        days, sections = [], []
        lo, hi = DAY_FROM * 60, DAY_TO * 60
        for d in dates:
            mine = [e for e in events if e["date"] == d.isoformat()]
            timed = sorted((e for e in mine if not e["all_day"]), key=lambda e: (e["from_min"], e["title"]))
            whole = [e for e in mine if e["all_day"]]
            lanes(timed)
            for e in timed:
                lo, hi = min(lo, e["from_min"]), max(hi, e["to_min"])
            days.append({"date": d.isoformat(), "name": _day(d, today), "short": d.strftime("%a"), "number": d.day,
                         "today": d == today, "range": f"day:{d}", "all_day": whole, "events": timed,
                         **({"columns": columns(timed)} if view == "day" else {})})
            if n == 1 or whole or timed:
                sections.append({"title": None if n == 1 else _day(d, today), "card": {
                    "rows": [self._row(e) for e in whole + timed]},
                    **({} if whole or timed else {"line": "Nothing planned"})})
        if not sections:
            sections = [{"line": "Nothing on the calendar these seven days", "card": {}}]
        last = today + timedelta(days=AHEAD_DAYS - n)
        body = {"view": view, "days": days, "from_hour": lo // 60, "to_hour": -(-hi // 60),
                "now_min": now.hour * 60 + now.minute if start <= today <= dates[-1] else None,
                "previous": f"{view}:{max(today, start - timedelta(days=n))}" if start > today else None,
                "next": f"{view}:{min(last, start + timedelta(days=n))}" if start < last else None,
                "views": [{"id": f"day:{start}", "title": "Day", "on": view == "day"},
                          {"id": f"week:{start}", "title": "Week", "on": view == "week"}]}
        if view == "day":
            body["week"] = [self._glance(d, today, start) for d in around
                            if (d - today).days < AHEAD_DAYS]
            title = "Today" if start == today else _full(start)
        else:
            end = dates[-1]
            title = f"{start.strftime('%B')} {start.day} to " + \
                    (f"{end.day}" if end.month == start.month else f"{end.strftime('%B')} {end.day}")
        return {"title": title, "icon": "📅", "refresh_s": 300, "sections": sections, "family": {"calendar": body}}

    @staticmethod
    def _glance(d: date, today: date, shown: date) -> dict[str, Any]:
        """A day to turn to."""
        return {"name": _day(d, today), "short": d.strftime("%a"), "number": d.day, "today": d == today,
                "on": d == shown, "range": f"day:{d}"}

    def _opens(self, s: Subject, ref: str) -> dict[str, str]:
        """`open` for a page another part of the hub offers, once it does."""
        return {"open": ref} if self.hub.wall_pages.may_open(s, ref) else {}

    @staticmethod
    def _row(e: dict[str, Any]) -> dict[str, Any]:
        return {"name": e["title"], "value": e["time"], "sub": ", ".join(w["name"] for w in e["who"]) or None,
                "done": e["done"], **({"open": e["ref"]} if e.get("ref") else {})}

    async def event(self, s: Subject, id: str) -> dict[str, Any]:
        now = self.cards._now()
        today = now.date()
        # The day is in the board's own id ("swim-2026-12-24@..."), so a near event needs no month read.
        m = re.search(r"(\d{4}-\d\d-\d\d)@", id)
        near = (_date(m.group(1)) if m else None) or today
        events = await self._events(near)
        e = next((x for x in events if x["id"] == id and x.get("ref")), None)
        if e is None:
            raise FamilyError(404, "not_found", "That is no longer on the calendar")
        day = date.fromisoformat(e["date"])
        when = "All day" if e["all_day"] else f"{e['time']} to {e['until']}" if e["until"] else e["time"]
        rows = [{"icon": "🕑", "name": when, "sub": self._until(e, now)}]
        if e["who"]:
            rows.append({"icon": "👤", "name": ", ".join(w["name"] for w in e["who"])})
        if e["place"]:
            rows.append({"icon": "📍", "name": str(e["place"])})
        try:
            daily = (await self.cards._forecast()).get("daily") or []
            sky = next((d for d in daily if _date(d.get("date")) == day), None)
        except Unread:
            sky = None  # the event is what was asked for
        if sky:
            rows.append({"icon": icon(sky.get("symbol")) or "🌡️", "art": sky.get("art"),
                         "name": f"{_deg(sky.get('high'))} and {_deg(sky.get('low'))}", "sub": "The weather that day",
                         **self._opens(s, "weather:days")})
        sections: list[dict[str, Any]] = [{"card": {"rows": rows}}]
        series = id.partition(f"-{e['date']}@")[0]
        again = [x for x in events if x["id"] != id and x.get("ref") and x["date"] > e["date"]
                 and x["id"].startswith(f"{series}-20")] if m else []
        if again:
            sections.append({"title": "And again", "card": {"rows": [
                {"name": _day(date.fromisoformat(x["date"]), today), "value": x["time"], "open": x["ref"]}
                for x in again[:4]]}})
        same = [x for x in events if x["date"] == e["date"] and x["id"] != id]
        same.sort(key=lambda x: (not x["all_day"], x.get("from_min") or 0))
        sections.append({"title": "Also that day", "side": True, "line": None if same else "Nothing else planned",
                         "card": {"rows": [self._row(x) for x in same[:12]]}})
        return {"title": e["title"], "sub": "Today" if day == today else _full(day), "icon": "📅", "sections": sections}

    def _until(self, e: dict[str, Any], now: datetime) -> str | None:
        """How long until it starts, on the day itself."""
        if e["all_day"] or e["date"] != now.date().isoformat():
            return None
        left = e["from_min"] - now.hour * 60 - now.minute
        if e["done"]:
            return "Done"
        if left > 0:
            return f"In {walltimers.words(left * 60)}"
        return "Now" if now.hour * 60 + now.minute < e["to_min"] else "Over"

    # ------------------------------------------------------------ chores

    def _chores(self, s: Subject) -> list[dict[str, Any]]:
        """Each child with today's jobs, ticked the way the chores tile does."""
        out = []
        for p in self._people():
            today = self.hub.smart.chores.get(p["id"])
            if not p["child"] or today is None:
                continue
            items = [{"name": str(x["title"]), "icon": x.get("icon"), "done": bool(x["done"] or x["waiting"]),
                      "value": "Asked a parent" if x["waiting"] else "Later" if x.get("locked") else None,
                      "sub": self._points(int(x.get("points") or 0)),
                      "tick": None if x.get("locked") or x["done"] or x["waiting"] else
                      {"kind": "chore", "id": str(x["id"]), "person": p["id"]}} for x in today.get("items") or []]
            items.sort(key=lambda x: x["done"])
            left = sum(1 for x in items if not x["done"])
            out.append({**p, "items": items, "left": left, "points": int(today.get("points") or 0),
                        "streak": int(today.get("streak") or 0),
                        "line": "Nothing to do today" if not items else "All done 🎉" if not left else f"{left} to go"})
        return out

    @staticmethod
    def _points(n: int) -> str | None:
        return f"{n} point{'s' if n != 1 else ''}" if n else None

    def chores(self, s: Subject) -> dict[str, Any]:
        rows = self._chores(s)
        sections = [{"title": f"{p['name']} · {p['line']}", **({"side": True} if i % 2 else {}),
                     "card": {"rows": p["items"]}} for i, p in enumerate(rows)]
        if not rows:
            sections = [{"line": "The family board hasn't answered yet", "card": {}}]
        return {"title": "Chores", "icon": "🧹", "refresh_s": 60, "sections": sections,
                "family": {"chores": [self._board(p) for p in rows]}}

    @staticmethod
    def _board(p: dict[str, Any]) -> dict[str, Any]:
        return {**{k: p[k] for k in ("id", "name", "color", "items", "line")}, "open": f"person:{p['id']}"}

    async def person(self, s: Subject, id: str) -> dict[str, Any]:
        p = next((x for x in self._people() if x["id"] == id), None)
        if p is None:
            raise FamilyError(404, "not_found", "Nobody by that name lives here")
        today = self.cards._now().date()
        sections: list[dict[str, Any]] = []
        own: dict[str, Any] = {"name": p["name"], "color": p["color"]}
        mine = next((x for x in self._chores(s) if x["id"] == id), None)
        if mine:
            own["chores"] = self._board(mine)
            total = len(mine["items"])
            head = [{"icon": "⭐", "name": self._points(mine["points"]) or "No points yet",
                     "sub": f"{mine['streak']} days in a row" if mine["streak"] > 1 else None,
                     "progress": round(1 - mine["left"] / total, 3) if total else None}]
            sections += [{"card": {"rows": head}},
                         {"title": "To do today", "line": mine["line"], "card": {"rows": mine["items"]}}]
        try:
            events = [e for e in self.cards._real(await self._events(today + timedelta(days=NEAR_DAYS - 1)))
                      if any(w["name"] == p["name"] for w in e["who"])]
            own["days"] = self._days(events, today)
            sections.append({"title": "This week", "side": bool(mine), "line": None if events else "Nothing planned",
                             "card": {"rows": self._agenda(events, today)}})
        except Unread as exc:
            own["line"] = str(exc)
            sections.append({"title": "This week", "side": bool(mine), "line": str(exc), "card": {}})
        return {"title": p["name"], "icon": "👤", "refresh_s": 60, "sections": sections, "family": {"person": own}}

    @staticmethod
    def _days(events: list[dict[str, Any]], today: date) -> list[dict[str, Any]]:
        """The days that have something on, in the calendar's own shape."""
        out: list[dict[str, Any]] = []
        for e in sorted(events, key=lambda e: (e["date"], not e["all_day"], e.get("from_min") or 0)):
            d = date.fromisoformat(e["date"])
            if not out or out[-1]["date"] != e["date"]:
                out.append({"date": e["date"], "name": _day(d, today), "short": d.strftime("%a"), "number": d.day,
                            "today": d == today, "range": f"day:{d}", "all_day": [], "events": []})
            out[-1]["all_day" if e["all_day"] else "events"].append(e)
        return out

    def _agenda(self, events: list[dict[str, Any]], today: date) -> list[dict[str, Any]]:
        rows, last = [], None
        for e in sorted(events, key=lambda e: (e["date"], not e["all_day"], e.get("from_min") or 0))[:20]:
            label = _day(date.fromisoformat(e["date"]), today)
            rows.append({**self._row(e), "group": label if label != last else None})
            last = label
        return rows

    # ------------------------------------------------------------ dinner, its recipe, the list

    async def _week(self) -> list[dict[str, Any]]:
        if not self.hub.mealie.enabled:
            raise Unread("The meal plan isn't set up on the hub")
        return await self.cards._kept("meals", 300, 6 * 3600, self.hub.mealie.week,  # type: ignore[no-any-return]
                                      "The meal plan didn't answer. It is asked again shortly.")

    async def meals(self, s: Subject) -> dict[str, Any]:
        today = self.cards._now().date()
        rows: list[dict[str, Any]] = []
        for m in sorted(await self._week(), key=lambda m: str(m.get("date"))):
            day = _date(m.get("date"))
            if day is None or day < today or not m.get("title"):
                continue
            kind = str(m.get("meal") or "")
            rows.append({"day": day, "kind": "" if kind == "dinner" else kind, "image": m.get("image_url"), "row": {
                "name": m["title"], "value": _day(day, today), "tone": "accent" if day == today else None,
                "sub": " · ".join(x for x in ("" if kind in ("", "dinner") else kind.capitalize(),
                                              m.get("total_time") or "") if x) or None,
                **({"open": f"recipe:{m['slug']}"} if m.get("slug") else {})}})
        sections: list[dict[str, Any]] = []
        first = next((r for r in rows if r["day"] == today), None)
        if first and first["image"]:
            sections.append({"title": "Tonight", "side": True, "picture": {
                "path": first["image"], "w": 1200, "h": 800, "caption": first["row"]["name"]}})
        sections.append({"line": None if rows else "Nothing planned this week",
                         "card": {"rows": [r["row"] for r in rows[:21]]}})
        dinners = {"days": [self._dinner_day(s, today + timedelta(days=i), today, rows) for i in range(7)],
                   "ideas": [{"title": i["title"], **self._opens(s, f"recipe:{i['slug']}")}
                             for i in self.cards._ideas() if SLUG.match(str(i["slug"]))]}
        return {"title": "Dinner", "icon": "🍽️", "refresh_s": 300, "sections": sections,
                "family": {"meals": dinners}}

    def _dinner_day(self, s: Subject, d: date, today: date, rows: list[dict[str, Any]]) -> dict[str, Any]:
        """One evening of the week, planned or not. Dinner leads where a day has several meals."""
        mine = sorted((r for r in rows if r["day"] == d), key=lambda r: r["kind"] != "")
        return {"name": _day(d, today), "short": d.strftime("%a"), "number": d.day, "today": d == today, "meals": [
            {"title": r["row"]["name"], "line": r["row"]["sub"], "image": r["image"],
             **({"open": r["row"]["open"]} if r["row"].get("open") else {})} for r in mine[:3]]}

    async def recipe(self, s: Subject, id: str) -> dict[str, Any]:
        if not SLUG.match(id):
            raise FamilyError(404, "not_found", "No such recipe")
        if not self.hub.mealie.enabled:
            raise Unread("Recipes aren't set up on the hub")
        r = await self.cards._kept(f"recipe:{id}", 600, 6 * 3600, lambda: self.hub.mealie.recipe(id),
                                   "The recipe didn't answer. Go back and open it again.")
        title = str(r.get("title") or "Recipe")
        steps, rows = [], []
        for text in (" ".join(str(x).split()) for x in r.get("steps") or []):
            if not text:
                continue
            times = [{"title": f"Start {walltimers.words(t)}", "action": "timer.start", "target": None,
                      "params": {"seconds": t, "title": title[:40]}} for t in step_timers(text)]
            steps.append({"text": text, "timers": times})
            rows.append({"icon": f"{len(steps)}.", "name": text, "buttons": times[:1]})
        things = [x.strip() for x in r.get("ingredients") or [] if str(x).strip()]
        sub = " · ".join(x for x in (f"For {r['servings']}" if r.get("servings") else "", r.get("total_time") or "")
                         if x) or None
        add = self.cards._button(s, "Add to the shopping list", "shopping.recipe", id, {}) if things else None
        if add:
            add["confirm"] = f"Tap again to add {len(things)} things"
        sections: list[dict[str, Any]] = [
            {"title": "Steps", "line": None if rows else "This recipe has no steps", "card": {"rows": rows}},
            {"title": "Ingredients", "side": True, "line": None if things else "This recipe lists no ingredients",
             "card": {"rows": [{"name": x} for x in things], "buttons": [add] if add else []}}]
        if r.get("image_url"):
            sections.append({"side": True, "picture": {"path": r["image_url"], "w": 1200, "h": 800}})
        return {"title": title, "sub": sub, "icon": "🍳", "hold_s": COOK_HOLD_S, "sections": sections, "family": {
            "recipe": {"image": r.get("image_url"), "ingredients": things, "steps": steps, "add": add}}}

    async def shopping(self, s: Subject) -> dict[str, Any]:
        if not self.hub.mealie.enabled:
            raise Unread("The shopping list isn't set up on the hub")
        lists = await self.cards._kept("shopping", 30, 3600, self.hub.mealie.shopping,
                                       "The shopping list didn't answer. It is asked again shortly.")
        can = self.hub.policy.has(s, "shopping.add")
        sections: list[dict[str, Any]] = []
        for x in lists:
            rows = [{"name": i["text"], "done": bool(i["done"]), "tick": {
                "kind": "shopping", "id": str(i["id"]), "person": ""} if can else None}
                for i in x["items"] if i["text"]]
            left = [r for r in rows if not r["done"]]
            # What was just ticked stays at the end, so a wrong tap can be taken back.
            sections.append({"title": x.get("name") or "Shopping", "line": f"{len(left)} to get" if left else
                             "Nothing to buy", "card": {"rows": left + [r for r in rows if r["done"]][:15]}})
        if len(sections) > 1:
            for i, sec in enumerate(sections):
                sec.update({"side": True} if i % 2 else {})
        return {"title": "Shopping list", "icon": "🛒", "refresh_s": 30,
                "sections": sections or [{"line": "There is no shopping list yet", "card": {}}],
                "family": {"shopping": {"lists": [{"id": x["id"], "name": x.get("name")} for x in lists if can],
                                        "shown": [{"name": x["title"], "line": x["line"], "items": x["card"]["rows"]}
                                                  for x in sections]}}}

    async def add_recipe(self, s: Subject, slug: str) -> str:
        """A recipe's ingredients onto the first shopping list (action `shopping.recipe`)."""
        from . import kept

        r = await self.hub.mealie.recipe(slug)
        first = await self.hub.mealie.first_list()
        if not first:
            raise FamilyError(409, "no_list", "Make a shopping list in Mealie first")
        await self.hub.mealie.add_recipe_to_list(first, r["id"])
        kept.forget(self.hub, "wall:shopping")
        self.hub.bus.publish({"type": "wall_data", "data": {}})
        return f"Added {len(r['ingredients'])} things to the list"

    # ------------------------------------------------------------ timers and notes

    def timers(self, s: Subject) -> dict[str, Any]:
        got = self.hub.wall_timers.card(s)
        return {"title": "Timers", "icon": "⏲️", "refresh_s": 15, "hold_s": 600, "sections": [
            {"line": got.get("line"), "card": got["card"]}],
            "family": {"timers": {"running": self.hub.wall_timers.view(s), "quick_min": list(walltimers.QUICK_MIN)}}}

    def notes(self, s: Subject) -> dict[str, Any]:
        from .wallnotes import COLORS, UNTIL

        board = self.hub.wall_notes
        got = board.card(s)
        return {"title": "Notes", "icon": "📝", "refresh_s": 60, "sections": [
            {"line": None if got["card"]["rows"] else "No notes yet", "card": got["card"]}],
            "family": {"notes": {"items": board.view(s), "writers": board.writers(s),
                                 "colors": [{"id": k, "color": v} for k, v in COLORS.items()],
                                 "until": [{"id": k, "title": v} for k, v in UNTIL.items()]}}}

    # ------------------------------------------------------------ all of it on one page

    async def family(self, s: Subject, tab: str, span: str | None = None) -> dict[str, Any]:
        tab = tab if tab in dict(TABS) else "today"
        if tab == "calendar":
            page = await self.calendar(s, span)
        elif tab == "chores":
            page = self.chores(s)
        elif tab == "food":
            page = await self._food(s)
        elif tab == "notes":
            page = self.notes(s)
        else:
            page = await self._today(s)
        return {**page, "tabs": [{"id": k, "title": v} for k, v in TABS], "tab": tab}

    async def _part(self, make: Any) -> dict[str, Any]:
        """One part of a page that holds several: a service that is away leaves its own line, not an empty page."""
        try:
            return await make  # type: ignore[no-any-return]
        except Unread as exc:
            return {"sections": [{"line": str(exc), "card": {}}]}

    async def _food(self, s: Subject) -> dict[str, Any]:
        meals, shop = await asyncio.gather(self._part(self.meals(s)), self._part(self.shopping(s)))
        sections = [x for x in meals["sections"] if "card" in x][:1]
        sections[0].setdefault("title", "Dinner this week")
        for x in shop["sections"]:
            sections.append({"title": "Shopping list", **x, "side": True})
        own = {**meals.get("family", {}), **shop.get("family", {})}
        return {"title": "Food", "icon": "🍽️", "refresh_s": 60, "sections": sections,
                **({"family": own} if own else {})}

    async def _today(self, s: Subject) -> dict[str, Any]:
        now = self.cards._now()
        today = now.date()
        minute = now.hour * 60 + now.minute
        own: dict[str, Any] = {"events": [], "dinner": None}

        async def events() -> dict[str, Any]:
            day = [e for e in await self._events(today) if e["date"] == today.isoformat()]
            rows = [e for e in day if e["all_day"] or e["to_min"] > minute]
            rows.sort(key=lambda e: (e["all_day"], e.get("from_min") or 0))
            own["events"] = rows
            return {"sections": [{"title": "Still to come today", "line": None if rows else "Nothing more today",
                                  "card": {"rows": [{**x, "group": None} for x in self._agenda(rows, today)]}}]}

        async def dinner() -> dict[str, Any]:
            rows = [m for m in await self._week() if m.get("title") and _date(m.get("date")) == today
                    and m.get("meal") in (None, "", "dinner")]
            if rows:
                own["dinner"] = {"title": rows[0]["title"], "line": rows[0].get("total_time") or None,
                                 "image": rows[0].get("image_url"), **self._start(rows[0], minute),
                                 **({"open": f"recipe:{rows[0]['slug']}"} if rows[0].get("slug") else {})}
            return {"sections": [{"title": "Dinner", "line": None if rows else "Nothing planned tonight", "card": {
                "rows": [{"icon": "🍽️", "name": m["title"], "sub": m.get("total_time") or None,
                          **({"open": f"recipe:{m['slug']}"} if m.get("slug") else {})} for m in rows]}}]}

        plan, food = await asyncio.gather(self._part(events()), self._part(dinner()))
        own["line"] = plan["sections"][0].get("line")
        own["dinner_line"] = food["sections"][0].get("line")
        sections = [*plan["sections"], *food["sections"]]
        timers = self.hub.wall_timers.card(s, quick=False)["card"]
        if timers.get("rows"):
            sections.insert(0, {"title": "Timers", "card": timers})
        kids = [{"icon": "🧹", "name": p["name"], "value": p["line"], "open": f"person:{p['id']}",
                 "progress": round(1 - p["left"] / len(p["items"]), 3) if p["items"] else None}
                for p in self._chores(s)]
        if kids:
            sections.append({"title": "Chores", "side": True, "card": {"rows": kids}})
        notes = self.hub.wall_notes.card(s)["card"]["rows"]
        own["notes"] = self.hub.wall_notes.view(s)[:2]
        sections.append({"title": "Notes", "side": True, "line": None if notes else "No notes yet", "card": {
            "rows": [{**r, "open": "notes:"} for r in notes[:4]]
            or [{"icon": "✏️", "name": "Leave a note", "open": "notes:"}]}})
        return {"title": _full(today), "icon": "🏡", "refresh_s": 60, "sections": sections, "family": {"today": own}}

    def _start(self, meal: dict[str, Any], minute: int) -> dict[str, Any]:
        """When to begin so dinner is on the table in time, while that is still ahead."""
        text = str(meal.get("total_time") or "").lower()
        took = sum(int(n) * (60 if unit.startswith("h") else 1) for n, unit in re.findall(r"(\d+)\s*(h|m)", text))
        at = hm(self.hub.config.smart.dinner_time, 1095) - took
        return {"start": f"Start at {clock(at)}"} if 0 < took <= 360 and at > minute else {}
