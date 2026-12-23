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
import time
from datetime import datetime, timedelta
from typing import Any

from . import kidbedtime
from .home import iso
from .policy import Subject
from .smart import clock, hm

log = logging.getLogger("hub.walltiles")

KV_STEPS = "wall.steps"          # {"date": "2026-12-23", "done": {"<person>:<list>": ["Dressed", ...]}}

STEAM_OFF = "steam.off"          # timers.py: end of a steam, and its tries again
STEAM_FAN_OFF = "steam.fan_off"
STEAM_RETRY_S = 30
STEAM_FAN_MIN = 20               # the blower clears the room this long after
STEAM: dict[str, Any] = {"climate": "Steam Shower", "fan_after": "Shower Blower", "lengths_min": [10, 15, 20, 30],
                         "temp_range": [100, 115]}
STEAM_MAX_MIN = 30               # whatever a saved screen says
STEAM_MAX_TEMP = 115

BUS_WARN, BUS_ALERT = 10, 3
UPSTAIRS_BEFORE_MIN = 15
MAX_CAMERAS = 6
OUTSIDE_WAIT_S = 4.0
# A meter for the whole house, by name; anything else that reports watts is one appliance.
WHOLE_HOUSE = ("whole house", "whole home", "house power", "home power", "mains", "main panel", "total power", "grid")


class TileError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def key(tile: dict[str, Any]) -> str:
    return f"{tile['tile']}@{tile['x']},{tile['y']}"


def _first(name: Any) -> str:
    return (str(name or "").split() or [""])[0]


