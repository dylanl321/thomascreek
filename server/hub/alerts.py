"""Opt-in house alerts: Frigate detections, the doorbell, Home Assistant sensors,
and alerts sent by Home Assistant automations.

Each person chooses their own alerts (``alert_prefs`` table). Alerts are off for
a person until they switch them on; the choices underneath start at sensible
defaults. Dylan chooses which
extra Home Assistant things are on offer and, if auto-detection misses it, which
entity is the doorbell (``hub_kv`` key ``alerts.sources``).

Everything goes out through ``Notifier.send``, so it also lands in the person's
inbox. Quiet hours make an alert silent instead of dropping it; the doorbell,
leaks and smoke still ring unless the person turned that off.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import ssl
import time
from datetime import datetime, time as dtime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from .state import Hub

from .alertlife import AlertTimings
from .db import new_id

log = logging.getLogger("hub.alerts")

WEBHOOK_SECRET = "alerts.webhook_token"
ALERT_ROLES = ("admin", "adult")  # cameras, doors and garage are grown-up alerts

# Frigate labels grouped into what a person picks per camera.
LABEL_GROUPS = {
    "person": {"person"},
    "car": {"car", "motorcycle", "truck", "bus"},
    "animal": {"dog", "cat", "deer", "bear", "horse", "fox", "raccoon"},
}
LABEL_TITLES = {"person": "Person", "car": "Car", "animal": "Animal"}
PACKAGE_LABELS = {"package"}
HAZARD_CLASSES = {"moisture", "smoke", "gas", "carbon_monoxide"}
SCAN_S = 30.0  # how long a scan of the entities for doorbells, garages and hazards is kept
DOORBELL_WORDS = re.compile(r"doorbell|door bell|visitor|\bding\b|\bring\b", re.I)
DEAD_STATES = {"unavailable", "unknown", "", None}
OPEN_STATES = {"on", "open", "opening", "unlocked", "detected"}

DEFAULT_PREFS: dict[str, Any] = {
    "on": True,
    "doorbell": True,
    "package": True,
    "cameras": {},          # camera id -> ["person", "car", "animal"]; filled from DEFAULT_CAMERAS on first read
    "skip_known": True,     # skip faces/plates Frigate recognised (sub_label)
    "only_away": False,     # camera alerts only when nobody is home
    "gap_s": 300,           # one alert per camera and kind in this window
    "garage": True,         # a garage door left open
    "hazards": True,        # leak, smoke, gas, CO
    "away_doors": False,    # an outside door opens while nobody is home
    "entities": {},         # extra Home Assistant entities -> bool
    "automations": True,    # alerts sent by Home Assistant automations
    "overnight": True,      # the morning note on what the cameras saw overnight (hub/camerasense.py), quiet
    "now_playing": True,    # the Now playing Live Activity on the Lock Screen (hub/nowplaying_live.py)
    "lock_screen": True,    # the one House moment card on the Lock Screen (hub/lockscreen.py); pushes don't change
    # Firewalla alarms about the house network (Dylan only). No push unless switched on; History keeps them.
    "network": {"new_device": False, "security": False, "internet": False, "vpn": False, "offline": False},
    # Firewalla alarms about the kids' devices (parents). Off by default too.
    "kids": {"adult": False, "bedtime": False, "gaming": False, "video": False, "bandwidth": False},
    # Official weather alerts (NWS at home, DWD on a trip in Germany). Grown-ups only; on by default.
    "weather": {"warnings": True, "watches": True, "advisories": False, "trips": True},
    "quiet": {"on": False, "from": "22:00", "to": "06:30", "ring_urgent": True},
}
DEFAULT_CAMERA_WORDS = ("frontdoor", "front_door", "sidedoor", "side_door")
# A Frigate event first heard this long after it started (a hub restart, a detection that only later stopped
# being a false positive, a parked car's update) goes to History, never to a phone: "a person at the door"
# an hour late is worse than none. The live feed hears a real one within a few seconds.
STALE_S = 180
# A camera alert leaves the Lock Screen and the inbox this long after Frigate says the person (car, animal) left,
# unless something newer arrived on that camera. Packages stay: a package is still there when the carrier leaves.
LEFT_S = 120
# A ring counts as answered when a door by it opens or unlocks within this long.
ANSWER_S = 600
ANSWER_WORDS = re.compile(r"front|entry|breezeway|porch|foyer|main door", re.I)
GAPS = (60, 300, 900, 3600)


def _is_time(v: Any) -> bool:
    return isinstance(v, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v) is not None


class Alerts:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self._last: dict[tuple[str, str, str], float] = {}   # (person, camera|entity, kind) -> sent at
        self._garage_sent: dict[str, str] = {}               # entity -> last_changed already alerted
        self._ws_task: asyncio.Task | None = None
        self._tick_task: asyncio.Task | None = None
        self.ws_connected = False
        self.ws_error: str | None = None
        self.sent = 0
        self._hist_last: dict[str, float] = {}
        self._pruned = 0.0
        # event id -> the push already sent, so a snapshot that arrives a moment later can replace it
        self._frigate_open: dict[str, dict[str, Any]] = {}
        self.timings = AlertTimings()                      # hub/alertlife.py, GET /v1/alerts/timings
        self._cam_last: dict[str, dict[str, Any]] = {}     # camera alert group -> {event, people, at}
        self._rang: dict[str, Any] | None = None           # the last doorbell ring, until answered or ANSWER_S
        self._hazard_open: dict[str, dict[str, Any]] = {}  # hazard entity -> who was told, to say when it's clear
        self._tasks: set[asyncio.Task] = set()

    # -- settings ----------------------------------------------------------
    def sources(self) -> dict[str, Any]:
        # Read on every Home Assistant state change; the stamp is a small read, the value only when it changed.
        stamp = self.hub.db.kv_stamp("alerts.sources")
        memo = self.__dict__.get("_sources")
        if memo is not None and memo[0] == stamp:
            return dict(memo[1], outside_doors=list(memo[1]["outside_doors"]), extra=list(memo[1]["extra"]))
        raw = self.hub.db.kv_get("alerts.sources") or {}
        found: dict[str, Any] = {
            "doorbell_entity": raw.get("doorbell_entity"), "doorbell_camera": raw.get("doorbell_camera"),
            "outside_doors": list(raw.get("outside_doors") or []), "extra": list(raw.get("extra") or []),
            "garage_after_s": int(raw.get("garage_after_s") or 600)}
        self.__dict__["_sources"] = (stamp, found)
        return dict(found, outside_doors=list(found["outside_doors"]), extra=list(found["extra"]))

    def set_sources(self, values: dict[str, Any]) -> dict[str, Any]:
        cur = self.sources()
        cur.update({k: v for k, v in values.items() if k in cur})
        self.hub.db.kv_set("alerts.sources", cur)
        self.__dict__.pop("_sources", None)
        self.__dict__.pop("_scanned", None)
        return cur

    def default_cameras(self) -> dict[str, list[str]]:
        names = list(self.hub.frigate._info) or list(self.hub.frigate.cfg.cameras)
        return {c: ["person"] for c in names if any(w in c.lower() for w in DEFAULT_CAMERA_WORDS)}

    def prefs(self, person_id: str) -> dict[str, Any]:
        row = self.hub.db.one("SELECT prefs FROM alert_prefs WHERE person_id=?", [person_id])
        saved = row["prefs"] if row else {}
        if isinstance(saved, str):
            saved = json.loads(saved)
        out = json.loads(json.dumps(DEFAULT_PREFS))
        out["cameras"] = self.default_cameras()
        # Opt-in: nobody gets house alerts until they switch them on in the app.
        out["on"] = False if row is None else out["on"]
        person = self.hub.db.person(person_id)
        if person and person["role"] == "child":
            out["quiet"] = {"on": True, "from": "21:00", "to": "07:00", "ring_urgent": False}
            out["hazards"] = False
        for k, v in (saved or {}).items():
            if k in ("quiet", "network", "kids", "weather") and isinstance(v, dict):
                out[k].update(v)
            elif k in out:
                out[k] = v
        return out

    def set_prefs(self, person_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        """Merge and validate. Unknown keys and bad values are dropped, not stored."""
        cur = self.prefs(person_id)
        for k, v in changes.items():
            if k in ("on", "doorbell", "package", "skip_known", "only_away", "garage", "hazards", "away_doors",
                     "automations", "now_playing", "lock_screen", "overnight") and isinstance(v, bool):
                cur[k] = v
            elif k == "gap_s" and isinstance(v, int) and v in GAPS:
                cur[k] = v
            elif k == "cameras" and isinstance(v, dict):
                cams: dict[str, list[str]] = {}
                for cam, labels in v.items():
                    if isinstance(cam, str) and isinstance(labels, list):
                        ok = [lb for lb in labels if lb in LABEL_GROUPS]
                        if ok:
                            cams[cam[:64]] = sorted(set(ok))
                cur[k] = cams
            elif k == "entities" and isinstance(v, dict):
                offered = {e["entity_id"] for e in self.sources()["extra"]}
                ents = dict(cur.get("entities") or {})
                ents.update({e: bool(on) for e, on in v.items() if e in offered})
                cur[k] = {e: on for e, on in ents.items() if e in offered}
            elif k in ("network", "kids", "weather") and isinstance(v, dict):
                cur[k] = {**cur[k], **{kk: vv for kk, vv in v.items() if kk in cur[k] and isinstance(vv, bool)}}
            elif k == "quiet" and isinstance(v, dict):
                q = dict(cur["quiet"])
                for qk in ("on", "ring_urgent"):
                    if isinstance(v.get(qk), bool):
                        q[qk] = v[qk]
                for qk in ("from", "to"):
                    if _is_time(v.get(qk)):
                        q[qk] = v[qk]
                cur[k] = q
        self.hub.db.execute("INSERT INTO alert_prefs (person_id, prefs, updated_at) VALUES (?,?,?) "
                            "ON CONFLICT(person_id) DO UPDATE SET prefs=excluded.prefs, updated_at=excluded.updated_at",
                            [person_id, json.dumps(cur), time.time()])
        return cur

    def webhook_token(self) -> str:
        tok = self.hub.vault.get(WEBHOOK_SECRET)
        if not tok:
            tok = secrets.token_urlsafe(32)
            self.hub.vault.set(WEBHOOK_SECRET, tok)
        return str(tok)

    # -- what Home Assistant has ---------------------------------------------
    def _states(self) -> dict[str, dict[str, Any]]:
        return self.hub.home.states

    @staticmethod
    def _name(st: dict[str, Any] | None, eid: str) -> str:
        return ((st or {}).get("attributes") or {}).get("friendly_name") or eid.split(".", 1)[-1].replace("_", " ")

    def _scan(self) -> dict[str, list[str]]:
        """Doorbells, garages and hazards among Home Assistant's entities, kept for SCAN_S. `on_state` asked for
        them on every state change, and each ask read the sources and scanned every entity with a regex: the hub's
        loop stood 1 to 1.4 s at a time in `doorbells` on the live hub (Nov 21 2026). A new entity, a changed
        source or SCAN_S makes a new scan."""
        src = self.sources()
        states = self._states()
        key = (id(states), len(states), src["doorbell_entity"])
        now = time.monotonic()
        memo = self.__dict__.get("_scanned")
        if memo is not None and memo[0] == key and now - memo[1] < SCAN_S:
            return memo[2]
        found = {"doorbells": self._doorbells(src, states), "garages": self._garages(states),
                 "hazards": self._hazards(states)}
        self.__dict__["_scanned"] = (key, now, found)
        return found

    def doorbells(self) -> list[str]:
        return self._scan()["doorbells"]

    def garages(self) -> list[str]:
        return self._scan()["garages"]

    def hazards(self) -> list[str]:
        return self._scan()["hazards"]

    @staticmethod
    def _doorbells(src: dict[str, Any], states: dict[str, dict[str, Any]]) -> list[str]:
        if src["doorbell_entity"]:
            return [src["doorbell_entity"]]
        out = []
        for eid, st in states.items():
            dom = eid.split(".", 1)[0]
            if dom not in ("binary_sensor", "event"):
                continue
            attrs = st.get("attributes") or {}
            if dom == "event" and attrs.get("device_class") == "doorbell":
                out.append(eid)
            elif DOORBELL_WORDS.search(f"{eid} {attrs.get('friendly_name', '')}"):
                if attrs.get("device_class") not in ("motion", "occupancy", "door", "opening"):
                    out.append(eid)
        return sorted(out)

    @staticmethod
    def _garages(states: dict[str, dict[str, Any]]) -> list[str]:
        return sorted(e for e, st in states.items()
                      if e.startswith("cover.") and (st.get("attributes") or {}).get("device_class") == "garage")

    @staticmethod
    def _hazards(states: dict[str, dict[str, Any]]) -> list[str]:
        return sorted(e for e, st in states.items()
                      if e.startswith("binary_sensor.") and (st.get("attributes") or {}).get("device_class") in HAZARD_CLASSES)

    def nobody_home(self) -> bool:
        st = self._states()
        zone = st.get("zone.home")
        if zone and zone.get("state") not in DEAD_STATES:
            try:
                return int(float(zone["state"])) == 0
            except ValueError:
                pass
        persons = [s for e, s in st.items() if e.startswith("person.")]
        return bool(persons) and all(p.get("state") != "home" for p in persons)

    def summary(self) -> dict[str, Any]:
        """What the hub found, for the settings screen."""
        st = self._states()
        src = self.sources()
        return {
            "doorbells": [{"entity_id": e, "name": self._name(st.get(e), e)} for e in self.doorbells()],
            "garages": [{"entity_id": e, "name": self._name(st.get(e), e)} for e in self.garages()],
            "hazards": [{"entity_id": e, "name": self._name(st.get(e), e)} for e in self.hazards()],
            "outside_doors": [{"entity_id": e, "name": self._name(st.get(e), e)} for e in src["outside_doors"]],
            "extra": [{"entity_id": x["entity_id"], "name": x.get("name") or self._name(st.get(x["entity_id"]), x["entity_id"])}
                      for x in src["extra"]],
            "garage_after_s": src["garage_after_s"],
            "listening": self.listening,
        }

    def candidates(self, q: str = "") -> list[dict[str, Any]]:
        """Home Assistant entities Dylan can offer as alerts."""
        doms = ("binary_sensor", "cover", "lock", "event", "sensor", "input_boolean", "switch", "alarm_control_panel",
                "person", "device_tracker", "valve", "siren")
        ql = q.lower().strip()
        out = []
        for eid, s in sorted(self._states().items()):
            if not eid.startswith(doms):
                continue
            name = self._name(s, eid)
            if ql and ql not in eid.lower() and ql not in name.lower():
                continue
            out.append({"entity_id": eid, "name": name, "state": s.get("state"),
                        "device_class": (s.get("attributes") or {}).get("device_class")})
        return out[:200]

    # -- who gets it -------------------------------------------------------
    def _quiet_now(self, quiet: dict[str, Any], now: float | None = None) -> bool:
        if not quiet.get("on"):
            return False
        try:
            tz = ZoneInfo(self.hub.config.hub.timezone)
        except Exception:  # noqa: BLE001
            tz = None
        t = datetime.fromtimestamp(now or time.time(), tz).time()
        a = dtime.fromisoformat(quiet.get("from") or "22:00")
        b = dtime.fromisoformat(quiet.get("to") or "06:30")
        return (a <= t < b) if a <= b else (t >= a or t < b)

    def _people(self, roles: tuple[str, ...] = ALERT_ROLES) -> list[dict[str, Any]]:
        return [p for p in self.hub.db.people_with_role(*roles)
                if not (p.get("expires_at") and p["expires_at"] < time.time())]

    def _cooled(self, pid: str, key: str, kind: str, gap: float, now: float) -> bool:
        k = (pid, key, kind)
        if now - self._last.get(k, 0) < gap:
            return False
        self._last[k] = now
        return True

    # -- history: every alert, pushed or not ----------------------------------
    HISTORY_KINDS = ("camera", "package", "doorbell", "summary", "house", "doors", "kids", "network", "media", "weather")
    KEEP_DAYS = 30

    def record(self, kind: str, title: str, body: str | None, people: list[dict[str, Any]], *,
               ref: str | None = None, image: str | None = None, key: str | None = None, gap: float = 0,
               payload: dict[str, Any] | None = None, now: float | None = None) -> str | None:
        """One line in the alert history for everyone who could get this alert, whether or not
        they turned its push on. `key`+`gap` keep a busy source (a driveway camera) to one line per gap."""
        now = now or time.time()
        if not people:
            return None
        if key and gap and now - self._hist_last.get(key, 0) < gap:
            return None
        if key:
            self._hist_last[key] = now
        hid = new_id("alh")
        self.hub.db.insert("alert_log", {
            "id": hid, "ts": now, "kind": kind, "title": title, "body": body, "ref": ref, "image": image,
            "people": "," + ",".join(p["id"] for p in people) + ",", "payload": payload or {}})
        if now - self._pruned > 3600:
            self._pruned = now
            self.hub.db.execute("DELETE FROM alert_log WHERE ts < ?", [now - self.KEEP_DAYS * 86400])
        return hid

    def history(self, person_id: str, kind: str | None = None, before: float | None = None,
                limit: int = 50) -> list[dict[str, Any]]:
        sql = "SELECT * FROM alert_log WHERE people LIKE ?"
        args: list[Any] = [f"%,{person_id},%"]
        if kind:
            sql += " AND kind IN (" + ",".join("?" * len(kind.split(","))) + ")"
            args += kind.split(",")
        if before:
            sql += " AND ts < ?"
            args.append(before)
        sql += " ORDER BY ts DESC LIMIT ?"
        args.append(max(1, min(limit, 200)))
        return [{k: v for k, v in r.items() if k != "people"} for r in self.hub.db.all(sql, args)]

    async def _deliver(self, people: list[tuple[dict[str, Any], dict[str, Any]]], *, title: str, body: str | None,
                       cat: str, urgent: bool = False, level: str = "fyi", ref: str | None = None,
                       image: str | None = None, push_category: str | None = None, group: str | None = None,
                       extra: dict[str, Any] | None = None, named: bool = False, sort: bool = True,
                       trace: Any = None) -> int:
        """Everyone at once. One after another, the last of five phones heard the doorbell after every other
        phone's round trip to Apple; now they all go in the same moment."""

        async def one(person: dict[str, Any], prefs: dict[str, Any]) -> None:
            silent = self._quiet_now(prefs["quiet"]) and not (urgent and prefs["quiet"].get("ring_urgent", True))
            await self.hub.notify.send(
                title=title, body=body, cat=cat, level=("act_now" if urgent and not silent else level),
                person_ids=[person["id"]], ref=ref, group_key=group, push_category=push_category,
                silent=silent, image=image, interruption=None if urgent else "active", extra=extra, named=named,
                sort=sort, trace=trace,
            )

        results = await asyncio.gather(*(one(p, pr) for p, pr in people), return_exceptions=True)
        for (p, _), r in zip(people, results, strict=True):
            if isinstance(r, BaseException):
                log.warning("alert to %s failed: %s", p.get("id"), r)
        n = len(people)
        self.sent += n
        return n

    def _later(self, delay: float, job: Any) -> None:
        async def run() -> None:
            await asyncio.sleep(delay)
            try:
                await job()
            except Exception as exc:  # noqa: BLE001
                log.info("alert follow-up failed: %s", exc)

        try:
            t = asyncio.get_running_loop().create_task(run())
        except RuntimeError:
            return
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    # -- Frigate -----------------------------------------------------------
    async def on_frigate(self, e: dict[str, Any], now: float | None = None) -> int:
        """A new Frigate event. Returns how many people were alerted."""
        now = now or time.time()
        if e.get("false_positive"):
            return 0
        cam, label = e.get("camera") or "", e.get("label") or ""
        if self.suppressed(cam, label, (e.get("data") or {}).get("box")):
            return 0
        sub = e.get("sub_label")
        if isinstance(sub, list):
            sub = sub[0] if sub else None
        from .routes.cameras import camera_name

        cam_title = camera_name(self.hub, cam)
        image = push_image(e)
        ref = f"thomascreek://camera/{cam}"
        start = e.get("start_time")
        stale = isinstance(start, (int, float)) and time.time() - float(start) > STALE_S  # the real clock, not `now`
        trace = None if stale else self.timings.start("package" if label in PACKAGE_LABELS else "camera", start,
                                                        camera=cam, key=str(e.get("id") or ""), heard_at=now)
        sense = self.hub.camera_sense
        came = sense.note(e, now)
        viewers = self._camera_people(cam)
        if label in PACKAGE_LABELS:
            body = sense.describe(e, cam_title, came_from=came) or f"{cam_title} camera"
            self.record("package", f"Package at the {cam_title.lower()}", body, viewers,
                        ref=ref, image=image, key=f"pkg:{cam}", gap=1800, now=now,
                        payload={"event_id": e["id"], "label": label, "camera": cam})
            who = [] if stale else [(p, pr) for p in viewers if (pr := self.prefs(p["id"]))["on"] and pr["package"]
                                    and self._cooled(p["id"], cam, "package", 1800, now)]
            title = f"Package at the {cam_title.lower()}"
            extra = {"event_id": e["id"], "label": label}
            # Its own group: a person walking off on this camera clears their alert, never the package's.
            n = await self._deliver(who, title=title, body=body,
                                    cat="cameras", ref=ref, image=image, group=f"pkg:{cam}",
                                    push_category="CAMERA_PACKAGE", extra=extra, trace=trace)
            self._opened(e.get("id"), who, image=image, title=title, body=body, ref=ref,
                         group=f"pkg:{cam}", category="CAMERA_PACKAGE", extra=extra, came_from=came,
                         cam_title=cam_title)
            if who:
                self.timings.done(trace)
            if n:
                sense.see_soon(e, cam_title)
            return n
        group = next((g for g, labels in LABEL_GROUPS.items() if label in labels), None)
        if not group:
            return 0
        what = LABEL_TITLES[group] if group != "car" or label == "car" else label.capitalize()
        plain = f"{sub} · {cam_title}" if sub else f"{cam_title} camera"
        empty = group == "person" and self.nobody_home()
        line = sense.describe(e, cam_title, came_from=came, nobody_home=empty)
        body = line or plain
        self.record("camera", f"{what} at the {cam_title.lower()}", body, viewers, ref=ref, image=image,
                    key=f"cam:{cam}:{group}", gap=60, now=now, payload={"event_id": e["id"], "label": label, "camera": cam})
        away = None
        who = []
        for p in viewers:
            pr = self.prefs(p["id"])
            if not pr["on"] or group not in (pr["cameras"].get(cam) or []):
                continue
            if sub and pr["skip_known"]:
                continue
            if pr["only_away"]:
                away = self.nobody_home() if away is None else away
                if not away:
                    continue
            if self._cooled(p["id"], cam, group, float(pr["gap_s"]), now):
                who.append((p, pr))
        if not who or stale:
            return 0
        title = f"{what} at the {cam_title.lower()}"
        extra = {"event_id": e["id"], "label": label}
        n = await self._deliver(who, title=title, body=body, cat="cameras", ref=ref, image=image,
                                group=f"cam:{cam}", push_category=f"CAMERA_{group.upper()}", extra=extra, trace=trace)
        self._opened(e.get("id"), who, image=image, title=title, body=body, ref=ref, group=f"cam:{cam}",
                     category=f"CAMERA_{group.upper()}", extra=extra, came_from=came, cam_title=cam_title,
                     nobody_home=empty)
        self._cam_last[f"cam:{cam}"] = {"event": str(e.get("id") or ""), "people": [p["id"] for p, _ in who],
                                        "at": now, "ended": None}
        self.timings.done(trace)
        sense.see_soon(e, cam_title)
        return n

    async def frigate_ended(self, e: dict[str, Any], now: float | None = None) -> bool:
        """Frigate says the person (car, animal) left. If theirs is still the latest alert on that camera, it
        leaves the Lock Screen, the inbox and the TV LEFT_S later, unless someone new turns up first."""
        now = now or time.time()
        cam, label = e.get("camera") or "", e.get("label") or ""
        if label in PACKAGE_LABELS or not cam:
            return False
        group = f"cam:{cam}"
        last = self._cam_last.get(group)
        eid = str(e.get("id") or "")
        if not last or last["event"] != eid or last.get("ended"):
            return False
        last["ended"] = now

        async def clear() -> None:
            cur = self._cam_last.get(group)
            if cur is not last:  # someone newer arrived: their alert stays
                return
            self._cam_last.pop(group, None)
            info = self._frigate_open.get(cur["event"])
            if info is not None:
                info["cleared"] = True  # a late picture or Claude's words must not bring it back
            await self.hub.notify.clear_group(group, cur["people"], reason="left")

        self._later(LEFT_S, clear)
        return True

    def _camera_people(self, cam: str) -> list[dict[str, Any]]:
        """Grown-ups who may see this camera: a `cameras` deny or a camera.view deny for it keeps them out."""
        out = []
        for p in self._people():
            try:
                if self.hub.camera_sense.person_may_see(p, cam):
                    out.append(p)
            except Exception as exc:  # noqa: BLE001  a broken permission check must not drop the alert for all
                log.warning("camera permission check for %s: %s", p.get("id"), exc)
                out.append(p)
        return out

    def _opened(self, event_id: str | None, who: list[tuple[dict[str, Any], dict[str, Any]]], **info: Any) -> None:
        if not event_id or not who:
            return
        self._frigate_open[str(event_id)] = {
            "people": [(p["id"], self._quiet_now(pr["quiet"])) for p, pr in who],
            "level": "fyi", "interruption": "active", **info,
        }
        while len(self._frigate_open) > 100:
            self._frigate_open.pop(next(iter(self._frigate_open)))

    async def refresh_frigate(self, e: dict[str, Any]) -> int:
        """The same detection grew a snapshot. Replace the push; don't start another alert."""
        info = self._frigate_open.get(str(e.get("id") or ""))
        image = push_image(e)
        if not info or not image or info.get("image") or info.get("cleared"):
            return 0
        info["image"] = image
        tr = self.timings.get(str(e.get("id") or ""))
        if tr is not None:
            tr.mark("picture")
        try:
            sense = self.hub.camera_sense
            line = None if info.get("seen") else sense.describe(e, info.get("cam_title") or "",
                                                                 came_from=info.get("came_from"),
                                                                 nobody_home=bool(info.get("nobody_home")))
            if line and info.get("cam_title"):
                info["body"] = line
        except Exception as exc:  # noqa: BLE001  keep the first words
            log.info("camera line on refresh: %s", exc)
        # The picture replaces the alert quietly: the phone already buzzed for this person a moment ago.
        await asyncio.gather(*(self.hub.notify.push_update(
            pid, info["title"], info["body"], cat="cameras", level=info["level"], ref=info["ref"],
            group_key=info["group"], category=info["category"], silent=True, image=image,
            interruption="passive", extra=info["extra"],
        ) for pid, _silent in info["people"]), return_exceptions=True)
        return len(info["people"])

    async def retell_frigate(self, event_id: str, line: str) -> int:
        """Claude's words for the picture arrived: replace the alert's second line in place (same push group) and
        in the history. Nothing new rings."""
        info = self._frigate_open.get(str(event_id))
        self.hub.db.execute("UPDATE alert_log SET body=? WHERE payload LIKE ?",
                            [line, f'%"event_id": {json.dumps(event_id)}%'])
        if not info:
            return 0
        info["body"], info["seen"] = line, True
        if info.get("cleared"):  # the person already left and the alert was taken away: don't bring it back
            return 0
        await asyncio.gather(*(self.hub.notify.push_update(
            pid, info["title"], line, cat="cameras", level=info["level"], ref=info["ref"],
            group_key=info["group"], category=info["category"], silent=True, image=info.get("image"),
            interruption="passive", extra=info["extra"],
        ) for pid, _silent in info["people"]), return_exceptions=True)
        return len(info["people"])

    # -- Home Assistant ------------------------------------------------------
    async def on_state(self, eid: str, old: dict[str, Any] | None, new: dict[str, Any] | None,
                       now: float | None = None) -> int:
        now = now or time.time()
        if not new:
            return 0
        o, n = (old or {}).get("state"), new.get("state")
        if n in DEAD_STATES or o == n:
            return 0
        if o in DEAD_STATES and not eid.startswith("event."):
            return 0
        name = self._name(new, eid)
        src = self.sources()
        sent = 0
        # Doorbell
        if eid in self.doorbells() and (eid.startswith("event.") or n in OPEN_STATES):
            trace = self.timings.start("doorbell", _ha_time(new), heard_at=now)
            cam = src["doorbell_camera"] or next(iter(self.default_cameras()), None)
            # The TVs first: publishing is instant, and the pushes below wait on Apple.
            try:
                if self.hub.home_alerts.note_doorbell(eid, cam, now):
                    trace.mark("tv")
            except Exception as exc:  # noqa: BLE001
                log.info("door alert failed: %s", exc)
            image = f"/v1/cameras/{cam}/snapshot.jpg" if cam else None
            self.record("doorbell", "Someone's at the front door", "Doorbell pressed", self._people(),
                        ref=f"thomascreek://camera/{cam}" if cam else None, image=image, key=f"bell:{eid}", gap=20, now=now)
            who = [(p, pr) for p in self._people() if (pr := self.prefs(p["id"]))["on"] and pr["doorbell"]
                   and self._cooled(p["id"], eid, "doorbell", 20, now)]
            self._rang = {"at": now, "eid": eid, "people": [p["id"] for p, _ in who]}
            cam_name = self._name(self.hub.home.states.get(f"camera.{cam}"), cam or "Door") if cam else "Front door"
            pushed, live = await asyncio.gather(
                self._deliver(who, title="Someone's at the front door", body="Doorbell pressed",
                              cat="cameras", urgent=True, ref=f"thomascreek://camera/{cam}" if cam else None,
                              image=image, push_category="DOORBELL", group="doorbell", trace=trace),
                self.hub.household.doorbell_live([p["id"] for p, _ in who], cam, cam_name),
                return_exceptions=True)
            if isinstance(live, BaseException):
                log.info("doorbell live activity failed: %s", live)
            if isinstance(pushed, BaseException):
                log.warning("doorbell push failed: %s", pushed)
            else:
                sent += pushed
            self.timings.done(trace)
        # Someone opened the door after a ring: the ring is answered, on every phone, Home card and TV.
        elif self._rang and n in OPEN_STATES and now - self._rang["at"] < ANSWER_S and eid in self.answer_doors():
            await self.doorbell_answered(name, now)
        # Leak, smoke, gas, CO
        if eid in self.hazards() and n == "on":
            trace = self.timings.start("hazard", _ha_time(new), heard_at=now)
            dc = (new.get("attributes") or {}).get("device_class")
            what = {"moisture": "Water leak", "smoke": "Smoke", "gas": "Gas", "carbon_monoxide": "Carbon monoxide"}[dc]
            self.record("house", f"{what}: {name}", "Detected just now", self._people(("admin", "adult", "child")),
                        key=f"hz:{eid}", gap=300, now=now)
            who = [(p, pr) for p in self._people(("admin", "adult", "child")) if (pr := self.prefs(p["id"]))["on"]
                   and pr["hazards"] and self._cooled(p["id"], eid, "hazard", 300, now)]
            # One group per sensor: a second leak elsewhere must not replace the first one's alert.
            sent += await self._deliver(who, title=f"{what}: {name}", body="Detected just now", cat="house",
                                        urgent=True, group=f"hazard:{eid}", trace=trace)
            if who:
                self._hazard_open[eid] = {"what": what, "people": [p["id"] for p, _ in who], "at": now}
                from . import lockscreen

                lockscreen.kick(self.hub)  # a hazard takes the Lock Screen from whatever has it
            self.timings.done(trace)
        elif eid in self._hazard_open and n == "off" and o == "on":
            await self.hazard_clear(eid, name, now)
        # A garage door that closed takes its "left open" alert away.
        if eid in self._garage_sent and n == "closed":
            self._garage_sent.pop(eid, None)
            await self.hub.notify.clear_group(f"garage:{eid}", reason="closed")
        # Outside doors while nobody is home
        if eid in src["outside_doors"] and n in OPEN_STATES and self.nobody_home():
            self.record("doors", f"{name} opened", "Nobody is home", self._people(), ref="thomascreek://doors",
                        key=f"door:{eid}", gap=120, now=now)
            who = [(p, pr) for p in self._people() if (pr := self.prefs(p["id"]))["on"] and pr["away_doors"]
                   and self._cooled(p["id"], eid, "away_door", 120, now)]
            sent += await self._deliver(who, title=f"{name} opened", body="Nobody is home", cat="doors",
                                        level="decision", ref="thomascreek://doors", push_category="SECURE",
                                        group="doors")
        # Extra entities Dylan offered
        if any(x["entity_id"] == eid for x in src["extra"]):
            label = next((x.get("name") for x in src["extra"] if x["entity_id"] == eid), None) or name
            self.record("house", label, f"Now {self._state_words(new)}", self._people(("admin", "adult", "child")),
                        key=f"ha:{eid}", gap=60, now=now)
            who = [(p, pr) for p in self._people(("admin", "adult", "child")) if (pr := self.prefs(p["id"]))["on"]
                   and (pr["entities"] or {}).get(eid) and self._cooled(p["id"], eid, "entity", 60, now)]
            sent += await self._deliver(who, title=label, body=f"Now {self._state_words(new)}", cat="house",
                                        group=f"ha:{eid}")
        return sent

    @staticmethod
    def _state_words(st: dict[str, Any]) -> str:
        s = str(st.get("state"))
        unit = (st.get("attributes") or {}).get("unit_of_measurement")
        dc = (st.get("attributes") or {}).get("device_class")
        if s in ("on", "off") and dc in ("door", "window", "opening", "garage_door"):
            return "open" if s == "on" else "closed"
        if s in ("on", "off") and dc in ("motion", "occupancy", "presence"):
            return "detecting" if s == "on" else "clear"
        return f"{s} {unit}" if unit else s.replace("_", " ")

    def answer_doors(self) -> set[str]:
        """Doors whose opening answers the doorbell: Dylan's pick (`alerts.sources` doorbell_doors), else the
        outside doors plus any door sensor or lock named like the front door (front, entry, breezeway, porch)."""
        raw = self.hub.db.kv_get("alerts.sources") or {}
        chosen = raw.get("doorbell_doors")
        if isinstance(chosen, list) and chosen:
            return {str(x) for x in chosen}
        out = set(self.sources()["outside_doors"])
        bells = set(self.doorbells())
        for eid, st in self._states().items():
            if eid in bells:
                continue
            dom = eid.split(".", 1)[0]
            dc = (st.get("attributes") or {}).get("device_class")
            if (dom == "lock" or (dom == "binary_sensor" and dc in ("door", "opening"))) \
                    and ANSWER_WORDS.search(f"{eid} {self._name(st, eid)}"):
                out.add(eid)
        return out

    async def doorbell_answered(self, door: str, now: float | None = None) -> int:
        """Someone opened or unlocked the door after a ring. The ring leaves every phone, the Live Activity
        says so and ends, the Home card and the TV pop-up close. History keeps the ring."""
        rang, self._rang = self._rang, None
        if not rang:
            return 0
        n = await self.hub.notify.clear_group("doorbell", reason="answered")
        try:
            await self.hub.household.doorbell_answered(door)
        except Exception as exc:  # noqa: BLE001
            log.info("ending the doorbell Live Activity failed: %s", exc)
        try:
            self.hub.home_alerts.end("doorbell", reason="answered")
        except Exception as exc:  # noqa: BLE001
            log.info("ending the TV door alert failed: %s", exc)
        return n

    async def hazard_clear(self, eid: str, name: str, now: float | None = None) -> int:
        """A leak (smoke, gas, CO) sensor went back to clear. The alert is NOT taken away: someone still has to
        look. It is replaced, quietly, by one that says it's clear now and when it was found."""
        info = self._hazard_open.pop(eid, None)
        if not info:
            return 0
        from . import lockscreen

        lockscreen.kick(self.hub)
        try:
            tz = ZoneInfo(self.hub.config.hub.timezone)
        except Exception:  # noqa: BLE001
            tz = None
        found = datetime.fromtimestamp(info["at"], tz).strftime("%-I:%M %p")
        word = "Dry again" if info["what"] == "Water leak" else "Clear again"
        await asyncio.gather(*(self.hub.notify.push_update(
            pid, f"{info['what']}: {name}", f"{word} · found at {found}. Worth a look.", cat="house", level="fyi",
            group_key=f"hazard:{eid}", silent=True, interruption="passive",
        ) for pid in info["people"]), return_exceptions=True)
        self.record("house", f"{info['what']}: {name}", f"{word} (found at {found})",
                    self._people(("admin", "adult", "child")), now=now)
        return len(info["people"])

    async def check_garages(self, now: float | None = None) -> int:
        """A garage door open longer than the limit gets one alert per opening."""
        now = now or time.time()
        limit = self.sources()["garage_after_s"]
        sent = 0
        for eid in self.garages():
            st = self._states().get(eid) or {}
            if st.get("state") != "open":
                if self._garage_sent.pop(eid, None) is not None and st.get("state") == "closed":
                    await self.hub.notify.clear_group(f"garage:{eid}", reason="closed")
                continue
            changed = st.get("last_changed") or ""
            try:
                since = datetime.fromisoformat(changed.replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
            if now - since < limit or self._garage_sent.get(eid) == changed:
                continue
            self._garage_sent[eid] = changed
            mins = int((now - since) // 60)
            self.record("doors", f"{self._name(st, eid)} is open", f"Open for {mins} minutes", self._people(),
                        ref="thomascreek://garage", now=now)
            who = [(p, pr) for p in self._people() if (pr := self.prefs(p["id"]))["on"] and pr["garage"]]
            sent += await self._deliver(who, title=f"{self._name(st, eid)} is open", body=f"Open for {mins} minutes",
                                        cat="doors", level="decision", ref="thomascreek://garage",
                                        push_category="SECURE", group=f"garage:{eid}")
        return sent

    # -- Home Assistant automations ---------------------------------------
    async def from_automation(self, title: str, message: str | None, to: list[str] | str | None,
                              urgent: bool = False, camera: str | None = None) -> int:
        people = self._people(("admin", "adult", "child"))
        targets = [to] if isinstance(to, str) else (to or ["adults"])
        chosen: dict[str, dict[str, Any]] = {}
        for t in targets:
            tl = str(t).lower()
            for p in people:
                if (tl in ("everyone", "all") or (tl == "adults" and p["role"] in ALERT_ROLES)
                        or (tl in ("admin", "admins") and p["role"] == "admin")
                        or (tl in ("kids", "children") and p["role"] == "child") or p["name"].lower() == tl):
                    chosen[p["id"]] = p
        # The words come from Home Assistant, so the hub sorts them first (hub/notify_sort.py): a NAS or
        # device-health message reaches admins only, whoever the automation named. Urgent ones, doorbells and
        # anything with a camera snapshot skip the AI and go out at once.
        cat = await self.hub.notify.sorter.sort(cat="house", title=title, body=message,
                                                urgent=urgent or bool(camera))
        named = to is not None
        chosen = {pid: p for pid, p in chosen.items() if self.hub.notify.wants(p, cat, named=named)}
        who = [(p, pr) for p in chosen.values() if (pr := self.prefs(p["id"]))["on"] and pr["automations"]]
        image = f"/v1/cameras/{camera}/snapshot.jpg" if camera else None
        ref = f"thomascreek://camera/{camera}" if camera else None
        # The words may go to the kids; the camera picture and the link to the camera never do.
        grown = [(p, pr) for p, pr in who if p["role"] in ALERT_ROLES]
        kids = [(p, pr) for p, pr in who if p["role"] not in ALERT_ROLES]
        chosen_grown = [p for p in chosen.values() if p["role"] in ALERT_ROLES]
        chosen_kids = [p for p in chosen.values() if p["role"] not in ALERT_ROLES]
        if camera:
            self.record("house", title, message, chosen_grown, ref=ref, image=image)
            self.record("house", title, message, chosen_kids)
        else:
            self.record("house", title, message, list(chosen.values()))
        sent = await self._deliver(grown, title=title, body=message, cat=cat, urgent=urgent, ref=ref, image=image,
                                   group="automation", named=named, sort=False)
        sent += await self._deliver(kids, title=title, body=message, cat=cat, urgent=urgent,
                                    group="automation", named=named, sort=False)
        return sent

    # -- "That's not a person" ----------------------------------------------
    def suppressions(self) -> list[dict[str, Any]]:
        return list(self.hub.db.kv_get("alerts.suppress") or [])

    def suppressed(self, cam: str, label: str, box: list[float] | None) -> bool:
        if not box or len(box) != 4:
            return False
        for s in self.suppressions():
            if s["camera"] == cam and s["label"] == label and _iou(s["box"], box) >= 0.35:
                return True
        return False

    async def mark_wrong(self, event_id: str, person_id: str | None) -> dict[str, Any]:
        """Someone says this detection was wrong. Frigate+ learns from it (when Frigate+ is set up), the
        hub stops alerting for that object in that spot, and its alerts leave everyone's inbox."""
        e = await self.hub.frigate.event(event_id)
        cam, label = e.get("camera") or "", e.get("label") or ""
        box = (e.get("data") or {}).get("box")
        taught = False
        try:
            await self.hub.frigate.mark_false_positive(event_id)
            taught = True
        except Exception as exc:  # noqa: BLE001  (no Frigate+, no snapshot, already sent)
            log.info("Frigate+ false positive for %s: %s", event_id, exc)
        rule = None
        if box and len(box) == 4:
            rules = [s for s in self.suppressions() if not (s["camera"] == cam and s["label"] == label and _iou(s["box"], box) >= 0.8)]
            rule = {"id": secrets.token_hex(6), "camera": cam, "label": label, "box": [round(float(x), 4) for x in box],
                    "event_id": event_id, "by": person_id, "at": time.time()}
            rules.append(rule)
            self.hub.db.kv_set("alerts.suppress", rules[-200:])
        self.hub.db.execute("UPDATE inbox SET acked_at=? WHERE acked_at IS NULL AND ref LIKE ? AND title LIKE ?",
                            [time.time(), f"thomascreek://camera/{cam}%", f"{LABEL_TITLES.get(label, label.capitalize())}%"])
        self.hub.db.execute("DELETE FROM alert_log WHERE payload LIKE ?", [f'%"event_id": {json.dumps(event_id)}%'])
        self.hub.db.log("cameras.wrong", "ok", person_id=person_id, target=event_id,
                        params={"camera": cam, "label": label, "frigate_plus": taught}, source="app")
        return {"camera": cam, "label": label, "frigate_plus": taught, "ignored_spot": rule}

    def forget_suppression(self, rule_id: str) -> bool:
        rules = self.suppressions()
        left = [s for s in rules if s["id"] != rule_id]
        self.hub.db.kv_set("alerts.suppress", left)
        return len(left) != len(rules)

    # -- Firewalla alarms -----------------------------------------------------
    NETWORK_TYPES = {5: "new_device", 1: "security", 2: "security", 14: "security", 16: "security",
                     15: "internet", 11: "vpn", 13: "vpn", 7: "offline"}
    KID_TYPES = {10: "adult", 9: "gaming", 8: "video", 3: "bandwidth"}

    def device_links(self) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """The children and the hub's device links ({MAC: person_id}), read once for a caller that asks
        `kid_for_device` about many devices (presence asked two queries per Firewalla device on the loop)."""
        kids = self.hub.db.people_with_role("child")
        rows = self.hub.db.all("SELECT mac, person_id FROM network_rules WHERE mac IS NOT NULL")
        links = {str(r["mac"]).upper(): r["person_id"] for r in rows if r.get("mac")}
        # Devices an admin gave a child on the network device list (hub/netdevices.py) count too.
        ids = {k["id"] for k in kids}
        for mac, s in (self.hub.db.kv_get("netdev.state") or {}).items():
            if s.get("owner") in ids:
                links.setdefault(str(mac).upper(), s["owner"])
        return kids, links

    def kid_for_device(self, dev: dict[str, Any],
                       links: tuple[list[dict[str, Any]], dict[str, str]] | None = None) -> dict[str, Any] | None:
        """The child a Firewalla device belongs to: linked by the hub, or in a Firewalla group named after them."""
        mac = str(dev.get("mac") or dev.get("id") or "").upper()
        kids, by_mac = links if links is not None else self.device_links()
        linked = by_mac.get(mac) if mac else None
        if linked:
            return next((k for k in kids if k["id"] == linked), None)
        g = dev.get("group")
        # The Firewalla adapter flattens the group to its name; a raw Firewalla row has {name, id}.
        group = str((g.get("name") if isinstance(g, dict) else g) or "")
        dname = str(dev.get("name") or "")
        for k in kids:
            first = k["name"].split()[0].lower()
            if group.lower() == first or re.match(rf"^{re.escape(first)}('s|s)?\b", dname.lower()):
                return k
        return None

    def _bedtime(self, now: float) -> bool:
        bed = self.hub.config.child_policy.bedtime or "20:30"
        return self._quiet_now({"on": True, "from": bed, "to": "06:30"}, now)

    async def on_firewalla(self, a: dict[str, Any], now: float | None = None) -> int:
        now = now or time.time()
        t = int(a.get("type") or 0)
        dev = a.get("device") or {}
        dname = dev.get("name") or dev.get("mac") or "A device"
        msg = a.get("message") or ""
        kid = self.kid_for_device(dev) if dev else None
        sent = 0
        if kid:
            kind = self.KID_TYPES.get(t)
            if t in (6, 8, 9) and self._bedtime(now):
                kind = "bedtime"
            if kind:
                titles = {"adult": f"Adult site on {kid['name']}'s {dname}",
                          "gaming": f"{kid['name']} is gaming", "video": f"{kid['name']} is watching video",
                          "bandwidth": f"{kid['name']}'s {dname} is using a lot of data",
                          "bedtime": f"{kid['name']}'s {dname} is up past bedtime"}
                self.record("kids", titles[kind], msg or None, self._people(), ref="thomascreek://kids",
                            key=f"kid:{dev.get('mac') or dname}:{kind}", gap=1800, now=now,
                            payload={"kid": kid["name"], "kind": kind})
                who = [(p, pr) for p in self._people() if (pr := self.prefs(p["id"]))["on"] and pr["kids"].get(kind)
                       and self._cooled(p["id"], f"fw:{dev.get('mac') or dname}", kind, 1800, now)]
                sent += await self._deliver(who, title=titles[kind], body=msg or None, cat="house",
                                            urgent=False, level="decision" if kind == "adult" else "fyi",
                                            ref="thomascreek://kids", group=f"kid:{kid['id']}")
                return sent
        kind = self.NETWORK_TYPES.get(t)
        if kind:
            title = {"new_device": f"New device on the network: {dname}", "security": "Network security alert",
                     "internet": "Internet connection changed", "vpn": "VPN alert", "offline": f"{dname} went offline"}[kind]
            self.record("network", title, msg or None, self._people(("admin",)), ref="thomascreek://systems",
                        now=now, payload={"kind": kind})
            who = [(p, pr) for p in self._people(("admin",)) if (pr := self.prefs(p["id"]))["on"] and pr["network"].get(kind)
                   and self._cooled(p["id"], f"fw:{a.get('aid')}", kind, 60, now)]
            sent += await self._deliver(who, title=title, body=msg or None, cat="systems",
                                        level="decision" if kind == "security" else "fyi", ref="thomascreek://systems",
                                        group=f"fw:{kind}")
        return sent

    async def poll_firewalla(self) -> int:
        fw = self.hub.firewalla
        if not fw.enabled:
            return 0
        rows = await fw.alarms(limit=50)
        last = float(self.hub.db.kv_get("alerts.firewalla_ts") or 0)
        newest = max([last] + [float(a.get("ts") or 0) for a in rows])
        sent = 0
        if last:  # the first look only sets where to start
            for a in sorted(rows, key=lambda r: float(r.get("ts") or 0)):
                if float(a.get("ts") or 0) > last:
                    try:
                        sent += await self.on_firewalla(a)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("Firewalla alarm %s: %s", a.get("aid"), exc)
        if newest != last:
            self.hub.db.kv_set("alerts.firewalla_ts", newest)
        return sent

    # -- media someone asked for is ready ---------------------------------------
    async def poll_media(self) -> None:
        if not self.hub.jellyseerr.enabled:
            return
        from .routes.media_requests import push_ready

        await push_ready(self.hub)

    # -- background --------------------------------------------------------
    def firewalla_push_off_once(self) -> int:
        """Firewalla pushes used to default on, and saved prefs carry those old defaults. Turn them off
        once for everyone (Dylan, 2026-11-13); anyone can switch them back on afterwards."""
        if self.hub.db.kv_get("alerts.firewalla_off_v1"):
            return 0
        n = 0
        for row in self.hub.db.all("SELECT person_id, prefs FROM alert_prefs"):
            prefs = row["prefs"] if isinstance(row["prefs"], dict) else json.loads(row["prefs"] or "{}")
            changed = False
            for k in ("network", "kids"):
                if isinstance(prefs.get(k), dict) and any(prefs[k].values()):
                    prefs[k] = {kk: False for kk in prefs[k]}
                    changed = True
            if changed:
                self.hub.db.execute("UPDATE alert_prefs SET prefs=?, updated_at=? WHERE person_id=?",
                                    [json.dumps(prefs), time.time(), row["person_id"]])
                n += 1
        self.hub.db.kv_set("alerts.firewalla_off_v1", True)
        return n

    def start(self) -> None:
        try:
            self.firewalla_push_off_once()
        except Exception as exc:  # noqa: BLE001
            log.warning("Firewalla default-off migration: %s", exc)
        # The hub's shared websocket hands state changes to on_state; this one only runs when that is turned off.
        if self.hub.ha.enabled and self._ws_task is None and not self._shared_ws():
            self._ws_task = asyncio.create_task(self._listen())
        if self._tick_task is None:
            self._tick_task = asyncio.create_task(self._ticker())

    async def stop(self) -> None:
        for t in (self._ws_task, self._tick_task):
            if t:
                t.cancel()
        self._ws_task = self._tick_task = None

    async def _ticker(self) -> None:
        n = 0
        while True:
            await asyncio.sleep(30)
            n += 1
            for name, job, every in (("garage check", self.check_garages, 1),
                                     ("Firewalla alarms", self.poll_firewalla, 10), ("media ready", self.poll_media, 4),
                                     ("overnight cameras", self.hub.camera_sense.morning, 2)):
                if n % every:
                    continue
                try:
                    await job()
                except Exception as exc:  # noqa: BLE001
                    log.info("%s: %s", name, exc)

    def _shared_ws(self) -> bool:
        ws = getattr(self.hub, "ha_ws", None)
        return bool(ws is not None and ws.enabled)

    @property
    def listening(self) -> bool:
        if self._shared_ws():
            return bool(self.hub.ha_ws.connected)
        return self.ws_connected

    def _ws_url(self) -> str:
        url = (self.hub.config.home_assistant.url or "").rstrip("/")
        return re.sub(r"^http", "ws", url) + "/api/websocket"

    async def _listen(self) -> None:
        """Home Assistant's state changes as they happen (the 15 s poll is too slow for a doorbell)."""
        import websockets

        delay = 5.0
        while True:
            try:
                ctx = None
                if self._ws_url().startswith("wss://"):
                    ctx = ssl.create_default_context()
                    if not self.hub.config.home_assistant.verify_tls:
                        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
                token = self.hub.ha.secret(self.hub.config.home_assistant.token_secret)
                if not token:
                    raise RuntimeError("no Home Assistant token")
                async with websockets.connect(self._ws_url(), ssl=ctx, max_size=16 * 2**20, open_timeout=10) as ws:
                    await ws.recv()  # auth_required
                    await ws.send(json.dumps({"type": "auth", "access_token": token}))
                    if json.loads(await ws.recv()).get("type") != "auth_ok":
                        raise RuntimeError("Home Assistant refused the token")
                    await ws.send(json.dumps({"id": 1, "type": "subscribe_events", "event_type": "state_changed"}))
                    self.ws_connected, self.ws_error, delay = True, None, 5.0
                    async for raw in ws:
                        msg = json.loads(raw)
                        if msg.get("type") != "event":
                            continue
                        d = (msg.get("event") or {}).get("data") or {}
                        eid = d.get("entity_id") or ""
                        if isinstance(d.get("new_state"), dict):
                            # Phones hear about it now, not at the next 15 s poll.
                            self.hub.home.publish_soon(self.hub.home.merge_states([d["new_state"]]))
                        try:
                            await self.on_state(eid, d.get("old_state"), d.get("new_state"))
                        except Exception as exc:  # noqa: BLE001
                            log.warning("alert for %s failed: %s", eid, exc)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.ws_error = f"{type(exc).__name__}: {exc}"[:200]
                log.info("Home Assistant events: %s", self.ws_error)
            self.ws_connected = False
            await asyncio.sleep(delay)
            delay = min(delay * 2, 120)


def _ha_time(st: dict[str, Any] | None) -> float | None:
    """When Home Assistant saw this state change (its last_changed), for the alert timings."""
    raw = (st or {}).get("last_changed") or (st or {}).get("last_updated")
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def push_image(e: dict[str, Any]) -> str | None:
    """Hub path of this event's snapshot, or None when Frigate has no picture yet.

    `v` is the frame time, so a phone replacing an alert fetches the new frame
    instead of the one it already saved for this path.
    """
    if not e.get("id") or not e.get("has_snapshot", True):
        return None
    path = f"/v1/cameras/events/{e['id']}/snapshot.jpg"
    v = e.get("frame_time")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return f"{path}?v={v:.3f}"
    return path


def _iou(a: list[float], b: list[float]) -> float:
    """Overlap of two Frigate boxes [x, y, w, h] (0..1)."""
    ax2, ay2, bx2, by2 = a[0] + a[2], a[1] + a[3], b[0] + b[2], b[1] + b[3]
    iw, ih = max(0.0, min(ax2, bx2) - max(a[0], b[0])), max(0.0, min(ay2, by2) - max(a[1], b[1]))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0
