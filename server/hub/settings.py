"""Per-person settings and favorites that follow a person to every device they use.

One row per (person, key) in ``person_settings``, so two devices changing
different things never overwrite each other. Favorites are kept per kind
(``fav.room``, ``fav.device`` ...) as an ordered list, and the hub applies a
star or un-star to the list as it stands, so a star on the iPhone and an
un-star on the iPad both survive. Only a reorder replaces a whole list.

Each change bumps the person's version and sends a ``settings`` event to that
person's other devices, which re-read ``GET /v1/me/settings``.
"""

from __future__ import annotations

import json
import re
import time
from typing import TYPE_CHECKING, Any

from .policy import Subject

if TYPE_CHECKING:
    from .state import Hub

FAVORITE_KINDS = ("room", "device", "camera", "mode", "media", "recipe", "youtube", "channel", "title", "app")
MAX_FAVORITES = 60
# Filling Favorites for someone who hasn't starred anything: what they tapped most in the last four weeks.
AUTO_DAYS = 28
AUTO_MIN_USES = 3
AUTO_ACTIONS = {"light.set": "device", "switch.set": "device", "fan.set": "device", "lock.set": "device",
                "garage.set": "device", "climate.set": "device", "cover.set": "device", "mode.run": "mode"}
AUTO_MAX = {"device": 6, "mode": 3}
AUTO_TTL_S = 600.0
HOME_SECTIONS = ("whos_home", "rightnow", "weather", "status", "apps", "favorites", "modes", "kids", "playing",
                 "printer", "cameras", "holiday", "trip", "today", "systems")

_ID = re.compile(r"^[A-Za-z0-9_.:\-/]{1,200}$")
_APP_KEY = re.compile(r"^app\.[a-z0-9_.]{1,60}$")


def _bool(v: Any) -> bool:
    if not isinstance(v, bool):
        raise ValueError("must be true or false")
    return v


def _choice(*opts: str):
    def check(v: Any) -> str:
        if v not in opts:
            raise ValueError(f"must be one of {', '.join(opts)}")
        return v
    return check


def _entity(v: Any) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str) or not _ID.match(v):
        raise ValueError("must be an id")
    return v


def _sections(v: Any) -> list[str]:
    if not isinstance(v, list) or len(v) > len(HOME_SECTIONS):
        raise ValueError("must be a list of Home sections")
    out = []
    for s in v:
        if s not in HOME_SECTIONS:
            raise ValueError(f"unknown Home section {s!r}")
        if s not in out:
            out.append(s)
    return out


# Settings that follow the person. Anything device-only (VPN mode, hub address,
# downloaded files) never comes here.
SETTINGS: dict[str, tuple[Any, Any]] = {
    # key: (default, validator)
    "home.order": ([], _sections),
    "home.hidden": ([], _sections),
    "home.ai": (True, _bool),          # let the house brain arrange Home (brain/layout.py)
    "appearance": ("system", _choice("system", "light", "dark")),
    "simple_mode": (False, _bool),
    "text_size": ("standard", _choice("standard", "large", "larger")),
    "defaults.play_on": (None, _entity),
    "defaults.speaker": (None, _entity),
    "defaults.oven": (None, _entity),
    "cameras.layout": ("grid", _choice("grid", "list")),
    "cameras.home": ("all", _choice("all", "starred")),
    "downloads.quality": ("original", _choice("original", "high", "medium", "small")),
    "downloads.cellular": (False, _bool),
    "downloads.remove_watched": (True, _bool),
    "live_activity.auto": (True, _bool),
    # Follow my teams (hub/sportfollow.py): "NFL|23", or "Formula 1|*" for a whole series. Starts empty.
    "sport.teams": ([], lambda v: _sport_ids(v)),
    "sport.hide_scores": (False, _bool),   # no score, clock or result leaves the hub for this person
    "sport.game_push": (True, _bool),      # one push as a followed game starts
}


def _sport_ids(v: Any) -> list[str]:
    from .sportfollow import check_ids  # sportfollow pulls in the sport feed; keep this module light

    return check_ids(v)


def _lang(v: Any) -> str:
    if not isinstance(v, str) or not re.fullmatch(r"[a-z]{2,3}", v):
        raise ValueError("must be a language code like en")
    return v


def _count(low: int, high: int):
    def check(v: Any) -> int:
        if isinstance(v, bool) or not isinstance(v, int) or not low <= v <= high:
            raise ValueError(f"must be a whole number from {low} to {high}")
        return v
    return check


