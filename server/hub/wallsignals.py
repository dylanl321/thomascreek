"""What a wall tablet should notice right now (Dec 2026): a camera over its page, and its own light.

Dylan, Dec 23 2026: "When there is movement or door bell show the camera on the main screen but don't take all focus
just for movement. Add led indicator to things." So a press on the doorbell is `big` (the tablet shows it large until
the door is answered or its time is up), and movement is a small card in a corner that goes by itself.

`GET /v1/wall/now` is a read of its own: it asks nothing outside the hub, so a tablet has it at once, not after the
slowest tile on its screen. The `wall_now` event says to read it again; it carries nothing.

The rules are the door alerts' own (hub/home_alerts.py): their switch, their quiet hours, their kids switch, and only
cameras the caller may see. In quiet hours only an alarm, the doorbell and a door left open light a tablet.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any

from .alerts import HAZARD_CLASSES, STALE_S
from .camerasense import kind_of
from .policy import Subject
from .smart import hm
from .wallcameras import LEADERS, short, what

log = logging.getLogger("hub.wallsignals")

MOVE_S = 45                 # how long movement stays on the wall; more of it starts this again
FLASH_S = 10                # the doorbell's white, before it settles to blue
FILM_LEVEL = 0.12           # beside a screen in the dark
MOVE_WORDS = {"person": "Someone", "package": "A package", "animal": "An animal"}
HAZARD_WORDS = {"moisture": "Water leak", "smoke": "Smoke", "gas": "Gas", "carbon_monoxide": "Carbon monoxide"}

RED, WHITE, BLUE = "#E5665A", "#FFFFFF", "#8FB4FF"
GAME = "#4F6BFF"
AMBER, ORANGE, TEAL, VIOLET, GREEN = "#E8B04A", "#F2994A", "#5FD0B2", "#BB6BD9", "#62C96F"

Light = dict[str, Any]


def _light(color: str, level: float, why: str, pulse: bool = False) -> Light:
    return {"color": color, "level": level, "pulse": pulse, "why": why}


class WallSignals:
    def __init__(self, hub: Any):
        self.hub = hub
        self._moved: dict[str, dict[str, Any]] = {}     # camera id: the last thing worth showing there

    # ------------------------------------------------------------ what happens

    def nudge(self) -> None:
        self.hub.bus.publish({"type": "wall_now", "data": {}})

    def note(self, e: dict[str, Any], now: float | None = None) -> None:
        """Frigate saw something. Traffic never shows, nor what is old by the time it arrives."""
        now = time.time() if now is None else now
        kind, cam, start = kind_of(str(e.get("label") or "")), str(e.get("camera") or ""), e.get("start_time")
        if e.get("false_positive") or kind not in LEADERS or not cam:
            return
        if isinstance(start, (int, float)) and now - start > STALE_S:
            return
        if (self._moved.get(cam) or {}).get("id") == e.get("id"):
            return  # the same visit, now with its picture
        who = str(e.get("sub_label") or "") if isinstance(e.get("sub_label"), str) else ""
        self._moved[cam] = {"id": str(e.get("id")), "at": now, "who": who or MOVE_WORDS.get(kind) or what(e)}
        self.nudge()

    # ------------------------------------------------------------ what a tablet shows

    def now(self, s: Subject, mode_light: Light | None = None,
            going: str | None = None, glow: Light | None = None, on: Light | None = None) -> dict[str, Any]:
        """`going` is what the room is at (hub/wallactivity.py): a film wants the dark, a game its own blue. `glow` is
        the tablet's everyday colour, for when nothing else lights it, `on` the one of the service that plays
        (hub/wallon.py)."""
        at = time.time()
        # A child is asleep beside this one: from bedtime to waking only an alarm lights it, with no camera over it.
        asleep = self.hub.wall_kids.on(s) and self.hub.wall_kids.moment(s) == "night"
        alert = None if asleep else self._alert(s, at)
        out: dict[str, Any] = {"alert": alert}
        try:
            if asleep:
                return {**out, "light": self._hazard()}
            light = self._pick(s, at, alert)
            if going == "playing":
                if light and not light["pulse"] and not (alert and alert["big"]):
                    light["level"] = min(light["level"], FILM_LEVEL)
                light = light or on
            elif going == "console":
                light = light or _light(GAME, 0.35, "The PlayStation is on")
            else:
                if self.hub.home_alerts.quiet(None):
                    on = None
                light = light or on or mode_light or self._finished() or self._everyday(glow)
            out["light"] = light
        except Exception as exc:  # noqa: BLE001  the light never costs a tablet its doorbell
            log.warning("wall light failed: %s", type(exc).__name__)
            out["light"] = None if asleep else mode_light
        return out

    def _alert(self, s: Subject, at: float) -> dict[str, Any] | None:
        if not self.hub.home_alerts.shows_on(s.is_child_like):
            return None
        allowed = self.hub.camera_sense.allowed_cameras(s)
        ring = self.hub.home_alerts.ringing(at)
        if ring:
            cam = ring.get("camera") if ring.get("camera") in allowed else None
            return self._shown(ring["id"], "doorbell", ring["title"], cam, float(ring["at"]) + float(ring["ttl_s"]))
        if self.hub.home_alerts.quiet(at):
            return None
        rows = [(m["at"], cam, m) for cam, m in self._moved.items()
                if cam in allowed and at - m["at"] < MOVE_S]
        if not rows:
            return None
        began, cam, m = max(rows, key=lambda r: r[0])
        return self._shown(m["id"], "movement", f"{m['who']} at {self._place(cam)}", cam, began + MOVE_S)

    def _place(self, cam: str) -> str:
        info = self.hub.frigate._info.get(cam) or {}
        return short(str(info.get("name") or cam.replace("_", " ").title()))

    def _shown(self, id_: str, kind: str, title: str, cam: str | None, until: float) -> dict[str, Any]:
        out: dict[str, Any] = {"id": id_, "kind": kind, "title": title, "big": kind == "doorbell",
                               "left_s": max(1, round(until - time.time()))}
        if cam:
            info = self.hub.frigate._info.get(cam) or {}
            out["camera"] = {"id": cam, "name": self._place(cam), "online": info.get("online") is not False,
                             "snapshot_url": f"/v1/cameras/{cam}/snapshot.jpg",
                             "frame_url": f"/v1/wall/cameras/{cam}/frame.jpg", "active": True, "every_s": 1}
        return out

    # ------------------------------------------------------------ the light, most urgent first

    def _pick(self, s: Subject, at: float, alert: dict[str, Any] | None) -> Light | None:
        quiet = self.hub.home_alerts.quiet(at)
        if hazard := self._hazard():
            return hazard
        if alert and alert["kind"] == "doorbell":
            ring = self.hub.home_alerts.ringing(at) or {}
            if at - float(ring.get("at") or 0) < FLASH_S:
                return _light(WHITE, 1.0, alert["title"], pulse=True)
            return _light(BLUE, 0.7, alert["title"])
        if not quiet and (leaving := self._leaving()):
            return leaving
        if alert:
            return _light(BLUE, 0.35, alert["title"])
        if left := self._left_open(s, dim=quiet):
            return left
        if not quiet and not s.is_child_like and self.hub.wall_tiles.steam(s).get("on"):
            return _light(TEAL, 0.4, "The steam shower is on")
        return None

    def _hazard(self) -> Light | None:
        for eid in self.hub.alerts.hazards():
            st = self.hub.home.states.get(eid) or {}
            attrs = st.get("attributes") or {}
            if st.get("state") == "on" and attrs.get("device_class") in HAZARD_CLASSES:
                name = attrs.get("friendly_name") or eid.split(".", 1)[1].replace("_", " ").capitalize()
                return _light(RED, 0.9, f"{HAZARD_WORDS[attrs['device_class']]}: {name}", pulse=True)
        return None

    def _leaving(self) -> Light | None:
        """The last ten minutes before the door on a school morning."""
        c = self.hub.wall_tiles.countdown(None, {"params": {"target": "school_bus"}})
        if not c.get("at"):
            return None
        left = (datetime.fromisoformat(c["at"].replace("Z", "+00:00")) - self.hub.policy.now()).total_seconds() / 60
        if left > c["warn_min"]:
            return None
        minutes = max(1, round(left))
        why = f"Out the door in {minutes} minute{'s' if minutes != 1 else ''}"
        return _light(RED, 0.7, why) if left <= c["alert_min"] else _light(AMBER, 0.5, why)

    def _left_open(self, s: Subject, dim: bool) -> Light | None:
        """From locking-up time until 3 am: a garage still open or a door still unlocked."""
        now = self.hub.policy.now()
        m, late = now.hour * 60 + now.minute, hm(self.hub.config.smart.lockup_time, 1290)
        if s.is_child_like or 180 <= m < late:
            return None
        if not self.hub.policy.has(s, "doors"):
            return None
        row = next((x for x in self.hub.household.open_things() if x["kind"] in ("garage", "lock")), None)
        return _light(ORANGE, 0.12 if dim else 0.3, str(row["title"])) if row else None

    def _everyday(self, glow: Light | None) -> Light | None:
        """Off in quiet hours, at bedtime and while nobody is home."""
        if glow is None or self.hub.home_alerts.quiet(None) or self.hub.wall.mode() in ("bedtime", "away"):
            return None
        return dict(glow)

    def _finished(self) -> Light | None:
        """Nothing else going on: the washer or the printer is waiting for somebody."""
        if self.hub.home_alerts.quiet(None):
            return None
        for a in self.hub.home.appliances():
            words = str(a["status"]).lower()
            if a["available"] and a["type"] in ("washer", "dryer", "dishwasher") and \
                    ("finish" in words or "complete" in words):
                return _light(VIOLET, 0.2, f"{a['name']} is done")
        prints = self.hub.workshop.summaries() if self.hub.workshop.enabled else []
        if any(p["online"] and p["state"] == "done" for p in prints):
            return _light(GREEN, 0.2, "The 3D print is done")
        return None
