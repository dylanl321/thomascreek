"""Smart home devices that stopped answering days ago leave every screen, and become one thing to fix per cause.

Dylan picked this from the Dec 23 2026 AI pick list ("dead devices hidden + plain names"). That morning Home
Assistant showed three thermostats, the fridge, the freezer, both ovens and both vacuums as unavailable. None of
them was off: every one was on the Wi-Fi, and Home Assistant had lost the integration (GE Home and Roborock were no
longer set up at all, two ecobees were no longer paired) or kept a leftover copy of a device added again.

What this does:

- **Dead since.** The hub keeps its own "unavailable since" per entity (hub_kv `devices.dead_since`), because Home
  Assistant's `last_changed` starts again at every Home Assistant restart. A new dead entity is dated from Home
  Assistant's recorder (the last time it had a real state in the last 10 days), else from `last_changed`.
- **Hidden after DEAD_AFTER_S (3 days).** `hidden(eid)` is read by `HomeModel.listed`/`device` (Home, rooms,
  search, the assistant, controls), the appliance cards and the Kitchen's ovens. The room editor still lists them,
  marked `dead_since`. Nothing is written to Home Assistant.
- **Back by itself.** The moment an entity has a real state again it is dropped from the list and shows again;
  the apps are told to reload Home.
- **One fix per cause.** The hidden entities are grouped by why (`causes()`): the integration is gone from Home
  Assistant, the integration can't connect (with Home Assistant's own reason), one device is offline, or leftover
  entries Home Assistant keeps after a device was removed or added again. Each cause is one House upkeep job
  (hub/selffix.py's upkeep sources) and one screen-editor item, and `GET /v1/devices/upkeep` lists them.
- **Screen editor step `devices`** (hub/editor.py, when present): holds items about a hidden device and tidies the
  device names in their titles with the names a grown-up approved (hub/devnames.py).
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.devsweep")

DEAD_AFTER_S = 3 * 86400.0
CHECK_S = 300.0
ENTRIES_S = 600.0
HISTORY_DAYS = 10
KV_SINCE = "devices.dead_since"      # {entity id: epoch seconds it stopped answering}
KV_DATED = "devices.dead_dated"      # [entity ids already dated from the recorder]
DEAD = ("unavailable",)              # "unknown" is a normal state for many sensors; only "unavailable" counts
# The parts of a device a person sees: the cause's text names these, not its dozen sensors.
MAIN_DOMAINS = ("climate", "water_heater", "vacuum", "light", "lock", "cover", "media_player", "fan", "camera",
                "switch", "valve", "humidifier", "alarm_control_panel")
WATCHED_WORDS = ("fridge", "freezer", "refrigerator", "thermostat", "smoke", "leak", "water sensor", "co ")
INTEGRATIONS = {
    "ge_home": "GE Home (SmartHQ)", "roborock": "Roborock", "ecobee": "ecobee", "homekit_controller": "HomeKit",
    "nest": "Google Nest", "eight_sleep": "Eight Sleep", "hue": "Philips Hue", "govee_light_local": "Govee",
    "govee": "Govee", "wled": "WLED", "zha": "Zigbee", "zwave_js": "Z-Wave", "mqtt": "MQTT", "esphome": "ESPHome",
    "androidtv_remote": "Android TV Remote", "androidtv": "Android TV", "samsungtv": "Samsung TV", "cast":
    "Google Cast", "sonos": "Sonos", "plex": "Plex", "bluetooth": "Bluetooth", "fully_kiosk": "Fully Kiosk",
    "unifiprotect": "UniFi Protect", "frigate": "Frigate", "tplink": "TP-Link", "shelly": "Shelly",
    "smartthings": "SmartThings", "lg_thinq": "LG ThinQ", "myq": "myQ", "ratgdo": "ratgdo", "rainbird": "Rain Bird",
    "opensprinkler": "OpenSprinkler", "bambu_lab": "Bambu Lab",
}
IGNORED_PLATFORMS = {"mobile_app"}  # a phone's own sensors (battery, SIM, steps) aren't house devices
PAIRED_PLATFORMS = ("homekit_controller",)  # restored with no working copy means "pair again" only here
WATCHED_DOMAINS = ("climate", "water_heater", "vacuum", "lock", "alarm_control_panel", "humidifier")
OFFLINE_GROUP_AT = 3
DOMAIN_WORDS = {"light": "light", "switch": "switch", "sensor": "sensor", "binary_sensor": "sensor", "climate":
                "thermostat", "media_player": "player", "camera": "camera", "vacuum": "vacuum", "lock": "lock",
                "cover": "cover", "fan": "fan", "select": "setting", "number": "setting"}
SIGN_IN_WORDS = ("auth", "sign", "login", "log in", "credential", "password", "token", "expired", "unauthor",
                 "forbidden", "reauth")


def integration_name(platform: str | None) -> str:
    if not platform:
        return "Home Assistant"
    return INTEGRATIONS.get(platform) or platform.replace("_", " ").title()


def _ts(v: Any) -> float | None:
    if isinstance(v, (int, float)):
        return float(v)
    if not isinstance(v, str) or not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def ago(seconds: float) -> str:
    days = int(seconds // 86400)
    if days >= 14:
        return f"{days // 7} weeks"
    if days >= 2:
        return f"{days} days"
    hours = max(1, int(seconds // 3600))
    return f"{hours} hours" if hours > 1 else "an hour"


def dead_since_from_history(rows: list[dict[str, Any]], window_start: float) -> float | None:
    """When an entity that is dead now last stopped answering, from its recorder rows (oldest first).
    The window's start when it never answered in the window; None when the rows say it answers now."""
    if not rows:
        return None
    if rows[-1].get("state") not in DEAD:
        return None
    since: float | None = window_start
    for r in rows:
        at = _ts(r.get("last_changed")) or _ts(r.get("last_updated"))
        if r.get("state") in DEAD:
            if since is None:
                since = at or window_start
        else:
            since = None
    return since if since is not None else window_start


