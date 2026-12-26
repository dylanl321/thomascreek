"""Hours in which a wall tablet's screen is off (Dec 26 2026).

Dylan: "Allow both on device and hub settings change for when the device should turn on and off like the ones in the
bedrooms so the screen isn't on all night. But can be touched to turn on and then turn off after several seconds".

One setting per tablet, kept here, changed on the tablet (the moon on its bottom bar opens the page `sleep:`) and on the
Wall tablets page. It reaches the tablet with its screen, so both always show the same. The tablet keeps the time by
itself: a hub that is away changes nothing. A tablet in a bedroom starts with the night off, every other one stays on
until somebody chooses. A child's tablet is set on the Wall tablets page only.
"""

from __future__ import annotations

import re
from typing import Any

from .policy import WALL_PLATFORM, Subject

KV = "wall.sleep"               # {device id: {on, from, to, wake_s}}
ACTION = "wall.sleep"
PAGE = "sleep:"
SINCE = (0, 9, 7)               # the first wall app that turns its screen off
DEFAULT = {"on": False, "from": "22:00", "to": "06:30", "wake_s": 10}
WAKE_MIN, WAKE_MAX = 5, 120
TIME_RE = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
BEDROOM_RE = re.compile(r"(^|_)(bed|bedroom|master|primary|nursery|guest_room)(_|$)")
NOT_BEDROOM_RE = re.compile(r"(^|_)(bath|bathroom|closet|hall|hallway)(_|$)")
FROM = [f"{h:02d}:{m:02d}" for h in (20, 21, 22, 23) for m in (0, 30)] + ["00:00"]
TO = [f"{h:02d}:{m:02d}" for h in (5, 6, 7, 8) for m in (0, 30)] + ["09:00"]
WAKE = [5, 10, 15, 30, 60]


class SleepError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def clock(at: str) -> str:
    """"22:00" as "10:00 PM"."""
    h, m = (int(x) for x in at.split(":"))
    return f"{h % 12 or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def check(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw.get("on"), bool):
        raise SleepError(400, "bad_params", "on is true or false")
    for k in ("from", "to"):
        if not isinstance(raw.get(k), str) or not TIME_RE.fullmatch(raw[k]):
            raise SleepError(400, "bad_params", "A time is HH:MM, from 00:00 to 23:59")
    if raw["from"] == raw["to"]:
        raise SleepError(400, "bad_params", "It can't go off and come on at the same time")
    try:
        wake = float(raw["wake_s"])
    except (KeyError, TypeError, ValueError):
        wake = 0.0
    if not WAKE_MIN <= wake <= WAKE_MAX:        # also false for a NaN
        raise SleepError(400, "bad_params", f"After a touch it stays lit for {WAKE_MIN} to {WAKE_MAX} seconds")
    return {"on": raw["on"], "from": raw["from"], "to": raw["to"], "wake_s": round(wake)}


def words(row: dict[str, Any]) -> str:
    if not row["on"]:
        return "Always on"
    return f"Off from {clock(row['from'])} to {clock(row['to'])}. A touch lights it for {row['wake_s']} seconds."


class WallSleep:
    def __init__(self, hub: Any):
        self.hub = hub

    def _device(self, device_id: str | None) -> dict[str, Any] | None:
        d = self.hub.db.device(device_id) if device_id else None
        return d if d and d.get("platform") == WALL_PLATFORM else None

    def _bedroom(self, device: dict[str, Any]) -> bool:
        person = self.hub.db.person(device["person_id"]) if device.get("person_id") else None
        if person is None or person.get("role") != "tablet":
            return False
        for area in person.get("areas") or []:
            name = str((self.hub.home.areas.get(area) or {}).get("name") or "")
            slugs = [re.sub(r"[^a-z0-9]+", "_", x.lower()).strip("_") for x in (str(area), name)]
            if any(NOT_BEDROOM_RE.search(x) for x in slugs):
                continue
            if any(BEDROOM_RE.search(x) for x in slugs) or self.hub.wall_kids.kids_in([area]) is not None:
                return True
        return False

    def get(self, device_id: str | None) -> dict[str, Any] | None:
        """This tablet's hours, or None for anything that isn't our wall app."""
        d = self._device(device_id)
        if d is None:
            return None
        saved = (self.hub.db.kv_get(KV) or {}).get(d["id"])
        return dict(saved) if saved else {**DEFAULT, "on": self._bedroom(d)}

    def draws(self, device_id: str | None) -> bool:
        """Is the app on it new enough to turn its screen off?"""
        return self.hub.wall._draws(device_id, SINCE)

    def save(self, device_id: str, change: dict[str, Any]) -> dict[str, Any]:
        now = self.get(device_id)
        if now is None:
            raise SleepError(404, "not_found", "That isn't a wall tablet running our app")
        row = check({**now, **change})
        self.hub.db.kv_set(KV, {**(self.hub.db.kv_get(KV) or {}), device_id: row})
        self.hub.wall._changed(None)
        self.hub.wall_pages.changed(PAGE)
        return row

    def may(self, s: Subject) -> bool:
        """Whoever stands at a shared tablet. Not a child's own one: its night belongs to the grown-ups."""
        return not s.is_child_like and not s.tv and self._device(s.device_id) is not None

    def body(self, s: Subject, device_id: str | None) -> dict[str, Any] | None:
        """What goes along with the tablet's screen: `set` says whether it may be changed there."""
        row = self.get(device_id)
        return {**row, "set": self.may(s)} if row else None

    # ------------------------------------------------------------ changed on the tablet

    def check_action(self, s: Subject, params: dict[str, Any]) -> None:
        if not self.may(s):
            raise SleepError(403, "forbidden", "This is set on the hub's Wall tablets page")
        if not params or set(params) - set(DEFAULT):
            raise SleepError(400, "bad_params", "Unknown parameter")
        check({**(self.get(s.device_id) or DEFAULT), **params})

    def run(self, s: Subject, params: dict[str, Any]) -> str:
        self.check_action(s, params)
        return words(self.save(str(s.device_id), params))

    def page(self, s: Subject) -> dict[str, Any]:
        if not self.may(s):
            raise SleepError(403, "forbidden", "This is set on the hub's Wall tablets page")
        row = self.get(s.device_id) or dict(DEFAULT)

        def choice(key: str, title: str, offered: list[Any], say: Any, sub: str | None = None) -> dict[str, Any]:
            # A value set on the Wall tablets page that isn't one of these stands among them.
            ids = offered if row[key] in offered else [row[key], *offered]
            return {"id": key, "kind": "choice", "title": title, "sub": sub, "value": str(row[key]),
                    "options": [{"id": str(i), "title": say(i)} for i in ids], "action": ACTION, "param": key}

        sections: list[dict[str, Any]] = [{"controls": [
            {"id": "on", "kind": "toggle", "title": "Turn the screen off at night", "value": row["on"],
             "action": ACTION, "param": "on"}]}]
        if row["on"]:
            sections += [
                {"controls": [choice("from", "Goes off at", FROM, clock), choice("to", "Comes on at", TO, clock)]},
                {"controls": [choice("wake_s", "After a touch it stays lit for", WAKE, lambda n: f"{n} sec")]},
                {"line": "A touch only lights the screen. The doorbell or a timer started here does too."}]
        return {"title": "Screen at night", "icon": "🌙", "sub": words(row), "sections": sections}
