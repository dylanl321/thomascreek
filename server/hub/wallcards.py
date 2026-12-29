"""Card tiles for the wall tablets (Dec 2026): forecast, calendar, meals, shopping, laundry, thermostats, countdowns,
games and more, each worded and ordered here and drawn by one plain card on the tablet.

A maker answers `{title, line?, hide?, card}`. The tablet knows how to draw a card, not what it is about, so a new kind
of tile is a function here and a line in CARDS: no app build (docs/wall.md, "Cards"). A card has any of:

    icon, big, sub, tone         one thing worth reading from across the room
    columns [{top, icon, big, sub, tone}]          side by side (hours, days)
    rows [{icon, name, value, sub, tone, at, progress, done, tick, buttons}]
    buttons [{title, action, target, params}]      a hub action, sent to POST /v1/actions as it stands
    images [path], every_s       pictures, one at a time
    loop {ms, hold_ms, views [{name, frames [path]}]}      pictures played as a film; a tap shows the next view

`tone` is ok, warn, alert or accent. `at` (ISO) counts down on the tablet. `hide: true` means there is nothing worth
showing, so the tile takes no room (the alerts on a screensaver). `tick` goes back to POST /v1/wall/tick.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from datetime import date, datetime, timedelta
from statistics import median
from typing import Any, Awaitable, Callable

from . import kept, kidbedtime, wallkids
from .forecast import with_rain_seen
from .home import iso
from .playstation import BUTTONS
from .policy import Subject
from .smart import alert_when, clock
from .wallcoming import coming_up
from .wallday import DayCards
from .wallglance import glance
from .wallkitchen import KitchenCards
from .wallplay import PlayCards
from .wallweather import WeatherCards

log = logging.getLogger("hub.wallcards")

WAIT_S = 4.0            # a slow service gets this long; the card then says so and the kept answer shows next time
MAX_ROWS = 12
LOW_BATTERY = 20        # percent
BATTERY_WORD = re.compile(r"\s*battery(\s+(level|percentage))?\s*$", re.I)
ALERT_LEVELS = ("warning", "watch")

# id: (name on the Wall tablets page, what it shows, default width, default height on the 12 x 8 grid)
CARDS: dict[str, tuple[str, str, int, int]] = {
    "hourly": ("Next hours", "The weather for the next hours", 6, 2),
    "forecast": ("Next days", "Highs, lows and rain for the week", 6, 2),
    "radar": ("Radar", "Rain and snow around the house, moving; a tap zooms out", 7, 6),
    "rain": ("Rain soon", "The next two hours, a quarter of an hour at a time", 4, 2),
    "outside": ("Outside now", "Temperature, wind and humidity", 5, 2),
    "wear": ("What to wear", "Coat, boots or T-shirt, from today's weather", 5, 2),
    "warnings": ("Weather warnings", "Official warnings and watches for the house", 7, 1),
    "outlook": ("Weeks ahead", "Warmer, colder, wetter or drier than usual, up to three months", 4, 4),
    "moon": ("Moon", "Tonight's moon and the next full one", 3, 2),
    "sun": ("Sun and air", "Sunrise, sunset, UV and air quality", 3, 2),
    "music": ("Music", "What the speakers play; a tap opens every room and the library", 4, 3),
    "calendar": ("This week", "What's on the family calendar", 4, 4),
    "coming_up": ("When it matters", "One line for a timer, a warning, dinner or what is next; else nothing", 6, 1),
    "plans": ("Today's plans", "What is still on today and whose it is; tomorrow once today is done", 4, 3),
    "dinners": ("Dinner, with its photo", "Tonight's dinner, when to start, and the evenings after it", 3, 3),
    "week": ("The week in a row", "The next seven days beside each other; a tap opens a day", 7, 3),
    "day_board": ("The day at a glance", "Mornings: what the kids do. Evenings: dinner, tonight and tomorrow", 12, 3),
    "tonight": ("Dinner tonight", "What it is, how long it takes and when to start", 5, 2),
    "recipe": ("Tonight's recipe", "The steps or the ingredients, to cook from", 5, 6),
    "meals": ("Meals this week", "The meal plan", 4, 3),
    "shopping": ("Shopping list", "Tick things off as you go", 3, 4),
    "appliances": ("Laundry and dishes", "Which machine is running or done", 4, 3),
    "ovens": ("Ovens", "Oven temperatures and timers", 4, 2),
    "printer": ("3D printer", "The print and how long is left", 3, 2),
    "thermostats": ("Thermostats", "Every room's temperature, with a degree up or down", 4, 3),
    "house_3d": ("The house in 3D", "Every floor with its lights as they are; a tap opens the house", 4, 2),
    "lights_on": ("Lights on", "Which lights are on, and a way to turn them off", 3, 3),
    "goodnight": ("Goodnight", "One button, tapped twice: lights off and doors locked", 3, 1),
    "open_things": ("Left open or on", "Doors, garage, ovens and lights still on", 4, 2),
    "heads_up": ("Heads up", "Weather warnings and anything left open; gone when all is well", 6, 1),
    "glance": ("At a glance", "The one thing worth knowing right now, in a line", 12, 1),
    "bins": ("Bins", "When trash and recycling go out", 3, 1),
    "trips": ("Next trip", "Days until the next trip", 3, 2),
    "media_lights": ("Lights for watching", "Scenes for the film, show or game that is on; else hidden", 4, 4),
    "days_until": ("Days until", "Your own countdown, or the next holiday", 3, 2),
    "games": ("Games", "The family's teams, on now and next", 4, 3),
    "bedtimes": ("Bedtimes", "When each child goes to bed", 3, 2),
    "house_mode": ("House mode", "What mode the house is in and why", 3, 1),
    "activity": ("Today at home", "Doorbell, packages, doors and weather today", 4, 3),
    "systems": ("Internet and systems", "Anything the house runs on that isn't answering", 3, 2),
    "console": ("Game console", "What is on it and since when, with the volume", 5, 3),
    "my_day": ("My day", "A child's own day: events, dinner, bedtime and school tomorrow", 4, 5),
    "my_lights": ("My lights", "The room's lights: on, a night light, or off", 4, 3),
    "sleep": ("Time to get up?", "A moon until the child's wake-up time, then a sun", 4, 3),
    "call_grownup": ("Call a grown-up", "A child's tablet asks the grown-ups' phones for help", 4, 2),
    "my_colors": ("Light colors", "The room's lights in a color, where they can", 6, 3),
    "my_week": ("My week", "School or not, and what is on for this child", 5, 8),
    "kid_stars": ("My stars", "A star for each step or chore ticked off", 7, 3),
    "kid_timer": ("Timer", "Teeth, tidying up, reading or playing", 7, 3),
    "kid_quiz": ("Number quiz", "Counting or sums that follow how the child is doing", 7, 5),
    "kid_joke": ("Joke", "The question first, then the answer", 5, 4),
    "kid_fact": ("Did you know?", "Something true and surprising", 5, 4),
    "kid_move": ("Can you…", "Something to do with arms and legs", 7, 3),
    "note": ("Note", "Your own words", 3, 2),
    "notes": ("Family notes", "What the family left each other on the wall", 4, 3),
    "timers": ("Kitchen timers", "Timers running now, and one tap to start another", 4, 3),
    "room_temps": ("Room by room", "Temperature and humidity where there is a sensor", 4, 3),
    "fridge": ("Fridge and freezer", "How cold they are, and a door left open", 3, 2),
    "batteries": ("Low batteries", "Locks and sensors that need a new battery soon", 4, 2),
    "question": ("Question of the day", "Something to talk about at the table", 6, 2),
    "photo": ("Photo frame", "Your photos, one after another", 4, 3),
}

ICONS = (
    (("bolt", "thunder"), "⛈️"), (("snow", "sleet", "hail"), "❄️"), (("drizzle", "rain"), "🌧️"), (("fog", "smoke"), "🌫️"),
    (("cloud.sun",), "⛅"), (("cloud.moon",), "☁️"), (("cloud",), "☁️"), (("moon",), "🌙"), (("sun",), "☀️"),
    (("wind",), "💨"),
)
APPLIANCE_ICONS = {"oven": "🍳", "fridge": "🧊", "dishwasher": "🍽️", "microwave": "🍲", "washer": "🧺", "dryer": "🌀",
                   "vacuum": "🧹"}
ALERT_ICONS = {"doorbell": "🔔", "package": "📦", "doors": "🚪", "weather": "🌩️", "house": "🏠"}

# One a day, in order: no answer is wrong, and a five-year-old can join in.
QUESTIONS = (
    "What made you laugh today?", "If our house had a secret room, what would be in it?",
    "What is the kindest thing someone did for you this week?", "Which animal would make the best teacher?",
    "What would you do with an extra hour every day?", "What smell makes you think of home?",
    "If you could be invisible for one day, where would you go?", "What are you looking forward to?",
    "Which superpower would be the most annoying to have?", "What did you learn today that you didn't know yesterday?",
    "If we opened a restaurant, what would be on the menu?", "What is your favorite place in the house, and why?",
    "Who would play you in a movie about our family?", "What is something you are proud of?",
    "Would you rather live in a treehouse or on a boat?", "What was the best part of today?",
    "If the cats could talk, what would they say about us?", "What new holiday should we invent?",
    "What is the best present you ever gave someone?", "Which food could you eat every single day?",
    "What would you ask someone from the year 2126?", "What is a rule you would change for one day?",
    "What was hard today, and what helped?", "If you could learn anything overnight, what would it be?",
    "Where should our next trip go?", "What sound do you like most?", "What is the bravest thing you have done?",
    "Which toy or thing would you save for your own children?", "What would you name a new planet?",
    "Who should we call or write to this week?", "What does a perfect Saturday look like?",
    "What is something small that makes a day better?", "If you were a weather, which one were you today?",
    "What game should we play this weekend?", "What do you hope never changes?",
    "What is the strangest dream you remember?", "Which book or show would you step into?",
    "What would you build with a thousand cardboard boxes?", "Who did you help today?",
    "What are three good things about the person next to you?", "What would you put in a time capsule?",
)


def icon(symbol: Any) -> str | None:
    """The forecast's symbol name (the iPhone's) as a picture every tablet can draw."""
    s = str(symbol or "")
    return next((e for words, e in ICONS if any(w in s for w in words)), None)


def _deg(v: Any) -> str:
    return f"{round(float(v))}°" if isinstance(v, (int, float)) else "–"


def _chance(v: Any) -> str | None:
    return f"{round(v)}%" if isinstance(v, (int, float)) and v >= 15 else None


def _day(d: date, today: date) -> str:
    n = (d - today).days
    return "Today" if n == 0 else "Tomorrow" if n == 1 else d.strftime("%a") if 0 < n < 7 else f"{d:%b} {d.day}"


def _in_days(n: int) -> str:
    return "Today" if n <= 0 else "Tomorrow" if n == 1 else f"{n} days"


def _date(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _nth(year: int, month: int, weekday: int, n: int) -> date:
    """The nth weekday of a month (Monday is 0); n -1 is the last."""
    if n > 0:
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    last = (date(year + month // 12, month % 12 + 1, 1)) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _easter(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    p = h + m - 7 * n + 114
    return date(year, p // 31, p % 31 + 1)


def next_holiday(today: date) -> tuple[str, str, date]:
    """(name, picture, day) of the next one, today included."""
    rows = []
    for y in (today.year, today.year + 1):
        rows += [("New Year", "🎆", date(y, 1, 1)), ("Valentine's Day", "💝", date(y, 2, 14)),
                 ("St. Patrick's Day", "🍀", date(y, 3, 17)), ("Easter", "🐣", _easter(y)),
                 ("Mother's Day", "💐", _nth(y, 5, 6, 2)), ("Memorial Day", "🇺🇸", _nth(y, 5, 0, -1)),
                 ("Father's Day", "👔", _nth(y, 6, 6, 3)), ("Fourth of July", "🎇", date(y, 7, 4)),
                 ("Labor Day", "🇺🇸", _nth(y, 9, 0, 1)), ("Halloween", "🎃", date(y, 10, 31)),
                 ("Thanksgiving", "🦃", _nth(y, 11, 3, 4)), ("Christmas", "🎄", date(y, 12, 25))]
    return min((r for r in rows if r[2] >= today), key=lambda r: r[2])


def _moment(v: Any) -> datetime | None:
    """An event's time, or None for a bare day or one without its zone (then it stays on the list)."""
    try:
        at = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo is not None else None


