"""Frigate watchdog: notice when the cameras stop pulling live pictures, restart Frigate, and tell an admin.

Nov 26 2026: one of Frigate's own processes died. Its web page and API kept answering (the hub's ping to
`/api/version` stayed green), but `/api/stats` stopped moving and nothing was recorded for three days. So this
watches what Frigate is actually doing, not whether it answers:

- **frozen**: `/api/stats` answers, but its `service.last_updated` hasn't moved for STALE_S. Compared with the
  value seen before, not with the hub's clock, so the two machines' clocks don't matter.
- **no feeds**: every enabled camera is at 0 frames a second.
- **unreachable**: Frigate doesn't answer at all. The API can't restart it then; the admin page says so and the
  house brain's service check tells the admin.

A frozen Frigate or one with no feeds, for FAIL_FOR_S, is restarted through its own API (`POST /api/restart`),
then left alone for GRACE_S while it comes back. Another restart in the same incident waits longer each time
(BACKOFF_S), and there are at most MAX_PER_DAY restarts a day. The admin gets one push when it starts, and one
when the cameras are back or when restarting didn't help.

One camera without a picture for CAMERA_DOWN_S is a camera problem (power, network, a changed address), not a
Frigate one: no restart, one push naming it (again after a day if it lasts), one when it is back.

Nothing here logs an address or a camera login: Frigate's stats carry stream addresses with passwords in them,
and only frame rates and names are read.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

log = logging.getLogger("hub.frigatewatch")

KV = "frigate.watch"
CHECK_S = 60.0
STALE_S = 180.0
FAIL_FOR_S = 180.0
GRACE_S = 360.0
BACKOFF_S = (0.0, 15 * 60.0, 60 * 60.0, 4 * 3600.0)
MAX_PER_DAY = 6
CAMERA_DOWN_S = 15 * 60.0
RETELL_S = 24 * 3600.0
STARTING_S = 150.0

PROBLEMS = {
    "frozen": "Frigate is frozen: it answers, but its cameras stopped updating",
    "no_feeds": "Frigate is running but no camera is sending pictures",
    "unreachable": "Frigate isn't answering",
}
WAS = {"frozen": "frozen", "no_feeds": "without pictures", "unreachable": "unreachable"}


GROUP = "frigate.watch"  # whole-Frigate notices (frozen, no feeds, restarted, back)


def camera_group(name: str) -> str:
    """One camera's own notice group. The Inbox shows one row per group, so a camera coming back must not
    share a group with another camera that is still dark; its row is cleared when its picture returns."""
    return f"{GROUP}:{name}"


def _fps(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def assess(stats: dict[str, Any], enabled: dict[str, bool] | None = None) -> dict[str, Any]:
    """Frame rates from one `/api/stats` body: {cameras: {name: fps}, live, total, uptime, updated}.

    `enabled` (name -> on) leaves switched-off cameras out; a camera missing from it counts as on.
    """
    raw_cams, raw_service = stats.get("cameras"), stats.get("service")
    cams: dict[str, Any] = raw_cams if isinstance(raw_cams, dict) else {}
    service: dict[str, Any] = raw_service if isinstance(raw_service, dict) else {}
    fps = {str(name): round(_fps((c or {}).get("camera_fps")), 1) for name, c in cams.items()
           if (enabled or {}).get(str(name), True)}
    return {
        "cameras": fps,
        "live": sum(1 for v in fps.values() if v > 0),
        "total": len(fps),
        "uptime": _fps(service.get("uptime")),
        "updated": service.get("last_updated"),
    }


def label(name: str, names: dict[str, str] | None = None) -> str:
    """A camera's name for people: Frigate's friendly name, else `140_front_house` -> `Front house`."""
    if names and names.get(name):
        return names[name]
    words = [w for w in name.split("_") if w and not w.isdigit()]
    return " ".join(words).capitalize() or name


def ago(s: float) -> str:
    s = max(0, int(s))
    return f"{s // 60} min" if s < 3600 else f"{s // 3600} h" if s < 86400 else f"{s // 86400} d"


class FrigateWatch:
    def __init__(self, h: Any) -> None:
        self.h = h
        self._task: asyncio.Task[None] | None = None
        self.state = "unknown"  # ok | frozen | no_feeds | unreachable | starting | unknown | off
        self.problem_since: float | None = None
        self.checked: float | None = None
        self.last: dict[str, Any] = {}
        self.dead_since: dict[str, float] = {}
        self._dead_loaded = False  # dead_since is kept, so a hub restart doesn't make "dark for hours" read "18 min"
        self._updated: Any = None
        self._updated_at: float | None = None
        self.names: dict[str, str] = {}

    # -- settings and saved state -----------------------------------------------------------------------------------
    @property
    def cfg(self) -> Any:
        return self.h.config.frigate

    @property
    def enabled(self) -> bool:
        return bool(self.h.frigate.enabled and getattr(self.cfg, "watchdog", True))

    def saved(self) -> dict[str, Any]:
        raw = self.h.db.kv_get(KV) or {}
        return dict(raw) if isinstance(raw, dict) else {}

    def _save(self, **kw: Any) -> None:
        s = self.saved()
        s.update(kw)
        self.h.db.kv_set(KV, s)

    def restarts(self, now: float | None = None) -> list[float]:
        now = time.time() if now is None else now
        return [float(t) for t in self.saved().get("restarts") or [] if now - float(t) < 86400]

    def in_grace(self, now: float | None = None) -> bool:
        """Just restarted: Frigate is coming back, so a missing answer isn't news."""
        now = time.time() if now is None else now
        last = float(self.saved().get("restarted_at") or 0)
        return bool(last) and now - last < GRACE_S

    # -- the loop ---------------------------------------------------------------------------------------------------
    def start(self) -> None:
        if self._task is None and self.enabled:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(30)
        while True:
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - next pass tries again
                log.info("frigate watch: %s", type(exc).__name__)
            await asyncio.sleep(CHECK_S)

    async def _read(self) -> dict[str, Any] | None:
        fr = self.h.frigate
        try:
            stats = await fr.get_json("/api/stats")
        except Exception:  # noqa: BLE001 - the adapter recorded why
            return None
        enabled: dict[str, bool] = {}
        try:
            info = await fr.camera_info(max_age=600)
            enabled = {n: bool(i.get("enabled", True)) for n, i in info.items()}
            self.names = {n: str(i["name"]) for n, i in info.items() if i.get("name")}
        except Exception:  # noqa: BLE001 - stats alone are enough
            pass
        return assess(stats if isinstance(stats, dict) else {}, enabled)

    async def check(self, now: float | None = None) -> str:
        """One pass. Returns the state it found."""
        now = time.time() if now is None else now
        self.checked = now
        if not self.enabled:
            self.state = "off"
            return self.state
        seen = await self._read()
        if seen is None:
            state = "unreachable"
        else:
            self.last = seen
            if seen["updated"] != self._updated or self._updated_at is None:
                self._updated, self._updated_at = seen["updated"], now
            if 0 < seen["uptime"] < STARTING_S:
                state = "starting"
            elif now - (self._updated_at or now) >= STALE_S:
                state = "frozen"
            elif seen["total"] and not seen["live"]:
                state = "no_feeds"
            else:
                state = "ok"
        if state in PROBLEMS:
            self.problem_since = self.problem_since or now
        elif state == "ok":
            self.problem_since = None  # "starting" keeps it: a restart that never finishes is still the same problem
        self.state = state
        if state == "ok" and seen is not None:
            await self._cameras(seen, now)
        await self._incident(state, now)
        return state

    # -- whole Frigate: restart and tell -----------------------------------------------------------------------------
    async def _incident(self, state: str, now: float) -> None:
        s = self.saved()
        incident = s.get("incident") if isinstance(s.get("incident"), dict) else None
        if state == "ok":
            if incident:
                live, total = self.last.get("live", 0), self.last.get("total", 0)
                n = int(incident.get("restarts") or 0)
                how = f" after {n} restart{'s' if n != 1 else ''}" if n else ""
                was = WAS.get(str(incident.get("kind")), "down")
                await self._tell("Cameras are back", f"Frigate is pulling live pictures again{how}: {live} of {total} "
                                 f"cameras live. It was {was} for {ago(now - float(incident.get('since') or now))}.")
                self._save(incident=None)
            return
        if state not in ("frozen", "no_feeds") or self.in_grace(now):
            return
        if self.problem_since is None or now - self.problem_since < FAIL_FOR_S:
            return
        if incident is None:
            incident = {"kind": state, "since": self.problem_since, "restarts": 0, "gave_up": False}
        n = int(incident.get("restarts") or 0)
        wait = BACKOFF_S[min(n, len(BACKOFF_S) - 1)]
        last = float(s.get("restarted_at") or 0)
        today = self.restarts(now)
        if not getattr(self.cfg, "auto_restart", True):
            if not incident.get("told"):
                incident["told"] = True
                await self._tell(PROBLEMS[state].split(":")[0], PROBLEMS[state] + ". Automatic restarts are off, so "
                                 "restart it from the admin page (Connections, Camera feeds).")
            self._save(incident=incident)
            return
        if len(today) >= MAX_PER_DAY or (n >= len(BACKOFF_S) and not incident.get("gave_up")):
            if not incident.get("gave_up"):
                incident["gave_up"] = True
                await self._tell("Frigate still isn't recording", f"{PROBLEMS[state]}. The hub restarted it {n} times "
                                 "and it didn't help, so it has stopped trying. Check the NVR itself (power, disk, the "
                                 "Coral) and restart the Frigate container there.")
            self._save(incident=incident)
            return
        if incident.get("gave_up") or now - last < wait:
            self._save(incident=incident)
            return
        ok, why = await self.restart(now, reason=state)
        incident["restarts"] = n + 1
        if n == 0:
            since = ago(now - float(incident["since"]))
            await self._tell(PROBLEMS[state].split(":")[0], f"{PROBLEMS[state]} ({since}). "
                             + ("The hub restarted it and will tell you when the cameras are back." if ok
                                else f"The hub tried to restart it, but {why}."))
        self._save(incident=incident)

    async def restart(self, now: float | None = None, *, reason: str = "admin") -> tuple[bool, str]:
        """Ask Frigate to restart itself. (done, short reason)."""
        now = time.time() if now is None else now
        try:
            await self.h.frigate.request("POST", "/api/restart")
        except Exception as exc:  # noqa: BLE001
            why = "Frigate didn't take the restart" if "answered" in str(exc) else "Frigate couldn't be reached"
            log.warning("frigate watch: restart (%s) failed: %s", reason, type(exc).__name__)
            return False, why
        log.warning("frigate watch: restarted Frigate (%s)", reason)
        self._save(restarted_at=now, restarts=self.restarts(now) + [now], last_reason=reason)
        if reason not in ("why", "admin"):  # a press is logged by whoever ran it (hub/selffix.py)
            from . import selffix

            selffix.log(self.h, key="service:frigate", area="house", action="frigate_restart", by="hub", ok=True,
                        words=f"Restarted Frigate: it was {WAS.get(reason, reason)}.", title="Camera feeds",
                        now=now)
        # dead_since is kept: a camera that was dark before the restart and stays dark has been dark all along.
        return True, "restarting"

    # -- one camera at a time ----------------------------------------------------------------------------------------
    async def _cameras(self, seen: dict[str, Any], now: float) -> None:
        saved = self.saved()
        told = {k: float(v) for k, v in (saved.get("told") or {}).items()}
        if not self._dead_loaded:
            self._dead_loaded = True
            raw = saved.get("dead_since")
            kept: dict[str, Any] = raw if isinstance(raw, dict) else {}
            for k, v in kept.items():
                self.dead_since.setdefault(str(k), float(v))
        before = dict(self.dead_since)
        changed = False
        for name, fps in seen["cameras"].items():
            if fps > 0:
                self.dead_since.pop(name, None)
                if name in told:
                    told.pop(name)
                    changed = True
                    await self._clear(name)  # its "no picture" notice leaves the Inbox; no "is back" row
                continue
            since = self.dead_since.setdefault(name, now)
            if now - since >= CAMERA_DOWN_S and now - told.get(name, 0) >= RETELL_S:
                told[name] = now
                changed = True
                await self._tell(f"{label(name, self.names)} camera has no picture",
                                 f"{label(name, self.names)} hasn't sent Frigate a picture for {ago(now - since)}. "
                                 "The other cameras are fine, so check that camera's power and network (an address "
                                 "that changed is a common cause).", group=camera_group(name))
        for name in [n for n in told if n not in seen["cameras"]]:
            told.pop(name)
            changed = True
            await self._clear(name)  # the camera was taken out of Frigate
        for name in [n for n in self.dead_since if n not in seen["cameras"]]:
            self.dead_since.pop(name)
        if changed or self.dead_since != before:
            self._save(told=told, dead_since=dict(self.dead_since))

    async def _tell(self, title: str, body: str, *, group: str = GROUP) -> None:
        try:
            await self.h.notify.send(title=title[:120], body=body[:600], cat="systems", level="maintenance",
                                     roles=["admin"], ref="thomascreek://systems", group_key=group,
                                     sort=False)
        except Exception as exc:  # noqa: BLE001 - the admin page still shows it
            log.info("frigate watch: push failed: %s", type(exc).__name__)

    async def _clear(self, name: str) -> None:
        try:
            await self.h.notify.clear_group(camera_group(name), reason="fixed")
        except Exception as exc:  # noqa: BLE001 - the notice just stays until read
            log.info("frigate watch: clear failed: %s", type(exc).__name__)

    # -- the admin page ----------------------------------------------------------------------------------------------
    def row(self, now: float | None = None) -> dict[str, Any] | None:
        """The admin page's "Camera feeds" row, or None when the watchdog is off."""
        if not self.enabled:
            return None
        now = time.time() if now is None else now
        live, total = self.last.get("live", 0), self.last.get("total", 0)
        dead = [n for n, fps in (self.last.get("cameras") or {}).items() if fps <= 0]
        bits = []
        if total:
            bits.append(f"{live} of {total} live")
        restarts = self.restarts(now)
        last = self.saved().get("restarted_at")
        if last:
            today = f" ({len(restarts)} today)" if len(restarts) > 1 else ""
            bits.append(f"restarted {ago(now - float(last))} ago{today}")
        error = None
        if self.state in PROBLEMS:
            error = PROBLEMS[self.state] + (f" for {ago(now - self.problem_since)}" if self.problem_since else "")
            if self.in_grace(now):
                error += "; restarting"
        elif self.state == "ok" and dead:
            names = ", ".join(f"{label(n, self.names)} ({ago(now - self.dead_since.get(n, now))})" for n in dead[:4])
            error = f"no picture from {names}"
        note = " · ".join(bits) or ("restarting" if self.state == "starting" else "checking")
        row = {"id": "frigate_feeds", "title": "Camera feeds", "enabled": True, "ok": self.state == "ok" and not dead,
               "last_ok": self.checked if self.state == "ok" else None, "error": error, "note": note,
               "checked": self.checked, "down_since": self.problem_since}
        if self.state == "ok" and dead:
            row["attention"] = self.dark_attention(dead, live, now)
        return row

    def dark_attention(self, dead: list[str], live: int, now: float) -> dict[str, str] | None:
        """The "Needs you" item when Frigate is fine but some cameras have no picture (Dec 23 2026: one dark camera
        read "Camera feeds is down: Broken" while 13 of 14 were live). Names the cameras, is a "Check soon", and
        waits CAMERA_DOWN_S like the push does, so a camera that blinks for a minute isn't listed."""
        long = sorted(n for n in dead if now - self.dead_since.get(n, now) >= CAMERA_DOWN_S)
        if not long:
            return None
        if len(long) == 1:
            what = f"{label(long[0], self.names)} camera has no picture"
        else:
            what = f"{len(long)} cameras have no picture"
        names = ", ".join(f"{label(n, self.names)} for {ago(now - self.dead_since.get(n, now))}" for n in long[:4])
        others = f"; the other {live} camera{'s are' if live != 1 else ' is'} fine" if live else ""
        return {"key": "camera_dark:" + ",".join(long), "level": "warn",
                "text": f"{what}: {names}{others}. Check its power and network, or restart the camera"}
