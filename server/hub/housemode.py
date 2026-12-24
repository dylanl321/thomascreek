"""House mode: which part of the day the house is in, worked out on the hub for every screen.

One of eight modes (morning rush, school day, home day, dinner, wind-down, bedtime, away, guests over), from facts the
hub already holds: the clock and the family's dinner, bedtime and wake times (`smart`), who is home (presence), an
active guest pass, Dinner's ready, a trip under way, and whether today is a school day (weekends, `no_school`, the
family board's all-day events, the usual breaks). Rules decide; the model is asked only when the board leaves a school
day unclear, once a day, and the plain rule stands when the model is off, capped or unreachable.

A mode changes what screens show, never a device. `effects` are plain data the screen editor (hub/editor.py) applies:
which Home sections to hide or lift, whether non-urgent pushes wait, which TV rows lead or drop. Safety items
(doorbell, smoke, leaks) and kids' filtering are never touched by a mode. A mode may suggest one of the house's own
manual modes ("Goodnight") to a grown-up; it never runs one.

A grown-up can pick a mode (it holds `override_hours`, bedtime until the morning, away until someone is home) or put
it back to automatic. Running a manual mode whose name says what it is ("Goodnight", "Away", "Guests") sets the house
mode too, with that as the reason.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .policy import Subject
    from .state import Hub

log = logging.getLogger("hub.housemode")

JOB = "house_mode"
OVERRIDE_KV = "house_mode.override"
HISTORY_KV = "house_mode.history"
SCHOOL_KV = "house_mode.school_ai"
CACHE_S = 30.0
TICK_S = 60.0
AWAY_CAP_S = 7 * 86400

try:
    from . import aiusage
except ImportError:  # pragma: no cover - an older hub
    aiusage = None  # type: ignore[assignment]
if aiusage is not None:
    aiusage.register("house_mode_wall", "House mode: wall tablet screens",
                     "Picks which saved screen each wall tablet shows when the house mode changes.", area="house")
    aiusage.register(JOB, "House mode: school day check",
                     "Reads the family board once a day when it can't tell whether there is school today.",
                     area="house")

# Home section ids are settings.HOME_SECTIONS; TV row ids are tvhome.LAYOUT. Kept to those ids so the editor can apply
# them as they are.
MODES: dict[str, dict[str, Any]] = {
    "morning_rush": {
        "name": "Morning rush", "symbol": "sunrise",
        "effects": {"push": "normal", "first": ["rightnow", "weather", "today"],
                    "hide": ["playing", "printer", "holiday", "systems"],
                    "tv": {"calm": False, "kids_calm": False, "rows_first": ["continue"], "rows_hide": []}},
    },
    "school_day": {
        "name": "School day", "symbol": "backpack",
        "effects": {"push": "normal", "first": ["today", "rightnow"], "hide": [],
                    "tv": {"calm": False, "kids_calm": False, "rows_first": [], "rows_hide": []}},
    },
    "home_day": {
        "name": "Home day", "symbol": "house",
        "effects": {"push": "normal", "first": [], "hide": [],
                    "tv": {"calm": False, "kids_calm": False, "rows_first": ["continue", "picks", "because"],
                           "rows_hide": []}},
    },
    "dinner": {
        "name": "Dinner", "symbol": "fork.knife",
        "effects": {"push": "quiet", "first": ["rightnow", "today"],
                    "hide": ["cameras", "printer", "systems", "playing"],
                    "tv": {"calm": True, "kids_calm": True, "rows_first": [], "rows_hide": []}},
    },
    "wind_down": {
        "name": "Wind-down", "symbol": "moon.haze",
        "effects": {"push": "quiet", "first": ["kids", "rightnow"],
                    "hide": ["cameras", "printer", "systems", "status"],
                    "tv": {"calm": True, "kids_calm": True, "rows_first": ["continue", "mylist"],
                           "rows_hide": ["top10", "popular", "new", "new_movies", "new_series"]}},
    },
    "bedtime": {
        "name": "Bedtime", "symbol": "moon.zzz",
        "effects": {"push": "quiet", "first": ["rightnow"],
                    "hide": ["cameras", "printer", "systems", "playing", "holiday", "trip", "weather"],
                    "tv": {"calm": True, "kids_calm": True, "rows_first": ["continue", "mylist"],
                           "rows_hide": ["top10", "popular", "new", "new_movies", "new_series", "chnow"]}},
    },
    "away": {
        "name": "Away", "symbol": "figure.walk.departure",
        "effects": {"push": "away", "first": ["status", "cameras", "whos_home"],
                    "hide": ["playing", "kids", "holiday", "modes"],
                    "tv": {"calm": False, "kids_calm": False, "rows_first": [], "rows_hide": []}},
    },
    "guests": {
        "name": "Guests over", "symbol": "person.3",
        "effects": {"push": "normal", "first": ["favorites", "playing"],
                    "hide": ["cameras", "systems", "printer"],
                    "tv": {"calm": False, "kids_calm": False, "rows_first": [],
                           "rows_hide": ["because", "history", "rewatch"]}},
    },
}
ORDER = tuple(MODES)

# Wall tablets (hub/wallscreens.py draws them): which saved screen each room's tablet shows in a mode. The first id
# that exists wins; "own" is the room's own screen. The model may pick another saved screen when it has a reason
# (WALL_JOB); these rules are the plain fallback. Dylan, Dec 23 2026: "when kids are getting ready for school or
# dinner time we should show family day or other screens".
WALL_JOB = "house_mode_wall"
WALL_PREFS: dict[str, dict[str, list[str]]] = {
    "morning_rush": {"*": ["family_day", "morning", "own"], "master": ["own"]},
    "school_day": {"*": ["own"]},
    "home_day": {"*": ["own"]},
    "dinner": {"*": ["dinner", "family_day", "own"], "master": ["own"]},
    "wind_down": {"*": ["wind_down", "own"]},
    "bedtime": {"*": ["night", "own"]},
    "away": {"*": ["away", "own"]},
    "guests": {"*": ["guests", "own"], "master": ["own"]},
}
# The tablet's own RGB light (never a house light): a soft colour per mode, or None to leave it off.
WALL_LIGHT: dict[str, dict[str, Any] | None] = {
    "morning_rush": {"color": "#F2C94C", "level": 0.6, "pulse": False},
    "dinner": {"color": "#F2994A", "level": 0.7, "pulse": False},
    "wind_down": {"color": "#BB6BD9", "level": 0.25, "pulse": False},
    "bedtime": None, "away": None, "school_day": None, "home_day": None, "guests": None,
}
SET_ROLES = ("admin", "adult")
HIDDEN_ROLES = ("pending", "guest")

# What a manual mode's id or name says it is. Word boundaries, so "Workout" is not "out".
_MANUAL = (
    ("bedtime", re.compile(r"\b(good\s*night|night|bed(time)?|sleep)\b", re.I)),
    ("away", re.compile(r"\b(away|leav(e|ing)|vacation|holiday mode)\b", re.I)),
    ("guests", re.compile(r"\b(guests?|party|company)\b", re.I)),
    ("dinner", re.compile(r"\b(dinner|supper)\b", re.I)),
    ("morning_rush", re.compile(r"\b(morning|wake( up)?|good\s*morning)\b", re.I)),
)
_NO_SCHOOL = re.compile(r"\b(no school|school closed|schools? closed|snow day|winter break|spring break|fall break|"
                        r"thanksgiving break|christmas break|holiday break|teacher work(day| day)|in-?service|"
                        r"professional development|staff development|day off|vacation|break)\b", re.I)
_SCHOOL = re.compile(r"\b(first day of school|back to school|early (release|dismissal)|half day|school)\b", re.I)
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _hm(v: str | None, default: int) -> int:
    try:
        h, m = str(v).split(":")[:2]
        return int(h) * 60 + int(m)
    except (ValueError, AttributeError):
        return default


def clock(minutes: int) -> str:
    """'7:30 PM' for 1170."""
    minutes %= 1440
    h, m = divmod(minutes, 60)
    return f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def _between(m: int, start: int, end: int) -> bool:
    return start <= m < end if start <= end else (m >= start or m < end)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    d = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def usual_break(d: date) -> str | None:
    """The US school breaks most districts share, as a fallback when the board says nothing."""
    if (d.month == 12 and d.day >= 22) or (d.month == 1 and d.day <= 1):
        return "Winter break"
    thanks = _nth_weekday(d.year, 11, 3, 4)
    if thanks - timedelta(days=1) <= d <= thanks + timedelta(days=1):
        return "Thanksgiving break"
    if d.month == 7 or (d.month == 6 and d.day >= 20) or (d.month == 8 and d.day < 15):
        return "Summer break"
    fixed = {(7, 4): "Independence Day", (11, 11): "Veterans Day"}
    if (d.month, d.day) in fixed:
        return fixed[(d.month, d.day)]
    named = {_nth_weekday(d.year, 1, 0, 3): "Martin Luther King Jr. Day",
             _nth_weekday(d.year, 2, 0, 3): "Presidents' Day",
             _last_weekday(d.year, 5, 0): "Memorial Day", _nth_weekday(d.year, 9, 0, 1): "Labor Day"}
    return named.get(d)


def _near_break_edge(d: date) -> bool:
    return any(bool(usual_break(d + timedelta(days=k))) != bool(usual_break(d)) for k in (-3, -2, -1, 1, 2, 3))


def _in_ranges(d: date, ranges: list[str]) -> bool:
    iso = d.isoformat()
    for r in ranges:
        a, _, b = str(r).partition("..")
        if (b and a.strip() <= iso <= b.strip()) or (not b and a.strip() == iso):
            return True
    return False


def manual_kind(mode_id: str, name: str) -> str | None:
    """The house mode a manual mode stands for ("Goodnight" -> bedtime), or None."""
    text = f"{mode_id.replace('_', ' ')} {name}"
    for kind, rx in _MANUAL:
        if rx.search(text):
            return kind
    return None


class HouseMode:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self._cache: tuple[float, dict[str, Any]] | None = None
        self._task: asyncio.Task[None] | None = None
        self._asking: str | None = None
        self.last_id: str | None = None
        self._wall_ai: dict[str, dict[str, dict[str, str]]] = {}   # mode|day|screens -> room -> {screen, why}
        self._wall_asking: set[str] = set()

    @property
    def cfg(self) -> Any:
        return self.hub.config.house_mode

    # ---- life cycle -------------------------------------------------------------------------------------------

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception as exc:  # noqa: BLE001
                log.warning("house mode tick failed: %s", exc)
            await asyncio.sleep(TICK_S)

    async def tick(self, now: datetime | None = None) -> dict[str, Any]:
        """Work the mode out afresh; tell screens when it changed; ask the model about school when it's unclear."""
        self._cache = None
        self.hub.wall_kids.tick()
        cur = self.current(now)
        if cur["id"] != self.last_id:
            if self.last_id is not None:
                self._remember(cur)
                self.hub.bus.publish({"type": "house_mode", "data": self._public_core(cur)})
                self.hub.bus.publish({"type": "wall_screen", "data": {"reason": "house_mode"}})
            self.last_id = cur["id"]
        await self._maybe_ask_school(now or self.hub.policy.now())
        return cur

    # ---- the answer -------------------------------------------------------------------------------------------

    def current(self, now: datetime | None = None) -> dict[str, Any]:
        """The mode now, with why and effects. Cached for a few seconds; never raises."""
        if now is None and self._cache and time.time() - self._cache[0] < CACHE_S:
            return self._cache[1]
        n = now or self.hub.policy.now()
        try:
            out = self._compute(n)
        except Exception as exc:  # noqa: BLE001 - a screen must still build
            log.warning("house mode failed, using home day: %s", exc)
            out = self._shape("home_day", "The hub couldn't work the mode out", "auto", n)
        if now is None:
            self._cache = (time.time(), out)
        return out

    def _compute(self, n: datetime) -> dict[str, Any]:
        if not self.cfg.enabled:
            return self._shape("home_day", "House mode is switched off", "auto", n, nxt=False)
        ov = self._override(n)
        if ov:
            return self._shape(ov["mode"], ov["why"], ov["source"], n, until=ov.get("until"), by=ov.get("by"),
                               manual=ov.get("manual"))
        home = self._someone_home()
        if home is False:
            trip = self._trip_now()
            why = f"Everyone's out: {trip}" if trip else "Everyone's out"
            return self._shape("away", why, "auto", n)
        guest = self._guest_pass(n.timestamp())
        if guest:
            return self._shape("guests", f"Guest pass for {guest['name']} until {clock(_mins(guest['until'], n))}",
                               "auto", n, until=guest["until"])
        call = self._dinner_call(n.timestamp())
        if call:
            return self._shape("dinner", f"{call} called everyone to dinner", "auto", n)
        mode, why = self.scheduled(n)
        return self._shape(mode, why, "auto", n)

    def scheduled(self, n: datetime, school: tuple[bool, str] | None = None) -> tuple[str, str]:
        """The mode by the clock and the day alone (no presence, guests or picks)."""
        sm = self.hub.config.smart
        c = self.cfg
        m = n.hour * 60 + n.minute
        wake = _hm(sm.wake_time, 420)
        dinner = _hm(sm.dinner_time, 1095)
        kid_name, kid_bed = self._first_bedtime()
        house_bed = _hm(c.bedtime or sm.lockup_time, 1290)
        if kid_bed >= house_bed:
            kid_bed = house_bed - 30
        wind = kid_bed - c.wind_down_lead_min
        d_start, d_end = dinner - c.dinner_before_min, dinner + c.dinner_after_min
        if _between(m, house_bed, wake):
            return "bedtime", f"Lights out at {clock(house_bed)}, up at {clock(wake)}"
        if d_start <= m < d_end:
            return "dinner", f"Dinner is at {clock(dinner)}"
        if max(wind, d_end) <= m < house_bed:
            who = f"{kid_name}'s bedtime" if kid_name else "The kids' bedtime"
            return "wind_down", f"{who} is {clock(kid_bed)}"
        is_school, school_why = school if school is not None else self.school_day(n.date())
        out = _hm(c.out_the_door, 495)
        if is_school:
            if wake <= m < out:
                return "morning_rush", f"School day: out the door by {clock(out)}"
            if out <= m < _hm(c.school_out, 930):
                return "school_day", f"School until {clock(_hm(c.school_out, 930))}"
            return "home_day", "School's out"
        return "home_day", school_why

    def school_day(self, d: date) -> tuple[bool, str]:
        """Whether the kids have school on this day, and why, from the plain rules and today's model answer."""
        c = self.cfg
        if _in_ranges(d, c.no_school):
            return False, "No school today"
        if d.weekday() >= 5:
            return False, _WEEKDAYS[d.weekday()]
        today = self.hub.policy.now().date()
        events = self._all_day_titles() if d == today else []
        for t in events:
            if _NO_SCHOOL.search(t):
                return False, f"No school: {t}"
        asked = self.hub.db.kv_get(SCHOOL_KV)
        if isinstance(asked, dict) and asked.get("date") == d.isoformat() and isinstance(asked.get("school"), bool):
            said = asked.get("why") or ("School day" if asked["school"] else "No school")
            return bool(asked["school"]), str(said)[:80]
        for t in events:
            if _SCHOOL.search(t):
                return True, t
        brk = usual_break(d)
        if brk:
            return False, brk
        return True, "School day"

    # ---- facts ------------------------------------------------------------------------------------------------

    def _someone_home(self) -> bool | None:
        """True, False (everyone's out, as conservatively as the smart cards' rule), or None when unknown."""
        try:
            if getattr(self.hub.smart, "kids_online", False):
                return True
            if self.hub.alerts.nobody_home() or self.hub.kitchen._everyone_away():
                return False
            return True
        except Exception:  # noqa: BLE001
            return None

    def _first_bedtime(self) -> tuple[str | None, int]:
        """The first child's bedtime tonight. One rule for the house: hub/kidbedtime.py when it is there, else each
        child's own bedtime (household.bedtime: set on the iPhone, then smart.bedtimes, then child_policy)."""
        try:
            from . import kidbedtime  # type: ignore[attr-defined]

            kb = kidbedtime.house(self.hub, None)
            if isinstance(kb, dict) and kb.get("bedtime"):
                pid = kb.get("person_id")
                p = self.hub.db.person(pid) if pid else None
                return (str(p["name"]).split()[0] if p and p.get("name") else None), _hm(kb["bedtime"], 1230)
        except Exception:  # noqa: BLE001 - not merged yet, or failed: the household rule below
            pass
        best: tuple[str | None, int] | None = None
        try:
            for p in self.hub.db.people_with_role("child"):
                bt = self.hub.household.bedtime(p)
                if not bt or not bt.get("enabled"):
                    continue
                m = _hm(bt.get("time"), -1)
                if m >= 12 * 60 and (best is None or m < best[1]):
                    best = (str(p.get("name") or "").split()[0] or None, m)
        except Exception:  # noqa: BLE001
            best = None
        if best is None:
            return None, _hm(self.hub.config.child_policy.bedtime, 1230)
        return best

    def _guest_pass(self, now: float) -> dict[str, Any] | None:
        try:
            row = self.hub.db.one("SELECT name, expires_at FROM guest_passes WHERE revoked_at IS NULL "
                                  "AND starts_at <= ? AND expires_at > ? ORDER BY expires_at DESC LIMIT 1", [now, now])
        except Exception:  # noqa: BLE001
            return None
        return {"name": row["name"], "until": float(row["expires_at"])} if row else None

    def _dinner_call(self, now: float) -> str | None:
        """Who pressed Dinner's ready in the last 45 minutes."""
        row = self.hub.db.kv_get("dinner.call")
        if not isinstance(row, dict) or now - float(row.get("at") or 0) > self.cfg.dinner_after_min * 60:
            return None
        return str(row.get("by_name") or "Someone")

    def _trip_now(self) -> str | None:
        for t in getattr(self.hub.smart, "trips", None) or []:
            if t.get("status") == "now":
                return str(t.get("title") or "a trip")
        return None

    def _all_day_titles(self) -> list[str]:
        out = []
        for e in getattr(self.hub.home, "calendar", None) or []:
            start = str(e.get("start") or "")
            if e.get("all_day") or len(start) == 10:
                t = str(e.get("title") or e.get("summary") or "").strip()
                if t:
                    out.append(t[:80])
        return out

    # ---- picking a mode ---------------------------------------------------------------------------------------

    def _override(self, n: datetime) -> dict[str, Any] | None:
        ov = self.hub.db.kv_get(OVERRIDE_KV)
        if not isinstance(ov, dict) or ov.get("mode") not in MODES:
            return None
        now = n.timestamp()
        until = ov.get("until")
        if until is not None and now >= float(until):
            self.hub.db.kv_set(OVERRIDE_KV, None)
            return None
        # "Away" picked by hand or by a manual mode ends when someone is home again.
        if ov["mode"] == "away" and until is None:
            if now - float(ov.get("at") or 0) > AWAY_CAP_S or (
                    now - float(ov.get("at") or 0) > 900 and self._someone_home() is True):
                self.hub.db.kv_set(OVERRIDE_KV, None)
                return None
        return ov

    def _until_for(self, mode: str, n: datetime, hours: float | None) -> float | None:
        if hours is not None:
            return n.timestamp() + max(0.25, min(float(hours), 24.0)) * 3600
        if mode == "bedtime":
            wake = _hm(self.hub.config.smart.wake_time, 420)
            t = n.replace(hour=wake // 60, minute=wake % 60, second=0, microsecond=0)
            if t <= n:
                t += timedelta(days=1)
            return t.timestamp()
        if mode == "away":
            return None
        return n.timestamp() + float(self.cfg.override_hours) * 3600

    def can_set(self, s: "Subject") -> bool:
        return s.role in SET_ROLES and not getattr(s, "tv", False)

    def set(self, s: "Subject", mode: str, hours: float | None = None, *, who: str | None = None,
            device_id: str | None = None) -> dict[str, Any]:
        """A grown-up picks a mode ("auto" goes back to working it out)."""
        if mode == "auto":
            self.hub.db.kv_set(OVERRIDE_KV, None)
            detail = "auto"
        else:
            if mode not in MODES:
                raise ValueError("unknown mode")
            n = self.hub.policy.now()
            until = self._until_for(mode, n, hours)
            name = who or "Someone"
            self.hub.db.kv_set(OVERRIDE_KV, {"mode": mode, "at": n.timestamp(), "until": until, "source": "set",
                                             "by": name, "why": f"{name} picked {MODES[mode]['name']}"})
            detail = mode
        self.hub.db.log("house_mode.set", "ok", person_id=s.person_id, device_id=device_id, target=detail)
        return self._changed()

    def note_manual(self, s: "Subject", mode_id: str, name: str, who: str | None = None) -> None:
        """A manual mode ran: when its name says what it is, the house mode follows it."""
        kind = manual_kind(mode_id, name)
        if not kind or not self.cfg.enabled:
            return
        n = self.hub.policy.now()
        by = who or "Someone"
        self.hub.db.kv_set(OVERRIDE_KV, {"mode": kind, "at": n.timestamp(), "until": self._until_for(kind, n, None),
                                         "source": "mode", "by": by, "manual": mode_id,
                                         "why": f"{by} ran {name}"})
        self._changed()

    def _changed(self) -> dict[str, Any]:
        self._cache = None
        cur = self.current()
        if cur["id"] != self.last_id:
            self._remember(cur)
            self.last_id = cur["id"]
            self.hub.bus.publish({"type": "wall_screen", "data": {"reason": "house_mode"}})
        self.hub.bus.publish({"type": "house_mode", "data": self._public_core(cur)})
        return cur

    def _remember(self, cur: dict[str, Any]) -> None:
        hist = self.hub.db.kv_get(HISTORY_KV)
        hist = hist if isinstance(hist, list) else []
        hist.append({"at": time.time(), "id": cur["id"], "why": cur["why"], "source": cur["source"]})
        self.hub.db.kv_set(HISTORY_KV, hist[-30:])

    def history(self) -> list[dict[str, Any]]:
        hist = self.hub.db.kv_get(HISTORY_KV)
        tz = self.hub.policy.tz
        return [{"at": _iso(h["at"], tz), "id": h["id"], "name": MODES.get(h["id"], {}).get("name", h["id"]),
                 "why": h.get("why"), "source": h.get("source")}
                for h in reversed(hist if isinstance(hist, list) else [])][:30]

    # ---- shapes -----------------------------------------------------------------------------------------------

    def _shape(self, mode: str, why: str, source: str, n: datetime, *, until: float | None = None,
               by: str | None = None, manual: str | None = None, nxt: bool = True) -> dict[str, Any]:
        spec = MODES[mode]
        out: dict[str, Any] = {"id": mode, "name": spec["name"], "symbol": spec["symbol"], "why": why[:90],
                               "source": source, "by": by, "manual_mode": manual,
                               "until": _iso(until, n.tzinfo) if until else None, "next": None,
                               "effects": spec["effects"]}
        if nxt and source == "auto" and mode not in ("away", "guests"):
            out["next"] = self._next(n, mode)
        return out

    def _next(self, n: datetime, mode: str) -> dict[str, Any] | None:
        """When the clock moves the house on next (within 18 hours)."""
        school = {n.date(): self.school_day(n.date())}
        t = n.replace(second=0, microsecond=0)
        t += timedelta(minutes=5 - t.minute % 5)
        for _ in range(18 * 12):
            day = t.date()
            if day not in school:
                school[day] = self.school_day(day)
            m, _why = self.scheduled(t, school[day])
            if m != mode:
                return {"id": m, "name": MODES[m]["name"], "at": t.isoformat(timespec="minutes"),
                        "clock": clock(t.hour * 60 + t.minute)}
            t += timedelta(minutes=5)
        return None

    @staticmethod
    def _public_core(cur: dict[str, Any]) -> dict[str, Any]:
        return {k: cur[k] for k in ("id", "name", "symbol", "why", "source", "by", "until", "next")}

    def public(self, s: "Subject | None" = None) -> dict[str, Any] | None:
        """What a screen shows: the mode, why, until when, what's next; for a grown-up's phone, the choices and a
        suggested manual mode (never run by the hub). A guest's or a pending phone gets nothing: "Everyone's out"
        is not theirs to know."""
        if s is not None and s.role in HIDDEN_ROLES:
            return None
        cur = self.current()
        out = self._public_core(cur)
        if s is not None and self.can_set(s):
            out["can_set"] = True
            out["choices"] = [{"id": k, "name": v["name"], "symbol": v["symbol"]} for k, v in MODES.items()]
            sug = self._suggest(cur)
            if sug:
                out["suggest"] = sug
        return out

    def active_manual(self) -> str | None:
        cur = self.current()
        return cur.get("manual_mode") if cur.get("source") == "mode" else None

    def _suggest(self, cur: dict[str, Any]) -> dict[str, Any] | None:
        """One of the house's manual modes that fits this mode, offered as a tap (the person runs it)."""
        if cur["id"] not in ("bedtime", "away", "guests", "morning_rush") or cur.get("manual_mode"):
            return None
        modes = list(self.hub.config.modes)
        pick = None
        if cur["id"] == "bedtime" and self.hub.config.smart.goodnight_mode:
            pick = next((m for m in modes if m.id == self.hub.config.smart.goodnight_mode), None)
        pick = pick or next((m for m in modes if manual_kind(m.id, m.name) == cur["id"]), None)
        if pick is None:
            return None
        return {"mode_id": pick.id, "name": pick.name, "symbol": pick.symbol,
                "line": f"Run {pick.name}? The hub won't do it by itself."}

    # ---- wall tablets ----------------------------------------------------------------------------------------

    def wall_for(self, room: str | None, screens: list[dict[str, Any]], own: str | None = None) -> dict[str, Any]:
        """Which saved screen a wall tablet in `room` shows now, why, and its own light. `screens` are the saved
        screens [{id, name, room, tiles: [tile names]}]; `own` is the room's own screen id (default: the screen whose
        room is this room). The model's pick for this mode is used when there is one; else the plain rules. Never
        raises; never touches a house device."""
        cur = self.current()
        ids = {str(x.get("id")) for x in screens if x.get("id")}
        own = own or next((str(x["id"]) for x in screens if room and x.get("room") == room), None) \
            or ("default" if "default" in ids else (sorted(ids)[0] if ids else None))
        out = {"screen": own, "why": cur["why"], "by": "rules", "light": WALL_LIGHT.get(cur["id"]),
               "house_mode": self._public_core(cur)}
        try:
            key = self._wall_key(cur, screens)
            ai = self._wall_ai.get(key, {}).get(room or "")
            if ai and ai.get("screen") in ids:
                return {**out, "screen": ai["screen"], "why": ai.get("why") or cur["why"], "by": "ai"}
            prefs = WALL_PREFS.get(cur["id"], {})
            for sid in prefs.get(room or "", prefs.get("*", ["own"])):
                if sid == "own":
                    break
                if sid in ids:
                    name = next((x.get("name") for x in screens if x.get("id") == sid), sid)
                    out.update(screen=sid, why=f"{cur['name']}: {name}")
                    break
            self._wall_ask_soon(key, cur, screens)
        except Exception as exc:  # noqa: BLE001
            log.info("wall pick failed: %s", exc)
        return out

    def _wall_key(self, cur: dict[str, Any], screens: list[dict[str, Any]]) -> str:
        sig = ",".join(sorted(str(x.get("id")) for x in screens))
        return f"{cur['id']}|{self.hub.policy.now().date().isoformat()}|{sig}"

    def _wall_ask_soon(self, key: str, cur: dict[str, Any], screens: list[dict[str, Any]]) -> None:
        if key in self._wall_ai or key in self._wall_asking or len(screens) < 2:
            return
        brain = getattr(self.hub, "brain", None)
        if brain is None or not brain.cfg.enabled or not brain.has_key() or brain.paused:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._wall_asking.add(key)
        loop.create_task(self._wall_ask(key, cur, screens))

    async def _wall_ask(self, key: str, cur: dict[str, Any], screens: list[dict[str, Any]]) -> None:
        """One model call per mode change: which saved screen fits each room right now, in a few words why."""
        try:
            rooms = sorted({str(x["room"]) for x in screens if x.get("room")})
            ids = [str(x["id"]) for x in screens if x.get("id")]
            schema = {"type": "object", "properties": {"rooms": {"type": "array", "items": {
                "type": "object", "properties": {"room": {"type": "string"}, "screen": {"type": "string", "enum": ids},
                                                 "why": {"type": "string"}},
                "required": ["room", "screen", "why"], "additionalProperties": False}}},
                "required": ["rooms"], "additionalProperties": False}
            system = ("You choose which saved screen each family wall tablet shows, for the house mode right now. "
                      "Pick the screen whose tiles help the people in that room most at this moment: on school "
                      "mornings and at dinner the family's day (today, chores, dinner, who's home) beats the calm "
                      "everyday screen; at wind-down and bedtime pick the calmest; a bedroom keeps its own screen "
                      "unless there is a clear reason. On an ordinary day a room keeps its own screen; never give a "
                      "room another room's screen or the default one. why: under 8 plain words.")
            payload = {"mode": cur["name"], "why": cur["why"], "time": self.hub.policy.now().strftime("%A %H:%M"),
                       "rooms": rooms,
                       "screens": [{"id": x.get("id"), "name": x.get("name"), "room": x.get("room"),
                                    "tiles": list(x.get("tiles") or [])[:24]} for x in screens][:20]}
            thought = await self.hub.brain.router.think(system=system, payload=payload, schema=schema,
                                                        feature=WALL_JOB, tier="cheap", escalate=False,
                                                        max_tokens=400, trigger=f"wall:{cur['id']}")
            data = thought.data if isinstance(thought.data, dict) else {}
            picks = {str(r.get("room")): {"screen": str(r.get("screen")), "why": str(r.get("why") or "")[:60]}
                     for r in data.get("rooms") or [] if isinstance(r, dict) and r.get("screen") in ids}
            self._wall_ai = {k: v for k, v in self._wall_ai.items() if k.split("|")[1] == key.split("|")[1]}
            self._wall_ai[key] = picks
            if picks:
                self.hub.bus.publish({"type": "wall_screen", "data": {"reason": "house_mode"}})
        except Exception as exc:  # noqa: BLE001 - the rules' pick stands
            log.info("wall screen check failed: %s", exc)
            self._wall_ai.setdefault(key, {})
        finally:
            self._wall_asking.discard(key)

    # ---- the model, only when the board is unclear ------------------------------------------------------------

    def _unclear(self, d: date) -> bool:
        if d.weekday() >= 5 or _in_ranges(d, self.cfg.no_school):
            return False
        events = self._all_day_titles()
        if any(_NO_SCHOOL.search(t) for t in events):
            return False
        unknown = [t for t in events if not _SCHOOL.search(t)]
        return bool(unknown) or _near_break_edge(d)

    async def _maybe_ask_school(self, n: datetime) -> None:
        d = n.date()
        iso = d.isoformat()
        if not self.cfg.ai_tiebreak or self._asking == iso or not self._unclear(d):
            return
        asked = self.hub.db.kv_get(SCHOOL_KV)
        if isinstance(asked, dict) and asked.get("date") == iso:
            return
        brain = getattr(self.hub, "brain", None)
        if brain is None or not brain.cfg.enabled or not brain.has_key() or brain.paused:
            return
        self._asking = iso
        try:
            schema = {"type": "object", "properties": {"school": {"type": "boolean"}, "why": {"type": "string"}},
                      "required": ["school", "why"], "additionalProperties": False}
            system = ("You decide whether children in a US family have school today, for a home app. Use the family "
                      "calendar's all-day events and the date. Usual breaks are a hint, not a rule. Answer with "
                      "school true or false and why in under 8 plain words (e.g. \"Winter break on the board\").")
            payload = {"date": iso, "weekday": _WEEKDAYS[d.weekday()], "all_day_events": self._all_day_titles(),
                       "usual_break": usual_break(d)}
            thought = await brain.router.think(system=system, payload=payload, schema=schema, feature=JOB,
                                               tier="cheap", escalate=False, max_tokens=120,
                                               trigger=f"school:{iso}")
            data = thought.data
            if isinstance(data, dict) and isinstance(data.get("school"), bool):
                self.hub.db.kv_set(SCHOOL_KV, {"date": iso, "school": data["school"],
                                               "why": str(data.get("why") or "")[:60]})
                self._cache = None
        except Exception as exc:  # noqa: BLE001
            log.info("school day check failed: %s", exc)
        finally:
            self._asking = None


def _iso(ts: float | None, tz: Any = None) -> str | None:
    """In the house's own time zone, like `next.at` (the hub's container runs on UTC)."""
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), tz).isoformat(timespec="minutes")


def _mins(ts: float, n: datetime) -> int:
    t = datetime.fromtimestamp(ts, n.tzinfo)
    return t.hour * 60 + t.minute