class Unread(Exception):
    """A service behind a card didn't answer: its words are the card's line."""


class WallCards(WeatherCards, KitchenCards, DayCards, PlayCards):
    def __init__(self, hub: Any):
        self.hub = hub

    def makers(self) -> dict[str, Callable[[Subject, dict[str, Any]], Any]]:
        return {k: getattr(self, k) for k in CARDS}

    async def coming_up(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        return await coming_up(self, s, tile)

    async def glance(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        return await glance(self, s, tile)

    async def make(self, kind: str, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        from .wallscreens import IDLE_SHOWS

        name = CARDS[kind][0]
        try:
            got = getattr(self, kind)(s, tile)
            out = await got if asyncio.iscoroutine(got) else got
        except Unread as exc:
            out = {"line": str(exc)}
        title = (tile.get("params") or {}).get("title")
        out.setdefault("title", name)
        if isinstance(title, str) and title.strip() and kind != "days_until":
            out["title"] = title.strip()[:60]
        out.setdefault("card", {})
        # Nothing planned, or nothing heard: worth saying in a box on a page, not across a picture on the screensaver.
        if (tile.get("params") or {}).get("bare") and kind in IDLE_SHOWS and not any(out["card"].values()):
            out["hide"] = True
        return out

    async def _kept(self, key: str, fresh_s: float, keep_s: float, make: Callable[[], Awaitable[Any]],
                    sorry: str) -> Any:
        try:
            return await asyncio.wait_for(kept.answer(self.hub, f"wall:{key}", fresh_s, keep_s, make), WAIT_S)
        except Exception as exc:  # noqa: BLE001
            log.info("wall card %s: %s", key, type(exc).__name__)
            raise Unread(sorry) from None

    def _now(self) -> datetime:
        return self.hub.policy.now()

    def _clock(self, ts: Any) -> str:
        try:
            at = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        except ValueError:
            return ""
        if at.tzinfo is not None:
            at = at.astimezone(self.hub.policy.tz)
        return clock(at.hour * 60 + at.minute)

    def music(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        return self.hub.wall_music.tile(s, tile)

    # ------------------------------------------------------------ weather

    async def _forecast(self) -> dict[str, Any]:
        async def read() -> Any:
            home = await self.hub.forecasts.home()
            if not home:
                raise Unread("The hub doesn't know where the house is yet")
            return await self.hub.forecasts.forecast(*home)

        try:
            fc = await asyncio.wait_for(read(), WAIT_S) or {}
        except Unread:
            raise
        except Exception as exc:  # noqa: BLE001
            log.info("wall forecast: %s", type(exc).__name__)
            raise Unread("The forecast didn't answer. It is asked again shortly.") from None
        return with_rain_seen(fc, await self.hub.wall_radar.over_home())

    async def hourly(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        fc = await self._forecast()
        n = max(3, min(12, int(tile.get("w") or 6)))
        step = 2 if (tile.get("params") or {}).get("step") == "2" else 1
        cols = []
        for i, h in enumerate((fc.get("hourly") or [])[::step][:n]):
            at = datetime.fromisoformat(h["t"])
            top = "Now" if i == 0 else f"{at.hour % 12 or 12} {'am' if at.hour < 12 else 'pm'}"
            cols.append({"top": top, "icon": icon(h.get("symbol")), "art": h.get("art"), "big": _deg(h.get("temp")),
                         "sub": _chance(h.get("rain_chance"))})
        return {"line": fc.get("next_hour") or None, "card": {"columns": cols}}

    async def forecast(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        fc = await self._forecast()
        today = self._now().date()
        n = max(3, min(10, int(tile.get("w") or 6)))
        cols = []
        for d in (fc.get("daily") or [])[:n]:
            day = _date(d.get("date"))
            cols.append({"top": _day(day, today) if day else "", "icon": icon(d.get("symbol")), "art": d.get("art"),
                         "big": _deg(d.get("high")), "open": f"weather:day/{d.get('date')}",
                         "sub": " · ".join(x for x in (_deg(d.get("low")), _chance(d.get("rain_chance"))) if x)})
        return {"card": {"columns": cols}}

    async def sun(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        fc = await self._forecast()
        rows: list[dict[str, Any]] = [
                {"icon": "🌅", "name": "Sunrise", "value": self._clock(fc.get("sunrise"))},
                {"icon": "🌇", "name": "Sunset", "value": self._clock(fc.get("sunset"))}]
        now = fc.get("now") or {}
        if now.get("uv_words") and now.get("is_day"):
            rows.append({"icon": "🧴", "name": "UV", "value": now["uv_words"],
                         "tone": "warn" if (now.get("uv") or 0) >= 6 else None})
        try:
            home = await self.hub.forecasts.home()
            air = await asyncio.wait_for(self.hub.forecasts.air(*home), WAIT_S) if home else None
        except Exception:  # noqa: BLE001  the sun still shows without the air
            air = None
        if air and air.get("words"):
            rows.append({"icon": "🍃", "name": "Air", "value": air["words"],
                         "tone": "ok" if (air.get("aqi") or 0) <= 50 else "warn"})
        return {"card": {"rows": rows}}

    # ------------------------------------------------------------ the family's week

    async def calendar(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        if not self.hub.family_board.enabled:
            raise Unread("The family calendar isn't set up on the hub")
        tz = self.hub.config.hub.timezone
        got = await self._kept("calendar", 300, 3600, lambda: self.hub.family_board.calendar(8, tz),
                               "The family calendar didn't answer. It is asked again shortly.")
        now = self._now()
        rows, last = [], None
        for e in got.get("events") or []:
            day = _date(e.get("start"))
            if day is None or day < now.date() and (_date(e.get("end")) or day) < now.date():
                continue
            day = max(day, now.date())
            if e.get("done"):
                continue
            label = _day(day, now.date())
            rows.append({"name": str(e.get("title") or ""), "sub": e.get("who") or None,
                         "value": "All day" if e.get("all_day") else self._clock(e.get("start")),
                         "group": label if label != last else None})
            last = label
            if len(rows) >= MAX_ROWS:
                break
        return {"line": None if rows else "Nothing on the calendar this week", "card": {"rows": rows}}

    async def meals(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        if not self.hub.mealie.enabled:
            raise Unread("The meal plan isn't set up on the hub")
        got = await self._kept("meals", 300, 6 * 3600, self.hub.mealie.week,
                               "The meal plan didn't answer. It is asked again shortly.")
        today = self._now().date()
        rows = []
        for m in sorted(got, key=lambda m: str(m.get("date"))):
            day = _date(m.get("date"))
            if day is None or day < today or not m.get("title"):
                continue
            kind = str(m.get("meal") or "")
            rows.append({"name": m["title"], "value": _day(day, today),
                         "sub": None if kind in ("", "dinner") else kind.capitalize(),
                         "tone": "accent" if day == today else None})
        return {"line": None if rows else "Nothing planned this week", "card": {"rows": rows[:MAX_ROWS]}}

    async def shopping(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        if not self.hub.mealie.enabled:
            raise Unread("The shopping list isn't set up on the hub")
        lists = await self._kept("shopping", 30, 3600, self.hub.mealie.shopping,
                                 "The shopping list didn't answer. It is asked again shortly.")
        want = str((tile.get("params") or {}).get("list") or "").strip().lower()
        if want:
            lists = [x for x in lists if str(x.get("name") or "").lower() == want]
        can = self.hub.policy.has(s, "shopping.add") or self.hub.policy.has(s, "family.edit")
        rows = [{"name": i["text"], "done": False,
                 "tick": {"kind": "shopping", "id": str(i["id"]), "person": ""} if can else None}
                for x in lists for i in x["items"] if not i["done"] and i["text"]]
        more = len(rows) - 30
        return {"line": f"{len(rows)} to get" if rows else "Nothing to buy", "card": {"rows": rows[:30],
                "sub": f"and {more} more" if more > 0 else None}}

    async def tick_shopping(self, item_id: str, done: bool) -> None:
        await self.hub.mealie.set_item_done(item_id, done)
        kept.forget(self.hub, "wall:shopping")

    def bedtimes(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        rows = []
        for r in kidbedtime.kids(self.hub, self._now()):
            left = r.get("minutes_left")
            value = "In bed" if r["phase"] == "bedtime" else r["label"]
            if r.get("extended_until"):
                value = self._clock(r["extended_until"])
            rows.append({"icon": "😴" if r["phase"] == "bedtime" else "🛏️", "name": r.get("name") or "",
                         "value": value, "sub": f"{left} min left" if left else None, "tone": "warn" if left else None})
        return {"line": None if rows else "No bedtimes set", "card": {"rows": rows}}

    def bins(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        night = str(self.hub.config.smart.trash_night or "").lower()
        now = self._now()
        for n in range(8):
            if night and (now + timedelta(days=n)).strftime("%A").lower() == night:
                tonight = n == 0
                big = "Tonight" if tonight else "Tomorrow" if n == 1 else night.capitalize()
                return {"card": {"icon": "🗑️", "big": big, "sub": "Trash and recycling go out",
                                 "tone": "warn" if tonight else None}}
        raise Unread("The hub doesn't know the trash night")

    # ------------------------------------------------------------ machines

    def appliances(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        rows = []
        for a in self.hub.home.appliances():
            if a["type"] in ("fridge", "oven") or a["name"].lower().startswith("steam") or not a["available"]:
                continue
            finished = "finish" in str(a["status"]).lower() or "complete" in str(a["status"]).lower()
            rows.append({"icon": APPLIANCE_ICONS.get(a["type"], "🔌"), "name": a["name"], "value": a["status"],
                         "tone": "ok" if finished else "accent" if a["running"] else None})
        rows.sort(key=lambda r: (r["tone"] is None, r["name"]))
        return {"line": None if rows else "No machines are answering", "card": {"rows": rows[:MAX_ROWS]}}

    def ovens(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        rows = []
        for eid in self.hub.kitchen.ovens():
            o = self.hub.kitchen.oven_out(eid)
            session = o.get("session") or {}
            cur, target = o.get("current_temp"), o.get("target_temp")
            if not o["available"]:
                value = "Not answering"
            elif not o["on"]:
                value = "Off"
            else:
                value = f"{_deg(cur)} of {_deg(target)}" if cur and target else str(o.get("mode") or "On").capitalize()
            rows.append({"icon": "🍳", "name": o["name"], "value": value, "sub": session.get("title"),
                         "at": session.get("timer_ends_at"), "tone": "warn" if o["on"] else None,
                         "progress": min(1.0, cur / target) if o["on"] and cur and target else None})
        return {"line": None if rows else "No ovens connected", "card": {"rows": rows}}

    def printer(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        rows = self.hub.workshop.summaries() if self.hub.workshop.enabled else []
        if not rows:
            raise Unread("No 3D printer is set up on the hub")
        busiest = ("printing", "preparing", "paused", "failed", "done")
        p = min(rows, key=lambda r: busiest.index(r["state"]) if r["state"] in busiest else len(busiest))
        job = p.get("job") or {}
        if not p["online"]:
            return {"title": p["name"], "line": "Switched off", "card": {}}
        if p["state"] not in ("printing", "preparing", "paused", "done", "failed"):
            return {"title": p["name"], "line": "Ready to print", "card": {}}
        left = job.get("minutes_left")
        big = {"done": "Done", "failed": "Stopped", "paused": "Paused"}.get(p["state"]) or (
            f"{job['progress']}%" if job.get("progress") is not None else "Starting")
        ends = f" · done at {self._clock(iso(job['finish_at']))}" if job.get("finish_at") and left else ""
        return {"title": p["name"], "card": {
            "big": big, "sub": f"{job.get('name') or 'Print'}{ends}",
            "progress": (job.get("progress") or 0) / 100 if p["state"] in ("printing", "paused") else None,
            "tone": {"failed": "alert", "paused": "warn", "done": "ok"}.get(p["state"], "accent")}}

    def thermostats(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        rows = []
        for eid, st in sorted(self.hub.home.states.items()):
            if not eid.startswith("climate.") or self.hub.wall_tiles.heats_steam(eid):
                continue
            a = st.get("attributes") or {}
            name = str(a.get("friendly_name") or eid)
            if st.get("state") in ("unavailable", "unknown") or a.get("current_temperature") is None:
                continue
            target, mode = a.get("temperature"), str(st.get("state"))
            low, high = a.get("target_temp_low"), a.get("target_temp_high")
            sub, buttons = "Off" if mode == "off" else None, []
            if mode != "off" and isinstance(target, (int, float)):
                sub = f"Set to {_deg(target)}"
                buttons = [self._warmer(eid, sign, {"target_temp": float(target) + d})
                           for sign, d in (("−", -1), ("+", 1))]
            elif mode != "off" and isinstance(low, (int, float)) and isinstance(high, (int, float)):
                sub = f"{_deg(low)} to {_deg(high)}"
                buttons = [self._warmer(eid, sign, {"target_low": float(low) + d, "target_high": float(high) + d})
                           for sign, d in (("−", -1), ("+", 1))]
            does = str(a.get("hvac_action") or "")
            rows.append({"name": name, "value": _deg(a["current_temperature"]), "sub": sub, "buttons": buttons,
                         "icon": {"heating": "🔥", "cooling": "❄️"}.get(does),
                         "open": self.hub.wall_devices.ref(s, eid)})
        return {"line": None if rows else "No thermostats are answering", "card": {"rows": rows[:MAX_ROWS]}}

    @staticmethod
    def _warmer(eid: str, title: str, params: dict[str, float]) -> dict[str, Any]:
        return {"title": title, "action": "climate.set", "target": eid, "params": params}

    def _sensors(self, kind: str) -> list[tuple[str, float, str | None, str]]:
        """(name, number, room, id) of every sensor of this kind that is answering."""
        out = []
        for eid, st in self.hub.home.states.items():
            a = st.get("attributes") or {}
            if not eid.startswith("sensor.") or a.get("device_class") != kind:
                continue
            try:
                v = float(st.get("state"))
            except (TypeError, ValueError):
                continue
            if math.isfinite(v):
                out.append((str(a.get("friendly_name") or eid).strip(), v, self.hub.home.entity_area.get(eid), eid))
        return out

    def room_temps(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """One line a room: its sensors' middle reading, so one in the sun or in a freezer doesn't set the number."""
        areas = self.hub.home.areas
        temps: dict[str, list[float]] = {}
        damp: dict[str, list[float]] = {}
        for kind, into, low, high in (("temperature", temps, 40, 100), ("humidity", damp, 5, 100)):
            for _, v, area, _eid in self._sensors(kind):
                if area is not None and area in areas and low <= v <= high:
                    into.setdefault(area, []).append(v)
        rows = [{"name": areas[r].get("name") or r, "value": _deg(median(v)),
                 "sub": f"Humidity {round(median(damp[r]))}%" if r in damp else None,
                 "open": self.hub.wall_devices.room_ref(s, r)} for r, v in temps.items()]
        rows.sort(key=lambda r: str(r["name"]))
        return {"line": None if rows else "No room has a temperature sensor", "card": {"rows": rows[:MAX_ROWS]}}

    def fridge(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        rows = []
        for a in self.hub.home.appliances():
            if a["type"] != "fridge" or not a["available"]:
                continue
            for p in a["parts"]:
                if p["value"] != "Not connected":
                    rows.append({"icon": "🧊", "name": p["name"], "value": p["value"], "tone": None})
            if a["door_open"]:
                rows.insert(0, {"icon": "🚪", "name": f"{a['name']} door is open", "value": None, "tone": "warn"})
        return {"line": None if rows else "The fridge isn't answering", "card": {"rows": rows[:MAX_ROWS]}}

    def batteries(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        # A phone's or a tablet's own charge is its owner's business; only what is in a room of the house counts.
        low = sorted((v, name, area, eid) for name, v, area, eid in self._sensors("battery")
                     if area and v <= LOW_BATTERY)
        rows = [{"icon": "🪫", "name": BATTERY_WORD.sub("", name).strip() or name, "value": f"{round(v)}%",
                 "sub": (self.hub.home.areas.get(area or "") or {}).get("name"), "tone": "alert" if v <= 10 else "warn",
                 "open": self.hub.wall_devices.ref(s, eid)} for v, name, area, eid in low]
        return {"line": None if rows else "Every battery is fine", "card": {"rows": rows[:MAX_ROWS]}}

    def question(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        return {"card": {"text": QUESTIONS[self._now().date().toordinal() % len(QUESTIONS)]}}

    async def house_3d(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """The way into the house in 3D: a line for the whole house, and each floor opens on its own."""
        house = self.hub.wall_map
        if not house.allowed(s):
            return {"hide": True}
        now, rows = house.now(s), []
        # The heading has room for a few words: what is open is named in the house.
        open_ = sum(len(r["open"]) for r in now["rooms"].values())
        lit = sum(r["lights_on"] for r in now["rooms"].values())
        for f in (await house.plan(s))["floors"]:
            if f["id"] != "outside":
                on = sum(now["rooms"].get(r["id"], {}).get("lights_on", 0) for r in f["rooms"])
                rows.append({"name": f["name"], "value": f"{on} light{'s' if on != 1 else ''} on" if on else "Dark",
                             "open": f"map:{f['id']}"})
        lights = f"{lit} light{'s' if lit != 1 else ''} on" if lit else "All lights off"
        line = f"{open_} open" if open_ else lights
        return {"line": line, "card": {"rows": rows}}

    def lights_on(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        home = self.hub.home
        rows: list[dict[str, Any]] = []
        for eid, st in home.states.items():
            if not eid.startswith("light.") or st.get("state") != "on" or eid not in home.entity_area:
                continue
            area = home.entity_area[eid]
            rows.append({"icon": "💡", "name": str((st.get("attributes") or {}).get("friendly_name") or eid).strip(),
                         "sub": (home.areas.get(area) or {}).get("name"), "open": self.hub.wall_devices.ref(s, eid),
                         "buttons": [{"title": "Turn off", "action": "light.set", "target": eid,
                                      "params": {"on": False}}]})
        rows.sort(key=lambda r: r["name"])
        if not rows:
            return {"line": "Every light is off", "card": {}}
        fix = next((x for x in self.hub.household.open_things() if x["id"] == "lights"), None)
        off = self._button(s, "All off", fix["action"], None, fix["params"]) if fix else None
        return {"line": f"{len(rows)} on", "card": {"rows": rows[:30], "buttons": [off] if off else []}}

    def _button(self, s: Subject, title: str, action: str, target: str | None,
                params: dict[str, Any]) -> dict[str, Any] | None:
        """A button, or None where the hub would refuse this caller: no dead buttons."""
        from .actions import ActionError

        try:
            if not self.hub.actions.plan(s, action, target, params).decision.allowed:
                return None
        except ActionError:
            return None
        button = {"title": title, "action": action, "target": target, "params": params}
        # A whole house of lights is one brush of a sleeve away on a wall: anything that does several things at once
        # asks for a second tap, in these words.
        several = len(params.get("steps") or []) if action == "steps.run" else 0
        return {**button, "confirm": f"Tap again for all {several}"} if several > 1 else button

    def _open(self, s: Subject) -> list[dict[str, Any]]:
        """What was left open or on, that this caller may see. Fixing a door is `doors`' own right."""
        doors = self.hub.policy.has(s, "doors")
        out = []
        for x in self.hub.household.open_things():
            if s.is_child_like or x["kind"] in ("lock", "garage") and not doors:
                continue
            # Closing the garage moves something heavy with nobody looking: the doors tile does that, on purpose.
            fix = None if x["kind"] == "garage" else self._button(s, x["fix"], x["action"], x["target"], x["params"])
            out.append({"icon": {"lock": "🔓", "garage": "🚗", "oven": "🍳"}.get(x["kind"], "💡"), "name": x["title"],
                        "tone": "warn" if x["kind"] != "lights" else None, "kind": x["kind"],
                        "open": self.hub.wall_devices.ref(s, x["target"]) if x["target"] else
                        "devices:lights" if x["kind"] == "lights" else None,
                        "buttons": [fix] if fix else []})
        return out

    def open_things(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        rows = self._open(s)
        return {"line": None if rows else "Everything is closed and off", "card": {"rows": rows[:MAX_ROWS]}}

    def goodnight(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """The house to bed: lights off, outside the children's rooms, and doors locked, on a second tap. The house's
        own Goodnight mode instead where one is set. The garage is never closed from here (see `_open`), only named."""
        if s.is_child_like:
            return {"line": "For a grown-up's tablet", "card": {}}
        mode = self.hub.config.smart.goodnight_mode
        icon = {"icon": "🌙"}
        if mode and (run := self._button(s, "Goodnight", "mode.run", mode, {})):
            return {"title": "", "card": {"choices": True, "buttons": [{**run, **icon, "confirm": "Tap again"}]}}
        open_ = [x for x in self.hub.household.open_things() if x["kind"] in ("lock", "garage")] \
            if self.hub.policy.has(s, "doors") else []
        locks = [t for x in open_ if x["kind"] == "lock"
                 for t in x["params"].get("steps") or [{k: x[k] for k in ("action", "target", "params")}]]
        lights = self.hub.smart.lights_for_the_night(s, self._now())
        steps = locks + [{"action": "light.set", "target": e, "params": {"on": False}} for e in lights]
        does = " and ".join(w for w, on in (("lights off", lights), ("doors locked", locks)) if on)
        button = self._button(s, "Goodnight", "steps.run", None, {"label": "Goodnight", "steps": steps}) \
            if steps else None
        if button:
            return {"title": "", "card": {"choices": True, "buttons": [
                {**button, **icon, "confirm": f"Tap again: {does}"}]}}
        garage = next((x["title"] for x in open_ if x["kind"] == "garage"), None)
        line = "This tablet can't do that" if steps else garage or "All set for the night"
        return {"title": "Goodnight", "line": line, "card": {}}

    def heads_up(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """The screensaver's alerts: only what is worth walking over for, and nothing at all otherwise."""
        rows = []
        for a in self.hub.forecasts.cached_home_alerts():
            if a.get("level") not in ALERT_LEVELS and not a.get("urgent"):
                continue
            rows.append({"icon": "🌩️", "name": a["event"], "sub": alert_when(a, self._now(), self.hub.policy.tz),
                         "tone": "alert" if a["level"] == "warning" else "warn", "open": "weather:warnings"})
        rows += [{**r, "buttons": [], "open": "devices:"} for r in self._open(s) if r["kind"] != "lights"]
        now = self._now()
        if not s.is_child_like and now.hour >= 18 and \
                now.strftime("%A").lower() == str(self.hub.config.smart.trash_night or "").lower():
            rows.append({"icon": "🗑️", "name": "Trash and recycling go out tonight", "tone": None})
        rows = [{k: v for k, v in r.items() if k != "open" or self.hub.wall_pages.may_open(s, v)} for r in rows[:5]]
        return {"hide": not rows, "card": {"rows": rows}}

    # ------------------------------------------------------------ looking forward to

    def trips(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        if not self.hub.trek.enabled or not self.hub.policy.has(s, "trips.view"):
            raise Unread("Trips aren't set up on the hub")
        # Everyone walks past a wall, the children too: a trip kept from them never shows on one, whoever is asking.
        secret = set(self.hub.config.trek.hidden_from_children)
        rows = [t for t in self.hub.smart.trips if t["id"] not in secret and t["status"] in ("now", "upcoming")]
        if not rows:
            return {"line": "No trip planned", "card": {}}
        t = min(rows, key=lambda t: t.get("days_until") or 0)
        if t["status"] == "now":
            return {"card": {"icon": "🧳", "big": f"Day {t['day_number']}", "sub": t["title"], "tone": "accent"}}
        return {"card": {"icon": "🧳", "big": _in_days(t["days_until"]), "sub": t["title"]}}

    def console(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """The PlayStation: on since when, and the room's receiver a step louder or quieter (`params.volume`). Linked
        (hub/playstation.py), it also switches: `style: "power"` is that alone, `"remote"` the controller's
        buttons, `"look"` (the screensaver) none."""
        p = tile.get("params") or {}
        if p.get("style") in ("room", "keys"):      # the main page while the projector is on
            got: dict[str, Any] = self.hub.wall_on.card(s, p, self._button)
            return got
        c = self.hub.wall_activity.console(p.get("console"))
        ps = self.hub.playstation
        linked, style = ps.ready(), p.get("style")
        if style == "remote":
            if c is None:
                return {"title": "Controller", "line": "Turn on the PlayStation first"}
            keys = [self._button(s, title, "console.press", None, {"button": k}) for k, title in BUTTONS.items()]
            return {"title": "Controller", "line": ps.shown().get("line"),
                    "card": {"choices": True, "buttons": [b for b in keys if b]}}
        switches = ps.buttons(s, self._button, style == "power") if linked and style != "look" else []
        if c is None:
            if not linked:
                return {"line": "Switched off"}
            now = ps.shown()
            words = {"off": "Resting", "starting": "Turning on", "looking": "Looking for it"}.get(
                now["state"], "Not answering")
            sub = now.get("line") or ("Press its power button once" if now["state"] == "silent" else None)
            return {"title": "PlayStation", "card": {"icon": "🎮", "big": words, "sub": sub, "buttons": switches}}
        minutes = max(0, int((time.time() - c["since"]) / 60))
        big = f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"
        sound = self.hub.wall_picture.sound() if p.get("volume") or style == "look" else None
        steps = (("Quieter", -1), ("Louder", 1)) if sound and p.get("volume") else ()
        buttons = [self._button(s, title, "receiver.volume", None, {"by": by}) for title, by in steps]
        sub = f"On since {self._clock(iso(c['since']))}"
        if sound:
            sub += " · muted" if sound["muted"] else f" · volume {sound['volume']}"
            if self.hub.wall_picture.elsewhere():
                sub = f"The projector shows the {sound['input']}"
        if linked:
            now = ps.shown()
            sub = now.get("line") or ("Going to rest mode" if now["state"] == "resting" else sub)
        card = {"icon": "🎮", "big": big, "sub": sub, "tone": "accent",
                "buttons": [b for b in (*buttons, *switches) if b]}
        return {"title": c["game"] or c["words"], "card": card, "stage": self._stage(s, c, big, sound),
                **self.beside(s, p)}

    def beside(self, s: Subject, params: dict[str, Any]) -> dict[str, Any]:
        """The lights on the page of what is on (`params.lights`), as the card `media_lights` has them."""
        want = params.get("lights")
        if not isinstance(want, dict):
            return {}
        got = self.hub.wall_lights.tile(s, want, self._button)
        return {} if got.get("hide") else {"lights": {"title": got["title"], "buttons": got["card"]["buttons"]}}

    def _stage(self, s: Subject, c: dict[str, Any], since: str, sound: dict[str, Any] | None) -> dict[str, Any]:
        """The console's own page, laid out as a film's: what it is, the room's volume, its controller in place of the
        picture, and everything that ends it behind one "Turn off". Drawn by the app from 0.9.4 on."""
        ps = self.hub.playstation
        now = ps.shown() if ps.ready() else {"state": "on"}
        out: dict[str, Any] = {"icon": "🎮", "title": c["game"] or c["words"],
                               "line": f"{c['words']}, on for {since}" if c["game"] else f"On for {since}"}
        if now["state"] == "resting":
            out["line"] = "Going to rest mode"
        if now.get("line"):
            out["note"] = now["line"]
        elif sound and self.hub.wall_picture.elsewhere():
            out["note"] = f"The projector shows the {sound['input']}"
        if sound:
            steps = {k: self._button(s, title, "receiver.volume", None, {"by": by})
                     for k, title, by in (("down", "Quieter", -1), ("mute", "Mute", 0), ("up", "Louder", 1))}
            if all(steps.values()):
                out["volume"] = {**steps, "words": "Muted" if sound["muted"] else f"Volume {sound['volume']}"}
        if ps.ready() and now["state"] == "on":
            if self.hub.wall_picture.elsewhere():
                out["main"] = self._button(s, "Show the PlayStation", "console.show", None, {})
            out["pad"] = [{**b, "key": k} for k, title in BUTTONS.items()
                          if (b := self._button(s, title, "console.press", None, {"button": k}))]
            out["keys"] = [b for b in (self._button(s, "Open game", "console.play", None, {}),) if b]
            off = (("Rest mode", "The projector stays on", {"on": False}),
                   ("Everything off", "The projector and the receiver too", {"on": False, "all": True}))
            out["off"] = [{**b, "sub": sub} for title, sub, params in off
                          if (b := self._button(s, title, "console.power", None, params))]
        return {k: v for k, v in out.items() if v}

    def media_lights(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        return self.hub.wall_lights.tile(s, tile.get("params") or {}, self._button)  # type: ignore[no-any-return]

    def days_until(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        p = tile.get("params") or {}
        today = self._now().date()
        name, pic, day = next_holiday(today)
        own = _date(p.get("date"))
        if own is not None:
            if p.get("yearly") in (True, "true", "1"):
                while own < today:
                    try:
                        own = own.replace(year=own.year + 1)
                    except ValueError:  # Feb 29
                        own = date(own.year + 1, 3, 1)
            name, pic, day = str(p.get("title") or "The day")[:60], str(p.get("icon") or "🎉")[:4], own
        n = (day - today).days
        if n < 0:
            return {"title": name, "line": f"That was {-n} day{'s' if n != -1 else ''} ago", "card": {}}
        return {"title": "Days until", "card": {"icon": pic, "big": _in_days(n), "tone": "accent" if n == 0 else None,
                                                "sub": name if n < 2 else f"until {name}"}}

    async def games(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        from . import sportfollow

        ids: list[str] = []
        hide = False
        for p in self.hub.db.people():
            if p["role"] in ("admin", "adult", "child"):
                teams, no_scores, _ = sportfollow.choices(self.hub, p["id"])
                ids += teams
                hide = hide or no_scores  # one person who doesn't want to know is enough: the wall can't look away
        try:
            games = await asyncio.wait_for(sportfollow.feed(self.hub).games(time.time()), WAIT_S)
        except Exception as exc:  # noqa: BLE001
            log.info("wall games: %s", type(exc).__name__)
            raise Unread("The scores didn't answer. They are asked again shortly.") from None
        games = sportfollow.personalize(games, ids, hide)
        mine = [g for g in games if g.get("mine")]
        rows = []
        for g in (mine if ids else games)[:MAX_ROWS]:
            home, away = g.get("home") or {}, g.get("away") or {}
            live = g.get("state") == "live"
            score = f"{away['score']}–{home['score']}" if away.get("score") and home.get("score") else None
            start = g.get("start")
            when = self._clock(iso(start)) if isinstance(start, (int, float)) else self._clock(start)
            rows.append({"name": sportfollow.title_of(g), "sub": str(g.get("league") or ""),
                         "value": score or ("Live" if live else "Final" if g.get("state") == "final" else when),
                         "tone": "accent" if live else None})
        return {"line": None if rows else "No games for your teams right now" if ids else "No games right now",
                "card": {"rows": rows}}

    # ------------------------------------------------------------ the house

    def house_mode(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        m = self.hub.housemode.current()
        return {"card": {"big": str(m.get("name") or "Home"), "sub": m.get("why")}}

    def activity(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """Today's lines from the alert history. Words only, and only the kinds the children get told as well: a wall
        is read by whoever walks past (AGENTS.md, camera roles)."""
        if s.is_child_like:
            return {"hide": True, "card": {}}
        now = self._now()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        kinds = list(ALERT_ICONS) if self.hub.policy.has(s, "doors") else ["weather"]
        marks = ",".join("?" * len(kinds))
        got = self.hub.db.all(f"SELECT ts, kind, title FROM alert_log WHERE ts >= ? AND kind IN ({marks}) "
                              "ORDER BY ts DESC LIMIT 40", [midnight, *kinds])
        rows: list[dict[str, Any]] = []
        for r in got:
            if rows and rows[-1]["name"] == r["title"]:
                continue  # the same thing again within the run is one line
            rows.append({"icon": ALERT_ICONS[r["kind"]], "name": r["title"], "value": self._clock(iso(r["ts"]))})
        return {"line": None if rows else "A quiet day so far", "card": {"rows": rows[:MAX_ROWS]}}

    def systems(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        from .home import service_line

        got = self.hub.home.systems_card()
        up = got["internet"]["up"]
        rows: list[dict[str, Any]] = [
            {"icon": "🌐", "name": "Internet", "value": "Up" if up else "Down", "tone": "ok" if up else "alert"}]
        down = [v for v in got["services"] if v.get("enabled", True) and not v.get("ok", True)]
        bad = [x for x in map(service_line, down) if x]
        rows += [{"icon": "⚠️", "name": x, "tone": "warn"} for x in bad[:6]]
        if not bad:
            rows.append({"icon": "🏠", "name": "Everything else", "value": "Fine", "tone": "ok"})
        for pool in got["storage"][:2]:
            pct = pool.get("used_pct")
            if isinstance(pct, (int, float)):
                rows.append({"icon": "💾", "name": str(pool.get("name") or "Storage"), "value": f"{round(pct)}% full",
                             "progress": pct / 100, "tone": "warn" if pct >= 85 else None})
        return {"card": {"rows": rows}}

    def note(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        text = str((tile.get("params") or {}).get("text") or "").strip()[:500]
        return {"title": "", "card": {"text": text}} if text else {"line": "Write your note on the Wall tablets page",
                                                                   "card": {}}

    def notes(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        return self.hub.wall_notes.card(s)  # type: ignore[no-any-return]

    def timers(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        return self.hub.wall_timers.card(s)  # type: ignore[no-any-return]

    def photo(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        from . import wallphotos

        p = tile.get("params") or {}
        paths = wallphotos.paths(self.hub, p.get("photos"))
        try:
            every = max(5, min(3600, int(p.get("every_s") or 30)))
        except (TypeError, ValueError):
            every = 30
        if not paths:
            return {"line": "Add photos on the Wall tablets page", "card": {}}
        return {"title": "", "card": {"images": paths, "every_s": every}}

    # ------------------------------------------------------------ a child's own room (hub/wallkids.py)

    def _today(self, s: Subject) -> dict[str, Any]:
        """Today as this child's phone gets it: their own events, never somebody else's surprise."""
        kids = self.hub.wall_kids.together(s)
        if kids:
            days = [self.hub.household.today(self.hub.subject_for_person(k), None) for k in kids]
            events: list[dict[str, Any]] = []
            for day in days:
                events += [e for e in day["events"] if e not in events]
            events.sort(key=lambda e: (not e.get("all_day"), str(e.get("start") or "")))
            return {**days[0], "events": events}
        child = self.hub.wall_kids.child(s)
        me = self.hub.subject_for_person(child) if child else s
        return self.hub.household.today(me, self.hub.smart.chores.get(child["id"]) if child else None)

    def my_day(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """What today holds, a picture to each line so a child who doesn't read yet can follow it."""
        day = self._today(s)
        rows: list[dict[str, Any]] = []
        now = self._now()
        school, _ = self.hub.housemode.school_day(now.date())
        if now.hour < 12:
            rows.append({"icon": "🎒", "name": "School today"} if school else {"icon": "🎈", "name": "No school today"})
        for e in day["events"]:
            over = _moment(e.get("end") or e.get("start"))
            if e.get("done") or not e.get("all_day") and over is not None and over < now:
                continue
            if not school and wallkids.is_school_bus(e):
                continue
            rows.append({"icon": "📅", "name": str(e.get("title") or ""),
                         "value": None if e.get("all_day") else self._clock(e.get("start")),
                         **({"sub": str(e["who"])} if e.get("who") and self.hub.wall_kids.together(s) else {})})
        dinner = day.get("dinner")
        if dinner and dinner.get("title") and now.hour < 20:
            rows.append({"icon": "🍽️", "name": str(dinner["title"]), "sub": "For dinner", "value": dinner.get("time")})
        beds = self.hub.wall_kids.bedtimes(s)
        for bed in beds:
            if bed["phase"] == "bedtime":
                continue
            rows.append({"icon": "🛏️", "name": f"{bed['name']}'s bedtime" if len(beds) > 1 else "Bedtime",
                         "value": self._clock(bed["extended_until"]) if bed.get("extended_until") else bed["label"]})
        tomorrow, _ = self.hub.housemode.school_day(now.date() + timedelta(days=1))
        if now.hour >= 15:
            rows.append({"icon": "🎒", "name": "School tomorrow"} if tomorrow else
                        {"icon": "🎈", "name": "No school tomorrow"})
        return {"line": None if rows else "Nothing planned today", "card": {"rows": rows[:MAX_ROWS]}}

    def my_lights(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """The room's lights as three large choices: on, a night light, off."""
        home = self.hub.home
        areas = [str(a) for a in [(tile.get("params") or {}).get("area"), *s.areas[:1]] if a][:1]
        ids = sorted(eid for eid, st in home.states.items()
                     if eid.startswith("light.") and home.entity_area.get(eid) in areas and home.listed(eid, s)
                     and st.get("state") in ("on", "off"))
        if not ids:
            raise Unread("The lights in this room aren't answering")
        lit = [e for e in ids if home.states[e]["state"] == "on"]
        # The gentlest one stays on low: one called a night light, else a lamp, and the one overhead last of all.
        dims = [e for e in ids if (home.states[e].get("attributes") or {}).get("supported_color_modes") != ["onoff"]]

        def gentle(eid: str) -> tuple[int, str]:
            name = f"{eid} {(home.states[eid].get('attributes') or {}).get('friendly_name') or ''}".lower()
            return (0 if "night" in name else 1 if "lamp" in name else 3 if "overhead" in name or "ceiling" in name
                    else 2, eid)

        def steps(on: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
            got = [{"action": "light.set", "target": e, "params": on.get(e) or {"on": False}} for e in ids]
            return self._button(s, "", "steps.run", None, {"label": "My lights", "steps": got})

        choices = [("💡", "On", {e: {"on": True, "brightness": 100} if e in dims else {"on": True} for e in ids})]
        if dims:
            choices.append(("🌙", "Night", {min(dims, key=gentle): {"on": True, "brightness": 5}}))
        choices.append(("⚫", "Off", {}))
        buttons = []
        for icon, title, on in choices:
            b = steps(on)
            if b:  # one room's lights are one tap: the second one is for a whole house
                buttons.append({k: v for k, v in b.items() if k != "confirm"} | {"title": title, "icon": icon})
        low = [e for e in lit if ((home.states[e].get("attributes") or {}).get("brightness") or 255) <= 30]
        big = "Off" if not lit else "Night light" if len(low) == len(lit) else "On"
        if int(tile.get("h") or 3) <= 2:  # too low for a large word over the buttons: it stands beside the title
            return {"line": big, "card": {"choices": True, "buttons": buttons}}
        return {"card": {"icon": {"Off": "🌑", "On": "💡"}.get(big, "🌙"), "big": big, "choices": True,
                         "buttons": buttons}}

    def sleep(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """Is it time to get up yet? A moon until the wake-up time, then a sun."""
        row = self.hub.wall_kids.bedtime(s)
        if row is None:
            raise Unread("No bedtime is set")
        if row["phase"] == "bedtime":
            return {"title": "", "card": {"icon": "🌙", "big": "Time to sleep",
                                          "sub": f"The sun comes up here at {row['wake_label']}"}}
        if row["phase"] == "wind_down":
            left = row["minutes_left"]
            return {"title": "", "card": {"icon": "🛏️", "big": "Almost bedtime",
                                          "sub": f"{left} minute{'s' if left != 1 else ''} to go"}}
        return {"title": "", "card": {"icon": "☀️", "big": "Time to be up", "sub": f"Bedtime is at {row['label']}"}}

    def call_grownup(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """One button, or with `reasons` one for each thing a child calls for at night. Then a grown-up's answer."""
        call = self.hub.wall_kids.called(s)
        if call:
            return {"title": "", "card": {
                "icon": "🏃" if call.get("answer") else "👍", "big": call.get("answer") or "You asked", "tone": "ok",
                "sub": None if call.get("answer") else "It is on the grown-ups' phones"}}
        reasons = bool((tile.get("params") or {}).get("reasons"))
        whys = {k: v[:2] for k, v in wallkids.WHYS.items()} if reasons else {"help": ("🙋", "Call a grown-up")}
        buttons = [{**b, "icon": icon} for k, (icon, title) in whys.items()
                   if (b := self._button(s, title, "grownup.call", None, {"why": k}))]
        if not buttons:
            return {"line": "For the tablet in a child's room", "card": {}}
        return {"title": "", "card": {"choices": True, "buttons": buttons}}