# The player's choices, the same on the phone, the TVs and the iPhone (they ride in `settings` with the other
# `app.` keys; null clears one back to the app's own default). Other `app.player.` keys stay free-form.
PLAYER: dict[str, Any] = {
    "app.player.autoplay": _bool,            # play the next episode by itself
    "app.player.auto_skip": _bool,           # skip intros and recaps the hub knows about
    "app.player.subtitles": _bool,
    "app.player.subtitle_lang": _lang,
    "app.player.subtitle_size": _choice("small", "medium", "large"),
    "app.player.audio_lang": _lang,
    "app.player.data_saver": _bool,          # away from home: the lightest copy
    "app.player.stats": _bool,               # the Stats panel (grown-ups; the apps hide it for children)
    "app.player.still_watching": _count(0, 10),  # ask after this many episodes in a row; 0 never asks
}


class SettingsError(ValueError):
    def __init__(self, error: str, message: str, status: int = 400):
        super().__init__(message)
        self.error, self.message, self.status = error, message, status


class PersonSettings:
    def __init__(self, hub: "Hub"):
        self.hub = hub

    # -- storage -------------------------------------------------------------
    def _rows(self, pid: str) -> dict[str, Any]:
        rows = self.hub.db.all("SELECT key, value FROM person_settings WHERE person_id=?", [pid])
        return {r["key"]: json.loads(r["value"]) for r in rows}

    def _put(self, pid: str, key: str, value: Any, device_id: str | None) -> None:
        if value is None and not key.startswith("defaults."):
            self.hub.db.execute("DELETE FROM person_settings WHERE person_id=? AND key=?", [pid, key])
            return
        self.hub.db.execute(
            "INSERT INTO person_settings (person_id, key, value, updated_at, device_id) VALUES (?,?,?,?,?) "
            "ON CONFLICT(person_id, key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, "
            "device_id=excluded.device_id",
            [pid, key, json.dumps(value), time.time(), device_id])

    def version(self, pid: str | None) -> int:
        if not pid:
            return 0
        return int(self.hub.db.kv_get(f"settings_version:{pid}") or 0)

    def _bump(self, pid: str, device_id: str | None) -> int:
        v = self.version(pid) + 1
        self.hub.db.kv_set(f"settings_version:{pid}", v)
        self.hub.bus.publish({"type": "settings", "data": {"version": v, "device_id": device_id}}, person_id=pid)
        return v

    def forget(self, pid: str) -> None:
        self.hub.db.execute("DELETE FROM person_settings WHERE person_id=?", [pid])
        self.hub.db.kv_delete(f"settings_version:{pid}")

    # -- reading ------------------------------------------------------------
    def get(self, s: Subject) -> dict[str, Any]:
        pid = s.person_id
        rows = self._rows(pid) if pid else {}
        settings = {k: rows.get(k, default) for k, (default, _) in SETTINGS.items()}
        settings.update({k: v for k, v in rows.items() if _APP_KEY.match(k) or k.startswith("tv.")})
        favorites = {kind: self._visible(s, kind, rows.get(f"fav.{kind}", self._default_favorites(s, kind)))
                     for kind in FAVORITE_KINDS}
        out = {"version": self.version(pid), "settings": settings, "favorites": favorites}
        # Nothing starred on Home yet: the hub fills Favorites from what they use most. Their own stars win:
        # the first star (or a starred room) and this list is no longer sent.
        if pid and not any(favorites[k] for k in ("room", "device", "camera", "mode")):
            auto = self.auto_favorites(s)
            if auto:
                out["favorites_auto"] = auto
        return out

    def auto_favorites(self, s: Subject, now: float | None = None) -> dict[str, list[dict[str, Any]]]:
        """{kind: [{id, uses}]}: the devices and modes this person ran most in the last AUTO_DAYS days, most used
        first, only what they may still use. Cached per person for AUTO_TTL_S."""
        now = time.time() if now is None else now
        pid = s.person_id
        if not pid:
            return {}
        cache = self.__dict__.setdefault("_auto_cache", {})
        hit = cache.get(pid)
        if hit and now - hit[0] < AUTO_TTL_S:
            return hit[1]
        rows = self.hub.db.all(
            "SELECT action, target, COUNT(*) AS n FROM activity WHERE ts > ? AND person_id = ? AND outcome = 'ok' "
            "AND target IS NOT NULL AND action IN (" + ",".join("?" * len(AUTO_ACTIONS)) + ") "
            "GROUP BY action, target ORDER BY n DESC LIMIT 60",
            [now - AUTO_DAYS * 86400, pid, *AUTO_ACTIONS])
        uses: dict[tuple[str, str], int] = {}
        for r in rows:
            k = (AUTO_ACTIONS[r["action"]], r["target"])
            uses[k] = uses.get(k, 0) + int(r["n"])  # one light turned on and off: one favourite
        # The use log (hub/uselog.py) goes first: it fades old taps and drops what the person quieted. The activity
        # count above still fills in what the log hasn't seen yet (taps from before it existed).
        learned: list[tuple[str, str]] = []
        use = getattr(self.hub, "uselog", None)
        if use is not None:
            owner = f"person:{pid}"[:80]
            for kind, log_kind in (("device", "device"), ("mode", "scene")):
                for ident in use.top(owner, log_kind, AUTO_MAX[kind], now):
                    learned.append((kind, ident))
                    uses[(kind, ident)] = max(uses.get((kind, ident), 0), AUTO_MIN_USES)
        first = {k: n for n, k in enumerate(learned)}
        out: dict[str, list[dict[str, Any]]] = {}
        for (kind, target), n in sorted(uses.items(), key=lambda kv: (first.get(kv[0], len(first)), -kv[1])):
            if n < AUTO_MIN_USES or len(out.get(kind, [])) >= AUTO_MAX[kind]:
                continue
            if self._allowed(s, kind, target):
                out.setdefault(kind, []).append({"id": target, "uses": n})
        if use is not None:
            for aid in use.top(f"person:{pid}"[:80], "app", 4, now):
                if self._allowed(s, "app", aid):
                    out.setdefault("app", []).append({"id": aid, "uses": AUTO_MIN_USES})
        cache[pid] = (now, out)
        return out

    def favorite_ids(self, s: Subject, kind: str) -> list[str]:
        """Starred ids of one kind, in the person's order (rooms on Home, cameras first...)."""
        if not s.person_id:
            return []
        rows = self._rows(s.person_id)
        return [f["id"] for f in self._visible(s, kind, rows.get(f"fav.{kind}", self._default_favorites(s, kind)))]

    def _default_favorites(self, s: Subject, kind: str) -> list[dict[str, Any]]:
        # Before anyone stars a room, everyone starts from the house-wide list in the config.
        if kind != "room":
            return []
        return [{"id": a} for a in self.hub.config.favorites if a in self.hub.home.areas]

    def _visible(self, s: Subject, kind: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # A favorite someone can no longer reach simply drops out; it comes back if access does.
        return [f for f in items if self._allowed(s, kind, f["id"], strict=False)]

    def _allowed(self, s: Subject, kind: str, item_id: str, strict: bool = True) -> bool:
        h, pol = self.hub, self.hub.policy
        if s.role in ("pending",) or not s.person_id:
            return False
        if kind == "room":
            if item_id not in h.home.areas:
                return not strict and not h.home.areas  # keep stars while the house list is still loading
            vis = h.home.visible_areas(s)
            return vis is None or item_id in vis
        if kind == "device":
            if item_id not in h.home.states:
                return not strict and not h.home.states
            return h.home.device(item_id, s) is not None
        if kind == "camera":
            return pol.has(s, "cameras")
        if kind == "mode":
            return any(m.id == item_id and s.role in m.roles for m in h.config.modes)
        if kind in ("media", "channel", "title"):
            # "channel": favourite live channels (the channel key). "title": My list on the TVs and phones,
            # `movie:<id>`, `series:<id>` or `plex:<id>`. Both follow the person to every screen.
            return pol.has(s, "media.all") or pol.has(s, "media.own_tv") or pol.has(s, "media.request")
        if kind == "recipe":
            return pol.has(s, "family.view")
        if kind == "youtube":
            return s.role in ("admin", "adult", "child")
        if kind == "app":
            from . import apps

            return apps.allowed(h, s, item_id)
        return False

    # -- writing ------------------------------------------------------------
    def patch(self, s: Subject, changes: dict[str, Any], device_id: str | None) -> dict[str, Any]:
        pid = self._pid(s)
        clean: dict[str, Any] = {}
        for key, value in changes.items():
            if key in SETTINGS:
                default, check = SETTINGS[key]
                try:
                    clean[key] = default if value is None else check(value)
                except ValueError as exc:
                    raise SettingsError("bad_setting", f"{key}: {exc}") from None
            elif key.startswith("tv."):
                from .tvs import TvsError, personal  # tvs pulls in the TV app; keep this module light
                try:
                    clean[key] = personal(key[3:], value)
                except TvsError as exc:
                    raise SettingsError("bad_setting", f"{key}: {exc.message}") from None
            elif key in PLAYER:
                try:
                    clean[key] = None if value is None else PLAYER[key](value)
                except ValueError as exc:
                    raise SettingsError("bad_setting", f"{key}: {exc}") from None
            elif _APP_KEY.match(key):
                if value is not None and len(json.dumps(value)) > 2000:
                    raise SettingsError("bad_setting", f"{key}: too large")
                clean[key] = value
            else:
                raise SettingsError("unknown_setting", f"Unknown setting {key}")
        for key, value in clean.items():
            if key in SETTINGS and value == SETTINGS[key][0]:
                self.hub.db.execute("DELETE FROM person_settings WHERE person_id=? AND key=?", [pid, key])
            else:
                self._put(pid, key, value, device_id)
        if clean:
            self._bump(pid, device_id)
        if any(key.startswith("tv.") for key in clean):
            # The TVs carry every person's TV settings in their config; tell them to pull it.
            try:
                self.hub.tv_app.bump_config()
            except Exception:  # noqa: BLE001 - a person's change must not fail on the TV app
                pass
        return self.get(s)

    def star(self, s: Subject, kind: str, item_id: str, on: bool, label: dict[str, Any] | None,
             device_id: str | None) -> dict[str, Any]:
        pid = self._pid(s)
        if kind not in FAVORITE_KINDS:
            raise SettingsError("unknown_kind", f"Can't star a {kind}", 404)
        if not _ID.match(item_id):
            raise SettingsError("bad_id", "That id isn't valid")
        if on and not self._allowed(s, kind, item_id):
            raise SettingsError("not_allowed", "That isn't something this person can use", 403)
        with self.hub.db._lock:  # read-modify-write as one step
            rows = self._rows(pid)
            items = list(rows.get(f"fav.{kind}", self._default_favorites(s, kind)))
            have = next((f for f in items if f["id"] == item_id), None)
            if on and have is None:
                if len(items) >= MAX_FAVORITES:
                    raise SettingsError("too_many", f"Up to {MAX_FAVORITES} favorites of each kind")
                items.append({"id": item_id, **_label(label)})
            elif on and have is not None and label:
                have.update(_label(label))
            elif not on and have is not None:
                items = [f for f in items if f["id"] != item_id]
            else:
                return self.get(s)
            self._put(pid, f"fav.{kind}", items, device_id)
        self._bump(pid, device_id)
        return self.get(s)

    def reorder(self, s: Subject, kind: str, ids: list[str], device_id: str | None) -> dict[str, Any]:
        pid = self._pid(s)
        if kind not in FAVORITE_KINDS:
            raise SettingsError("unknown_kind", f"Can't star a {kind}", 404)
        with self.hub.db._lock:
            items = list(self._rows(pid).get(f"fav.{kind}", self._default_favorites(s, kind)))
            by_id = {f["id"]: f for f in items}
            # Keep anything starred elsewhere since this list was shown, at the end.
            ordered = [by_id[i] for i in dict.fromkeys(ids) if i in by_id]
            ordered += [f for f in items if f["id"] not in set(ids)]
            self._put(pid, f"fav.{kind}", ordered, device_id)
        self._bump(pid, device_id)
        return self.get(s)

    def migrate(self, s: Subject, local: dict[str, Any], device_id: str | None) -> dict[str, Any]:
        """A device's own choices from before settings synced. The first device to send a key wins."""
        pid = self._pid(s)
        rows = self._rows(pid)
        fresh = {k: v for k, v in local.items() if k in SETTINGS and k not in rows}
        if not fresh:
            return self.get(s)
        try:
            return self.patch(s, fresh, device_id)
        except SettingsError:
            return self.get(s)

    @staticmethod
    def _pid(s: Subject) -> str:
        if not s.person_id or s.role == "pending":
            raise SettingsError("not_assigned", "This device isn't assigned to anyone yet", 403)
        return s.person_id


def _label(label: dict[str, Any] | None) -> dict[str, Any]:
    """Optional words the app shows without another fetch (a show's title, a recipe's picture)."""
    out: dict[str, Any] = {}
    for k in ("title", "subtitle", "image"):
        v = (label or {}).get(k)
        if isinstance(v, str) and v.strip():
            out[k] = v.strip()[:300]
    return out
