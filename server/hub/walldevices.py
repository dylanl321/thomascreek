"""One device in full on a wall tablet: how it is, what changed, its readings, its controls and its history (Dec 2026).

Three pages (hub/wallpages/devices.py serves them; the format is server/docs/wall.md, "Subpages"):

- `device:<entity id>`: controls, a history chart, and what else that device reports (battery, power, temperature).
- `room:<area id>`: everything in a room, and its temperature over time.
- `devices:`: what needs a look first, then every room. Its tabs are one kind of thing across the house, which is what a
  tile about that kind opens: `devices:lights`, `doors`, `climate`, `batteries`, `appliances`.

A device here is Home Assistant's device: a lock and its battery are one row, a power strip's four switches are four.
Old copies of the same sensor from a second integration are one row too.

`may` is the one rule for who sees what, and every page and link goes through it: only what is in a room that caller may
see; a child gets their own rooms' lights and temperatures; doors and movement need the right to see doors; cameras'
own sensors stay with the cameras. Reading any of this only reads: nothing here calls a service.

History comes from Home Assistant's recorder, which keeps about ten days. For a number over more than a day its
statistics are read instead (minutes or hours already averaged), so a week of a power meter isn't 100,000 rows, and a
month works. The tablets are slow, so every line is thinned here.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from .actions import can_dim
from .climate import RANGES as CLIMATE_RANGES
from .climate import _num, _ts
from .devsweep import ago
from .home import device_state, kind_for
from .policy import Subject, is_door_opener
from .smart import clock

log = logging.getLogger("hub.walldevices")

VIEWERS = ("admin", "adult", "child", "tablet", "guest")
RANGES = {**CLIMATE_RANGES, "30d": 30 * 86400}
RANGE_NAMES = {"6h": "6 hours", "24h": "Day", "3d": "3 days", "7d": "Week", "30d": "Month"}
DAY = "24h"
STATS_PERIOD = {"3d": "5minute", "7d": "hour", "30d": "hour"}

MAX_POINTS = 240           # a line on a tablet about 1,000 pixels wide
MAX_SPANS = 150
CACHE_S = 60.0
CHART_WAIT_S = 0.25        # a slower chart follows by itself (the `wall_page` event); the page never waits for it
RETRY_S = 15               # a history that failed is asked for again after this
OFFLINE_AFTER_S = 600      # a device that drops out for a minute needs nobody
LOW_BATTERY = 20
DIALS_MAX = 4              # with more thermostats than this the page is a list
MAX_READINGS = 12
MAX_ROOM_LINES = 4

CONTROLLED = ("lock", "garage", "climate", "light", "fan", "switch", "valve", "shower", "oven", "vacuum", "media",
              "speaker", "select")
ICONS = {"lock": "🔒", "garage": "🚗", "climate": "🌡️", "light": "💡", "fan": "🌀", "switch": "🔌", "valve": "💧",
         "shower": "🚿", "oven": "🍳", "vacuum": "🧹", "media": "📺", "speaker": "🔊", "select": "🎛️"}

# What a sensor measures: its word, its picture, and what "on" and "off" mean for one that is yes or no. In the order
# that decides which one stands for a device that is only sensors.
HAZARDS = {"moisture": ("Water", "💧", "Leak", "Dry"), "smoke": ("Smoke", "🔥", "Smoke", "Clear"),
           "gas": ("Gas", "⚠️", "Gas", "Clear"), "carbon_monoxide": ("Carbon monoxide", "⚠️", "Alarm", "Clear")}
CONTACTS = {"door": ("Door", "🚪", "Open", "Closed"), "window": ("Window", "🪟", "Open", "Closed"),
            "opening": ("Opening", "🚪", "Open", "Closed"), "garage_door": ("Garage door", "🚗", "Open", "Closed")}
MOVEMENT = {"motion": ("Movement", "🚶", "Movement", "Still"), "occupancy": ("Someone there", "🚶", "Someone", "Empty"),
            "presence": ("Someone there", "🚶", "Someone", "Empty")}
YES_NO: dict[str, tuple[str, str, str, str]] = {
    **HAZARDS, **CONTACTS, **MOVEMENT, "running": ("Running", "⚙️", "Running", "Stopped"),
    "problem": ("Problem", "⚠️", "Problem", "Fine"), "battery": ("Battery", "🪫", "Low", "Fine")}
NUMBERS: dict[str, tuple[str, str]] = {
    "temperature": ("Temperature", "🌡️"), "humidity": ("Humidity", "💧"), "moisture": ("Moisture", "🌱"),
    "power": ("Power", "⚡"), "energy": ("Energy", "⚡"), "illuminance": ("Light level", "☀️"),
    "carbon_dioxide": ("Carbon dioxide", "🌬️"), "pm25": ("Fine dust", "🌬️"), "water": ("Water", "🚰"),
    "battery": ("Battery", "🔋"), "signal_strength": ("Signal", "📶")}
CHILD_READINGS = ("temperature", "humidity", "battery")
NO_CHART = ("energy", "water")  # they only count up: a line of that says nothing
QUIET = ("battery", "signal_strength")  # read with the device they belong to; a chart is a press away

# How several integrations end a sensor's name; the row already says what it measures.
SENSOR_WORDS = re.compile(
    r"[\s_]*(window/door is open|open sensor|door sensor|contact sensor|(current |air )?(temperature|humidity)"
    r"|motion|occupancy|battery( level| percentage)?|sensor)$", re.I)
DOOR_LEFT = re.compile(r"\b(door|window|cabinet|closet)\b", re.I)
SWATCHES = (("Warm", "#ffb46b"), ("White", "#fff4e5"), ("Red", "#ff3b30"), ("Orange", "#ff9500"), ("Green", "#34c759"),
            ("Blue", "#0a84ff"), ("Purple", "#af52de"), ("Pink", "#ff5fa2"))
MODES = {"heat": "Heat", "cool": "Cool", "heat_cool": "Auto", "auto": "Auto", "off": "Off"}
# The subject whose colour the bar of a lamp, a fan or a plug has (server/docs/wall.md, "Subpages").
BAR_HUES = {"light": "light", "fan": "cool", "switch": "energy"}
DEAD = ("unavailable", "unknown", "", None)


HOUSE_TABS = {"all": "Rooms", "lights": "Lights", "doors": "Doors", "climate": "Climate", "cameras": "Cameras",
              "batteries": "Batteries", "appliances": "Appliances"}
HOUSE_ICONS = {"all": "🏠", "lights": "💡", "doors": "🚪", "climate": "🌡️", "cameras": "📷", "batteries": "🔋",
               "appliances": "🧺"}
NOTHING = {"lights": "No lights here", "doors": "No locks or garage doors here", "climate": "No room has a thermometer",
           "cameras": "No cameras are answering",
           "batteries": "Nothing in a room reports its battery", "appliances": "No appliance is answering"}


class DeviceError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ---------------------------------------------------------------- numbers and times in words

def number(v: float, unit: str | None, cls: str | None = None) -> str:
    """71.3 °F is "71°", 1234 W is "1,234 W", 0.42 kWh is "0.42 kWh"."""
    if unit in ("°F", "°C"):
        return f"{round(v)}°"
    size = abs(v)
    text = f"{v:,.0f}" if size >= 100 or v == int(v) else f"{v:,.1f}" if size >= 1 else \
        f"{v:.2f}".rstrip("0").rstrip(".")
    if text in ("-0", ""):
        text = "0"
    return f"{text}%" if unit == "%" else f"{text} {unit}" if unit else text


def lasted(seconds: float) -> str:
    m = int(seconds // 60)
    if m < 1:
        return "under a minute"
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h {m} min" if m and h < 10 else f"{h} h"
    return f"{h // 24} days"


# ---------------------------------------------------------------- shaping (pure: tested without a hub)

def thin(points: list[tuple[float, float | None]], start: float, end: float,
         most: int = MAX_POINTS) -> list[list[float | None]]:
    """At most about `most` points. Each stretch of time keeps its lowest and highest reading, so a kettle's short
    peak or a freezer door left open is still on the line. A gap stays a gap."""
    def out(ps: list[tuple[float, float | None]]) -> list[list[float | None]]:
        return [[round(t), None if v is None else round(v, 2)] for t, v in ps]

    if len(points) <= most:
        return out(points)
    width = (end - start) / (most // 2)
    kept: list[tuple[float, float | None]] = []
    bucket: list[tuple[float, float | None]] = []
    at = None

    def flush() -> None:
        real = [(t, v) for t, v in bucket if v is not None]
        if real:
            low, high = min(real, key=lambda p: p[1]), max(real, key=lambda p: p[1])
            kept.extend(sorted({low, high}))
        elif bucket and (not kept or kept[-1][1] is not None):
            kept.append(bucket[0])

    for p in points:
        k = int((p[0] - start) // width)
        if k != at:
            flush()
            bucket, at = [], k
        bucket.append(p)
    flush()
    return out(kept)


def readings(rows: list[dict[str, Any]], start: float, end: float) -> list[tuple[float, float | None]]:
    """A recorder's rows as (time, number); what isn't a number is a gap. The last reading holds until `end`."""
    out: list[tuple[float, float | None]] = []
    for r in rows:
        t = _ts(r.get("last_changed") or r.get("last_updated"))
        if t is None:
            continue
        v = _num(r.get("state"))
        if out and out[-1][1] == v:
            continue
        out.append((min(max(t, start), end), v))
    if out and out[-1][1] is not None and out[-1][0] < end:
        out.append((end, out[-1][1]))
    return out


def average(points: list[tuple[float, float | None]]) -> float | None:
    """By time, so a burst of readings doesn't count more than a quiet hour."""
    total = span = 0.0
    for (t, v), (u, _) in zip(points, points[1:], strict=False):
        if v is not None:
            total, span = total + v * (u - t), span + (u - t)
    if span:
        return total / span
    real = [v for _, v in points if v is not None]
    return sum(real) / len(real) if real else None


