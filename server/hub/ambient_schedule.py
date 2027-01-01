"""Ambiance schedules: at a set time the hub turns TVs on and starts a scene, and can turn them off later.

A schedule is {name, tvs, days, at, until?, scene, power_on, power_off, enabled}. ``scene`` is "season" (the
hub's pick for the moment), "favorites" (one of the house's favorites), "shuffle" (any saved scene), or one
scene id. The hub prefers a scene whose clip it already saved, because that loops in the TV app without ads.

Starting a TV, in order, each step best effort:
1. Power: an Android box the hub reaches over network debugging gets HDMI-CEC One Touch Play (hub/tvcec.py);
   any TV with a Home Assistant media player (`media_entity`, the Apple TVs) gets `media_player.turn_on`.
2. The app: Android over adb (`monkey` on the launcher intent); an Apple TV through Home Assistant's
   `play_media` with the app's own link `thomascreek://ambience?id=<scene>`, which plays the scene at once.
3. The scene: a queued `tv_command` kind "ambience", which the app picks up when it connects (2 minutes).
At `until` the hub sends stop, and with power_off turns the TV off the same way it turned it on.

A kids' TV gets only scenes a child would see (the hub's lists, never a search result).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta
from typing import Any

from .db import new_id

log = logging.getLogger("hub.ambient")

KV = "tv.ambient.schedules"
KV_RUNS = "tv.ambient.schedule_runs"
_CLOCK = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
SCENE_CHOICES = ("season", "favorites", "shuffle")
LATE_S = 10 * 60          # a start missed by more than this (hub was down) is skipped, not run late
TICK_S = 30
MAX_SCHEDULES = 30
APP_LINK = "thomascreek://ambience?id={id}"


class ScheduleError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class AmbientSchedules:
    def __init__(self, hub: Any):
        self.hub = hub
        self._task: asyncio.Task | None = None

    # -- the list ---------------------------------------------------------------
    def rows(self) -> list[dict[str, Any]]:
        raw = self.hub.db.kv_get(KV) or []
        rows = [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []
        runs = self._runs()
        return [{**r, "last_run": runs.get(r["id"], {}).get("result")} for r in rows]

    def _store(self, rows: list[dict[str, Any]]) -> None:
        self.hub.db.kv_set(KV, [{k: v for k, v in r.items() if k != "last_run"} for r in rows])

    def _runs(self) -> dict[str, Any]:
        raw = self.hub.db.kv_get(KV_RUNS) or {}
        return raw if isinstance(raw, dict) else {}

    def get(self, sid: str) -> dict[str, Any]:
        row = next((r for r in self.rows() if r["id"] == sid), None)
        if row is None:
            raise ScheduleError(404, "not_found", "That schedule isn't there any more.")
        return row

    def save(self, body: dict[str, Any], sid: str | None = None, who: str | None = None) -> dict[str, Any]:
        rows = self.rows()
        old = next((r for r in rows if r["id"] == sid), None) if sid else None
        if sid and old is None:
            raise ScheduleError(404, "not_found", "That schedule isn't there any more.")
        row = self._clean({**(old or {}), **body})
        if old is None:
            if len(rows) >= MAX_SCHEDULES:
                raise ScheduleError(400, "too_many", f"Keep it to {MAX_SCHEDULES} schedules.")
            row.update(id=new_id("ams"), created_by=who, created_at=time.time())
            rows.append(row)
        else:
            row.update(id=old["id"], created_by=old.get("created_by"), created_at=old.get("created_at"))
            rows = [row if r["id"] == old["id"] else r for r in rows]
        self._store(rows)
        return {**row, "last_run": self._runs().get(row["id"], {}).get("result")}

    def delete(self, sid: str) -> None:
        rows = self.rows()
        if not any(r["id"] == sid for r in rows):
            raise ScheduleError(404, "not_found", "That schedule isn't there any more.")
        self._store([r for r in rows if r["id"] != sid])

    def _clean(self, body: dict[str, Any]) -> dict[str, Any]:
        name = " ".join(str(body.get("name") or "").split())[:60] or "Ambiance"
        tvs_ = body.get("tvs")
        known = self.hub.tv_app.tvs()
        if not isinstance(tvs_, list) or not tvs_:
            raise ScheduleError(400, "bad_request", "Pick at least one TV.")
        tvs = [str(t) for t in tvs_ if isinstance(t, str) and (known.get(t) or {}).get("status") == "approved"]
        if len(tvs) != len(tvs_):
            raise ScheduleError(400, "bad_request", "One of those TVs isn't approved in the house.")
        days = body.get("days", [0, 1, 2, 3, 4, 5, 6])
        if not isinstance(days, list) or not days or not all(isinstance(d, int) and not isinstance(d, bool)
                                                            and 0 <= d <= 6 for d in days):
            raise ScheduleError(400, "bad_request", "days are 0 (Monday) to 6 (Sunday).")
        at = body.get("at")
        if not isinstance(at, str) or not _CLOCK.fullmatch(at):
            raise ScheduleError(400, "bad_request", "Say when to start, like 17:30.")
        until = body.get("until") or None
        if until is not None and (not isinstance(until, str) or not _CLOCK.fullmatch(until) or until == at):
            raise ScheduleError(400, "bad_request", "Say when to stop, like 22:00, or leave it empty.")
        scene = body.get("scene") or "season"
        if scene not in SCENE_CHOICES and not (isinstance(scene, str) and self.hub.ambient.scenes.find(scene)):
            raise ScheduleError(400, "bad_request", "Pick the season, favorites, shuffle, or a scene in the list.")
        flags = {}
        for key, default in (("enabled", True), ("power_on", True), ("power_off", False)):
            value = body.get(key, default)
            if not isinstance(value, bool):
                raise ScheduleError(400, "bad_request", f"{key} is true or false.")
            flags[key] = value
        return {"name": name, "tvs": tvs, "days": sorted(set(days)), "at": at, "until": until, "scene": scene,
                **flags}

    # -- running ----------------------------------------------------------------
    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(20)
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("ambient schedules: %s", exc)
            await asyncio.sleep(TICK_S)

    @staticmethod
    def _due(clock: str, days: list[int], moment: datetime) -> str | None:
        """Today's date when `clock` came due within LATE_S and today is one of `days`, else None."""
        hh, mm = (int(x) for x in clock.split(":"))
        when = moment.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if 0 <= (moment - when).total_seconds() <= LATE_S and moment.weekday() in days:
            return when.date().isoformat()
        return None

    async def tick(self, now: datetime | None = None) -> list[str]:
        moment = self.hub.ambient._now(now)
        runs = self._runs()
        done: list[str] = []
        for row in self.rows():
            if not row.get("enabled"):
                continue
            state = runs.get(row["id"]) or {}
            day = self._due(row["at"], row["days"], moment)
            if day and state.get("started") != day:
                state["started"] = day
                runs[row["id"]] = state
                self.hub.db.kv_set(KV_RUNS, runs)
                await self.run(row, moment)
                runs = self._runs()
                done.append(f"start:{row['id']}")
                continue
            if row.get("until") and state.get("started") and state.get("stopped") != state.get("started"):
                hh, mm = (int(x) for x in row["until"].split(":"))
                started = datetime.fromisoformat(state["started"])
                end = datetime(started.year, started.month, started.day, hh, mm, tzinfo=moment.tzinfo)
                if row["until"] <= row["at"]:
                    end += timedelta(days=1)
                if 0 <= (moment - end).total_seconds() <= LATE_S:
                    state["stopped"] = state["started"]
                    runs[row["id"]] = state
                    self.hub.db.kv_set(KV_RUNS, runs)
                    await self.finish(row)
                    done.append(f"stop:{row['id']}")
        return done

    def pick(self, choice: str, child: bool, moment: datetime, salt: int = 0) -> dict[str, Any] | None:
        """The scene a schedule plays: a saved clip first, so it loops in the app."""
        scenes = self.hub.ambient.scenes
        if choice not in SCENE_CHOICES:
            item = scenes.item(choice)
            if item and not (child and item.get("category") == "search") and not scenes._out_of_season(item):
                return item
            choice = "season"
        if choice == "favorites":
            pool = [scenes.item(str(v.get("id"))) for v in scenes.house_favorites()]
            pool = [p for p in pool if p]
        elif choice == "shuffle":
            pool = [i for c in scenes.page(None, child, False, moment)["categories"] for i in c["items"]]
        else:
            page = scenes.page(None, child, False, moment)
            pool = [i for c in page["categories"] if c.get("kind") != "favorites" for i in c["items"]][:8]
        if not pool:
            return None
        ready = [p for p in pool if p.get("state") == "ready"] or pool
        if choice in ("shuffle", "favorites"):
            return ready[(moment.timetuple().tm_yday + moment.hour + salt) % len(ready)]
        return ready[0]

    async def run(self, row: dict[str, Any], moment: datetime | None = None, who: str = "schedule") -> dict[str, Any]:
        """Start the schedule now on every TV. Returns {"at", "tvs": [{"id","name","ok","steps"}]}."""
        moment = self.hub.ambient._now(moment)
        out = []
        for i, install_id in enumerate(row.get("tvs") or []):
            try:
                out.append(await self._start_tv(install_id, row, moment, i, who))
            except Exception as exc:  # noqa: BLE001
                log.warning("ambient schedule %s on %s: %s", row.get("id"), install_id, exc)
                out.append({"id": install_id, "ok": False, "steps": [f"Failed: {type(exc).__name__}"]})
        self.hub.db.log("ambient.schedule", "ok" if all(t["ok"] for t in out) else "partial",
                        target=row.get("id"), source=who)
        result = {"at": time.time(), "tvs": out}
        runs = self._runs()
        runs[row["id"]] = {**(runs.get(row["id"]) or {}), "result": result}
        self.hub.db.kv_set(KV_RUNS, runs)
        return result

    async def _start_tv(self, install_id: str, row: dict[str, Any], moment: datetime, salt: int,
                        who: str) -> dict[str, Any]:
        from . import tvs as tvs_mod

        tv = self.hub.tv_app.tvs().get(install_id) or {}
        name = tv.get("name") or "TV"
        if tv.get("status") != "approved":
            return {"id": install_id, "name": name, "ok": False, "steps": ["Not approved in the house any more."]}
        kids = tv.get("profile") == "kids"
        scene = self.pick(str(row.get("scene") or "season"), kids, moment, salt)
        if scene is None:
            return {"id": install_id, "name": name, "ok": False, "steps": ["The hub has no scenes yet."]}
        steps: list[str] = []
        apple = _is_apple(tv)
        if row.get("power_on", True):
            steps.append(await self._power(install_id, tv, True))
        if tvs_mod._can_adb(self.hub, tv) and not apple:
            try:
                await tvs_mod._adb_launch(self.hub, tv, restart=False)
                steps.append("Opened the app.")
            except Exception as exc:  # noqa: BLE001
                steps.append(f"Couldn't open the app ({getattr(exc, 'message', type(exc).__name__)}).")
        elif tv.get("media_entity"):
            data: dict[str, Any] = {"entity_id": tv["media_entity"]}
            if apple:
                data.update(media_content_type="url", media_content_id=APP_LINK.format(id=scene["id"]))
            else:
                data.update(media_content_type="app", media_content_id=self.hub.tv_app.cfg.package)
            try:
                await self.hub.ha.call_service("media_player", "play_media", data)
                steps.append("Opened the app through Home Assistant.")
            except Exception as exc:  # noqa: BLE001
                steps.append(f"Home Assistant couldn't open the app ({type(exc).__name__}).")
        sent = self.hub.tv_app.enqueue_command(install_id, {"action": "play", "kind": "ambience",
                                                            "ambience_id": scene["id"], "title": scene["title"][:120]})
        self.hub.bus.publish({"type": "tv_command", "data": sent}, device_id=f"tv:{install_id}")
        self.hub.ambient.scenes.want(scene["id"])
        steps.append(f"Sent {scene['title'][:60]}.")
        return {"id": install_id, "name": name, "ok": True, "scene": scene["id"], "steps": steps}

    async def finish(self, row: dict[str, Any]) -> None:
        for install_id in row.get("tvs") or []:
            tv = self.hub.tv_app.tvs().get(install_id) or {}
            if tv.get("status") != "approved":
                continue
            sent = self.hub.tv_app.enqueue_command(install_id, {"action": "stop"})
            self.hub.bus.publish({"type": "tv_command", "data": sent}, device_id=f"tv:{install_id}")
            if row.get("power_off"):
                await self._power(install_id, tv, False)

    async def _power(self, install_id: str, tv: dict[str, Any], on: bool) -> str:
        from . import tvs as tvs_mod

        word = "on" if on else "off"
        if tvs_mod._can_adb(self.hub, tv) and not _is_apple(tv):
            try:
                result = await tvs_mod.act(self.hub, install_id, {"action": "tv_power", "power": word}, "schedule")
                return str(result.get("message") or f"Turned the TV {word}.")
            except Exception as exc:  # noqa: BLE001
                if not tv.get("media_entity"):
                    return f"Couldn't turn the TV {word} ({getattr(exc, 'message', type(exc).__name__)})."
        if tv.get("media_entity"):
            try:
                await self.hub.ha.call_service("media_player", f"turn_{word}", {"entity_id": tv["media_entity"]})
                return f"Turned it {word} through Home Assistant."
            except Exception as exc:  # noqa: BLE001
                return f"Home Assistant couldn't turn it {word} ({type(exc).__name__})."
        return f"No way to turn this TV {word}: no network debugging and no Home Assistant player."


def _is_apple(tv: dict[str, Any]) -> bool:
    from .tvstate import is_apple

    return is_apple(tv, {})