class WallTiles:
    def __init__(self, hub: Any):
        self.hub = hub

    # ------------------------------------------------------------ the tiles on one screen

    async def data(self, app: Any, s: Subject, layouts: list[list[dict[str, Any]]]) -> dict[str, Any]:
        makers = {"steam": self.steam, "countdown": self.countdown, "chores": self.chores, "cameras": self.cameras,
                  "energy": self.energy, "ask": self.ask, "tree": self.tree}
        out: dict[str, Any] = {}
        for t in (t for layout in layouts for t in layout):
            make = makers.get(t["tile"])
            if make is None or key(t) in out:
                continue
            try:
                got = make(s, t)
                out[key(t)] = await got if asyncio.iscoroutine(got) else got
            except Exception as exc:  # noqa: BLE001  one tile failing never takes the others down
                log.warning("wall tile %s failed: %s", t["tile"], type(exc).__name__)
                out[key(t)] = {"line": "The hub couldn't read this just now"}
        return out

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
        """Our own wall app at home (a shared tablet has nobody signed in: it asks for a long press), or a grown-up."""
        return not s.tv and (s.wall or s.role in ("admin", "adult"))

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
        return {"available": True, "on": on, "line": line, "temp": temp, "target": target,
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
        if not self.can_steam(s):
            raise TileError(403, "forbidden", "A grown-up starts the steam shower")
        lo, hi = STEAM["temp_range"]
        if minutes not in STEAM["lengths_min"] or minutes > STEAM_MAX_MIN:
            raise TileError(400, "bad_params", "Pick one of the lengths shown")
        if not lo <= temp <= min(hi, STEAM_MAX_TEMP):
            raise TileError(400, "bad_params", f"Pick {lo} to {hi} degrees")
        state = self.steam(s)
        if not state["available"]:
            raise TileError(503, "unavailable", state["line"])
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
                "target": temp}

    async def steam_stop(self, s: Subject) -> dict[str, Any]:
        """Anyone who sees the tile may stop it, whoever started it."""
        if self._steam_climate() is None:
            raise TileError(503, "unavailable", "Home Assistant has no steam shower")
        ok = await self.steam_off()
        self.hub.db.log("steam.stop", "ok" if ok else "error", person_id=s.person_id, device_id=s.device_id)
        if not ok:
            raise TileError(503, "unavailable", "The steam shower didn't answer. "
                            "The hub keeps trying to switch it off.")
        return {**self.steam(s), "on": False, "line": "Off", "ends_at": None}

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
            return self._bedtime(now)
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

    def _bedtime(self, now: datetime) -> dict[str, Any]:
        rows = [r for r in kidbedtime.kids(self.hub, now) if r["phase"] != "bedtime"]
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

    def _child(self, want: Any) -> dict[str, Any] | None:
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
            child = self._child(p.get("person"))
            if child is None:
                return {"title": "Bedtime" if p.get("list") == "bedtime" else "Get ready", "items": [],
                        "line": "Everyone's in bed" if p.get("person") == "next_to_bed" else "Nobody by that name"}
            done = self._steps().get(f"{child['id']}:{p.get('list') or 'steps'}") or []
            items = [{"id": str(x), "title": str(x), "done": str(x) in done, "kind": "step", "person": child["id"],
                      "list": p.get("list") or "steps"} for x in steps[:10]]
            left = sum(1 for x in items if not x["done"])
            return {"title": _first(child["name"]), "items": items,
                    "line": "All done" if not left else f"{left} to go"}
        only = self._child(p["person"]) if p.get("person") else None
        items = []
        linked = False
        for k in self.hub.db.people_with_role("child"):
            today = self.hub.smart.chores.get(k["id"])
            if today is None or (only is not None and k["id"] != only["id"]):
                continue
            linked = True
            items += [{"id": str(x["id"]), "title": x["title"], "done": bool(x["done"] or x["waiting"]),
                       "kind": "chore", "person": k["id"], "who": _first(k["name"]), "locked": bool(x.get("locked")),
                       "waiting": bool(x["waiting"])} for x in today.get("items") or []]
        items.sort(key=lambda x: x["done"])
        left = sum(1 for x in items if not x["done"])
        if not items:
            line = "No chores today" if linked else "The family board hasn't answered yet"
        else:
            line = "All done" if not left else f"{left} left"
        return {"title": "Chores", "items": items[:20], "line": line}

    async def tick(self, s: Subject, body: dict[str, Any]) -> dict[str, Any]:
        """Tick (or untick) one step, or say one of a child's chores is done."""
        if s.role not in ("admin", "adult", "tablet") or s.tv:
            raise TileError(403, "forbidden", "Not available")
        child = next((k for k in self.hub.db.people_with_role("child") if k["id"] == body.get("person")), None)
        what = str(body.get("id") or "")[:80]
        if child is None or not what:
            raise TileError(404, "not_found", "That isn't on the list any more")
        if body.get("kind") == "step":
            name = f"{child['id']}:{str(body.get('list') or 'steps')[:30]}"
            done = self._steps()
            row = [x for x in done.get(name) or [] if x != what]
            if body.get("done") is not False:
                row.append(what)
            done[name] = row[-20:]
            self.hub.db.kv_set(KV_STEPS, {"date": self.hub.policy.now().date().isoformat(), "done": done})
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
        self.hub.db.log("chores.done", "ok", person_id=child["id"], device_id=s.device_id, target=what)
        self._changed()
        return {"ok": True}

    # ------------------------------------------------------------ cameras, energy, tree, ask

    async def cameras(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        from .routes.cameras import camera_list

        if self.hub.frigate.enabled and not self.hub.frigate._info:  # nobody has asked for the cameras since a restart
            try:
                await asyncio.wait_for(self.hub.frigate.camera_info(), OUTSIDE_WAIT_S)
            except Exception as exc:  # noqa: BLE001
                log.info("wall cameras: %s", type(exc).__name__)

        allowed = self.hub.camera_sense.allowed_cameras(s)
        if not allowed:
            return {"cameras": [], "line": "The doorbell shows here when it rings"}
        want = (tile.get("params") or {}).get("cameras")
        rows = [c for c in camera_list(self.hub) if c["id"] in allowed]
        if isinstance(want, list) and want:
            rows = [c for w in want for c in rows if c["id"] == w or c["name"].lower() == str(w).lower()]
        out = [{"id": c["id"], "name": c["name"], "online": c["online"] is not False, "snapshot_url": c["snapshot_url"]}
               for c in rows[:MAX_CAMERAS]]
        return {"cameras": out, "line": None if out else "No cameras are answering"}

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
            elif watts >= 1:
                rows.append({"name": name.removesuffix(" Power").removesuffix(" power"), "watts": round(watts)})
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
        return {"available": True, "on": v["on"], "line": v["note"] or v["summary"], "brightness": v["brightness"],
                "vibe": v["vibe"], "vibes": [{"id": x["id"], "name": x["name"]} for x in v["vibes"]]}

    def ask(self, s: Subject, tile: dict[str, Any] | None = None) -> dict[str, Any]:
        from . import aiusage

        ready = self.hub.assistant.ready() and s.role != "pending" and not aiusage.blocked(self.hub, "assistant")
        chips = [c for c in self.hub.assistant.screens.chips(s, "home") if c["kind"] == "ask"] if ready else []
        return {"ready": ready, "line": None if ready else "Asking is switched off on the hub",
                "chips": [c["text"] for c in chips]}