def runs(rows: list[dict[str, Any]], active: Callable[[str], bool], start: float, end: float) -> dict[str, Any]:
    """When something was on: `{runs: [[from, to]], gaps: [[from, to]], times, seconds, last}`. `times` counts what
    started inside the window; a drop-out in the middle of being on is not a new start."""
    on: list[list[float]] = []
    gaps: list[list[float]] = []
    times, last = 0, None
    before: bool | None = None  # on or off, before any gap
    now: str | None = None      # "on", "off" or "gap"
    for r in rows:
        t = _ts(r.get("last_changed") or r.get("last_updated"))
        if t is None:
            continue
        t = min(max(t, start), end)
        word = str(r.get("state") or "")
        what = "gap" if word in DEAD else "on" if active(word) else "off"
        if what == now:
            continue
        for lst, name in ((on, "on"), (gaps, "gap")):
            if now == name:
                lst[-1][1] = t
        if what == "on":
            on.append([t, end])
            if before is False:
                times += 1
                last = t
        elif what == "gap":
            gaps.append([t, end])
        if what != "gap":
            before = what == "on"
        now = what
    on = [r for r in on if r[1] > r[0]]
    return {"runs": on, "gaps": [g for g in gaps if g[1] - g[0] >= 60], "times": times, "last": last,
            "seconds": sum(b - a for a, b in on)}


def joined(spans: list[list[float]], start: float, end: float, most: int = MAX_SPANS) -> list[list[float]]:
    """Runs too close together to tell apart on the strip become one, until there are few enough to draw."""
    gap = (end - start) / 600
    out = spans
    while True:
        merged: list[list[float]] = []
        for a, b in out:
            if merged and a - merged[-1][1] <= gap:
                merged[-1][1] = max(b, merged[-1][1])
            else:
                merged.append([a, b])
        if len(merged) <= most:
            return [[round(a), round(b)] for a, b in merged]
        out, gap = merged, gap * 2


# ---------------------------------------------------------------- the pages

