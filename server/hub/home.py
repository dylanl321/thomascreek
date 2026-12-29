"""The home model: one merged, role-filtered picture of the house.

Home Assistant states are polled (and diffed into live events); slower sources
(NAS, meals, calendar) refresh on their own cadence. Every device carries
`updated_at` and `available` so the app can show freshness honestly.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from . import devnames
from .forecast import with_rain_seen
from .policy import Subject, Target

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.home")

APPLIANCE_KINDS_S = 600.0  # how long the list of which devices are appliances is kept
DOMAIN_KIND = {
    "light": "light", "fan": "fan", "switch": "switch", "climate": "climate", "lock": "lock",
    "camera": "camera", "vacuum": "vacuum", "valve": "valve", "water_heater": "shower",
    "select": "select",
}

KIND_ACTIONS = {
    "light": ["light.set"], "fan": ["fan.set"], "switch": ["switch.set"], "climate": ["climate.set"],
    "select": ["select.set"],
    "lock": ["lock.set"], "garage_lock": ["lock.set"],
    "garage": ["garage.set"], "media": ["media.command", "media.volume", "media.play"],
    "speaker": ["media.command", "media.volume", "speaker.group"], "vacuum": ["vacuum.start"],
    "valve": ["valve.run"], "shower": ["shower.preheat"], "oven": ["oven.set", "oven.timer"], "camera": ["camera.view"],
}

SYMBOLS = {
    "kitchen": "fork.knife", "living": "sofa", "bed": "bed.double", "master": "bed.double", "garage": "car",
    "office": "desktopcomputer", "basement": "stairs", "sunroom": "sun.max", "workshop": "hammer",
    "apartment": "building", "porch": "leaf", "bath": "shower", "guest": "person.crop.circle",
}


def iso(ts: float | str | None) -> str | None:
    if ts is None:
        return None
    if isinstance(ts, str):
        return ts
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _symbol(name: str) -> str:
    low = name.lower()
    for key, sym in SYMBOLS.items():
        if key in low:
            return sym
    return "square.split.2x2"


# Sprinkler zones that Home Assistant exposes as plain switches (Rachio, Rain Bird, OpenSprinkler):
# they show as valves so they run for a set time. The controller's schedules, rain delay and standby
# switches stay switches.
IRRIGATION = re.compile(r"irrigation|sprinkler|rachio|rain ?bird|opensprinkler", re.I)
NOT_A_ZONE = re.compile(r"schedule|rain ?delay|standby|enabled?$", re.I)


def is_irrigation_zone(state: dict[str, Any]) -> bool:
    return _names_a_zone(state["entity_id"], str(state.get("attributes", {}).get("friendly_name") or ""))


@lru_cache(maxsize=4096)
def _names_a_zone(eid: str, name: str) -> bool:
    return bool(IRRIGATION.search(eid) or IRRIGATION.search(name)) and not (
        NOT_A_ZONE.search(name) or NOT_A_ZONE.search(eid.replace("_", " ")))


# A garage opener's own "lock" (ratgdo's "Lock remotes", MyQ, Tailwind and the like) only stops the remotes
# and keypad from opening that door. It is not a door lock: it must never count as an unlocked door. The hub
# tags such a lock's state with the garage cover it belongs to (see `garage_lock_pairs`), and it is shown on
# that garage door as its remote lock instead of as a lock of its own.
GARAGE_LOCK_KEY = "tc_garage_of"


def _words(name: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", name.lower())


def garage_lock_pairs(states: dict[str, dict[str, Any]], entity_device: dict[str, str],
                      entity_area: dict[str, str]) -> dict[str, str]:
    """Each lock that belongs to a garage door opener, with that garage cover.

    Home Assistant's device registry decides when it is known: a lock on the same device as a garage cover is
    the opener's lock. Without the registry (or for an opener split into two devices), a lock in the garage's
    room whose name starts with the same two or more words as the garage's ("Large Garage Door Lock" and
    "Large Garage Door Garage Door") is taken as the opener's. A real door lock such as "Garage Entry Door"
    shares no leading words with "Large Garage Door ..." and stays a lock.
    """
    covers = [e for e, st in states.items() if e.startswith("cover.")
              and (st.get("attributes") or {}).get("device_class") in ("garage", "gate")]
    if not covers:
        return {}
    by_device = {entity_device[c]: c for c in covers if c in entity_device}
    out: dict[str, str] = {}
    for eid, st in states.items():
        if not eid.startswith("lock."):
            continue
        dev = entity_device.get(eid)
        if dev and dev in by_device:
            out[eid] = by_device[dev]
            continue
        name = _words(str((st.get("attributes") or {}).get("friendly_name") or ""))
        best, best_n = None, 1
        for c in covers:
            a_lock, a_cover = entity_area.get(eid), entity_area.get(c)
            if a_lock and a_cover and a_lock != a_cover:
                continue
            cname = _words(str((states[c].get("attributes") or {}).get("friendly_name") or ""))
            n = 0
            while n < min(len(name), len(cname)) and name[n] == cname[n]:
                n += 1
            if n > best_n:
                best, best_n = c, n
        if best:
            out[eid] = best
    return out


def kind_for(state: dict[str, Any]) -> str | None:
    eid: str = state["entity_id"]
    domain = eid.split(".", 1)[0]
    attrs = state.get("attributes", {})
    if domain == "lock" and state.get(GARAGE_LOCK_KEY):
        return "garage_lock"
    if domain == "cover":
        return "garage" if attrs.get("device_class") in ("garage", "gate") else None
    if domain == "media_player":
        return "speaker" if "group_members" in attrs else "media"
    if domain == "sensor" and attrs.get("device_class") in ("temperature", "humidity", "moisture"):
        return "sensor"
    if domain == "switch" and is_irrigation_zone(state):
        return "valve"
    if domain == "water_heater":
        from .catalog import is_fridge
        from .kitchen import is_oven

        if is_oven(state):
            return "oven"
        # GE reports the fridge and freezer as water heaters: they live on the Appliances page, not as showers.
        return None if is_fridge(state) else "shower"
    return DOMAIN_KIND.get(domain)


# media_player supported_features bits (MediaPlayerEntityFeature)
MP_PAUSE, MP_VOLUME_SET, MP_VOLUME_MUTE, MP_PREV, MP_NEXT = 1, 4, 8, 16, 32
MP_TURN_ON, MP_TURN_OFF, MP_VOLUME_STEP, MP_SELECT_SOURCE, MP_STOP, MP_PLAY = 128, 256, 1024, 2048, 4096, 16384
from .tvremote import DPAD, PLAYER_KEY_SERVICES, REMOTE_KEYS, app_label, remote_info  # noqa: E402,F401


def media_commands(st: dict[str, Any], link: dict[str, Any] | None) -> list[str]:
    """The remote buttons this TV or player really supports through Home Assistant."""
    f = int(st.get("attributes", {}).get("supported_features") or 0)
    cmds = []
    if f & (MP_TURN_ON | MP_TURN_OFF):
        cmds.append("power")
    if f & MP_PLAY:
        cmds.append("play")
    if f & MP_PAUSE:
        cmds.append("pause")
    if f & MP_STOP:
        cmds.append("stop")
    if f & MP_PREV:
        cmds.append("prev")
    if f & MP_NEXT:
        cmds.append("next")
    if f & (MP_VOLUME_STEP | MP_VOLUME_SET):
        cmds += ["vol_up", "vol_down"]
    if f & MP_VOLUME_SET:
        cmds.append("volume")
    if f & MP_VOLUME_MUTE:
        cmds.append("mute")
    if f & MP_SELECT_SOURCE and st.get("attributes", {}).get("source_list"):
        cmds.append("source")
    link = link or {}
    plat = link.get("platform")
    if plat in REMOTE_KEYS and (link.get("remote") or plat in PLAYER_KEY_SERVICES):
        cmds += list(REMOTE_KEYS[plat])
    if plat == "androidtv_remote" or (f & MP_SELECT_SOURCE and st.get("attributes", {}).get("source_list")):
        cmds.append("app")
    if plat == "androidtv_remote" and link.get("remote"):
        cmds.append("text")
    return cmds


def _num(v: Any) -> float | None:
    """HA attributes are numbers, but some integrations send them as text."""
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def device_state(kind: str, st: dict[str, Any], link: dict[str, Any] | None = None) -> dict[str, Any]:
    s = st.get("state")
    a = st.get("attributes", {})
    out: dict[str, Any] = {}
    if kind in ("light", "fan", "switch", "valve"):
        out["on"] = s == "on" or s == "open"
        if "brightness" in a and a["brightness"] is not None:
            out["brightness"] = round(a["brightness"] * 100 / 255)
        if a.get("rgb_color"):
            r, g, b = a["rgb_color"]
            out["color"] = f"#{r:02x}{g:02x}{b:02x}"
        if kind == "fan" and a.get("percentage") is not None:
            out["speed"] = a["percentage"]
    elif kind == "climate":
        low, high = _num(a.get("target_temp_low")), _num(a.get("target_temp_high"))
        target = _num(a.get("temperature"))
        out.update(current_temp=_num(a.get("current_temperature")), target_temp=target,
                   target_low=low, target_high=high, humidity=_num(a.get("current_humidity") or a.get("humidity")),
                   hvac=s, hvac_action=a.get("hvac_action"), unit=a.get("temperature_unit"),
                   on=s not in ("off", "unavailable", "unknown"), available=s not in ("unavailable", "unknown"))
        if target is None and low is not None and high is not None:
            # Heat/cool keeps two set points; one "target" is the middle of the range.
            out["target_temp"] = round((low + high) / 2, 1)
    elif kind == "lock":
        out["locked"] = s == "locked"
    elif kind == "garage":
        out["open"] = s in ("open", "opening")
        out["position"] = a.get("current_position")
    elif kind in ("media", "speaker"):
        out.update(on=s not in ("off", "standby", "unavailable"), playing=s == "playing",
                   volume=round(a["volume_level"] * 100) if a.get("volume_level") is not None else None,
                   muted=bool(a.get("is_volume_muted")) if "is_volume_muted" in a else None,
                   source=app_label(a.get("source") or a.get("app_name") or a.get("app_id")),
                   sources=list(a.get("source_list") or []),
                   commands=media_commands(st, link))
        if kind == "media" and (rc := remote_info(st, link)):
            out["remote"] = rc
    elif kind == "vacuum":
        out["value"] = s
    elif kind == "sensor":
        out.update(value=s, unit=a.get("unit_of_measurement"))
    elif kind == "oven":
        from .kitchen import oven_state

        o = oven_state(st)
        out.update(on=o["on"], current_temp=o["current_temp"], target_temp=o["target_temp"], mode=o["mode"],
                   modes=o["modes"], remote_ready=o["remote_ready"], available=o["available"])
    elif kind == "select":
        options = [str(x) for x in (a.get("options") or [])]
        current = None if s in ("unavailable", "unknown", None) else str(s)
        out.update(value=current, options=options, on=bool(current) and current.lower() != "off",
                   available=s not in ("unavailable", "unknown"))
    elif kind == "shower":
        out.update(current_temp=a.get("current_temperature"), target_temp=a.get("temperature"),
                   on=s not in ("off", "unavailable", "unknown"))
    return out


class HomeModel:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self.states: dict[str, dict[str, Any]] = {}
        self.areas: dict[str, dict[str, Any]] = {}
        self.floors: list[dict[str, Any]] = []
        self.entity_area: dict[str, str] = {}
        # media_player -> {"remote": remote entity or None, "platform": integration}
        self.media_links: dict[str, dict[str, Any]] = {}
        # Home Assistant's device registry: device id -> {name, manufacturer, model, integration, entities}
        self.ha_devices: dict[str, dict[str, Any]] = {}
        self.entity_device: dict[str, str] = {}
        self.platforms: dict[str, str] = {}
        # Entity registry facts the dead-device sweep needs (hub/devsweep.py): entity -> {platform, device_id,
        # config_entry_id, name}. Empty when the registry comes from templates.
        self.entity_meta: dict[str, dict[str, Any]] = {}
        # Garage openers' own locks (lock entity -> its garage cover); see GARAGE_LOCK_KEY.
        self.garage_locks: dict[str, str] = {}
        self.remote_locks: dict[str, str] = {}  # garage cover -> its opener's lock
        # Rooms as Home Assistant has them, before the layout's moves and borrowed TV rooms.
        self.ha_area: dict[str, str] | None = None
        self.base_areas: dict[str, dict[str, Any]] = {}
        # One media player per real TV or box; None until worked out (then every player is listed).
        self.screens: set[str] | None = None
        from .catalog import HomeLayout

        self.layout = HomeLayout(hub)
        self.systems: dict[str, Any] | None = None
        self.dinner: dict[str, Any] | None = None
        self.calendar: list[dict[str, Any]] = []
        self.ha_ok_at: float | None = None
        self.slow_at = 0.0
        self.areas_at = 0.0
        self.rest_at = 0.0
        self._task: asyncio.Task | None = None
        # Entities changed since the last `device` events went out (see publish_soon).
        self._dirty: set[str] = set()
        self._flush: asyncio.Task | None = None

    # -- refresh loop ------------------------------------------------------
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
        while True:
            try:
                await self.refresh()
            except Exception as exc:  # noqa: BLE001
                log.warning("refresh failed: %s", exc)
            await asyncio.sleep(self.hub.config.hub.poll_interval_s)

    # With the websocket up, states arrive as they change; the REST read of every state is only a safety net.
    REST_SAFETY_S = 300.0

    def _ws(self):
        ws = getattr(self.hub, "ha_ws", None)
        return ws if ws is not None and ws.ready else None

    async def refresh(self) -> None:
        ha = self.hub.ha
        was_ok = self.ha_ok_at is not None and ha.last_error is None
        if ha.enabled:
            try:
                # Registries over the websocket are cheap; the REST templates load Home Assistant, so rarely.
                if not self.areas or time.time() - self.areas_at > (300 if self._ws() else 1800):
                    await self._refresh_areas()
                if self._ws() is None or time.time() - self.rest_at > self.REST_SAFETY_S:
                    states = await ha.states()
                    self._apply_states(states)
                    self.rest_at = time.time()
                self.ha_ok_at = time.time()
            except Exception as exc:  # noqa: BLE001
                log.warning("Home Assistant read failed: %s", exc)
        if time.time() - self.slow_at > 120:
            self.slow_at = time.time()
            await self._refresh_slow()
        now_ok = ha.last_error is None and self.ha_ok_at is not None
        if was_ok != now_ok:
            self.hub.bus.publish({"type": "status", "data": {}})

    def mark_nas_dirty(self) -> None:
        """Re-read the NAS on the next loop, after an app was started, stopped or updated."""
        self.slow_at = 0.0

    async def _nas_crash_notice(self, before: dict[str, Any] | None, now: dict[str, Any]) -> None:
        """Tell the admins when an app newly crashes (not on the first read after the hub starts)."""
        if before is None:
            return
        was = set((before.get("apps") or {}).get("crashed_names") or [])
        for name in (now.get("apps") or {}).get("crashed_names") or []:
            if name in was:
                continue
            await self.hub.notify.send(
                title=f"{name} crashed on the NAS", body="Open it to see the logs or restart it.",
                cat="systems", level="maintenance", roles=["admin"], ref=f"thomascreek://nas/app/{name}",
                group_key=f"nas.crash.{name}",
            )

    async def _refresh_areas(self) -> None:
        self.areas_at = time.time()
        ws = self._ws()
        if ws is not None:
            from .adapters.homeassistant import MEDIA_INTEGRATIONS
            from .ha_ws import areas_from, devices_from, floors_from, media_links_from

            try:
                r = await ws.registry()
            except Exception as exc:  # noqa: BLE001
                log.info("registry read over the websocket failed (%s); using templates", exc)
            else:
                if r.get("entity"):
                    self.entity_meta = {e["entity_id"]: {"platform": e.get("platform"), "device_id": e.get("device_id"),
                                                         "config_entry_id": e.get("config_entry_id"),
                                                         "unique_id": e.get("unique_id"),
                                                         "name": e.get("name"),
                                                         "category": e.get("entity_category")}
                                        for e in r["entity"] if e.get("entity_id")}
                if r.get("area") or r.get("entity"):
                    self._install_areas(areas_from(r), floors_from(r), media_links_from(r, self.states),
                                        devices_from(r, MEDIA_INTEGRATIONS, set(self.states)))
                    return
        areas = await self.hub.ha.areas()
        floors = await self.hub.ha.floors()
        links = await self.hub.ha.media_links()
        reg = await self.hub.ha.devices()
        self._install_areas(areas, floors, links, reg)

    def _install_areas(self, areas: list[dict[str, Any]], floors: list[dict[str, Any]],
                       links: list[dict[str, Any]], reg: dict[str, Any]) -> None:
        if reg.get("devices"):
            self.ha_devices = {d["id"]: d for d in reg["devices"] if d.get("id")}
            self.entity_device = {e: d["id"] for d in reg["devices"] for e in d.get("entities") or []}
            self.platforms = {p[0]: p[1] for p in reg.get("platforms") or [] if isinstance(p, list) and len(p) == 2}
        extra = self.hub.config.home_assistant.extra.get("remotes", {})
        # The media player's own integration wins over the device's first identifier: a Google TV that
        # Home Assistant also found over Cast lists "cast" first, which hid its whole remote.
        self.media_links = {m["entity_id"]: {"remote": extra.get(m["entity_id"]) or m.get("remote"),
                                             "platform": self.platforms.get(m["entity_id"]) or m.get("platform")}
                            for m in links if m.get("entity_id")}
        overrides = self.hub.config.areas
        self.areas = {}
        self.entity_area = {}
        for a in areas:
            o = overrides.get(a["id"])
            self.areas[a["id"]] = {
                "id": a["id"],
                "name": (o.name if o and o.name else a["name"]),
                "floor_id": (o.floor if o and o.floor else a.get("floor")),
                "symbol": (o.symbol if o and o.symbol else _symbol(a["name"])),
                "shared": bool(o.shared) if o else False,
            }
            for e in a.get("entities", []):
                self.entity_area.setdefault(e, a["id"])
        for area_id, o in overrides.items():
            if area_id not in self.areas:
                self.areas[area_id] = {"id": area_id, "name": o.name or area_id, "floor_id": o.floor,
                                       "symbol": o.symbol or _symbol(o.name or area_id), "shared": o.shared}
            for e in o.entities:
                self.entity_area[e] = area_id
        self.floors = floors or self.hub.config.floors
        self.base_areas = {k: dict(v) for k, v in self.areas.items()}
        self.ha_area = dict(self.entity_area)
        self.recompute()

    def _tag_garage_locks(self) -> None:
        """Mark garage openers' locks so every reader treats them as the garage's remote lock, not a door."""
        self.garage_locks = garage_lock_pairs(self.states, self.entity_device, self.ha_area or self.entity_area)
        self.remote_locks = {}
        for lock, cover in self.garage_locks.items():
            self.remote_locks.setdefault(cover, lock)
        for eid, st in self.states.items():
            if eid in self.garage_locks:
                st[GARAGE_LOCK_KEY] = self.garage_locks[eid]
            elif eid.startswith("lock."):
                st.pop(GARAGE_LOCK_KEY, None)

    def event_id(self, eid: str) -> str:
        """The device a change belongs to on screen: an opener's lock change updates its garage door."""
        return self.garage_locks.get(eid, eid)

    def recompute(self) -> None:
        """Apply the TV picks and the admin's layout (moves, room names and icons) to the raw HA rooms."""
        from .catalog import pick_screens

        if self.ha_area is None:
            self.ha_area = dict(self.entity_area)
            self.base_areas = {k: dict(v) for k, v in self.areas.items()}
        ea = dict(self.ha_area)
        keep = {p["tv_device"] for p in self.hub.db.people() if p.get("tv_device")}
        keep |= {e for e in self.hub.config.favorites if e.startswith("media_player.")}
        keep &= set(self.states)
        if self.states:
            self.screens, borrowed = pick_screens(self.states, self.platforms, self.entity_device, self.ha_devices,
                                                  ea, keep)
            for e, a in borrowed.items():
                if a in self.base_areas:
                    ea.setdefault(e, a)
        for e, a in self.layout.moves.items():
            if a in self.base_areas:
                ea[e] = a
        self.entity_area = ea
        self._tag_garage_locks()
        areas = {}
        for k, v in self.base_areas.items():
            r = self.layout.room(k)
            areas[k] = {**v, "name": r.get("name") or v["name"], "symbol": r.get("symbol") or v["symbol"],
                        "hidden": bool(r.get("hidden"))}
        self.areas = areas

    async def _refresh_slow(self) -> None:
        if self.hub.truenas.enabled:
            try:
                before = self.systems
                self.systems = await self.hub.truenas.summary()
                await self._nas_crash_notice(before, self.systems)
            except Exception as exc:  # noqa: BLE001
                log.info("NAS summary failed: %s", exc)
        if self.hub.mealie.enabled:
            try:
                today = await self.hub.mealie.today()
                dinner = next((m for m in today if m.get("meal") == "dinner"), today[0] if today else None)
                self.dinner = ({"title": dinner["title"], "image_url": dinner.get("image_url"), "slug": dinner.get("slug")}
                               if dinner else None)
            except Exception as exc:  # noqa: BLE001
                log.info("meal read failed: %s", exc)
        if self.hub.family_board.enabled:
            try:
                self.calendar = (await self.hub.family_board.calendar(1, self.hub.config.hub.timezone))["events"]
            except Exception as exc:  # noqa: BLE001
                log.info("calendar read failed: %s", exc)

    def _apply_states(self, states: list[dict[str, Any]]) -> None:
        fresh = {s["entity_id"]: s for s in states}
        changed = [eid for eid, s in fresh.items()
                   if eid in self.states and (self.states[eid].get("last_updated") != s.get("last_updated"))]
        first = not self.states
        before = {e for e in self.states if e.startswith("media_player.")}, \
            {e for e, st in self.states.items() if e.startswith("media_player.") and st.get("state") == "unavailable"}
        self.states = fresh
        self._tag_garage_locks()
        self._learn_apps(first)
        after = {e for e in fresh if e.startswith("media_player.")}, \
            {e for e, st in fresh.items() if e.startswith("media_player.") and st.get("state") == "unavailable"}
        if first or before != after or self.screens is None:
            self.recompute()
        if first:
            return
        for eid in dict.fromkeys(self.event_id(e) for e in changed):
            if eid in self.entity_area or eid in self.hub.config.favorites:
                self.hub.bus.publish({"type": "device", "entity_id": eid})

    # -- live changes --------------------------------------------------------
    # Seconds a burst of changes is gathered before `device` events go out: a dimming light reports several
    # brightness steps, and a group switch reports every member, within a few hundred milliseconds.
    PUBLISH_DEBOUNCE_S = 0.15

    def merge_states(self, states: list[dict[str, Any]] | None) -> list[str]:
        """Fold fresh states into the model now instead of waiting for the next poll.

        They come from a service call's reply (Home Assistant lists what the call changed) and from its
        event stream. Only entities the model already knows are taken; a new entity waits for the poll,
        which also works out its room. Returns the entities that changed.
        """
        changed: list[str] = []
        for st in states or []:
            if not isinstance(st, dict):
                continue
            eid = st.get("entity_id")
            old = self.states.get(eid) if isinstance(eid, str) else None
            if old is None:
                continue
            stamp = st.get("last_updated")
            if stamp and stamp == old.get("last_updated"):
                continue
            self.states[eid] = {**old, **st}  # type: ignore[index]
            changed.append(eid)  # type: ignore[arg-type]
        return changed

    def apply_full_states(self, states: list[dict[str, Any]]) -> None:
        """Every state at once (the websocket's get_states after each connect)."""
        self._apply_states(states)
        self.ha_ok_at = self.rest_at = time.time()

    def ws_changed(self, up: bool) -> None:
        """The websocket came up or went down: phones' status line, and the rooms re-read from the registries."""
        self.hub.bus.publish({"type": "status", "data": {}})
        if up:
            self.areas_at = 0.0

    def publish_soon(self, eids: list[str] | set[str]) -> None:
        """Send `device` events for these entities after a short gathering pause (one per entity)."""
        self.hub.wall_house.note(eids)
        for eid in eids:
            eid = self.event_id(eid)
            if eid in self.entity_area or eid in self.hub.config.favorites:
                self._dirty.add(eid)
        if not self._dirty or (self._flush is not None and not self._flush.done()):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._flush_now()
            return
        self._flush = loop.create_task(self._flush_later())

    async def _flush_later(self) -> None:
        await asyncio.sleep(self.PUBLISH_DEBOUNCE_S)
        self._flush_now()

    def _flush_now(self) -> None:
        dirty, self._dirty = self._dirty, set()
        for eid in sorted(dirty):
            self.hub.bus.publish({"type": "device", "entity_id": eid})

    def _learn_apps(self, first: bool) -> None:
        """Sideloaded apps (TREX) have no fixed package name: remember it once any box shows it open."""
        from . import tvremote

        if first:
            tvremote.LEARNED.update(self.hub.db.kv_get("tv.learned_apps") or {})
            tvremote.LEARNED.update(self.hub.config.home_assistant.extra.get("app_packages") or {})
        seen = [st.get("attributes", {}).get("app_id") for e, st in self.states.items() if e.startswith("media_player.")]
        if tvremote.learn(seen):
            self.hub.db.kv_set("tv.learned_apps", dict(tvremote.LEARNED))

    # -- shaping for one person -------------------------------------------
    def visible_areas(self, s: Subject) -> set[str] | None:
        """None means every area. A TV is always limited to the room it was given."""
        if s.tv:
            return set(s.areas) | set(s.shared_areas)
        if s.role in ("admin", "adult", "tablet"):
            return None
        return set(s.areas) | set(s.shared_areas)

    def listed(self, eid: str, s: Subject | None = None) -> bool:
        """False for devices the admin hid, devices that stopped answering days ago (hub/devsweep.py; they come back
        by themselves once they answer), and media players that aren't the chosen copy of a TV."""
        if eid in self.layout.hidden:
            return False
        if self.hub.devsweep.hidden(eid):
            return False
        if eid.startswith("media_player.") and self.screens is not None and eid not in self.screens:
            st = self.states.get(eid) or {}
            if "group_members" not in st.get("attributes", {}) and not (s and s.tv_device == eid):
                return False
        return True

    def setting_switch(self, eid: str) -> bool:
        """A switch Home Assistant files as a device's own setting (a light strip's "Sync send", a light's "Do
        not disturb"), not something a room is controlled with."""
        return eid.startswith("switch.") and bool((self.entity_meta.get(eid) or {}).get("category"))

    def camera_light(self, eid: str) -> bool:
        """A doorbell's or camera's own status or ring light is not a room light: it never counts as "lights on" or
        shows in a room's lights, on any screen. A camera's floodlight or spotlight is a real light people switch, so
        it stays. Home Assistant's device registry decides when it is known (the light shares a device with a
        camera); otherwise its name or id says doorbell."""
        name = str((self.states.get(eid) or {}).get("attributes", {}).get("friendly_name") or "")
        words = f"{eid} {name}".lower()
        if "flood" in words or "spot" in words:
            return False
        dev = self.entity_device.get(eid)
        if dev and any(e.startswith("camera.") for e in (self.ha_devices.get(dev) or {}).get("entities") or []):
            return True
        return "doorbell" in words

    def device(self, eid: str, s: Subject, include_hidden: bool = False) -> dict[str, Any] | None:
        st = self.states.get(eid)
        if st is None:
            return None
        steam = eid.startswith("climate.") and eid == self.steam_shower()
        kind = "shower" if steam else kind_for(st)
        if kind is None or kind == "garage_lock":  # shown on its garage door as `remote_lock`
            return None
        if kind == "light" and self.camera_light(eid):
            return None
        sweep = self.hub.devsweep
        if not self.listed(eid, s) and not (include_hidden and (eid in self.layout.hidden or sweep.hidden(eid))):
            return None
        area = self.steam_room() if steam else self.entity_area.get(eid)
        vis = self.visible_areas(s)
        if vis is not None and area not in vis and not (s.tv_device and eid == s.tv_device):
            return None
        policy = self.hub.policy
        target = Target(entity_id=eid, area=area, kind=kind)
        actions = [a for a in KIND_ACTIONS.get(kind, []) if policy.decide(s, a, target, {}).allowed]
        if kind == "camera" and not actions:
            return None
        if kind == "garage" and not policy.has(s, "doors"):
            return None
        if kind == "lock" and not policy.has(s, "doors"):
            return None
        state = device_state(kind, st, self.media_links.get(eid))
        if kind == "media" and (tv := self.hub.hookups.summary(eid)):
            state["plugged_into"] = tv  # this box sits on that TV's input; the hub wakes and switches it
        if kind == "garage" and (rl := self.remote_lock(eid, s)):
            state["remote_lock"] = rl
        if steam and state["on"] and (ends := self.hub.wall_tiles.steam(s).get("ends_at")):
            state["ends_at"] = ends     # the hub switches it off by itself then
        if kind == "valve" and state.get("on"):
            left = self.hub.actions.valve_remaining(eid)
            if left is not None:
                state["remaining_s"] = left
        out = {
            "id": eid,
            "kind": kind,
            "name": devnames.once(str(st.get("attributes", {}).get("friendly_name") or eid)),
            "room_id": area,
            "state": state,
            "updated_at": st.get("last_updated"),
            "available": st.get("state") not in ("unavailable", "unknown"),
            "actions": actions,
        }
        if include_hidden:
            out["hidden"] = eid in self.layout.hidden
            if sweep.hidden(eid):
                out["dead_since"] = iso(sweep.since.get(eid))  # hidden by itself until it answers again
        return out

    def steam_shower(self) -> str | None:
        """The steam shower. Home Assistant has it as a thermostat; people have a shower that heats for a set time."""
        return self.hub.wall_tiles._steam_climate()

    def steam_room(self) -> str | None:
        """Its room, else its blower's: Home Assistant gave it none, so the app never showed it (Dylan, Dec 27 2026)."""
        from .walltiles import STEAM    # it needs this module

        eid = self.steam_shower()
        fan = self.hub.wall_tiles._entity(STEAM["fan_after"], "switch")
        return self.entity_area.get(eid or "") or self.entity_area.get(fan or "")

    def remote_lock(self, cover: str, s: Subject) -> dict[str, Any] | None:
        """The garage opener's remote lock for this door: {id, name, locked, available, can_set}.

        "locked" means the remotes and keypad can't open the door; the app shows it as "Remote lock on/off".
        """
        lock = self.remote_locks.get(cover)
        st = self.states.get(lock or "")
        if not lock or st is None:
            return None
        target = Target(entity_id=lock, area=self.entity_area.get(cover), kind="garage_lock")
        return {"id": lock, "name": (st.get("attributes") or {}).get("friendly_name", lock),
                "locked": st.get("state") == "locked",
                "available": st.get("state") not in ("unavailable", "unknown"),
                "can_set": self.hub.policy.decide(s, "lock.set", target, {}).allowed}

    def _doors_without_a_room(self, s: Subject, listed: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Locks and garage doors Home Assistant has in no room, for whoever sees the whole house. Home warns when one
        is open, so the Doors page has to show it (a new lock said "unlocked" on Home and was nowhere else, Dec 29
        2026). Two locks of one model share a name: they are numbered. One lock listed twice shows once: the same
        device, or, where Home Assistant doesn't say the device, the same name and state."""
        if self.visible_areas(s) is not None:
            return []

        def same(d: dict[str, Any]) -> tuple[Any, ...]:
            shut = d["state"].get("locked", d["state"].get("open"))
            return d["kind"], self.entity_device.get(d["id"]) or d["name"].strip().lower(), shut

        seen = {same(d) for d in listed if d["kind"] in ("lock", "garage")}
        named: dict[str, int] = {}
        for x in listed:
            if x["kind"] in ("lock", "garage"):
                named[x["name"].strip().lower()] = 1
        out = []
        for eid in sorted(self.states):
            if not eid.startswith(("lock.", "cover.")) or self.entity_area.get(eid):
                continue
            d = self.device(eid, s)
            if d is None or d["kind"] not in ("lock", "garage") or same(d) in seen:
                continue
            seen.add(same(d))
            name = d["name"].strip().lower()
            named[name] = named.get(name, 0) + 1
            if named[name] > 1:
                d["name"] = f"{d['name']} {named[name]}"
            out.append(d)
        return out

    def snapshot(self, s: Subject, open_home: bool = False, timing: dict[str, float] | None = None) -> dict[str, Any]:
        """`timing` (optional) gets the milliseconds of each part, for the route's Server-Timing."""
        marks = timing if timing is not None else {}
        clock = time.perf_counter()

        def lap(name: str) -> None:
            nonlocal clock
            at = time.perf_counter()
            marks[name] = round((at - clock) * 1000, 1)
            clock = at

        cfg = self.hub.config
        policy = self.hub.policy
        starred = set(self.hub.settings.favorite_ids(s, "room"))
        kept = set(self.hub.settings.favorite_ids(s, "device"))
        # Only devices in a room reach Home: an entity with no area is skipped before its actions are decided. A
        # device's own settings stay out too, unless this person starred one.
        steam = self.steam_shower()
        devices = [d for eid in list(self.states) if (self.entity_area.get(eid) or eid == steam)
                   and (eid in kept or not self.setting_switch(eid))
                   and (d := self.device(eid, s)) is not None and d["room_id"]]
        devices += self._doors_without_a_room(s, devices)
        lap("devices")
        vis = self.visible_areas(s)
        rooms = []
        for a in self.areas.values():
            if vis is not None and a["id"] not in vis:
                continue
            if a.get("hidden"):
                continue
            in_room = [d for d in devices if d["room_id"] == a["id"]]
            scenes = self.scenes(a["id"], s)
            if not in_room and not scenes:
                continue
            rooms.append({
                "id": a["id"], "name": a["name"], "floor_id": a["floor_id"], "symbol": a["symbol"],
                "summary": self._summary(in_room), "favorite": a["id"] in starred,
                "device_ids": self.layout.order(a["id"], [d["id"] for d in in_room]),
                "scenes": scenes,
            })
        room_ids = {r["id"] for r in rooms}
        floors = [{"id": f["id"], "name": f["name"], "room_ids": [r["id"] for r in rooms if r["floor_id"] == f["id"]]}
                  for f in self.floors]
        floors = [f for f in floors if f["room_ids"]]
        from . import roomgroups    # it needs this module

        groups = roomgroups.groups(self.hub, rooms, devices)
        lap("rooms")

        cameras = []
        if policy.has(s, "cameras") and self.hub.frigate.enabled:
            from .routes.cameras import camera_list

            cameras = camera_list(self.hub)
        elif policy.has(s, "cameras"):
            for eid, st in self.states.items():
                if eid.startswith("camera."):
                    cameras.append({
                        "id": eid.split(".", 1)[1], "name": st.get("attributes", {}).get("friendly_name", eid),
                        "room_id": self.entity_area.get(eid), "snapshot_url": f"/v1/cameras/{eid.split('.', 1)[1]}/snapshot.jpg",
                        "updated_at": st.get("last_updated"),
                    })

        now_playing = []
        for d in devices:
            if d["kind"] in ("media", "speaker") and d["state"].get("playing"):
                a = self.states[d["id"]].get("attributes", {})
                # Some apps play without naming what is on (our own on an Apple TV). Phones up to iPhone build 63
                # drop the whole house when a title is missing, so this is never empty.
                title = a.get("media_title") or a.get("app_name") or d["name"] or "Playing"
                subtitle = a.get("media_artist") or a.get("media_series_title") or a.get("app_name")
                now_playing.append({
                    "device_id": d["id"], "room_id": d["room_id"], "title": title,
                    "subtitle": subtitle if subtitle != title else None,
                    "art_url": f"/v1/media/player-art/{d['id']}" if a.get("entity_picture") else None, "state": "playing",
                })

        house_mode = self.hub.housemode.public(s)
        ran = self.hub.housemode.active_manual()
        modes = [{"id": m.id, "name": m.name, "symbol": m.symbol, "active": m.id == ran}
                 for m in cfg.modes if s.role in m.roles]
        month = policy.now().month
        lap("cameras")
        plan, smart = self.plan_and_cards(s, open_home=open_home, timing=marks)
        lap("plan")
        snap: dict[str, Any] = {
            "generated_at": iso(time.time()),
            "status": self.status(s, devices, smart),
            "people": self.people(s),
            "modes": modes,
            "house_mode": house_mode,
            "floors": floors,
            "rooms": rooms,
            **({"groups": groups} if groups else {}),
            # A door is on the Doors page whatever Home Assistant or the layout say about its room.
            "devices": [d for d in devices if d["room_id"] in room_ids
                        or (vis is None and d["kind"] in ("lock", "garage"))],
            "cameras": cameras,
            "now_playing": now_playing,
            "today": {"events": self.calendar if policy.has(s, "family.view") else [],
                      "dinner": self.dinner},
            "seasonal": {"holiday_lights": month in (11, 12, 1)},
            "weather": self.weather_now(s),
            "smart": smart,
        }
        if plan is not None:
            snap["plan"] = plan
        handled = self.hub.smart.handled(s)
        if handled:
            snap["handled"] = handled  # what the editor kept off Home, for one quiet "handled" line
        if policy.has(s, "appliances"):
            snap["appliances"] = self.appliances()
        if self.hub.workshop.enabled and (policy.has(s, "appliances") or s.role == "child"):
            snap["printers"] = self.hub.workshop.summaries()
        if policy.has(s, "systems"):
            snap["systems"] = self.systems_card()
        # What each house-app feature has behind it: the app hides or explains an empty one (hub/features.py).
        snap["features"] = self.hub.features.for_subject(s)
        lap("rest")
        return snap

    def scenes(self, area_id: str, s: Subject, include_hidden: bool = False) -> list[dict[str, Any]]:
        """The room's Home Assistant scenes this person may run, in the room's saved order."""
        out = []
        hidden = self.layout.hidden
        # The scenes by room, kept while the room assignments stay the same: Home asked every entity once per room.
        memo = self.__dict__.get("_scenes_by_area")
        if memo is None or memo[0] is not self.entity_area or memo[2] != len(self.entity_area):
            index: dict[str, list[str]] = {}
            for eid, ar in self.entity_area.items():
                if eid.startswith("scene."):
                    index.setdefault(ar, []).append(eid)
            memo = self.__dict__["_scenes_by_area"] = (self.entity_area, index, len(self.entity_area))
        for eid in memo[1].get(area_id, ()):
            if eid not in self.states:
                continue
            if eid in hidden and not include_hidden:
                continue
            st = self.states[eid]
            if st.get("state") == "unavailable":
                continue
            if not self.hub.policy.decide(s, "scene.run", Target(entity_id=eid, area=area_id, kind="scene"), {}).allowed:
                continue
            if self.hub.wall_tiles.scene_heats_steam(eid) and self.hub.wall_tiles.on_tablet(s):
                continue  # the hub refuses it from a wall tablet (hub/actions.py), so it isn't offered there
            item = {"id": eid, "name": st.get("attributes", {}).get("friendly_name") or eid,
                    "icon": st.get("attributes", {}).get("icon")}
            if include_hidden:
                item["hidden"] = eid in hidden
            out.append(item)
        order = self.layout.order(area_id, [x["id"] for x in out])
        by = {x["id"]: x for x in out}
        return [by[e] for e in order]

    def appliances(self, include_hidden: bool = False) -> list[dict[str, Any]]:
        """One card per real appliance (fridge, ovens, dishwasher, washer, dryer, vacuum, steam shower)."""
        from .catalog import appliance_card, appliance_type

        devs = self.ha_devices
        if not devs:  # no device registry: each appliance entity stands on its own
            devs = {e: {"id": e, "name": st.get("attributes", {}).get("friendly_name"), "entities": [e]}
                    for e, st in self.states.items() if e.startswith(("water_heater.", "vacuum."))}
        hidden = self.layout.hidden
        cards = []
        # Which devices are appliances is worked out once in ten minutes for the same devices and entities: matching
        # every device's names against the appliance words on each /v1/home held the loop over a second (Nov 21 2026).
        mark = (id(devs), len(devs), id(self.states), len(self.states))
        memo = self.__dict__.get("_appliance_kinds")
        now = time.monotonic()
        if memo is None or memo[0] != mark or now - memo[1] >= APPLIANCE_KINDS_S:
            found = {k: appliance_type(d, self.states) for k, d in devs.items()}
            memo = self.__dict__["_appliance_kinds"] = (mark, now, found)
        kinds = memo[2]
        for dev_key, d in devs.items():
            kind = kinds.get(dev_key)
            if kind is None:
                continue
            key = f"device:{d['id']}" if self.ha_devices else d["id"]
            if key in hidden and not include_hidden:
                continue
            if not include_hidden and self.hub.devsweep.all_hidden(d.get("entities") or []):
                continue  # every part of it stopped answering days ago (hub/devsweep.py)
            area = next((self.entity_area[e] for e in d.get("entities") or [] if e in self.entity_area), None)
            card = appliance_card(d, kind, self.states, area)
            card["id"] = key
            if include_hidden:
                card["hidden"] = key in hidden
            cards.append(card)
        order = {"oven": 0, "fridge": 1, "dishwasher": 2, "microwave": 3, "washer": 4, "dryer": 5, "vacuum": 6}
        cards.sort(key=lambda c: (not c["available"], order.get(c["type"], 9), c["name"]))
        return cards

    def plan_and_cards(self, s: Subject, open_home: bool = False, timing: dict[str, float] | None = None
                       ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """This person's Right-now cards and the house brain's arrangement of their Home (brain/layout.py).
        Only `open_home` (the app's Home screen asking) may start a model call. `timing` (optional) gets `cards`
        and each slow card rule's milliseconds (`rule.<name>`)."""
        began = time.perf_counter()
        cards = self._smart_cards(s, timing)
        if timing is not None:
            timing["cards"] = round((time.perf_counter() - began) * 1000, 1)
        brain = getattr(self.hub, "brain", None)
        if brain is None:
            return None, cards
        return brain.layout.plan_for(s, cards, ask=open_home)

    def _smart_cards(self, s: Subject, timing: dict[str, float] | None = None) -> list[dict[str, Any]]:
        # Suggestions must never take Home down with them.
        try:
            return self.hub.smart.cards(s, timing=timing)
        except Exception as exc:  # noqa: BLE001
            log.warning("smart cards failed: %s", exc)
            return []

    def _summary(self, devices: list[dict[str, Any]]) -> str:
        lights_on = sum(1 for d in devices if d["kind"] == "light" and d["state"].get("on"))
        climate = next((d for d in devices if d["kind"] == "climate"), None)
        parts = []
        if lights_on:
            parts.append(f"{lights_on} light{'s' if lights_on != 1 else ''} on")
        if climate and climate["state"].get("current_temp") is not None:
            parts.append(f"{round(climate['state']['current_temp'])}°")
        playing = next((d for d in devices if d["kind"] in ("media", "speaker") and d["state"].get("playing")), None)
        if playing:
            parts.append("playing")
        return ", ".join(parts) or "All off"

    def people(self, s: Subject) -> list[dict[str, Any]]:
        out = []
        for p in self.hub.db.people():
            if p["role"] in ("tablet", "pending"):
                continue
            if s.role == "guest" and p["id"] != s.person_id:
                continue
            row: dict[str, Any] = {"id": p["id"], "name": p["name"], "role": p["role"], "avatar": p.get("avatar")}
            home = self.hub.household.presence(p)["home"]
            if home is not None:
                row["home"] = home
            out.append(row)
        return out

    def status(self, s: Subject, devices: list[dict[str, Any]],
               smart: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """The status strip. Problems the "Needs you" card on the same screen already lists are left to that card,
        so one broken thing shows in one place; `covered` tells the app the strip has nothing of its own to say."""
        if smart is not None:
            covered = any(c.get("rule") == "needs_you" for c in smart)
        else:  # a live status event: ask the card rule alone
            try:
                covered = self.hub.smart.needs_you_showing(s)
            except Exception:  # noqa: BLE001 - the strip says everything, as before
                covered = False
        out = self._status(s, devices, covered)
        ws = getattr(self.hub, "ha_ws", None)
        if ws is not None and ws.enabled:
            # The app's Live / Reconnecting hint: changes reach phones the moment they happen only with this up.
            out["ha_live"] = bool(ws.connected)
        return out

    def _status(self, s: Subject, devices: list[dict[str, Any]], covered: bool = False) -> dict[str, Any]:
        ha = self.hub.ha
        if ha.enabled and (self.ha_ok_at is None or ha.last_error):
            since = iso(self.ha_ok_at) if self.ha_ok_at else None
            line = "Can't reach the house controls" + (f" since {since}" if since else "")
            if s.is_child_like:
                line = "The house is napping. Try again in a bit."
            return {"level": "offline", "line": line, "since": since}
        issues = []
        now = time.time()
        for d in devices:
            if d["kind"] == "garage" and d["state"].get("open"):
                changed = self.states[d["id"]].get("last_changed")
                mins = int((now - _ts(changed)) / 60) if changed else None
                issues.append(f"{d['name']} open" + (f" {mins} min" if mins else ""))
        if s.role == "admin" and not covered:
            for h in self.hub.health():
                if h["enabled"] and h["error"]:
                    said = service_line(h)
                    if said:
                        issues.append(said)
            # Broken things on the "Needs you" list too, so the status line never says all good above that card.
            watch = getattr(self.hub, "needs_you", None)
            for i in (watch.latest if watch is not None else []):
                if i["level"] == "bad" and i["kind"] != "tv_test" and i["title"] not in issues:
                    issues.append(i["title"])
        if issues:
            return {"level": "attention", "line": "; ".join(issues[:3])}
        if covered:
            return {"level": "ok", "line": "Nothing else needs you", "covered": True}
        return {"level": "ok", "line": "Everything looks good"}

    def weather_now(self, s) -> dict[str, Any] | None:
        """The date-line weather, plus the most serious official alert for the house (warnings only for kids)."""
        w = self.hub.smart.weather.now()
        fc = self.hub.forecasts.cached_home()
        if fc:  # like the Weather page and the wall's tiles: rain the radar sees over the house counts
            fc = with_rain_seen(fc, self.hub.wall_radar.last_over_home())
        fresh = self.hub.forecasts.cached_home_now(fc)
        if fresh:  # the same forecast as the Weather page, so the two always agree
            w = {**(w or {}), **fresh, "source": "open-meteo"}
            if fc:
                from . import wallsky

                w["sky"] = wallsky.sky(fc.get("now") or {}, self.hub.policy.now())
        alerts = self.hub.forecasts.cached_home_alerts()
        if s.role == "child":
            alerts = [a for a in alerts if a["level"] == "warning"]
        alerts = [a for a in alerts if a["level"] != "statement"]
        if alerts:
            from .smart import alert_when

            w = dict(w or {})
            a = alerts[0]
            w["alert"] = {"id": a["id"], "event": a["event"], "level": a["level"],
                          "when": alert_when(a, self.hub.policy.now(), self.hub.policy.tz)}
            if len(alerts) > 1:
                w["alert_count"] = len(alerts)
        if (not w or w.get("temp") is None) and time.time() - self.hub.started_at < 180:
            # Just after a restart nothing has been fetched yet: say so, so the app shows "loading" not nothing.
            # (After a few minutes with nothing, the weather is really unavailable and the card stays hidden.)
            w = {**(w or {}), "pending": True}
        loc = self.hub.forecasts._home_loc()
        if w and w.get("temp") is not None and loc:
            # Rounded to about 10 km: enough to place the sun in the dollhouse, not to find the house.
            w = {**w, "lat": round(loc[0], 1), "lon": round(loc[1], 1)}
        return w

    def systems_card(self) -> dict[str, Any]:
        s = self.systems or {}
        return {
            "storage": s.get("storage", []),
            "apps": {k: v for k, v in s.get("apps", {"total": 0, "crashed": 0, "updates": 0}).items() if k != "items"},
            "internet": {"up": internet_up(self.hub.firewalla.last_error), "latency_ms": None},
            "services": self.hub.health(),
        }


def service_line(h: dict[str, Any]) -> str | None:
    """A service's failure as one line for the Home card: words a person reads, not the adapter's exception name
    ("cannot reach Holiday lights: ConnectError"). A rate limit (429) is a service that answered, not a problem."""
    err = str(h.get("error") or "")
    title = str(h.get("title") or h.get("id") or "A service")
    if not err or " answered 429" in err:
        return None
    if err.startswith("cannot reach"):
        return f"{title} isn't answering"
    if re.search(r" answered 5\d\d", err):
        return f"{title} is having trouble"
    if re.search(r" answered 40[13]", err):
        return f"{title} refused the hub's sign-in"
    return err


def internet_up(firewalla_error: str | None) -> bool:
    """Firewalla is reached over the internet: any answer from it, even a refusal or a rate limit, means the line is up.
    Only no answer at all says it may be down."""
    return firewalla_error is None or " answered " in firewalla_error


def _ts(v: str) -> float:
    try:
        return datetime.fromisoformat(v).timestamp()
    except ValueError:
        return time.time()
