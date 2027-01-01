"""The Christmas season: one switch for everything Christmas in the apps (Dylan, Jan 1 2027: "hide all of the
Christmas stuff since it's no longer the holidays. Make it ready and setup where next year it's an easy setup").

Two dates decide, every year, with nobody doing anything: in season from `start` to `end` (Nov 1 to Dec 31 until the
hub page says otherwise). "Show now" and "Hide now" on /admin/holidays win until the next of those dates, so a button
pressed this year can't leave next year's season switched off.

Out of season nothing is deleted. Keys, addresses, saved tree looks, tiles on the wall tablets and favorite scenes
stay as they are; the hub only stops offering them:

- the light show and the tree count as not enabled (`away` on their adapters): no tiles, no cards, no "isn't
  answering" for boxes that are in the attic, and nothing is asked of them;
- nobody has the `holiday.*` capabilities, which takes the sections off the iPhones and iPads (`Policy.away`);
- the wall tablets' tree tile is left out of the screen they are sent (hub/wallscreens.py);
- Christmas scenes leave Ambiance (`FESTIVE`, hub/ambient_scenes.py), and the holiday film row and the decorated
  house wait for the season.

A new Christmas feature asks `hub.holidays.on()` and is then part of the same switch.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

KV = "holidays.christmas"
START, END = "11-01", "12-31"
# A scene, by its title or search, that belongs to Christmas whatever category it is in.
FESTIVE = re.compile(r"christmas|\bx-?mas\b|\bsanta\b|\bnoel\b|\bholidays?\b|nutcracker|reindeer|"
                     r"\bjingle\b|\bnativity\b", re.I)


class HolidayError(ValueError):
    pass


def check_day(raw: Any) -> str:
    """"12-31" from "12-31" or a date field's "2026-12-31"."""
    text = str(raw or "").strip()[-5:]
    try:
        d = date.fromisoformat(f"2027-{text}")  # not a leap year: Feb 29 would be missing three years in four
    except ValueError:
        raise HolidayError("Pick a day, like November 1.") from None
    return f"{d.month:02d}-{d.day:02d}"


class Holidays:
    def __init__(self, hub: Any):
        self.hub = hub
        self._row: dict[str, Any] | None = None
        self.always: bool | None = None  # tests: in or out of season whatever the clock says

    def settings(self) -> dict[str, Any]:
        if self._row is None:  # asked for on every permission check, and only this class changes it
            raw = self.hub.db.kv_get(KV)
            self._row = {"start": START, "end": END, "override": None, **(raw if isinstance(raw, dict) else {})}
        return self._row

    def today(self) -> date:
        return self.hub.policy.now().date()

    def by_date(self, day: date) -> bool:
        s, md = self.settings(), f"{day.month:02d}-{day.day:02d}"
        if s["start"] <= s["end"]:
            return bool(s["start"] <= md <= s["end"])
        return bool(md >= s["start"] or md <= s["end"])  # an end in January

    def next_change(self, day: date) -> date | None:
        """The next day the dates change the answer; None when they cover the whole year."""
        now = self.by_date(day)
        days = (day + timedelta(days=n) for n in range(1, 367))
        return next((d for d in days if self.by_date(d) != now), None)

    def _override(self, day: date) -> dict[str, Any] | None:
        o = self.settings().get("override")
        return o if isinstance(o, dict) and day.isoformat() < str(o.get("until") or "") else None

    def on(self, day: date | None = None) -> bool:
        if self.always is not None:
            return self.always
        day = day or self.today()
        o = self._override(day)
        return bool(o["show"]) if o else self.by_date(day)

    def away(self) -> bool:
        return not self.on()

    def status(self) -> dict[str, Any]:
        """For the hub page: on or not, why, and the day it changes by itself."""
        day = self.today()
        s, o = self.settings(), self._override(day)
        on, turns = self.on(day), self.next_change(day)
        if o and turns and self.by_date(turns) == on:  # pressed early: that date changes nothing, the one after does
            turns = self.next_change(turns)
        return {"on": on, "by": "button" if o else "dates", "changes": turns.isoformat() if turns else None,
                "start": s["start"], "end": s["end"]}

    # ------------------------------------------------------------ changes

    def _save(self, **change: Any) -> None:
        before = self.on()
        row = {**self.settings(), **change}
        self.hub.db.kv_set(KV, row)
        self._row = row
        if self.on() != before:
            self._tell()

    def show(self, on: bool | None) -> None:
        """Show or hide now, until the next of the two dates. None goes back to the dates."""
        day = self.today()
        until = self.next_change(day)
        if on is None or on == self.by_date(day):
            self._save(override=None)
        else:
            self._save(override={"show": on, "until": (until or day + timedelta(days=366)).isoformat()})

    def dates(self, start: Any, end: Any) -> None:
        a, b = check_day(start), check_day(end)
        if a == b:
            raise HolidayError("The first and the last day can't be the same.")
        self._save(start=a, end=b, override=None)

    def _tell(self) -> None:
        """Open apps read again: what a person may use (`me`), Home, and the wall tablets' screens."""
        for event in ({"type": "me", "data": {}}, {"type": "snapshot", "data": {"reason": "holidays"}},
                      {"type": "wall_screen", "data": {"id": None}}, {"type": "ambient", "data": {}}):
            self.hub.bus.publish(event)