class WallDevices:
    def __init__(self, hub: Any):
        self.hub = hub
        self._kept: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
        self._reading: dict[tuple[str, str], asyncio.Task[dict[str, Any]]] = {}
        self._boot: tuple[float, float | None] = (0.0, None)

    # ------------------------------------------------------------ who sees what

    def _state(self, eid: str) -> dict[str, Any]:
        return self.hub.home.states.get(eid) or {}

    def _cls(self, eid: str) -> str | None:
        c = (self._state(eid).get("attributes") or {}).get("device_class")
        return str(c) if c else None

    def _known(self, eid: str) -> bool:
        """A sensor this page has words for."""
        c = self._cls(eid)
        return c in YES_NO if eid.startswith("binary_sensor.") else eid.startswith("sensor.") and c in NUMBERS

    def _of_camera(self, eid: str) -> bool:
        home = self.hub.home
        if (home.entity_meta.get(eid) or {}).get("platform") == "frigate":
            return True
        dev = home.ha_devices.get(home.entity_device.get(eid) or "") or {}
        return any(e.startswith("camera.") for e in dev.get("entities") or [])

    def may(self, s: Subject, eid: str) -> bool:
        """Whether this caller may read this one, now and in the past."""
        home = self.hub.home
        if s.tv or s.role not in VIEWERS or eid not in home.states:
            return False
        area = home.entity_area.get(eid)
        room = home.areas.get(area or "")
        if room is None or room.get("hidden") or not home.listed(eid, s) or home.setting_switch(eid):
            return False
        seen = home.visible_areas(s)
        if seen is not None and area not in seen:
            return False
        kind = kind_for(home.states[eid])
        if kind in CONTROLLED:
            return home.device(eid, s) is not None
        if not self._known(eid) or self._of_camera(eid):
            return False
        cls = self._cls(eid)
        if s.is_child_like:
            return eid.startswith("sensor.") and cls in CHILD_READINGS
        if eid.startswith("binary_sensor.") and (cls in CONTACTS or cls in MOVEMENT):
            return bool(self.hub.policy.has(s, "doors"))
        return True

    def ref(self, s: Subject, eid: str) -> str | None:
        """What a row about this device opens, or None where this caller may not open it."""
        return f"device:{eid}" if self.may(s, eid) else None

    def room_ref(self, s: Subject, area: str) -> str | None:
        seen = self.hub.home.visible_areas(s)
        room = self.hub.home.areas.get(area)
        return f"room:{area}" if room and not room.get("hidden") and (seen is None or area in seen) else None

    # ------------------------------------------------------------ words

    def name(self, eid: str) -> str:
        from .devnames import clean, needs_tidy, once

        raw = once(str((self._state(eid).get("attributes") or {}).get("friendly_name") or eid).strip())
        if not eid.startswith(("sensor.", "binary_sensor.")):
            return raw if " " in raw or "_" not in raw else clean(raw) or raw
        short = raw
        while (cut := SENSOR_WORDS.sub("", short).strip(" -:")) != short and cut:
            short = cut
        # "Exterior Cat Door Open Sensor" is the cat door; "Theos Closet Door Sensor" is the closet door.
        if short != raw and "door sensor" in raw.lower() and not DOOR_LEFT.search(short.split()[-1]):
            short += " door"
        return (clean(short, cut=False) if needs_tidy(short) else "") or short[:1].upper() + short[1:]

    def _measures(self, eid: str) -> str:
        c = self._cls(eid) or ""
        return (YES_NO[c] if eid.startswith("binary_sensor.") else NUMBERS[c])[0]

    def icon(self, eid: str) -> str:
        c = self._cls(eid) or ""
        if eid.startswith("binary_sensor."):
            return YES_NO.get(c, ("", "•"))[1]
        if eid.startswith("sensor."):
            return NUMBERS.get(c, ("", "•"))[1]
        st = self._state(eid)
        kind = kind_for(st) or ""
        return "🔓" if kind == "lock" and st.get("state") not in ("locked", *DEAD) else ICONS.get(kind, "•")

    def answering(self, eid: str) -> bool:
        return self._state(eid).get("state") not in DEAD

    def words(self, eid: str) -> tuple[str, str | None]:
        """How it is right now, and the tone of that."""
        st = self._state(eid)
        state, a = str(st.get("state") or ""), st.get("attributes") or {}
        if state in DEAD:
            return "Not answering", "warn"
        c = self._cls(eid) or ""
        if eid.startswith("binary_sensor."):
            on = state == "on"
            tone = "alert" if on and c in HAZARDS else "warn" if on and c in ("problem", "battery") else \
                "accent" if on else None
            return YES_NO.get(c, ("", "", "On", "Off"))[2 if on else 3], tone
        if eid.startswith("sensor."):
            v = _num(state)
            if v is None or not math.isfinite(v):
                return state, None
            low = c == "battery" and v <= LOW_BATTERY
            return number(v, a.get("unit_of_measurement"), c), ("alert" if v <= 10 else "warn") if low else None
        kind = kind_for(st) or ""
        d = device_state(kind, st)
        if kind == "lock":
            return state.replace("_", " ").capitalize(), None if state in ("locked", "locking") else "warn"
        if kind == "garage":
            return state.capitalize(), None if state == "closed" else "warn"
        if kind == "climate":
            now = d.get("current_temp")
            return (f"{round(now)}°" if now is not None else MODES.get(state, state.capitalize())), None
        if kind == "light" and d["on"]:
            return f"On, {d['brightness']}%" if d.get("brightness") else "On", "accent"
        if kind == "fan" and d["on"]:
            return f"On, {round(d['speed'])}%" if d.get("speed") else "On", "accent"
        if kind in ("light", "fan", "switch", "valve"):
            return ("On", "accent") if d["on"] else ("Off", None)
        if kind in ("media", "speaker"):
            return state.replace("_", " ").capitalize(), "accent" if state == "playing" else None
        return state.replace("_", " ").capitalize(), None

    def _climate_line(self, eid: str) -> str | None:
        """"Heating to 70°": what the thermostat is doing about it."""
        st = self._state(eid)
        a, mode = st.get("attributes") or {}, str(st.get("state"))
        if mode in DEAD:
            return None
        if mode == "off":
            return "Off"
        low, high, target = (_num(a.get(k)) for k in ("target_temp_low", "target_temp_high", "temperature"))
        aim = f"{round(low)}° to {round(high)}°" if low is not None and high is not None else \
            f"{round(target)}°" if target is not None else ""
        does = str(a.get("hvac_action") or "")
        if does in ("heating", "cooling"):
            to = low if does == "heating" else high
            to = to if to is not None else target
            return f"{does.capitalize()}{f' to {round(to)}°' if to is not None else ''}"
        return f"Holding {aim}" if aim else MODES.get(mode, mode.capitalize())

    def _now(self) -> datetime:
        return self.hub.policy.now()

    def when(self, ts: float) -> str:
        at, now = datetime.fromtimestamp(ts, self.hub.policy.tz), self._now()
        days = (now.date() - at.date()).days
        t = clock(at.hour * 60 + at.minute)
        if days <= 0:
            return t
        return f"yesterday, {t}" if days == 1 else f"{at:%A}, {t}" if days < 7 else f"{at:%B} {at.day}"

    def _started(self) -> float | None:
        """About when Home Assistant last started: nothing it holds changed before that, so a state dated then only says
        that it was read again."""
        read, at = self._boot
        if time.time() - read > 300:
            stamps = [t for st in self.hub.home.states.values() if (t := _ts(st.get("last_changed"))) is not None]
            at = min(stamps) if len(stamps) >= 100 else None
            self._boot = (time.time(), at)
        return at

    def changed(self, eid: str) -> float | None:
        """When it last changed, when that is known."""
        if not self.answering(eid) and (dead := self.hub.devsweep.since.get(eid)):
            return float(dead)
        t = _ts(self._state(eid).get("last_changed"))
        boot = self._started()
        return None if t is None or (boot is not None and t - boot < 300) else t

    # ------------------------------------------------------------ devices, one row each

    def _device_of(self, eid: str) -> str:
        return self.hub.home.entity_device.get(eid) or eid

    def _rank(self, eid: str) -> tuple[Any, ...]:
        """Which sensor stands for a device that is only sensors; one that answers comes first."""
        order = list(YES_NO)[:-1] if eid.startswith("binary_sensor.") else list(NUMBERS)
        c = self._cls(eid) or ""
        return (not self.answering(eid), eid.startswith("sensor."), order.index(c) if c in order else 99, len(eid), eid)

    def seen(self, s: Subject, area: str | None = None) -> list[str]:
        """Everything this caller may see, in one room or in all of them. A page works it out once: the house has
        thousands of entities."""
        return [e for e, room in self.hub.home.entity_area.items() if (area is None or room == area) and self.may(s, e)]

    def rows_of(self, seen: list[str]) -> list[str]:
        """The entity that stands for each device among these."""
        home = self.hub.home
        groups: dict[tuple[str, str], list[str]] = {}
        for eid in seen:
            groups.setdefault((home.entity_area[eid], self._device_of(eid)), []).append(eid)
        out: list[str] = []
        for (_room, _dev), ents in groups.items():
            controls = [e for e in ents if kind_for(home.states[e]) in CONTROLLED]
            main = [e for e in controls if not e.startswith("select.")]
            # A TV's or a light's choices belong to it; a device that is only a choice (a scene knob) is its own row.
            out += main or controls or [min(ents, key=self._rank)]
        # The same sensor through a second integration has the same name in the same room.
        once: dict[tuple[Any, ...], str] = {}
        for eid in sorted(out, key=self._rank):
            sensor = eid.startswith(("sensor.", "binary_sensor."))
            key = (home.entity_area[eid], self.name(eid).lower(), self._cls(eid)) if sensor else (eid,)
            once.setdefault(key, eid)
        return list(once.values())

    def siblings(self, s: Subject, eid: str) -> list[str]:
        """What else the same device reports: one of each kind, unless there are really several."""
        home = self.hub.home
        dev = home.ha_devices.get(home.entity_device.get(eid) or "") or {}
        got = [e for e in dev.get("entities") or [] if e != eid and self._known(e) and self.may(s, e)]
        out, seen = [], set()
        mine = (self._measures(eid), self.name(eid).lower()) if self._known(eid) else None
        for e in sorted(got, key=self._rank):
            key = (self._measures(e), self.name(e).lower())
            if key not in seen and key != mine:
                seen.add(key)
                out.append(e)
        return out[:MAX_READINGS]

    def _switch(self, s: Subject, eid: str) -> dict[str, Any] | None:
        """The one button on a row in a room: a lamp, a fan or a switch on or off, and a door, which asks twice before
        it opens. Everything else is on the device's own page."""
        kind = kind_for(self._state(eid))
        state = self._state(eid).get("state")
        if kind == "lock" and self.answering(eid):
            if state in ("locked", "locking"):
                return self._button(s, "Unlock", "lock.set", eid, {"locked": False}, "Tap again to unlock")
            return self._button(s, "Lock", "lock.set", eid, {"locked": True})
        if kind == "garage" and self.answering(eid):
            shut = state == "closed"
            return self._button(s, "Open" if shut else "Close", "garage.set", eid, {"open": shut},
                                f"Tap again to {'open' if shut else 'close'} it")
        if kind not in ("light", "fan", "switch") or not self.answering(eid) or is_door_opener(eid):
            return None
        on = self._state(eid).get("state") == "on"
        return self._button(s, "Turn off" if on else "Turn on", f"{kind}.set", eid, {"on": not on})

    def _button(self, s: Subject, title: str, action: str, eid: str | None, params: dict[str, Any],
                confirm: str | None = None) -> dict[str, Any] | None:
        b = self.hub.wall_tiles.cards._button(s, title, action, eid, params)
        return {**b, "confirm": confirm} if b and confirm else b

    def row(self, s: Subject, eid: str, *, where: bool = False, button: bool = False) -> dict[str, Any]:
        value, tone = self.words(eid)
        kind = kind_for(self._state(eid)) or ""
        sub = self._climate_line(eid) if kind == "climate" else None
        if sub is None and not self.answering(eid) and (since := self.changed(eid)):
            sub = f"Since {self.when(since)}"
        if where:
            room = (self.hub.home.areas.get(self.hub.home.entity_area.get(eid) or "") or {}).get("name")
            sub = " · ".join(x for x in (room, sub) if x) or None
        press = self._switch(s, eid) if button else None
        return {"icon": self.icon(eid), "name": self.name(eid), "value": value, "sub": sub, "tone": tone,
                "open": self.ref(s, eid), "buttons": [press] if press else []}

    # ------------------------------------------------------------ devices:

    def attention(self, s: Subject, seen: list[str], rows: list[str]) -> list[dict[str, Any]]:
        """What somebody should do something about, the most urgent first. Nothing for a child."""
        if s.is_child_like:
            return []
        out: list[dict[str, Any]] = []
        for eid in seen:
            if eid.startswith("binary_sensor.") and self._cls(eid) in HAZARDS and self._state(eid).get("state") == "on":
                out.append(self.row(s, eid, where=True))
        for x in self.hub.household.open_things():
            if x["kind"] == "lights" or not self.may(s, x["target"]):
                continue
            # Closing the garage moves something heavy with nobody looking: that is on its own page, on purpose.
            fix = None if x["kind"] == "garage" else self._button(s, x["fix"], x["action"], x["target"], x["params"])
            out.append({**self.row(s, x["target"], where=True), "tone": "warn", "buttons": [fix] if fix else []})
        now = time.time()
        quiet: dict[str, str] = {}
        for eid in rows:
            since = self.hub.devsweep.since.get(eid)
            if self._state(eid).get("state") == "unavailable" and since and now - since >= OFFLINE_AFTER_S:
                quiet.setdefault(self._device_of(eid), eid)
        for eid in sorted(quiet.values(), key=lambda e: self.hub.devsweep.since[e]):
            out.append({**self.row(s, eid, where=True), "value": f"Quiet for {ago(now - self.hub.devsweep.since[eid])}",
                        "buttons": []})
        # In this list a door may stand twice: left open, and with a low battery.
        out += [{**r, "name": f"{r['name']} battery"} for eid, _ in self._batteries(seen, low=True)
                for r in (self.row(s, eid, where=True),)]
        return out

    def _batteries(self, seen: list[str], low: bool = False) -> list[tuple[str, float]]:
        """Every battery in the house, the emptiest first; one a device."""
        best: dict[str, tuple[str, float]] = {}
        for eid in seen:
            if self._cls(eid) != "battery" or not self.answering(eid):
                continue
            v = _num(self._state(eid).get("state")) if eid.startswith("sensor.") else \
                (0.0 if self._state(eid).get("state") == "on" else 100.0)
            if v is None or (low and v > LOW_BATTERY):
                continue
            dev = self._device_of(eid)
            # A percentage says more than "low" from the same device.
            if dev not in best or (eid.startswith("sensor."), -v) > (best[dev][0].startswith("sensor."), -best[dev][1]):
                best[dev] = (eid, v)
        return sorted(best.values(), key=lambda x: (x[1], x[0]))

    def _temps(self, seen: list[str], rows: list[str]) -> list[str]:
        """Room temperatures: thermostats and sensors, not the inside of an oven or a light strip."""
        home = self.hub.home
        out = []
        for eid in rows + [e for e in seen if e.startswith("sensor.") and self._cls(e) == "temperature"]:
            st = home.states[eid]
            v = _num((st.get("attributes") or {}).get("current_temperature")) if kind_for(st) == "climate" else \
                _num(st.get("state")) if self._cls(eid) == "temperature" and eid.startswith("sensor.") else None
            others = (home.ha_devices.get(home.entity_device.get(eid) or "") or {}).get("entities") or []
            warm = any(e.startswith(("light.", "water_heater.", "climate.")) and e != eid for e in others)
            if v is not None and 30 <= v <= 110 and not warm and eid not in out \
                    and not self.hub.wall_tiles.heats_steam(eid):
                out.append(eid)
        return sorted(out, key=lambda e: (not e.startswith("climate."), self.name(e)))

    def _room_line(self, area: str, seen: list[str], rows: list[str]) -> dict[str, Any]:
        # Lights, fans and switches each by their name: "6 on" beside a bar that said "5 of 6 on" read as a mistake.
        kinds = [kind_for(self._state(e)) for e in rows if self._state(e).get("state") == "on"]
        on = ", ".join(f"{n} {k}{'s' if n != 1 else ''}" if k != "switch" else f"{n} switch{'es' if n != 1 else ''}"
                       for k in ("light", "fan", "switch") if (n := kinds.count(k)))
        quiet = sum(1 for e in rows if self._state(e).get("state") == "unavailable")
        temps = self._temps(seen, rows)
        said = [self.words(temps[0])[0]] if temps else []
        return {"icon": None, "name": self.hub.home.areas[area].get("name") or area,
                "value": " · ".join(said + ([f"{on} on"] if on else [])) or None,
                "sub": f"{len(rows)} device{'' if len(rows) == 1 else 's'}"
                       + (f", {quiet} not answering" if quiet else ""),
                "tone": None, "open": f"room:{area}", "buttons": []}

    async def house(self, s: Subject, tab: str | None) -> dict[str, Any]:
        self._household(s)
        seen = self.seen(s)
        devices = self.rows_of(seen)
        kinds = {kind_for(self._state(e)) for e in devices}
        things = [] if s.is_child_like else self.hub.wall_tiles.cards.appliances(s, {})["card"].get("rows") or []
        # Only the tabs this caller has something in.
        have = {"all": True, "lights": "light" in kinds, "doors": bool(kinds & {"lock", "garage"}),
                "climate": bool(self._temps(seen, devices)), "batteries": bool(self._batteries(seen)),
                "appliances": bool(things),
                "cameras": not s.is_child_like and bool(self.hub.camera_sense.allowed_cameras(s))}
        tabs = [{"id": i, "title": n} for i, n in HOUSE_TABS.items() if have[i]]
        if tab and tab in HOUSE_TABS and not have[tab]:
            return {"title": HOUSE_TABS[tab], "refresh_s": 30, "tabs": [], "sections": [{"line": NOTHING[tab]}]}
        tab = tab if tab in HOUSE_TABS else "all"
        page: dict[str, Any] = {"title": "House" if tab == "all" else HOUSE_TABS[tab], "icon": HOUSE_ICONS[tab],
                                "refresh_s": 30, "tabs": tabs if len(tabs) > 1 else [], "tab": tab}
        if tab == "cameras":
            # The tablet draws the pictures; the rows are for an app that can't yet. Who sees which is the tile's rule.
            tile = await self.hub.wall_cameras.tile(
                s, {"tile": "cameras", "w": 12, "h": 8, "params": {"style": "one_big"}})
            rows = [{"name": c["name"], "value": c["seen"], "open": c["open"]} for c in tile["cameras"]]
            return {**page, "cameras": tile["cameras"], "lead": tile.get("lead"),
                    "sections": [_rows(rows, NOTHING[tab])]}
        if tab == "batteries":
            rows = [self.row(s, e, where=True) for e, _ in self._batteries(seen)]
            low = sum(1 for r in rows if r["tone"])
            page["sub"] = f"{low} low" if low else "Every battery is fine"
            page["sections"] = [_rows(rows, NOTHING[tab])]
            return page
        if tab == "climate":
            temps = self._temps(seen, devices)
            heat = [self.row(s, e, where=True) for e in temps if e.startswith("climate.")]
            rest = [self.row(s, e, where=True) for e in temps if not e.startswith("climate.")]
            page.update(self._plan(s, "heat"))
            dials = [(self.name(e), d) for e in temps if e.startswith("climate.") and (d := self.dial(s, e))]
            if len(dials) == len(heat) <= DIALS_MAX:
                page["sections"] = [{"title": n, "controls": d} for n, d in dials]
            else:
                page["sections"] = [{"title": "Thermostats", "card": {"rows": heat}}] if heat else []
            if rest:
                page["sections"].append({"title": "Rooms", "side": bool(heat), "on_plan": True, "card": {"rows": rest}})
            return page
        if tab == "appliances":
            page["sections"] = [_rows(things, NOTHING[tab])]
            return page
        if tab == "doors":
            doors = sorted((e for e in devices if kind_for(self._state(e)) in ("lock", "garage")), key=self.name)
            shut = self._contacts(seen, doors)
            page["sub"] = self._shut_line(doors, shut)
            page.update(self._plan(s, "doors"))
            # What stands open comes first: it is what one came for.
            cards = sorted((c for e in doors if (c := self.door(s, e))), key=lambda c: c["hue"] == "shut")
            left = [self.row(s, e) for e in doors if e not in {c["target"] for c in cards}]
            page["sections"] = ([{"controls": cards}] if cards else []) + ([{"card": {"rows": left}}] if left else [])
            if shut:
                page["sections"].append({"title": "Sensors", "side": True,
                                         "card": {"rows": [self.row(s, e, where=True) for e in shut]}})
            return page
        if tab == "lights":
            lit = sorted((e for e in devices if e.startswith("light.") and self._state(e).get("state") == "on"),
                         key=self.name)
            page["sub"] = f"{len(lit)} on" if lit else "Every light is off"
            page.update(self._plan(s, "light"))
            bars = self._lit_rooms(s, devices)
            page["sections"] = [{"title": "On now", "controls": bars} if bars else {"line": "Every light is off"}]
            if off := self._lights_off(s, lit):
                page["sections"].append({"card": {"buttons": [off]}})
            shining = {self.hub.home.entity_area[e] for e in lit}
            dim = {self.hub.home.entity_area[e] for e in devices if e.startswith("light.")} - shining
            dark = [{"name": x.get("name") or a, "open": f"room:{a}"}
                    for a, x in self.hub.home.areas.items() if a in dim]
            if dark:
                page["sections"].append({"title": "All off", "side": True, "on_plan": True, "card": {"rows": dark}})
            return page
        need = self.attention(s, seen, devices)
        rooms: list[dict[str, Any]] = []
        for area in self.hub.home.areas:
            here = [e for e in seen if self.hub.home.entity_area[e] == area]
            if here:
                rooms.append(self._room_line(area, here, [e for e in devices if self.hub.home.entity_area[e] == area]))
        older = len(self.hub.devsweep.causes()) if not s.is_child_like else 0
        first = _rows(need, "Everything answers, and nothing was left open", title="Needs a look")
        if older:
            first["line"] = (f"{first['line']}. " if "line" in first else "") + (
                             f"{older} older problem{'' if older == 1 else 's'}: see House upkeep in the "
                             "Thomas Creek app on a phone")
        page["sub"] = f"{len(need)} to look at" if need else "All is well"
        bars = self._lit_rooms(s, devices)
        lights = [{"title": "Lights on", "controls": bars}] if bars else []
        page["sections"] = ([] if s.is_child_like else [first]) + lights + [
            {**_rows(rooms, "No room has a device yet", title="Rooms"), "side": True, "on_plan": True}]
        page.update(self._plan(s, "all"))
        return page

    def _lit_rooms(self, s: Subject, devices: list[str]) -> list[dict[str, Any]]:
        """Every room with a light on, as one bar each."""
        of: dict[str, list[str]] = {}
        for e in devices:
            if e.startswith("light."):
                of.setdefault(self.hub.home.entity_area[e], []).append(e)
        return [c for a, x in self.hub.home.areas.items()
                if any(self._state(e).get("state") == "on" for e in of.get(a, []))
                if (c := self.together(s, a, of[a], str(x.get("name") or a), f"room:{a}"))]

    def _lights_off(self, s: Subject, lit: list[str]) -> dict[str, Any] | None:
        if len(lit) < 2:
            return None  # its own button does that
        steps = [{"action": "light.set", "target": e, "params": {"on": False}} for e in lit]
        return self._button(s, "All off", "steps.run", None, {"label": "Lights off", "steps": steps})

    # ------------------------------------------------------------ room:

    async def room(self, s: Subject, area: str, tab: str | None, rng: str | None) -> dict[str, Any]:
        self._household(s)
        home = self.hub.home
        seen = self.seen(s, area) if area in home.areas else []
        scenes = home.scenes(area, s) if seen or (home.visible_areas(s) is None and area in home.areas) else []
        if not seen and not scenes:
            raise DeviceError(404, "not_found", "That room has nothing to show here")
        rows = self.rows_of(seen)
        temps = self._temps(seen, rows)
        facts = [e for e in rows if not self._controlled(e)]
        # What can be set comes first and alone; what is only measured is a tab away.
        # A room with nothing to set is its sensors.
        apart = len(facts) if len(facts) < len(rows) else 0
        tabs = [{"id": "now", "title": "Now"}] + ([{"id": "history", "title": "Temperature"}] if temps else []) + (
            [{"id": "sensors", "title": "Sensors"}] if apart else [])
        page: dict[str, Any] = {"title": home.areas[area].get("name") or area, "refresh_s": 15, "tabs": tabs,
                                "tab": tab if tab in [t["id"] for t in tabs] else "now",
                                "sub": self._room_line(area, seen, rows)["value"], **self._plan(s, "all", area)}
        if page["tab"] == "history":
            page["sections"] = [{"title": "Temperature",
                                  "chart": await self._chart(f"room:{area}", temps[:MAX_ROOM_LINES], rng)}]
            return page
        sensors = [self.row(s, e) for e in sorted(facts, key=self.name)]
        if page["tab"] == "sensors":
            page["sections"] = [{"card": {"rows": sensors}}]
            return page
        place = {e: i for i, e in enumerate(home.layout.order(area, [e for e in rows if self._controlled(e)]))}
        controlled = sorted((e for e in rows if self._controlled(e)), key=lambda e: place.get(e, 999))
        lights = [e for e in controlled if e.startswith("light.")]
        plugs = [e for e in controlled if e.startswith(("fan.", "switch."))]
        lamps = [c for e in lights if (c := self.lamp(s, e))]
        toggles = [c for e in plugs if (c := self.lamp(s, e))]
        # On the room's own page the room goes without saying, so what tells two lamps apart comes first.
        own = str(home.areas[area].get("name") or area)
        brief = [self.hub.wall_map._short(c["title"], own) for c in lamps + toggles]
        for c, short in zip(lamps + toggles, brief, strict=True):
            if brief.count(short) == 1:
                c["title"] = short
        doors = [c for e in controlled if (c := self.door(s, e))]
        heat = {e: d for e in controlled if e.startswith("climate.") and (d := self.dial(s, e))}
        done = {c["target"] for c in lamps + toggles + doors} | set(heat)
        beside = bool(lamps or toggles)
        # The narrow column has no room for a name, a state and a button: there the row opens the device instead.
        others = [self.row(s, e, button=not beside) for e in controlled if e not in done]
        buttons = [b for x in scenes if (b := self._button(s, x["name"], "scene.run", x["id"], {}))]
        whole = self.together(s, area, lights, "All lights") if len(lamps) > 1 else None
        # The bar over all of them turns them off as well.
        dark = None if whole else self._lights_off(s, [e for e in lights if self._state(e).get("state") == "on"])
        off = [dark] if dark else []
        if self.hub.wall_map.allowed(s) and area in self.hub.wall_map._areas(s):
            off.append({"title": "See it in 3D", "icon": "🏠", "open": f"map:{area}"})
        page["sections"] = []
        if whole:
            lamps.insert(0, whole)
        if lamps:
            page["sections"].append({"title": "Lights", "controls": lamps})
        if buttons or off:
            page["sections"].append({"card": {"buttons": buttons + off}})
        for d in heat.values():
            page["sections"].append({"title": "Heating", "controls": d})
        if doors:
            page["sections"].append({"title": "Doors", "controls": doors})
        if toggles:
            page["sections"].append({"title": "Switches", "controls": toggles})
        if others:
            page["sections"].append({"title": "Also here", "side": beside, "card": {"rows": others}})
        if sensors and not apart:
            page["sections"].append({"title": "Sensors", "card": {"rows": sensors}})
        return page

    def lamp(self, s: Subject, eid: str) -> dict[str, Any] | None:
        """A light, fan or switch as one control: its level where it can be dimmed (all the way down is off), else on or
        off."""
        own = {c["id"]: c for c in self.controls(s, eid)}
        c = own.get("brightness") or own.get("speed") or own.get("on")
        if c is None:
            return None
        more = {"min": 0} if c["id"] == "brightness" else {}
        return {**c, **more, "id": eid, "title": self.name(eid), "icon": self.icon(eid), "open": self.ref(s, eid)}

    def _contacts(self, seen: list[str], doors: list[str]) -> list[str]:
        """The sensor that speaks for each door and window, the open ones first. As on the map
        (WallMap._things): one seen through two integrations is open when either says so. What a lock or garage door
        already says is left out."""
        home = self.hub.home
        same: dict[tuple[str, str], list[str]] = {}
        for e in seen:
            if e.startswith("binary_sensor.") and self._cls(e) in CONTACTS:
                same.setdefault((home.entity_area[e], self.name(e).lower()), []).append(e)
        says = [max(es, key=lambda e: (self.answering(e), self._state(e).get("state") == "on", -len(e), e))
                for es in same.values()]
        # A locked door can stand open all the same: its own sensor is left out only while it adds nothing.
        loose = {self._device_of(e): self.answering(e) and bool(self.words(e)[1]) for e in doors}
        called = {(home.entity_area[e], self.name(e).lower()) for e in doors if loose[self._device_of(e)]}
        out = [e for e in says if (home.entity_area[e], self.name(e).lower()) not in called and (
               (up := loose.get(self._device_of(e))) is None
               or (not up and self._state(e).get("state") == "on"))]
        return sorted(out, key=lambda e: (self._state(e).get("state") != "on", self.name(e)))

    def _shut_line(self, doors: list[str], contacts: list[str]) -> str:
        """The one line over the doors. It never says that all is shut while the drawing under it shows one open."""
        loose = [f"{self.name(e)} {self.words(e)[0].lower()}" for e in doors if self.answering(e) and self.words(e)[1]]
        loose += [f"{self.name(e)} open" for e in contacts if self._state(e).get("state") == "on"]
        quiet = sum(1 for e in doors if not self.answering(e))
        said = [loose[0] if len(loose) == 1 else f"{len(loose)} not shut"] if loose else []
        return " · ".join(said + ([f"{quiet} not answering"] if quiet else [])) or "All locked and closed"

    def door(self, s: Subject, eid: str) -> dict[str, Any] | None:
        """A lock or a garage door as one card to slide."""
        c = next((c for c in self.controls(s, eid) if c.get("look") == "slide"), None)
        return c and {**c, "id": eid, "title": self.name(eid), "icon": self.icon(eid), "open": self.ref(s, eid)}

    def dial(self, s: Subject, eid: str) -> list[dict[str, Any]]:
        """What a thermostat holds, one or both ends."""
        return [{**c, "id": f"{eid}.{c['id']}", "open": self.ref(s, eid)} for c in self.controls(s, eid)
                if c.get("look") == "dial"]

    def together(self, s: Subject, area: str, lights: list[str], title: str,
                 open: str | None = None) -> dict[str, Any] | None:
        """A room's lamps as one bar: as bright as those that are on are together."""
        there = [e for e in lights if self.answering(e)]
        lit = [e for e in there if self._state(e).get("state") == "on"]
        dims = [e for e in there if can_dim(self._state(e))]
        how = {"brightness": 50} if dims else {"on": True}
        if not there or self._button(s, title, "room.lights", area, how) is None:
            return None
        shine = [_num((self._state(e).get("attributes") or {}).get("brightness")) for e in lit]
        level = round(sum(v / 2.55 if v is not None else 100 for v in shine) / len(lit)) if lit else 0
        shades = [c for e in lit if (c := device_state("light", self._state(e)).get("color"))]
        out: dict[str, Any] = {
            "id": f"room.{area}", "title": title, "action": "room.lights", "target": area,
            "look": "lamp", "hue": "light",
            **({"state": f"{len(lit)} of {len(there)} on" if lit else "All off"} if len(there) > 1 else {}),
            "icon": "💡", "whole": True,
            **({"kind": "slider", "value": level, "param": "brightness", "min": 0, "max": 100, "step": 1, "unit": "%",
                "switch": "on"} if dims else {"kind": "toggle", "value": bool(lit), "param": "on"})}
        if shades and 2 * len(shades) >= len(lit):
            out["color"] = shades[0]
        return {**out, "open": open} if open else out

    def _plan(self, s: Subject, show: str, area: str | None = None) -> dict[str, Any]:
        """The floors beside the page, where this caller may see them."""
        if not self.hub.wall_map.allowed(s) or area and area not in self.hub.wall_map._areas(s):
            return {}
        return {"plan": {"show": show, **({"room": area} if area else {})}}

    def _controlled(self, eid: str) -> bool:
        return kind_for(self._state(eid)) in CONTROLLED

    # ------------------------------------------------------------ device:

    async def device(self, s: Subject, eid: str, rng: str | None) -> dict[str, Any]:
        self._household(s)
        if not self.may(s, eid):
            raise DeviceError(404, "not_found", "That device isn't in the house any more, or isn't for this tablet")
        value, tone = self.words(eid)
        climate = self._climate_line(eid) if eid.startswith("climate.") else None
        page: dict[str, Any] = {"title": self.name(eid), "icon": self.icon(eid), "refresh_s": 15,
                                "sub": (self.hub.home.areas.get(self.hub.home.entity_area[eid]) or {}).get("name"),
                                "sections": []}
        # It stands in its room, and the plan says of the house what this thing is about.
        about = {"climate": "heat", "lock": "doors", "cover": "doors", "light": "light"}.get(eid.split(".")[0], "all")
        page.update(self._plan(s, about, self.hub.home.entity_area[eid]))
        chart = await self._chart(f"device:{eid}", [eid], rng) if self.charted(eid) else None
        # One calm answer first: how it is, or the last thing it said and when.
        first: dict[str, Any] = {"big": value, "sub": climate, "tone": tone}
        if not self.answering(eid):
            since = self.changed(eid)
            first["sub"] = f"Since {self.when(since)}" if since else None
            lines = (chart or {}).get("series") or []
            heard = next(((t, v) for t, v in reversed(lines[0]["points"]) if v is not None), None) if lines else None
            if heard:
                unit = "°F" if (chart or {}).get("unit") == "°" else (chart or {}).get("unit")
                first.update(big=number(heard[1], unit), sub=f"Last heard {self.when(heard[0])}")
        page["sections"].append({"card": first})
        controls = self.controls(s, eid)
        # Its level is its switch as well: all the way down is off.
        if (one := self.lamp(s, eid)) and one["kind"] == "slider":
            controls = [{**one, "open": None}] + [c for c in controls if c["id"] not in ("on", "brightness", "speed")]
        if controls:
            page["sections"].append({"controls": controls, **({"title": "Set to", "side": True} if climate else {})})
        if chart:
            page["sections"].append({"title": chart.pop("found", None) or "History", "chart": chart})
        page["sections"].append({"title": "Details", "side": True, "card": {"rows": self.details(s, eid)}})
        return page

    def details(self, s: Subject, eid: str) -> list[dict[str, Any]]:
        home = self.hub.home
        rows: list[dict[str, Any]] = []
        if at := self.changed(eid):
            rows.append({"icon": "🕑", "name": "Last change" if self.answering(eid) else "Quiet since",
                         "value": self.when(at)})
        others = self.siblings(s, eid)
        for e in others:
            word, t = self.words(e)
            same = self._measures(e) in [self._measures(x) for x in others if x != e]
            rows.append({"icon": self.icon(e), "name": self.name(e) if same else self._measures(e), "value": word,
                         "tone": t, "open": self.ref(s, e)})
        area = home.entity_area[eid]
        rows.append({"icon": "🏠", "name": "Room", "value": home.areas[area].get("name") or area,
                     "open": f"room:{area}"})
        dev = home.ha_devices.get(home.entity_device.get(eid) or "") or {}
        if not s.is_child_like and (made := " ".join(str(dev[k]) for k in ("manufacturer", "model") if dev.get(k))):
            rows.append({"icon": "🏷️", "name": "Made by", "value": made[:60]})
        if not self.answering(eid):
            rows.append({"icon": "💡", "name": "Check that it has power and is on the Wi-Fi",
                         "sub": "It comes back by itself once it answers"})
        return rows

    def controls(self, s: Subject, eid: str) -> list[dict[str, Any]]:
        """Only what the hub would do for this caller, and what this device can do. Locks and garage doors ask twice."""
        st = self._state(eid)
        kind, a = kind_for(st), st.get("attributes") or {}
        there = self.answering(eid)
        out: list[dict[str, Any]] = []

        def add(what: str, how: str, title: str, value: Any, action: str, param: str, probe: Any,
                params: dict[str, Any] | None = None, **more: Any) -> None:
            if there and self._button(s, title, action, eid, {**(params or {}), param: probe}) is None:
                return
            out.append({"id": what, "kind": how, "title": title, "value": value, "action": action, "target": eid,
                        "param": param, "params": params or {},
                        **{k: v for k, v in more.items() if v is not None}, **({} if there else {"available": False})})

        on = st.get("state") == "on"
        bar: dict[str, Any] = {"look": "lamp", "hue": BAR_HUES.get(kind or "")}
        if kind in ("light", "fan", "switch") and not is_door_opener(eid):
            if kind == "light" and on:
                bar["color"] = device_state(kind, st).get("color")
            add("on", "toggle", "On", on, f"{kind}.set", "on", True, **bar)
        if kind == "light":
            modes = [str(m) for m in a.get("supported_color_modes") or []]
            if can_dim(st):
                bright = _num(a.get("brightness"))
                add("brightness", "slider", "Brightness", round(bright / 2.55) if on and bright is not None else 0,
                    "light.set", "brightness", 50, {"on": True}, min=1, max=100, step=1, unit="%", switch="on", **bar)
            if any(m in ("hs", "rgb", "rgbw", "rgbww", "xy") for m in modes):
                add("color", "choice", "Color", None, "light.set", "color", "#ffffff", {"on": True},
                    options=[{"id": c, "title": t, "color": c} for t, c in SWATCHES])
        elif kind == "fan" and a.get("percentage") is not None:
            add("speed", "slider", "Speed", round(_num(a["percentage"]) or 0), "fan.set", "speed", 50, min=0, max=100,
                step=max(1, round(_num(a.get("percentage_step")) or 1)), unit="%", switch="on", **bar)
        elif kind == "climate" and not self.hub.wall_tiles.heats_steam(eid):
            mode = str(st.get("state"))
            low, high, target = (_num(a.get(k)) for k in ("target_temp_low", "target_temp_high", "temperature"))
            lo, hi = _num(a.get("min_temp")) or 45, _num(a.get("max_temp")) or 95
            step = _num(a.get("target_temp_step")) or 1
            does = str(a.get("hvac_action") or "")
            dial: dict[str, Any] = {"look": "dial", "now": _num(a.get("current_temperature")),
                                    "state": self._climate_line(eid)}
            if mode != "off" and low is not None and high is not None:
                # Home Assistant takes both ends in one call: each stepper carries the other as it is now.
                add("heat_to", "stepper", "Heat to", low, "climate.set", "target_low", low, {"target_high": high},
                    min=lo, max=high - 2, step=step, unit="°", hue="heat", busy=does == "heating" or None, **dial)
                add("cool_to", "stepper", "Cool to", high, "climate.set", "target_high", high, {"target_low": low},
                    min=low + 2, max=hi, step=step, unit="°", hue="cool", busy=does == "cooling" or None, **dial)
            elif mode != "off" and target is not None:
                add("target", "stepper", "Set to", target, "climate.set", "target_temp", target, min=lo, max=hi,
                    step=step, unit="°", hue="cool" if mode == "cool" else "heat",
                    busy=does in ("heating", "cooling") or None, **dial)
            offered = [m for m in a.get("hvac_modes") or [] if m in MODES]
            if len(offered) > 1:
                add("mode", "choice", "Mode", mode, "climate.set", "hvac", offered[0],
                    options=[{"id": m, "title": MODES[m]} for m in offered])
        elif kind == "lock":
            locked = st.get("state") == "locked"
            add("locked", "toggle", "Locked", locked, "lock.set", "locked", not locked,
                confirm="Tap again to unlock" if locked else None, look="slide", hue="shut" if locked else "open",
                state=self.words(eid)[0], slide="Slide to unlock" if locked else None, press=None if locked else "Lock")
        elif kind == "garage":
            is_open = st.get("state") in ("open", "opening")
            add("open", "toggle", "Open", is_open, "garage.set", "open", not is_open,
                confirm="Tap again to close it" if is_open else "Tap again to open it", look="slide",
                hue="open" if is_open else "shut", state=self.words(eid)[0],
                slide="Slide to close" if is_open else "Slide to open")
        elif kind == "select":
            options = [str(x) for x in a.get("options") or []]
            if 1 < len(options) <= 12:
                add("option", "choice", "Choice", st.get("state"), "select.set", "option", options[0],
                    options=[{"id": o, "title": o} for o in options])
        return out

    # ------------------------------------------------------------ history

    def charted(self, eid: str) -> bool:
        c = self._cls(eid)
        if eid.startswith("sensor."):
            return c not in NO_CHART and _num(self._state(eid).get("state")) is not None or not self.answering(eid)
        return kind_for(self._state(eid)) not in ("select", "oven", "shower")

    def ranges(self, eids: list[str]) -> list[str]:
        if all(e.startswith("sensor.") and self._averaged(e) for e in eids) and self.hub.ha_ws.ready:
            return list(RANGES)
        return list(CLIMATE_RANGES)

    def _averaged(self, eid: str) -> bool:
        """Home Assistant keeps this sensor's averages for good."""
        return (self._state(eid).get("attributes") or {}).get("state_class") == "measurement"

    async def _chart(self, ref: str, eids: list[str], rng: str | None) -> dict[str, Any]:
        offered = self.ranges(eids)
        rng = rng if rng in offered else DAY
        now = time.time()
        for k in [k for k, (at, _) in self._kept.items() if now - at > 10 * CACHE_S]:
            del self._kept[k]
        key = (",".join(eids) + "|" + ref.split(":", 1)[0], rng)
        kept = self._kept.get(key)
        ranges = {"ranges": [{"id": r, "title": RANGE_NAMES[r]} for r in offered], "range": rng}
        if kept and now - kept[0] < CACHE_S:
            return {**kept[1], **ranges}
        task = self._reading.get(key)
        if task is None:
            async def read() -> dict[str, Any]:
                try:
                    chart = await self._read(eids, rng, alone=ref.startswith("device:"))
                    good_for = CACHE_S
                except Exception as exc:  # noqa: BLE001  the page stands without its chart, and says why
                    log.info("history of %d devices failed: %s", len(eids), type(exc).__name__)
                    # An older chart beats none. Kept a moment either way, or every open tablet would ask at once.
                    chart = kept[1] if kept else {
                        "from": round(now - RANGES[rng]), "to": round(now), "series": [],
                        "line": "The history isn't answering. Trying again."}
                    good_for = RETRY_S
                self._kept[key] = (time.time() - CACHE_S + good_for, chart)
                return chart
            task = self._reading[key] = asyncio.create_task(read())
            task.add_done_callback(lambda _t: self._reading.pop(key, None))
        done, _ = await asyncio.wait({task}, timeout=CHART_WAIT_S)
        if done:
            return {**task.result(), **ranges}
        task.add_done_callback(lambda _t: self.hub.wall_pages.changed(ref))
        if kept:
            return {**kept[1], **ranges}
        return {"from": round(now - RANGES[rng]), "to": round(now), "series": [], "line": "Reading the history",
                **ranges}

    async def _read(self, eids: list[str], rng: str, alone: bool) -> dict[str, Any]:
        end = time.time()
        start = end - RANGES[rng]
        frame: dict[str, Any] = {"from": round(start), "to": round(end)}
        if alone and eids[0].startswith("climate."):
            return {**frame, **await self._climate(eids[0], rng)}
        if alone and not eids[0].startswith("sensor."):
            return {**frame, **self._strip(eids[0], await self._recorded(eids[0], start, end), start, end)}
        lines = await asyncio.gather(*(self._line(e, rng, start, end) for e in eids))
        unit = (self._state(eids[0]).get("attributes") or {}).get("unit_of_measurement") or \
            (self._state(eids[0]).get("attributes") or {}).get("temperature_unit") or \
            ("°F" if eids[0].startswith("climate.") else None)
        series = [{"name": self._measures(e) if alone else self.name(e), "points": thin(ps, start, end)}
                  for e, ps in zip(eids, lines, strict=True) if any(v is not None for _, v in ps)]
        out = {**frame, "unit": "°" if unit in ("°F", "°C") else unit, "series": series}
        if not series:
            return {**out, "line": "Nothing was recorded in that time"}
        if alone:
            real = [v for _, v in lines[0] if v is not None]
            mean = average(lines[0])
            low, high = number(min(real), unit), number(max(real), unit)
            out["found"] = f"Steady at {low}" if low == high else f"Between {low} and {high}"
            out["stats"] = [{"name": n, "value": number(v, unit)} for n, v in
                            (("Lowest", min(real)), ("Average", mean), ("Highest", max(real))) if v is not None]
        return out

    async def _recorded(self, eid: str, start: float, end: float) -> list[dict[str, Any]]:
        iso = lambda ts: datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()  # noqa: E731
        raw = await self.hub.ha.get_json(f"/api/history/period/{iso(start)}", params={
            "filter_entity_id": eid, "end_time": iso(end), "minimal_response": "", "no_attributes": ""})
        return next((lst for lst in raw or [] if lst and lst[0].get("entity_id") == eid), [])

    async def _line(self, eid: str, rng: str, start: float, end: float) -> list[tuple[float, float | None]]:
        if eid.startswith("climate."):
            got = await self.hub.climate.history(eid, rng if rng in CLIMATE_RANGES else "7d")
            return [(p["t"], p["temp"]) for p in got["points"]]
        if rng in STATS_PERIOD and self._averaged(eid) and self.hub.ha_ws.ready:
            points = await self._statistics(eid, STATS_PERIOD[rng], start, end)
            if points or rng not in CLIMATE_RANGES:
                return points
        return readings(await self._recorded(eid, start, end), start, end)

    async def _statistics(self, eid: str, period: str, start: float, end: float) -> list[tuple[float, float | None]]:
        got = await self.hub.ha_ws.request({
            "type": "recorder/statistics_during_period", "statistic_ids": [eid], "period": period, "types": ["mean"],
            "start_time": datetime.fromtimestamp(start, tz=timezone.utc).isoformat(),
            "end_time": datetime.fromtimestamp(end, tz=timezone.utc).isoformat()})
        width = {"5minute": 300, "hour": 3600}[period]
        out: list[tuple[float, float | None]] = []
        for r in (got or {}).get(eid) or []:
            at, v = r.get("start"), _num(r.get("mean"))
            t = at / 1000 if isinstance(at, (int, float)) else _ts(at)
            if t is None or v is None:
                continue
            t += width / 2  # an average stands for the middle of its time
            if out and t - out[-1][0] > 2.5 * width:
                out.append((out[-1][0] + width, None))
            out.append((min(max(t, start), end), v))
        live = _num(self._state(eid).get("state"))
        if out and live is not None and end - out[-1][0] < 3 * 3600:
            out.append((end, live))
        return out

    async def _climate(self, eid: str, rng: str) -> dict[str, Any]:
        d = await self.hub.climate.history(eid, rng)
        start, end = d["start"], d["end"]
        points = [(p["t"], p["temp"]) for p in d["points"]]
        series: list[dict[str, Any]] = [{"name": "Room", "points": thin(points, start, end)}]
        for key, name in (("heat", "Heat to"), ("cool", "Cool to"), ("target", "Set to")):
            held = [(p["t"], p[key]) for p in d["setpoints"]]
            if any(v is not None for _, v in held):
                series.append({"name": name, "kind": "step", "dash": True,
                               "points": [[round(t), v] for t, v in held[-MAX_POINTS:]]})
        if d["outdoor"]:
            series.append({"name": "Outside", "points": thin(
                [(min(max(p["t"], start), end), p["temp"]) for p in d["outdoor"]], start, end)})
        spans = []
        for act, name in (("heating", "Heating"), ("cooling", "Cooling")):
            ran = [[r["start"], r["end"]] for r in d["runs"] if r["action"] == act]
            if ran:
                spans.append({"name": name, "items": [[a, b, name, "accent"] for a, b in joined(ran, start, end)]})
        m = d["summary"]
        stats: list[dict[str, Any]] = []
        found = []
        if m["temp_min"] is not None:
            stats.append({"name": "Room", "value": f"{round(m['temp_min'])}° to {round(m['temp_max'])}°"})
        for act, name in (("heating", "Heat ran"), ("cooling", "Cooling ran")):
            if m[f"{act}_s"]:
                stats.append({"name": name, "value": f"{lasted(m[f'{act}_s'])}, {_times(m[f'{act}_cycles'])}"})
                found.append(f"{name} {lasted(m[f'{act}_s'])}")
        out = {"unit": "°", "series": [x for x in series if any(p[1] is not None for p in x["points"])], "spans": spans,
               "stats": stats, "found": " and ".join(found) or ("Neither heat nor cooling ran" if d["reports_action"]
                                                                 else None)}
        return out if out["series"] else {**out, "line": "Nothing was recorded in that time"}

    def _strip(self, eid: str, rows: list[dict[str, Any]], start: float, end: float) -> dict[str, Any]:
        kind, c = kind_for(self._state(eid)), self._cls(eid) or ""
        active: Callable[[str], bool]
        if kind == "lock":
            word, again, active = "Unlocked", "Unlocked", lambda x: x not in ("locked", "locking")
        elif kind == "garage":
            word, again, active = "Open", "Opened", lambda x: x != "closed"
        elif kind in ("media", "speaker"):
            word, again, active = "Playing", "Started", lambda x: x == "playing"
        elif kind == "vacuum":
            word, again, active = "Cleaning", "Started", lambda x: x == "cleaning"
        elif eid.startswith("binary_sensor."):
            word, active = YES_NO[c][2], lambda x: x == "on"
            again = "Opened" if c in CONTACTS else "Seen" if c in MOVEMENT else "Happened"
        else:
            word, again, active = "On", "Turned on", lambda x: x not in ("off", "closed")
        if not rows:
            return {"series": [], "line": "Nothing was recorded in that time"}
        r = runs(rows, active, start, end)
        tone = "alert" if c in HAZARDS else "warn" if kind in ("lock", "garage") else "accent"
        items: list[list[Any]] = [[a, b, word, tone] for a, b in joined(r["runs"], start, end)]
        items += [[a, b, "Not answering", None] for a, b in joined(r["gaps"], start, end)]
        stats = [{"name": again, "value": _times(r["times"])}]
        if r["seconds"]:
            stats.append({"name": f"{word} for", "value": lasted(r["seconds"])})
        if r["last"]:
            stats.append({"name": "Last time", "value": self.when(r["last"])})
        found = f"{word} {lasted(r['seconds'])} in all" if r["seconds"] else f"Never {word.lower()}"
        return {"found": found, "series": [], "stats": stats,
                "spans": [{"name": word, "items": sorted(items, key=lambda i: i[0])}]}

    @staticmethod
    def _household(s: Subject) -> None:
        if s.tv or s.role not in VIEWERS:
            raise DeviceError(403, "forbidden", "Devices are for the household's own tablets and phones")


def _times(n: int) -> str:
    return "Not once" if n == 0 else "once" if n == 1 else "twice" if n == 2 else f"{n} times"


def _rows(rows: list[dict[str, Any]], none: str, title: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"title": title} if title else {}
    return {**out, "card": {"rows": rows}} if rows else {**out, "line": none}