class DeviceSweep:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self._since: dict[str, float] | None = None
        self._dated: set[str] | None = None
        self.entries: dict[str, dict[str, Any]] = {}   # config entry id -> entry
        self.entries_ok = False                        # entries were read at least once
        self.entries_at = 0.0
        self.checked_at = 0.0
        self._causes: list[dict[str, Any]] = []
        self._task: asyncio.Task | None = None

    # -- state ----------------------------------------------------------------------------------
    @property
    def since(self) -> dict[str, float]:
        if self._since is None:
            raw = self.hub.db.kv_get(KV_SINCE) or {}
            self._since = {str(k): float(v) for k, v in raw.items() if isinstance(v, (int, float))} \
                if isinstance(raw, dict) else {}
        return self._since

    @property
    def dated(self) -> set[str]:
        if self._dated is None:
            raw = self.hub.db.kv_get(KV_DATED) or []
            self._dated = {str(e) for e in raw} if isinstance(raw, list) else set()
        return self._dated

    def _save(self) -> None:
        self.hub.db.kv_set(KV_SINCE, self.since)
        self.hub.db.kv_set(KV_DATED, sorted(self.dated & set(self.since)))

    def hidden(self, eid: str, now: float | None = None) -> bool:
        """True while Home Assistant has had this entity unavailable for DEAD_AFTER_S or longer."""
        at = self.since.get(eid)
        if at is None:
            return False
        st = self.hub.home.states.get(eid)
        if st is None or st.get("state") not in DEAD:
            return False  # answers again: shown at once, the next sweep forgets it
        return (now or time.time()) - at >= DEAD_AFTER_S

    def all_hidden(self, eids: list[str]) -> bool:
        live = [e for e in eids if e in self.hub.home.states]
        return bool(live) and all(self.hidden(e) for e in live)

    # -- the sweep ------------------------------------------------------------------------------
    def sweep(self, now: float | None = None) -> dict[str, list[str]]:
        """Bring dead-since up to date with Home Assistant's states. Returns {"new": [...], "back": [...]}."""
        now = now or time.time()
        states = self.hub.home.states
        since = self.since
        new, back = [], []
        for eid, st in states.items():
            dead = st.get("state") in DEAD
            if dead and eid not in since:
                at = _ts(st.get("last_changed")) or now
                since[eid] = min(at, now)
                new.append(eid)
            elif not dead and eid in since:
                if now - since.pop(eid) >= DEAD_AFTER_S:
                    back.append(eid)
                self.dated.discard(eid)
        for eid in [e for e in since if e not in states]:  # deleted in Home Assistant
            since.pop(eid)
            self.dated.discard(eid)
        if new or back or self.checked_at == 0:
            self._save()
        self.checked_at = now
        self._causes = self._work_out_causes(now)
        if back:
            log.info("devices answering again: %s", ", ".join(back[:10]))
            self.hub.bus.publish({"type": "snapshot", "data": {"reason": "devices_back"}})
        return {"new": new, "back": back}

    async def date_from_history(self, now: float | None = None) -> int:
        """Date entities that died recently (as far as Home Assistant's clock goes) from the recorder: a Home
        Assistant restart sets last_changed to the restart even for a device that died weeks ago."""
        now = now or time.time()
        start = now - HISTORY_DAYS * 86400
        todo_all = [e for e, at in self.since.items() if e not in self.dated and at > start + 3600]
        changed = 0
        for i in range(0, min(len(todo_all), 600), 60):  # a few hundred after a restart; 60 ids per recorder read
            got = await self._date_batch(todo_all[i:i + 60], start, now)
            if got is None:
                break
            changed += got
        self._save()
        if changed:
            self._causes = self._work_out_causes(now)
        return changed

    async def _date_batch(self, todo: list[str], start: float, now: float) -> int | None:
        try:
            raw = await self.hub.ha.get_json(f"/api/history/period/{_iso(start)}", params={
                "filter_entity_id": ",".join(todo), "end_time": _iso(now), "minimal_response": "",
                "no_attributes": ""})
        except Exception as exc:  # noqa: BLE001 - dated from last_changed until the recorder answers
            log.info("recorder read for dead devices failed: %s", type(exc).__name__)
            return None
        rows_by: dict[str, list[dict[str, Any]]] = {}
        for lst in raw or []:
            if lst:
                eid = lst[0].get("entity_id")
                if eid:
                    rows_by[eid] = lst
        changed = 0
        for eid in todo:
            self.dated.add(eid)
            at = dead_since_from_history(rows_by.get(eid) or [], start)
            if at is not None and at < self.since.get(eid, now):
                self.since[eid] = at
                changed += 1
        return changed

    async def refresh_entries(self) -> None:
        """Home Assistant's config entries (which integrations are set up and loaded)."""
        rows: Any = None
        ws = self.hub.ha_ws if getattr(self.hub, "ha_ws", None) is not None else None
        if ws is not None and ws.enabled and ws.ready:
            try:
                rows = await ws.request({"type": "config_entries/get"}, timeout=20)
            except Exception as exc:  # noqa: BLE001
                log.info("config entries over the websocket failed: %s", type(exc).__name__)
        if rows is None:
            try:
                rows = await self.hub.ha.get_json("/api/config/config_entries/entry")
            except Exception as exc:  # noqa: BLE001 - causes fall back to "not answering"
                log.info("config entries over REST failed: %s", type(exc).__name__)
                return
        if isinstance(rows, list):
            self.entries = {r["entry_id"]: r for r in rows if isinstance(r, dict) and r.get("entry_id")}
            self.entries_ok = True
            self.entries_at = time.time()

    # -- causes ---------------------------------------------------------------------------------
    def _cause_key(self, eid: str) -> tuple[str, dict[str, Any]]:
        home = self.hub.home
        meta = home.entity_meta.get(eid) or {}
        platform = meta.get("platform") or (home.ha_devices.get(home.entity_device.get(eid, "")) or {}).get(
            "integration")
        attrs = (home.states.get(eid) or {}).get("attributes") or {}
        entry = self.entries.get(meta.get("config_entry_id") or "")
        domains = {e.get("domain") for e in self.entries.values()}
        if self.entries_ok and platform and platform not in domains:
            return f"missing:{platform}", {"platform": platform}
        if entry is None and self.entries_ok and platform:
            # Not linked to an entry (or linked to one that's gone): the integration's own entries decide.
            mine = [e for e in self.entries.values() if e.get("domain") == platform]
            down = [e for e in mine if e.get("state") != "loaded" and not e.get("disabled_by")]
            if mine and len(down) == len(mine):
                entry = down[0]
        if entry is not None and entry.get("state") != "loaded":
            return f"down:{entry['entry_id']}", {"platform": platform, "entry": entry}
        if attrs.get("restored"):
            # A leftover only when a working copy of it is still there (climate.upstairs beside climate.upstairs_2,
            # same name). With no working copy the device has to be added or paired again: deleting it would lose it.
            if self._working_copy(eid):
                return "leftover", {"platform": platform}
            if platform in PAIRED_PLATFORMS:  # checked by hand: the device is up, only the pairing is gone
                return f"unpaired:{platform}", {"platform": platform}
            return f"gone:{platform or 'ha'}", {"platform": platform}
        dev = meta.get("device_id") or home.entity_device.get(eid)
        return f"offline:{dev or eid}", {"platform": platform, "device_id": dev}

    def _working_copy(self, eid: str) -> bool:
        """True when another entity of the same kind, with the same name or the same id plus _2/_3, answers."""
        import re

        states = self.hub.home.states
        dom, obj = eid.split(".", 1)
        name = ((states.get(eid) or {}).get("attributes") or {}).get("friendly_name")
        base = re.sub(r"_\d+$", "", obj)
        for other, st in states.items():
            if other == eid or not other.startswith(dom + ".") or st.get("state") in DEAD:
                continue
            o = other.split(".", 1)[1]
            if re.sub(r"_\d+$", "", o) == base:
                return True
            if name and (st.get("attributes") or {}).get("friendly_name") == name:
                return True
        return False

    def _seen(self, eid: str) -> bool:
        """Whether a dead entity is worth a fix: something a person would have seen (a device in a room, or a
        thermostat, appliance, vacuum, lock...). A phone's own sensors, code slots and diagnostics aren't."""
        from .home import kind_for

        home = self.hub.home
        meta = home.entity_meta.get(eid) or {}
        if meta.get("platform") in IGNORED_PLATFORMS:
            return False
        if eid.split(".", 1)[0] in WATCHED_DOMAINS:
            return True
        st = home.states.get(eid)
        return bool(st and home.entity_area.get(eid) and kind_for(st) not in (None, "sensor", "select", "garage_lock"))

    def _work_out_causes(self, now: float) -> list[dict[str, Any]]:
        groups: dict[str, dict[str, Any]] = {}
        for eid in list(self.since):
            if not self.hidden(eid, now) or not self._seen(eid):
                continue
            key, facts = self._cause_key(eid)
            g = groups.setdefault(key, {"key": key, **facts, "entities": [], "since": now})
            g["entities"].append(eid)
            g["since"] = min(g["since"], self.since[eid])
        # Many devices of one integration offline at once is one problem, not one per device.
        by_platform: dict[str, list[str]] = {}
        for key, g in groups.items():
            if key.startswith("offline:") and g.get("platform"):
                by_platform.setdefault(g["platform"], []).append(key)
        for platform, keys in by_platform.items():
            if len(keys) < OFFLINE_GROUP_AT:
                continue
            merged: dict[str, Any] = {"key": f"offline_many:{platform}", "platform": platform, "entities": [],
                                      "since": now, "devices": len(keys)}
            for k in keys:
                g = groups.pop(k)
                merged["entities"] += g["entities"]
                merged["since"] = min(merged["since"], g["since"])
            groups[f"offline_many:{platform}"] = merged
        return [self._words(g, now) for g in sorted(groups.values(), key=lambda g: g["since"])]

    def _label(self, eid: str) -> str:
        from .devnames import clean

        home = self.hub.home
        st = home.states.get(eid) or {}
        name = (st.get("attributes") or {}).get("friendly_name") or ""
        dev = home.ha_devices.get(home.entity_device.get(eid, "")) or {}
        label = clean(name or dev.get("name") or eid.split(".", 1)[1].replace("_", " "),
                      manufacturer=dev.get("manufacturer"), model=dev.get("model"), cut=False)
        return label or f"An unnamed {DOMAIN_WORDS.get(eid.split('.', 1)[0], 'device')}"

    def _words(self, g: dict[str, Any], now: float) -> dict[str, Any]:
        ents = g["entities"]
        main = [e for e in ents if e.split(".", 1)[0] in MAIN_DOMAINS] or ents
        # One name per device: a light and its "do not disturb" switch are one thing to fix.
        home = self.hub.home
        per_device: dict[str, str] = {}
        for e in sorted(main, key=lambda x: (x.split(".", 1)[0] not in WATCHED_DOMAINS + ("light", "fan"), x)):
            dev = (home.entity_meta.get(e) or {}).get("device_id") or home.entity_device.get(e) or e
            if dev not in per_device and (lab := self._label(e)):
                per_device[dev] = lab
        labels = list(dict.fromkeys(per_device.values()))
        shown = ", ".join(labels[:4]) + (f" and {len(labels) - 4} more" if len(labels) > 4 else "")
        what = shown or f"{len(ents)} entities"
        how_long = ago(now - g["since"])
        integ = integration_name(g.get("platform"))
        kind, key = g["key"].split(":", 1)[0], g["key"]
        if kind == "missing":
            title = f"Add {integ} back to Home Assistant"
            why = (f"{what} stopped reporting {how_long} ago because {integ} isn't set up in Home Assistant any more. "
                   "The devices themselves may be fine.")
            fix = f"In Home Assistant open Settings, Devices & services, Add integration, choose {integ} and sign in."
            short = "Add again"
        elif kind == "down":
            entry = g.get("entry") or {}
            reason = str(entry.get("reason") or "").strip()
            sign_in = entry.get("state") == "setup_error" and any(w in reason.lower() for w in SIGN_IN_WORDS) \
                or any(w in reason.lower() for w in SIGN_IN_WORDS)
            title = f"Sign in to {integ} again" if sign_in else f"{integ} can't connect"
            why = f"{what} stopped reporting {how_long} ago." + (f" Home Assistant says: {reason[:140]}." if reason
                                                                  else "")
            fix = (f"In Home Assistant open Settings, Devices & services, {integ}, and "
                   + ("sign in again." if sign_in else "reload it or fix what it reports."))
            short = "Sign in" if sign_in else "Reconnect"
        elif kind == "unpaired":
            title = f"Pair {what} with Home Assistant again"
            why = (f"{what} stopped reporting {how_long} ago: Home Assistant still lists "
                   f"{'it' if len(labels) <= 1 else 'them'}, but {integ} no longer connects to "
                   f"{'it' if len(labels) <= 1 else 'them'}. The device itself may be fine.")
            if g.get("platform") == "homekit_controller":
                fix = ("In Home Assistant open Settings, Devices & services, Add integration, HomeKit Device, pick "
                       "each one and enter the HomeKit code from its screen. Delete the old entry after it's back.")
            else:
                fix = f"In Home Assistant open Settings, Devices & services, {integ}, and add it again."
            short = "Pair again"
        elif kind == "gone":
            n = len(labels) or len(ents)
            title = (f"{integ} no longer has {what}" if n <= 2 else f"{n} {integ} devices are gone from {integ}")
            why = (f"{what} stopped reporting {how_long} ago. {integ} is working but doesn't provide "
                   f"{'it' if n == 1 else 'them'} any more; usually a device was renamed, replaced or removed.")
            fix = (f"If {'it is' if n == 1 else 'they are'} still in use, check {integ} and reload it in Home "
                   "Assistant. If not, delete the old entries under Settings, Entities, filtered on unavailable.")
            short = "Check"
        elif kind == "leftover":
            n = len(ents)
            title = f"Delete {n} leftover entr{'y' if n == 1 else 'ies'} in Home Assistant"
            why = (f"{what}: old copies Home Assistant kept after a device was removed or added again. The working "
                   "copies are still shown.")
            fix = "In Home Assistant open Settings, Entities, filter on unavailable, and delete these."
            short = "Delete"
        elif kind == "offline_many":
            n = g.get("devices") or len(labels)
            title = f"{n} {integ} devices aren't answering"
            why = f"{what} stopped answering, the first {how_long} ago."
            fix = (f"Check {integ} itself first (its hub, bridge or app), then each device's power and Wi-Fi. "
                   "Each comes back by itself once it answers. If one was removed, delete it in Home Assistant.")
            short = "Check them"
        else:
            dev = (self.hub.home.ha_devices.get(g.get("device_id") or "") or {})
            name = labels[0] if labels else (dev.get("name") or what)
            title = f"{name} isn't answering"
            why = f"{what} stopped answering {how_long} ago."
            fix = "Check that it has power and is on the Wi-Fi. It comes back by itself once it answers."
            short = "Check power"
        watched = any(w in (" ".join(labels) + " ").lower() or e.startswith("climate.")
                      for e in main for w in WATCHED_WORDS)
        return {"key": key, "kind": kind, "title": title, "why": why, "fix": fix, "short": short,
                "integration": integ if g.get("platform") else None, "entities": sorted(ents),
                "names": labels, "since": _iso(g["since"]), "watched": watched}

    def causes(self) -> list[dict[str, Any]]:
        return list(self._causes)

    def upkeep_jobs(self, now: float | None = None) -> list[dict[str, Any]]:
        """House upkeep jobs (hub/selffix.py's source shape): quick, from the last sweep."""
        return [{"key": f"devices:{c['key']}", "title": c["title"], "why": f"{c['why']} {c['fix']}",
                 "level": "warn", "short": c["short"], "ref": "thomascreek://systems",
                 "link": "/admin/home"} for c in self._causes]

    def upkeep_items(self) -> list[dict[str, Any]]:
        """The same causes as screen-editor items (/mnt/project-files/api/screen-editor-contract.md)."""
        return [{"id": f"devices:{c['key']}", "source": "upkeep", "subject": f"devices:{c['key']}",
                 "use_key": "upkeep:devices", "urgency": "soon" if c["watched"] else "fyi", "why": c["why"],
                 "until": None, "score": 0.6 if c["watched"] else 0.4, "where": ["upkeep"], "held": None,
                 "merged": [], "payload": c} for c in self._causes]

    # -- screen editor step -----------------------------------------------------------------------
    def editor_step(self, items: list[dict[str, Any]], ctx: Any) -> list[dict[str, Any]]:
        names = self.hub.devnames.renamed()
        for it in items:
            subj = str(it.get("subject") or "")
            if subj.startswith("device:"):
                eid = subj.split(":", 1)[1]
                if self.hidden(eid) and it.get("urgency") != "safety":
                    at = self.since.get(eid)
                    it["held"] = {"by": "devices",
                                  "reason": f"Not responding for {ago(time.time() - at)}" if at else "Not responding"}
            if names:
                p = it.get("payload")
                if isinstance(p, dict):
                    for field in ("title", "detail", "subtitle", "body"):
                        v = p.get(field)
                        if isinstance(v, str) and v:
                            for old, new in names.items():
                                if old in v:
                                    v = v.replace(old, new)
                            p[field] = v
        return items

    # -- loop -----------------------------------------------------------------------------------
    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())
        editor = getattr(self.hub, "editor", None)
        if editor is not None and hasattr(editor, "add_step"):
            try:
                editor.add_step("devices", self.editor_step)
            except Exception as exc:  # noqa: BLE001 - screens build without the step
                log.info("editor step not added: %s", exc)
        try:
            from . import selffix  # type: ignore[attr-defined]

            selffix.add_upkeep_source("Smart home devices", lambda h, now: h.devsweep.upkeep_jobs(now))
        except Exception:  # noqa: BLE001 - House upkeep isn't on this hub yet
            pass

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(90)  # Home Assistant's states and registry arrive first
        while True:
            try:
                now = time.time()
                if self.hub.home.states:
                    if now - self.entries_at >= ENTRIES_S:
                        await self.refresh_entries()
                    self.sweep(now)
                    await self.date_from_history(now)
                    await self.hub.devnames.refresh()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("dead device sweep: %s", exc)
            await asyncio.sleep(CHECK_S)
