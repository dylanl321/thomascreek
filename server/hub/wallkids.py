"""The kids' version of the wall tablet: the same app, in a child's own room (Dylan, Dec 23 2026).

A wall tablet belongs to the house and a room, and anyone at a shared one has full control. One that hangs in a child's
room acts with that child's limits instead: their own room's lights, their chores, their bedtime, their ratings, and
nothing of the locks, the garage, the cameras or the rest of the house. The room decides, so there is nothing to
remember when a tablet is approved or moved; the Wall tablets page can say otherwise for a room (`choose`).

- `kids_in`: whose room it is. Only a room called after a child is theirs by itself, and one called after the kids (a
  playroom, "Kids Living Room") belongs to all of them. A shared room can be on a child's record too (they may use its
  lights), so that alone never makes its tablet a child's: someone picks it.
- `subject`: the rights of a tablet there (hub/state.py `subject_for`). Two children sharing a room get the stricter
  one's bedtime and ratings.
- `together`: the children of a tablet that is for more than one. Its day screen (`play_day`) and its tiles name each.
- `moment` and `screen_id`: which of the kids' screens it shows. It follows the child's own bedtime
  (hub/kidbedtime.py) and the school morning, never the house's moments.
- `call`: "Call a grown-up", a push to the grown-ups' phones.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from . import kidbedtime
from .policy import WALL_PLATFORM, Subject
from .smart import clock, hm

log = logging.getLogger("hub.wallkids")

KV_ROOMS = "wall.kid_rooms"         # {room: EVERYONE | ALL_KIDS | person id}, only where someone chose
EVERYONE = "everyone"
ALL_KIDS = "kids"                   # every child: a playroom (Dylan, Dec 27 2026)
KIDS_ROOM_RE = re.compile(r"((kids?|childrens?)_.+|(.+_)?play_?room(_.*)?)")
KV_CALLS = "wall.kid_calls"         # {device id: when a grown-up was last called}
CALL_AGAIN_S = 5 * 60
CALL = "grownup.call"
# Why a child calls: the button's picture and words, and what the phone says after their name.
WHYS: dict[str, tuple[str, str, str]] = {
    "help": ("🙋", "Please come", "is asking for a grown-up"), "ill": ("🤒", "I feel sick", "doesn't feel well"),
    "dream": ("😨", "Bad dream", "had a bad dream"), "drink": ("💧", "I'm thirsty", "is thirsty")}
ANSWERS = {"coming": "On my way", "soon": "In 5 minutes"}
# The school bus as the family's calendar names it: "Morning bus", "Afternoon bus home". Never "Bus trip to the zoo".
_BUS = re.compile(r"((the|school|morning|afternoon|am|pm) )*bus"
                  r"( (home|stop|ride|pick ?up|drop ?off|(to|from) school))*")
# What every school day and every evening has: getting up and going to bed. "Theo's bedtime" too, never
# "Bedtime story hour".
_WAKE = re.compile(r"(wake ?up|waking up|get up|getting up)( (time|for school))*")
_BED = re.compile(r"(bed ?time|bed|go to bed|going to bed|time for bed|lights out)")
LITTLE_SCALE = 1.2                  # words for a child who is only starting to read


def slug(name: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name or "").lower()).strip("_")


def first(name: Any) -> str:
    return (str(name or "").split() or [""])[0]


def is_school_bus(event: dict[str, Any]) -> bool:
    return bool(_BUS.fullmatch(slug(event.get("title")).replace("_", " ")))


def _plain(event: dict[str, Any], names: Iterable[str]) -> str:
    """The title without the family's names: "Theo's bedtime" is "bedtime"."""
    own = {slug(first(n)) for n in names} | {"kid", "kids", "s"}
    return " ".join(w for w in slug(event.get("title")).split("_") if w not in own)


def is_wake_up(event: dict[str, Any], names: Iterable[str] = ()) -> bool:
    return bool(_WAKE.fullmatch(_plain(event, names)))


def is_bedtime(event: dict[str, Any], names: Iterable[str] = ()) -> bool:
    return bool(_BED.fullmatch(_plain(event, names)))


def is_for_school(event: dict[str, Any], names: Iterable[str] = ()) -> bool:
    """The bus and getting up for it. The calendar repeats them through every holiday, where they mean nothing."""
    return bool(_BUS.fullmatch(_plain(event, names))) or is_wake_up(event, names)


