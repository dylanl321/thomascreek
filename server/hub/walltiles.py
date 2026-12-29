"""What the wall tablets' own tiles show (Dec 2026): the steam shower, countdowns, chores, cameras, the Christmas
tree, energy and Ask. The other tiles read `/v1/home`; these need something worked out for the wall, so the hub does
it and the tablet only draws it (AGENTS.md rule 1).

`data()` answers for the tiles on the screen the tablet shows, each under `tile@x,y` (its place on the grid), because
one screen can hold two of a kind (each child's own list).

The steam shower is the one thing here that heats something, so its rules are the hub's, not the tablet's: only our
own wall app at home or a grown-up may start it, never for longer than the longest length offered, and the switch-off
is a stored timer set before the heat goes on. A hub restart keeps it, and it tries again until Home Assistant takes it.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta
from collections.abc import Callable
from typing import Any

from . import kidbedtime, wallidle
from .db import new_id
from .home import iso
from .policy import WALL_PLATFORM, Subject
from .smart import clock, hm
from .wallcards import CARDS, WallCards

log = logging.getLogger("hub.walltiles")

KV_STEPS = "wall.steps"          # {"date": "2026-12-23", "done": {"<person>:<list>": ["Dressed", ...]}}

STEAM_OFF = "steam.off"          # timers.py: end of a steam, and its tries again
STEAM_FAN_OFF = "steam.fan_off"
STEAM_RETRY_S = 30
STEAM_FAN_MIN = 20               # the blower clears the room this long after
STEAM_ASK = "steam:ask:"         # the inbox group of one ask from a wall; its id follows
STEAM_ASK_S = 5 * 60             # an unanswered ask, or a "Not now", holds this long
KV_STEAM_ASK = "wall.steam_ask"
STEAM: dict[str, Any] = {"climate": "Steam Shower", "fan_after": "Shower Blower",
                         "heaters": ("steam shower", "steam generator"),
                         "lengths_min": [10, 15, 20, 30],
                         "temp_range": [100, 115]}
STEAM_MAX_MIN = 30               # whatever a saved screen says
STEAM_MAX_TEMP = 115

BUS_WARN, BUS_ALERT = 10, 3
UPSTAIRS_BEFORE_MIN = 15
OUTSIDE_WAIT_S = 4.0
TILE_WAIT_S = 0.7                # a slower tile answers with what it last showed, while its read goes on
TILE_FIRST_S = 1.0               # a tile with nothing kept yet is left out after this, and follows when it is read
LAST_KEEP_S = 10 * 60            # and never with anything older than this
SLOW_S = 1.0
ALWAYS_READ = ("steam", "countdown", "chores", "shopping", "timers", "notes")  # these answer a press
# A meter for the whole house, by name; anything else that reports watts is one appliance.
WHOLE_HOUSE = ("whole house", "whole home", "house power", "home power", "mains", "main panel", "total power", "grid")
# How a power meter's name ends in Home Assistant (Emporia, TP-Link and others): the wall says what it measures.
METER_WORDS = re.compile(
    r"[\s_]*(power minute average|electric consumption(\s*\[?w\]?)?|current power|power|watts)$", re.I)


def _meter_name(name: str) -> str:
    short = METER_WORDS.sub("", name).strip() or name
    return short[:1].upper() + short[1:]


class TileError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def key(tile: dict[str, Any]) -> str:
    return tile.get("data") or f"{tile['tile']}@{tile['x']},{tile['y']}"


def _first(name: Any) -> str:
    return (str(name or "").split() or [""])[0]


class WallTiles:
    def __init__(self, hub: Any):
        self.hub = hub
        self.cards = WallCards(hub)
        self._last: dict[str, tuple[float, dict[str, Any]]] = {}    # what a tile showed, per caller, tile and settings
        self._reading: dict[str, asyncio.Task[dict[str, Any]]] = {}
        self._late: set[str] = set()  # first reads a tablet is waiting for

    # ------------------------------------------------------------ the tiles on one screen

    async def data(self, app: Any, s: Subject, layouts: list[list[dict[str, Any]]]) -> dict[str, Any]:
        makers = {"steam": self.steam, "countdown": self.countdown, "chores": self.chores,
                  "cameras": self.hub.wall_cameras.tile, "media": self.hub.wall_media.tile, "energy": self.energy,
                  "ask": self.ask, "tree": self.tree}
        wanted = {key(t): t for layout in layouts for t in layout if t["tile"] in makers or t["tile"] in CARDS}

        turn = asyncio.Lock()

        async def read(t: dict[str, Any], name: str | None) -> dict[str, Any]:
            # One tile at a time up to its first wait, with everybody else's requests in between: a page of cards made
            # in one go held the event loop for over a second on the NAS (Dec 27 2026, /v1/ping/stalls).
            async with turn:
                await asyncio.sleep(0)
            began = time.monotonic()
            try:
                make = makers.get(t["tile"])
                got: Any = make(s, t) if make else self.cards.make(t["tile"], s, t)
                out = dict(await got if asyncio.iscoroutine(got) else got)
            except Exception as exc:  # noqa: BLE001  one tile failing never takes the others down
                log.warning("wall tile %s failed: %s", t["tile"], type(exc).__name__)
                out = {"line": "The hub couldn't read this just now"}
                if name:  # said to a tablet that is still waiting; what the tile really showed is worth more
                    self._last.setdefault(name, (time.monotonic(), out))
                return out
            if (took := time.monotonic() - began) > SLOW_S:
                log.info("wall tile %s took %.1f s", t["tile"], took)
            if name:
                self._last[name] = (time.monotonic(), out)
            return out

        def arrived(name: str) -> Callable[[Any], None]:
            def tell(_task: Any) -> None:
                self._late.discard(name)
                self._changed()  # the tablets ask again, and it is kept now
            return tell

        async def one(t: dict[str, Any]) -> dict[str, Any] | None:
            if t["tile"] in ALWAYS_READ or (t["tile"] == "media" and (t.get("params") or {}).get("style") == "now"):
                return await read(t, None)
            try:
                viewer = self.hub.wall_media.viewer(s, t) if t["tile"] == "media" else None
            except Exception:  # noqa: BLE001  the read itself says what is wrong
                return await read(t, None)
            hour = wallidle.asked() if t["tile"] == "day_board" else None    # a test looking at another hour
            name = repr((s, t["tile"], t.get("params"), t["w"], t["h"], viewer, hour))
            task = self._reading.get(name)
            if task is None:
                task = self._reading[name] = asyncio.create_task(read(t, name))
                task.add_done_callback(lambda _t: self._reading.pop(name, None))
            at, last = self._last.get(name, (0.0, None))
            if last is None or time.monotonic() - at > LAST_KEEP_S:
                done, _ = await asyncio.wait({task}, timeout=TILE_FIRST_S)
                if done:
                    return task.result()
                if name not in self._late:
                    self._late.add(name)
                    task.add_done_callback(arrived(name))
                return None
            done, _ = await asyncio.wait({task}, timeout=TILE_WAIT_S)
            if done:
                return task.result()
            return self.hub.wall_media.renewed(s, t, last) if t["tile"] == "media" else last

        for name in [n for n, (at, _) in self._last.items() if time.monotonic() - at > LAST_KEEP_S]:
            del self._last[name]
        # All at once. The slowest one doesn't set the wait: what it showed a moment ago stands in for it, and its read
        # goes on for the next time. One with nothing to show yet is left out: the tablet says it is reading.
        got = await asyncio.gather(*(one(t) for t in wanted.values()))
        return {k: v for k, v in zip(wanted, got, strict=True) if v is not None}

    # ------------------------------------------------------------ steam shower

    def _entity(self, name: str, domain: str) -> str | None:
        """An entity by its id or its name in Home Assistant."""
        states = self.hub.home.states
        if name in states and name.startswith(domain + "."):
            return name
        want = name.strip().lower()
        for eid, st in states.items():
            if eid.startswith(domain + ".") and \
                    str((st.get("attributes") or {}).get("friendly_name") or "").strip().lower() == want:
                return eid
        return None

    def _steam_climate(self) -> str | None:
        return self._entity(STEAM["climate"], "climate")

    def _steam_timer(self) -> dict[str, Any] | None:
        return next(iter(self.hub.timers.pending(STEAM_OFF)), None)

    def can_steam(self, s: Subject) -> bool:
        """A grown-up on their own phone. Never a wall tablet, whoever owns its record: anyone can be standing at it, a
        small child too, so a start from there waits for a grown-up's OK on their phone (steam_ask)."""
        return not s.tv and s.role in ("admin", "adult") and not self._at_wall(s)

    def _at_wall(self, s: Subject) -> bool:
        device = self.hub.db.device(s.device_id) if s.device_id else None
        return s.wall or (device or {}).get("platform") == WALL_PLATFORM

    def on_tablet(self, s: Subject) -> bool:
        """A shared tablet, or a wall tablet whose record is still a grown-up's own."""
        return s.role == "tablet" or self._at_wall(s)

    def _steam_ask(self) -> dict[str, Any] | None:
        """The last ask from a wall while it still counts: waiting for an answer, or just turned down."""
        ask = self.hub.db.kv_get(KV_STEAM_ASK)
        return ask if isinstance(ask, dict) and float(ask.get("until") or 0) > time.time() else None

    async def steam_ask(self, s: Subject, minutes: int, temp: int) -> dict[str, Any]:
        """Someone at a wall tablet wants the steam: every grown-up's phone gets Approve and Not now."""
        ask = self._steam_ask()
        if ask and ask["state"] == "declined":
            raise TileError(409, "declined", "A grown-up said not now. Ask again in a few minutes.")
        if ask and ask["state"] == "withdrawn":
            raise TileError(409, "withdrawn", "That was just taken back. Ask again in a minute.")
        if ask is None:
            where = str((self.hub.db.device(s.device_id or "") or {}).get("name") or "a wall tablet")
            ask = {"id": new_id("stm"), "minutes": minutes, "temp": temp, "state": "waiting",
                   "until": time.time() + STEAM_ASK_S}
            self.hub.db.kv_set(KV_STEAM_ASK, ask)
            sent = await self.hub.notify.send(
                title="Start the steam shower?", ref="thomascreek://inbox",
                body=f"Asked at {where}: {minutes} minutes at {temp}°. It switches itself off.",
                cat="requests", level="decision", roles=("admin", "adult"), sort=False, rollup=False,
                actions=[{"id": "approve", "title": "Approve"},
                         {"id": "deny", "title": "Not now", "destructive": True}],
                group_key=f"{STEAM_ASK}{ask['id']}", push_category="REQUEST", interruption="time-sensitive")
            if not sent:
                self.hub.db.kv_set(KV_STEAM_ASK, None)
                raise TileError(503, "nobody", "No grown-up's phone takes this ask. Turn on Requests in their alerts.")
            self.hub.db.log("steam.ask", "waiting", person_id=s.person_id, device_id=s.device_id,
                            params={"minutes": minutes, "temp": temp})
            self._changed()
        return {**self.steam(s), "message": "Asked. It starts when a grown-up says yes on their phone."}

    async def steam_answer(self, s: Subject, ask_id: str, yes: bool) -> dict[str, Any]:
        """A grown-up pressed Approve or Not now. Never from the wall itself, whoever owns its record."""
        if not self.can_steam(s):
            raise TileError(403, "forbidden", "A grown-up answers this on their own phone")
        ask = self._steam_ask()
        if ask is None or ask["id"] != ask_id or ask["state"] != "waiting":
            raise TileError(409, "expired", "That ask has run out. Ask again at the tablet.")
        if yes:
            self.hub.db.kv_set(KV_STEAM_ASK, None)  # one yes is one start
            return await self.steam_start(s, int(ask["minutes"]), int(ask["temp"]))
        self.hub.db.kv_set(KV_STEAM_ASK, {**ask, "state": "declined", "until": time.time() + STEAM_ASK_S})
        self.hub.db.log("steam.ask", "declined", person_id=s.person_id, device_id=s.device_id)
        self._changed()
        return {"ok": True, "message": "Told the tablet not now"}

    def heats_steam(self, eid: str) -> bool:
        """The steam shower or its generator, for the one-tap controls (hub/actions.py): a wall tablet may switch them
        off there, not on."""
        name = str(((self.hub.home.states.get(eid) or {}).get("attributes") or {}).get("friendly_name") or "").lower()
        return eid.split(".")[0] in ("climate", "switch") and any(w in name for w in STEAM["heaters"])

    def scene_heats_steam(self, eid: str) -> bool:
        """A Home Assistant scene that holds the steam shower or its generator (a scene lists what it sets, not to what,
        so one that switches the steam off counts too: Stop on the steam screen does that)."""
        held = ((self.hub.home.states.get(eid) or {}).get("attributes") or {}).get("entity_id") or []
        return any(self.heats_steam(str(e)) for e in ([held] if isinstance(held, str) else held))

    def steam(self, s: Subject, tile: dict[str, Any] | None = None) -> dict[str, Any]:
        eid = self._steam_climate()
        if eid is None:
            return {"available": False, "line": "Home Assistant has no steam shower"}
        st = self.hub.home.states[eid]
        a = st.get("attributes") or {}
        if st.get("state") in ("unavailable", "unknown"):
            return {"available": False, "line": "The steam shower isn't answering"}
        on = st.get("state") != "off"
        timer = self._steam_timer()
        ends = float(timer["payload"].get("ends_at") or timer["due_at"]) if timer and on else None
        temp, target = a.get("current_temperature"), a.get("temperature")
        lo, hi = STEAM["temp_range"]
        if not on:
            line = "Off"
        elif ends is None:
            line = "On, with no end time"
        else:
            line = f"On until {self._clock(ends)}"
        wall = self._at_wall(s) and not on
        ask = self._steam_ask() if wall else None
        if ask:
            line = ("Waiting for a grown-up to say yes on their phone" if ask["state"] == "waiting"
                    else "Taken back. Ask again in a minute" if ask["state"] == "withdrawn"
                    else "A grown-up said not now")
        return {"available": True, "on": on, "line": line, "can_ask": wall and ask is None,
                "asking": bool(ask and ask["state"] == "waiting"), "temp": temp, "target": target,
                "ends_at": iso(ends) if ends else None, "lengths_min": STEAM["lengths_min"], "temp_range": [lo, hi],
                "start_temp": int(min(max(float(target or 110), lo), hi)), "can_start": self.can_steam(s)}

    def _clock(self, ts: float) -> str:
        at = datetime.fromtimestamp(ts, self.hub.policy.tz)
        return clock(at.hour * 60 + at.minute)

    def _live(self) -> bool:
        return bool(self.hub.actions.is_live("climate.set"))

    def _clear(self, kind: str) -> None:
        for t in self.hub.timers.pending(kind):
            self.hub.db.execute("DELETE FROM timers WHERE id=?", [t["id"]])

    async def steam_start(self, s: Subject, minutes: int, temp: int) -> dict[str, Any]:
        wall = self._at_wall(s)
        if not wall and not self.can_steam(s):
            raise TileError(403, "forbidden", "A grown-up starts the steam shower")
        lo, hi = STEAM["temp_range"]
        if minutes not in STEAM["lengths_min"] or minutes > STEAM_MAX_MIN:
            raise TileError(400, "bad_params", "Pick one of the lengths shown")
        if not lo <= temp <= min(hi, STEAM_MAX_TEMP):
            raise TileError(400, "bad_params", f"Pick {lo} to {hi} degrees")
        state = self.steam(s)
        if not state["available"]:
            raise TileError(503, "unavailable", state["line"])
        if wall:
            return await self.steam_ask(s, minutes, temp)
        eid = self._steam_climate()
        if not self._live():
            self.hub.db.log("steam.start", "dry_run", person_id=s.person_id, device_id=s.device_id, target=eid)
            return {**state, "dry_run": True, "message": "Practice mode: the steam shower was not started"}
        # The end is stored first: if the start is only half answered, the shower is still switched off.
        ends = time.time() + minutes * 60
        self._clear(STEAM_OFF)
        self._clear(STEAM_FAN_OFF)
        self.hub.timers.add(ends, STEAM_OFF, {"entity_id": eid, "ends_at": ends})
        try:
            await self.hub.ha.call_service("climate", "set_temperature", {"entity_id": eid, "temperature": float(temp)})
            await self.hub.ha.call_service("climate", "set_hvac_mode", {"entity_id": eid, "hvac_mode": "heat"})
        except Exception as exc:  # noqa: BLE001
            self.hub.db.log("steam.start", "error", person_id=s.person_id, device_id=s.device_id, target=eid,
                            detail=type(exc).__name__)
            await self.steam_off()
            raise TileError(503, "unavailable", "The steam shower didn't answer. It is being switched off.") from None
        self.hub.db.log("steam.start", "ok", person_id=s.person_id, device_id=s.device_id, target=eid,
                        params={"minutes": minutes, "temp": temp})
        self._changed()
        return {**self.steam(s), "on": True, "line": f"On until {self._clock(ends)}", "ends_at": iso(ends),
                "target": temp, "message": "The steam shower is starting"}

    async def steam_stop(self, s: Subject) -> dict[str, Any]:
        """Anyone who sees the tile may stop it, whoever started it."""
        if self._steam_climate() is None:
            raise TileError(503, "unavailable", "Home Assistant has no steam shower")
        ask = self._steam_ask()
        if ask and ask["state"] == "waiting":  # held a minute, so the phones can't be rung over and over
            self.hub.db.kv_set(KV_STEAM_ASK, {**ask, "state": "withdrawn", "until": time.time() + 60})
            await self.hub.notify.clear_group(f"{STEAM_ASK}{ask['id']}", reason="taken back")
            self._changed()
            now = self.steam(s)
            if now["available"] and not now["on"] and self._steam_timer() is None:
                return {**now, "message": "Taken back"}  # nothing was running, so no blower either
        ok = await self.steam_off()
        self.hub.db.log("steam.stop", "ok" if ok else "error", person_id=s.person_id, device_id=s.device_id)
        if not ok:
            raise TileError(503, "unavailable", "The steam shower didn't answer. "
                            "The hub keeps trying to switch it off.")
        return {**self.steam(s), "on": False, "line": "Off", "ends_at": None,
                "message": "The steam is off. The blower runs for a while."}

    async def steam_off(self, tries: int = 0, last: str | None = None) -> bool:
        """Heat off, then the blower for a while. Not answered: tried again every half minute (timers.py).
        `last` is the shower as it was when it was started, for when Home Assistant no longer lists it."""
        pending = self._steam_timer()
        target = self._steam_climate() or last or (pending or {}).get("payload", {}).get("entity_id")
        if target is None:
            return False
        if not self._live():
            self._clear(STEAM_OFF)
            return True
        try:
            # Home Assistant takes a call for a device it has lost and does nothing with it, so that isn't an answer.
            if (self.hub.home.states.get(target) or {}).get("state") in (None, "unavailable", "unknown"):
                raise ConnectionError("steam shower unavailable")
            # The next try is stored before this one is sent, so a hub that stops halfway picks it up when it is back.
            self._clear(STEAM_OFF)
            self.hub.timers.add(time.time() + STEAM_RETRY_S, STEAM_OFF, {"entity_id": target, "tries": tries + 1})
            await self.hub.ha.call_service("climate", "set_hvac_mode", {"entity_id": target, "hvac_mode": "off"})
        except Exception as exc:  # noqa: BLE001
            log.warning("steam shower off failed (%s); trying again in %d s", type(exc).__name__, STEAM_RETRY_S)
            self._clear(STEAM_OFF)
            self.hub.timers.add(time.time() + STEAM_RETRY_S, STEAM_OFF, {"entity_id": target, "tries": tries + 1})
            return False
        self._clear(STEAM_OFF)
        fan = self._entity(STEAM["fan_after"], "switch")
        if fan and (self.hub.home.states.get(fan) or {}).get("state") not in ("unavailable", "unknown"):
            try:
                await self.hub.ha.call_service("switch", "turn_on", {"entity_id": fan})
                self._clear(STEAM_FAN_OFF)
                self.hub.timers.add(time.time() + STEAM_FAN_MIN * 60, STEAM_FAN_OFF, {"entity_id": fan})
            except Exception as exc:  # noqa: BLE001  the heat is off, which is what matters
                log.info("shower blower: %s", type(exc).__name__)
        self._changed()
        return True

    async def fire(self, kind: str, payload: dict[str, Any]) -> None:
        """A stored timer came due (timers.py)."""
        if kind == STEAM_OFF:
            tries = int(payload.get("tries") or 0)
            ok = await self.steam_off(tries, payload.get("entity_id"))
            if ok or tries == 0:  # one line for the failure, one for the end of it, not one per try
                self.hub.db.log("steam.auto_off", "ok" if ok else "error", source="schedule")
        elif kind == STEAM_FAN_OFF and self._live():
            await self.hub.ha.call_service("switch", "turn_off", {"entity_id": payload["entity_id"]})

    def _changed(self) -> None:
        try:
            self.hub.bus.publish({"type": "wall_data", "data": {}})
        except Exception:  # noqa: BLE001  the tablets read it again within the minute anyway
            pass

    # ------------------------------------------------------------ countdown

    def countdown(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        p = tile.get("params") or {}
        now = self.hub.policy.now()
        if p.get("target") == "first_kid_bedtime":
            return self._bedtime(now, kidbedtime.kids(self.hub, now))
        if p.get("target") == "my_bedtime":
            row = self.hub.wall_kids.bedtime(s)
            if row and row["phase"] == "bedtime":
                return {"title": "Bedtime", "line": "Time to sleep"}
            return {**self._bedtime(now, [row] if row else []), "line": None if row else "No bedtime set"}
        return self._bus(now, p)

    def _bus(self, now: datetime, p: dict[str, Any]) -> dict[str, Any]:
        """Out of the door on a school morning. The time is house mode's own (`house_mode.out_the_door`)."""
        warn, alert = int(p.get("warn_min") or BUS_WARN), int(p.get("alert_min") or BUS_ALERT)
        school, why = self.hub.housemode.school_day(now.date())
        if not school:
            return {"title": "School", "line": why}
        m = hm(self.hub.config.house_mode.out_the_door, 495)
        at = now.replace(hour=m // 60, minute=m % 60, second=0, microsecond=0)
        if now >= at:
            return {"title": "School", "line": "Out the door"}
        return {"title": "Out the door", "at": iso(at.timestamp()), "warn_min": warn, "alert_min": alert,
                "line": f"Shoes on by {clock(m - warn)}"}

    def _bedtime(self, now: datetime, kids: list[dict[str, Any]]) -> dict[str, Any]:
        rows = [r for r in kids if r["phase"] != "bedtime"]
        if not rows:
            return {"title": "Bedtime", "line": "Everyone's in bed"}
        first = min(rows, key=lambda r: self._bed_at(now, r))
        at = self._bed_at(now, first)
        up = at - timedelta(minutes=UPSTAIRS_BEFORE_MIN)
        return {"title": f"{first['name']}'s bedtime" if first.get("name") else "Bedtime", "at": iso(at.timestamp()),
                "warn_min": UPSTAIRS_BEFORE_MIN, "alert_min": 5,
                "line": f"Upstairs by {clock(up.hour * 60 + up.minute)}"}

    def _bed_at(self, now: datetime, row: dict[str, Any]) -> datetime:
        if row.get("extended_until"):
            try:
                return datetime.fromisoformat(str(row["extended_until"]).replace("Z", "+00:00")).astimezone(now.tzinfo)
            except ValueError:
                pass
        m = hm(row["bedtime"], 1230)
        return now.replace(hour=m // 60, minute=m % 60, second=0, microsecond=0)

    # ------------------------------------------------------------ chores

    def _child(self, want: Any, s: Subject | None = None) -> dict[str, Any] | None:
        if want == "me" and s is not None:
            return self.hub.wall_kids.child(s)
        kids = self.hub.db.people_with_role("child")
        if want == "next_to_bed":
            now = self.hub.policy.now()
            rows = [r for r in kidbedtime.kids(self.hub, now) if r["phase"] != "bedtime"]
            if not rows:
                return None
            first = min(rows, key=lambda r: self._bed_at(now, r))
            return next((k for k in kids if k["id"] == first["person_id"]), None)
        name = str(want or "").strip().lower()
        return next((k for k in kids if k["id"] == want or _first(k["name"]).lower() == name), None)

    def _steps(self) -> dict[str, list[str]]:
        """Today's ticked steps. A new day starts empty."""
        row = self.hub.db.kv_get(KV_STEPS) or {}
        return dict(row.get("done") or {}) if row.get("date") == self.hub.policy.now().date().isoformat() else {}

    def chores(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """A child's own steps for this moment (`person` and `steps` on the tile, ticked on the wall and kept for the
        day), or the family board's chores that are still open for the kids."""
        p = tile.get("params") or {}
        steps = p.get("steps")
        if isinstance(steps, list) and steps:
            child = self._child(p.get("person"), s)
            if child is None:
                return {"title": "Bedtime" if p.get("list") == "bedtime" else "Get ready", "items": [],
                        "line": "Nothing left tonight" if p.get("person") == "next_to_bed" else "Nobody by that name"}
            done = self._steps().get(f"{child['id']}:{p.get('list') or 'steps'}") or []
            items = [{"id": str(x), "title": str(x), "done": str(x) in done, "kind": "step", "person": child["id"],
                      "list": p.get("list") or "steps"} for x in steps[:10]]
            left = sum(1 for x in items if not x["done"])
            return {"title": _first(child["name"]), "items": items,
                    "line": "All done" if not left else f"{left} to go"}
        only = self._child(p["person"], s) if p.get("person") else None
        items = []
        linked = False
        for k in self.hub.db.people_with_role("child"):
            today = self.hub.smart.chores.get(k["id"])
            if today is None or only is not None and k["id"] != only["id"] or not self._own(s, k["id"]):
                continue
            linked = True
            items += [{"id": str(x["id"]), "title": x["title"], "done": bool(x["done"] or x["waiting"]),
                       "kind": "chore", "person": k["id"],
                       "who": None if p.get("person") == "me" else _first(k["name"]),
                       "locked": bool(x.get("locked")), "waiting": bool(x["waiting"])}
                      for x in today.get("items") or []]
        items.sort(key=lambda x: x["done"])
        left = sum(1 for x in items if not x["done"])
        if not items:
            line = "No chores today" if linked else "The family board hasn't answered yet"
        else:
            line = "All done" if not left else f"{left} left"
        return {"title": "Chores", "items": items[:20], "line": line}

    def _own(self, s: Subject, person_id: str) -> bool:
        """A child's tablet ticks and shows that child's list only, never a brother's or sister's."""
        if not self.hub.wall_kids.on(s):
            return not s.is_child_like or s.person_id == person_id
        return person_id in {k["id"] for k in self.hub.wall_kids.kids_in(s.areas) or []}

    async def tick(self, s: Subject, body: dict[str, Any]) -> dict[str, Any]:
        """Tick (or untick) one step, or say one of a child's chores is done."""
        kids = self.hub.wall_kids.on(s)
        if s.role not in ("admin", "adult", "tablet") and not kids or s.tv or kids and body.get("kind") == "shopping":
            raise TileError(403, "forbidden", "Not available")
        if body.get("kind") == "shopping":
            return await self._tick_shopping(s, str(body.get("id") or ""), body.get("done") is not False)
        child = next((k for k in self.hub.db.people_with_role("child") if k["id"] == body.get("person")), None)
        what = str(body.get("id") or "")[:80]
        if child is None or not what or not self._own(s, child["id"]):
            raise TileError(404, "not_found", "That isn't on the list any more")
        if body.get("kind") == "step":
            name = f"{child['id']}:{str(body.get('list') or 'steps')[:30]}"
            done = self._steps()
            row = [x for x in done.get(name) or [] if x != what]
            if body.get("done") is not False:
                row.append(what)
            done[name] = row[-20:]
            self.hub.db.kv_set(KV_STEPS, {"date": self.hub.policy.now().date().isoformat(), "done": done})
            self.cards.count_stars(child)
            self._changed()
            return {"ok": True}
        today = self.hub.smart.chores.get(child["id"]) or {}
        item = next((x for x in today.get("items") or [] if str(x["id"]) == what), None)
        if item is None or not child.get("family_board_id"):
            raise TileError(404, "not_found", "That chore isn't on the board today")
        if item["done"] or item["waiting"]:
            return {"ok": True}
        if item.get("locked"):
            raise TileError(409, "locked", "That one opens later")
        if not self.hub.actions.is_live("chores.done"):
            self.hub.db.log("chores.done", "dry_run", person_id=child["id"], device_id=s.device_id, target=what)
            return {"ok": True, "dry_run": True, "message": "Practice mode: not sent to the family board"}
        try:
            await self.hub.family_board.chore_done(what, child["family_board_id"])
        except Exception as exc:  # noqa: BLE001
            log.info("wall chore: %s", type(exc).__name__)
            raise TileError(503, "unavailable", "The family board didn't answer. Try again.") from None
        item["done"] = True  # the board is read again within minutes; the wall shows the tick now
        self.cards.count_stars(child)
        self.hub.db.log("chores.done", "ok", person_id=child["id"], device_id=s.device_id, target=what)
        self._changed()
        return {"ok": True}

    async def _tick_shopping(self, s: Subject, item: str, done: bool) -> dict[str, Any]:
        if not item.replace("-", "").isalnum():
            raise TileError(404, "not_found", "That isn't on the list any more")
        if not self.hub.actions.is_live("shopping.add"):
            self.hub.db.log("shopping.check", "dry_run", person_id=s.person_id, device_id=s.device_id, target=item)
            return {"ok": True, "dry_run": True, "message": "Practice mode: the list was not changed"}
        try:
            await self.cards.tick_shopping(item, done)
        except Exception as exc:  # noqa: BLE001
            log.info("wall shopping: %s", type(exc).__name__)
            raise TileError(503, "unavailable", "The shopping list didn't answer. Try again.") from None
        self.hub.db.log("shopping.check", "ok", person_id=s.person_id, device_id=s.device_id, target=item)
        self._changed()
        return {"ok": True}

    # ------------------------------------------------------------ energy, tree, ask

    def energy(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """Watts right now from anything in Home Assistant that measures power: the whole house when there is a
        meter for it, and what is using the most."""
        house: float | None = None
        rows: list[dict[str, Any]] = []
        for eid, st in self.hub.home.states.items():
            a = st.get("attributes") or {}
            if not eid.startswith("sensor.") or a.get("device_class") != "power":
                continue
            try:
                watts = float(st.get("state")) * (1000 if a.get("unit_of_measurement") == "kW" else 1)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                continue
            name = str(a.get("friendly_name") or eid)
            if any(w in name.lower() for w in WHOLE_HOUSE):
                house = max(house or 0.0, watts)
            elif watts >= 1 and _meter_name(name).lower() != "balance":  # a panel's own remainder, not a thing
                rows.append({"name": _meter_name(name), "watts": round(watts)})
        rows.sort(key=lambda r: -r["watts"])
        if house is None and not rows:
            return {"watts": None, "rows": [], "line": "Nothing in the house measures its power yet"}
        return {"watts": round(house) if house is not None else None, "rows": rows[:5], "line": None}

    async def tree(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        t = self.hub.tree_lights
        if not t.enabled:
            return {"available": False, "line": "The Christmas tree isn't set up on the hub"}
        try:
            v = await asyncio.wait_for(t.view(can_save=False), OUTSIDE_WAIT_S)
        except Exception as exc:  # noqa: BLE001  unplugged after the holidays, most of the year
            log.info("wall tree: %s", type(exc).__name__)
            return {"available": False, "line": "The tree isn't plugged in"}
        now = f"Now: {v['summary']}" if v["on"] and v["vibe"] else v["summary"]
        return {"available": True, "on": v["on"], "line": v["note"] or now, "brightness": v["brightness"],
                "vibe": v["vibe"], "vibes": [{"id": x["id"], "name": x["name"]} for x in v["vibes"]]}

    async def ask(self, s: Subject, tile: dict[str, Any] | None = None) -> dict[str, Any]:
        from . import aiusage

        ready = self.hub.assistant.ready() and s.role != "pending" and not aiusage.blocked(self.hub, "assistant")
        chips = [c for c in self.hub.assistant.screens.chips(s, "home") if c["kind"] == "ask"] if ready else []
        return {"ready": ready, "line": None if ready else "Asking is switched off on the hub",
                "voice": ready and await self.hub.speech.ready(),  # the tablet shows its microphone button
                "chips": [c["text"] for c in chips]}