class WallKids:
    def __init__(self, hub: Any):
        self.hub = hub
        self._last: dict[str, str] | None = None

    # ------------------------------------------------------------ whose room

    def children(self) -> list[dict[str, Any]]:
        return self.hub.db.people_with_role("child")

    def choice(self, area: str) -> str | None:
        """What someone chose for this room, or None while the room itself decides."""
        got = (self.hub.db.kv_get(KV_ROOMS) or {}).get(slug(area))
        return got if isinstance(got, str) else None

    def choose(self, area: str, who: str | None) -> None:
        """`who` is EVERYONE, ALL_KIDS, a child's id, or None to let the room decide again."""
        if who not in (None, EVERYONE, ALL_KIDS) and who not in {k["id"] for k in self.children()}:
            raise ValueError("That isn't one of the children")
        rows = dict(self.hub.db.kv_get(KV_ROOMS) or {})
        rows.pop(slug(area), None)
        if who:
            rows[slug(area)] = who
        self.hub.db.kv_set(KV_ROOMS, rows)

    def owners(self, area: str) -> list[dict[str, Any]]:
        """The children this room is called after, before anyone chose otherwise: one of them, or all in a playroom."""
        room, out = slug(area), []
        for k in self.children():
            name = slug(first(k["name"]))
            if name and re.fullmatch(rf"{re.escape(name)}(s|_s)?(_.*)?", room):
                out.append(k)
        return out or (self.children() if KIDS_ROOM_RE.fullmatch(room) else [])

    def listed(self, area: str) -> list[dict[str, Any]]:
        """The children who have this room on their record: a hint for the Wall tablets page, never a decision."""
        return [k for k in self.children() if slug(area) in {slug(a) for a in k.get("areas") or []}]

    def kids_in(self, areas: list[str]) -> list[dict[str, Any]] | None:
        """The children a tablet in these rooms is for, or None for everyone's tablet."""
        for area in areas:
            who = self.choice(area)
            if who == EVERYONE:
                continue
            if who == ALL_KIDS:
                return self.children()
            if who:
                # A child who was since removed leaves the room a kids' room: nobody asked for full control there.
                return [k for k in self.children() if k["id"] == who]
            own = self.owners(area)
            if own:
                return own
        return None

    def subject(self, person: dict[str, Any], device: dict[str, Any], at_home: bool) -> Subject | None:
        """The rights of a wall tablet in a child's room, or None for any other device."""
        if person["role"] != "tablet" or device.get("platform") != WALL_PLATFORM:
            return None
        areas = person.get("areas") or []
        kids = self.kids_in(areas)
        if kids is None:
            return None
        one = kids[0] if len(kids) == 1 else None
        return Subject(
            person_id=one["id"] if one else None, role="child", areas=list(areas),
            # Only the room it hangs in: what a parent granted the child elsewhere stays on the child's own phone.
            denies=[d for k in kids for d in k.get("denies") or []], tv_device=one.get("tv_device") if one else None,
            at_home=at_home, device_id=device["id"], name=person["name"], wall=at_home)

    @staticmethod
    def on(s: Subject) -> bool:
        """Is this caller a kids' wall tablet?"""
        return s.wall and s.role == "child"

    def child(self, s: Subject) -> dict[str, Any] | None:
        """The one child a tile is about: the tablet's own, else the strictest of those in the room (of all of them on
        an admin's preview)."""
        kids = self.children()
        if s.role == "child" and s.person_id:
            return next((k for k in kids if k["id"] == s.person_id), None)
        here = (self.kids_in(s.areas) if self.on(s) else None) or kids
        row = self._strictest(here, self.hub.policy.now())
        return next((k for k in here if row and k["id"] == row["person_id"]), here[0] if here else None)

    def together(self, s: Subject) -> list[dict[str, Any]]:
        """The children of a tablet that is for more than one of them, by name. Empty anywhere else."""
        kids = (self.kids_in(s.areas) if self.on(s) else None) or []
        return sorted(kids, key=lambda k: first(k["name"])) if len(kids) > 1 else []

    def bedtimes(self, s: Subject) -> list[dict[str, Any]]:
        """The bedtime of each child here who has one."""
        now = self.hub.policy.now()
        here = self.together(s) or [k for k in [self.child(s)] if k]
        return [row for k in here if (row := kidbedtime.phase(self.hub, k, now))]

    def _strictest(self, kids: list[dict[str, Any]], now: datetime) -> dict[str, Any] | None:
        ids = {k["id"] for k in kids}
        rows = [r for r in kidbedtime.kids(self.hub, now) if r["person_id"] in ids]
        return min(rows, key=lambda r: hm(r["bedtime"], 1230)) if rows else None

    def bedtime(self, s: Subject) -> dict[str, Any] | None:
        return kidbedtime.phase(self.hub, self.child(s), self.hub.policy.now()) if self.child(s) else None

    def little(self, s: Subject) -> bool:
        kids = (self.kids_in(s.areas) if self.on(s) else None) or []
        return any(k.get("ui_style") == "little" for k in kids)

    # ------------------------------------------------------------ which screen

    def moment(self, s: Subject) -> str:
        """night, wind_down, morning (a school morning, up to going out of the door) or day."""
        row = self.bedtime(s)
        if row and row["phase"] == "bedtime":
            return "night"
        if row and row["phase"] == "wind_down":
            return "wind_down"
        now = self.hub.policy.now()
        try:
            school, _ = self.hub.housemode.school_day(now.date())
            out = hm(self.hub.config.house_mode.out_the_door, 495)
        except Exception:  # noqa: BLE001  without house mode it is an ordinary day
            return "day"
        return "morning" if school and 4 * 60 <= now.hour * 60 + now.minute < out else "day"

    def screen_id(self, s: Subject, moment: str) -> str:
        # Getting ready is each child's own list, so a room they share keeps its day screen until the night.
        if self.together(s) and moment != "night":
            return "play_day"
        if moment == "day":
            return "little_day" if self.little(s) else "kid_day"
        return {"night": "kid_night", "wind_down": "kid_bedtime", "morning": "kid_morning"}[moment]

    def screen(self, s: Subject, screens: dict[str, dict[str, Any]], home: dict[str, Any]) -> dict[str, Any]:
        """The kids' screen for now. `home` is the room's day screen, the hub's or one saved for it."""
        moment = self.moment(s)
        day = moment == "day" or self.together(s) and moment != "night"
        got = home if day else screens.get(self.screen_id(s, moment)) or home
        square = {"cols": 12, "rows": 8}
        if (got.get("grid") or square) != (home.get("grid") or square):
            got = home  # a landscape screen never lands on a portrait panel
        out = {**got, "room": s.areas[0] if s.areas else got.get("room"), "_extra": {}}
        row = self.bedtime(s)
        if moment == "night" and row and row.get("wake"):
            out["night"] = {"from": row["bedtime"], "to": row["wake"], "brightness": 0.04, **(got.get("night") or {})}
        return out

    def theme(self, s: Subject, theme: dict[str, Any]) -> dict[str, Any]:
        """The same look with larger words for a little one."""
        if not (self.on(s) and self.little(s)):
            return theme
        kind = theme.get("type") or {}
        return {**theme, "type": {**kind, "scale": round(min(2.0, float(kind.get("scale") or 1.0) * LITTLE_SCALE), 2)}}

    def tick(self) -> None:
        """Tell the kids' tablets when their screen changes: one asks again only when told, or every few minutes."""
        now: dict[str, str] = {}
        for d in self.hub.db.all("SELECT * FROM devices WHERE status='active' AND platform=?", [WALL_PLATFORM]):
            s = self.hub.subject_for(self.hub.db.device(d["id"]) or d, True)
            if self.on(s):
                now[d["id"]] = self.moment(s)
        if self._last is not None and any(self._last.get(k) != v for k, v in now.items()):
            self.hub.bus.publish({"type": "wall_screen", "data": {"reason": "kids"}})
        self._last = now

    # ------------------------------------------------------------ a grown-up, please

    def called(self, s: Subject) -> dict[str, Any] | None:
        """This tablet's call of the last minutes, with a grown-up's answer once there is one."""
        row = (self.hub.db.kv_get(KV_CALLS) or {}).get(s.device_id or "")
        return row if isinstance(row, dict) and time.time() - float(row.get("at") or 0) < CALL_AGAIN_S else None

    def _keep_call(self, device_id: str, row: dict[str, Any]) -> None:
        calls = {k: v for k, v in (self.hub.db.kv_get(KV_CALLS) or {}).items()
                 if isinstance(v, dict) and time.time() - float(v.get("at") or 0) < CALL_AGAIN_S}
        self.hub.db.kv_set(KV_CALLS, {**calls, device_id: row})
        self.hub.bus.publish({"type": "wall_data", "data": {}}, device_id=device_id)

    async def call(self, s: Subject, why: str = "help") -> str:
        """Ask the grown-ups to come. Once every few minutes per tablet, so a favourite button stays a useful one."""
        if self.called(s):
            return "They already know. It is on their phones."
        child = self.child(s) if s.person_id or not self.on(s) else None
        who = first(child["name"]) if child else "One of the kids"
        area = s.areas[0] if s.areas else ""
        room = (self.hub.home.areas.get(area) or {}).get("name") or area.replace("_", " ")
        now = self.hub.policy.now()
        # act_now and time-sensitive: the calm of the evening and the night must never hold this one back
        # (hub/editor.py), since that is when a child in bed calls.
        sent = await self.hub.notify.send(
            title=f"{who} {WHYS[why][2]}", ref="thomascreek://inbox",
            body=f"From the tablet{f' in {room}' if room else ''}, {clock(now.hour * 60 + now.minute)}",
            cat="kids", level="act_now", roles=("admin", "adult"), sort=False, rollup=False,
            actions=[{"id": k, "title": v} for k, v in ANSWERS.items()],
            group_key=f"{CALL}:{s.device_id}", interruption="time-sensitive")
        if not sent:
            return "No phone could be reached. Go and find a grown-up."
        self._keep_call(s.device_id or "", {"at": time.time()})
        return "Asked. It is on the grown-ups' phones now."

    def answer(self, s: Subject, device_id: str, answer: str) -> str | None:
        """What a grown-up pressed on their phone, for the tablet to show. None when the call has run out."""
        row = (self.hub.db.kv_get(KV_CALLS) or {}).get(device_id)
        if s.role not in ("admin", "adult") or answer not in ANSWERS or not isinstance(row, dict) \
                or time.time() - float(row.get("at") or 0) >= CALL_AGAIN_S:
            return None
        person = self.hub.db.person(s.person_id) if s.person_id else None
        who = first(person["name"]) if person else "A grown-up"
        self._keep_call(device_id, {**row, "answer": f"{who}: {ANSWERS[answer].lower()}"})
        return "The tablet shows it now"
