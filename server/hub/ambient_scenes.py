"""Ambiance scenes from YouTube for the TVs: a fireplace, a holiday cabin with jazz, rain on a window.

The hub keeps the catalog, so every TV and the iPhone see the same list:

* **Categories** ship with the hub (``CATEGORIES``). Each one has a fixed YouTube search, and the hub fills it
  with the top long videos every few days (``suggest_every_h``). Nobody types these searches on a TV, so a
  child sees only what these words find, minus anything a parent removed.
* **Added** scenes: a parent pastes a link or picks a search result on the iPhone and puts it in a category.
  Those come first in their category. Removing a suggestion hides it for good.
* **Saved clips**: a TV can't embed YouTube (tvOS has no web view), and an idle screen must loop quietly
  without ads or a second app. So the hub saves the first ``clip_min`` minutes of a scene to the NAS with the
  same yt-dlp the kids' YouTube uses, and the TVs loop that file. Added scenes, the season's top picks and
  the idle choice are saved on their own; any other scene is saved the first time someone plays it, and
  meanwhile the TV opens it in the YouTube app. ``save: false`` turns saving off and every scene opens in
  the YouTube app instead.
* **Idle**: a TV that nobody touched for ``after_min`` minutes shows the idle scene (the season's pick, or
  one a parent chose), sound off. House-wide, with an optional per-TV override.

Every outside call (YouTube search, the clip itself) is the hub's; TVs only get ``/v1/...`` paths.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import signal
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from .holidays import FESTIVE
from .yt_find import FILTERS, _best, picture_path

log = logging.getLogger("hub.ambient")

KV = "tv.ambient.scenes"
KV_CLIPS = "tv.ambient.clips"
KV_FAVS = "tv.ambient.favorites"   # {owner: [scene, ...]}; owner is "person:<id>" or "tv:<install id>"
MAX_FAVS = 60
MAX_SEEN = 300                     # search results remembered, so a TV can play or favorite one
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
MIN_SCENE_S = 15 * 60          # a suggestion shorter than this isn't an ambiance scene
PER_CATEGORY = 8
AUTO_SAVE = 2                  # the season's category saves its first two on its own
IDLE_CHOICES = ("season", "shuffle")
# Words that keep a search result out, for everyone. The searches are fixed, so this is a second net.
_NOT_FOR_US = re.compile(r"\b(sexy|bikini|lingerie|nsfw|18\+|horror|gore|jumpscare|scary|creepy|asmr girl|hot girl)\b", re.I)
# A sound to sleep to, with nothing to see. On a TV it is only a black screen, so the hub never offers one itself.
_NO_PICTURE = re.compile(r"\b(?:black|dark|blank)[\s-]*screen\b|\bscreen[\s-]*off\b|\bfad(?:es?|ing) to black\b|"
                         r"\baudio only\b|\bno picture\b", re.I)
STALLED_S = 5 * 60             # a download that brings nothing new for this long is given up
SAVE_MAX_S = 3600              # and one that only trickles, after this: scenes are saved one at a time
DARK_LOOKS = 5                 # moments of a saved clip that are looked at
DARK_MEAN = 6                  # out of 255: below this a frame is black, not a scene at night

CATEGORIES: tuple[dict[str, Any], ...] = (
    {"id": "holiday-cabin", "title": "Holiday cabin & jazz", "query": "christmas cabin ambience jazz fireplace snow",
     "seasons": ("winter",), "holidays": ("christmas",)},
    {"id": "fireplace", "title": "Fireplace", "query": "crackling fireplace 4k ambience no music",
     "seasons": ("winter", "autumn"), "holidays": ()},
    {"id": "snow", "title": "Snowy windows", "query": "snowfall window cozy ambience 4k",
     "seasons": ("winter",), "holidays": ()},
    {"id": "cafe", "title": "Coffee shop jazz", "query": "cozy coffee shop ambience jazz music",
     "seasons": ("winter", "spring", "summer", "autumn"), "holidays": ()},
    {"id": "autumn", "title": "Autumn cabin", "query": "autumn cabin rain fireplace ambience",
     "seasons": ("autumn",), "holidays": ()},
    {"id": "halloween", "title": "Halloween", "query": "cozy halloween ambience pumpkins autumn night",
     "seasons": ("autumn",), "holidays": ("halloween",)},
    {"id": "rain", "title": "Rain on the window", "query": "rain on window ambience 4k sleep",
     "seasons": ("spring", "autumn"), "holidays": ()},
    {"id": "forest", "title": "Forest & streams", "query": "forest stream nature ambience 4k birds",
     "seasons": ("spring", "summer"), "holidays": ()},
    {"id": "ocean", "title": "Beach & ocean", "query": "tropical beach ocean waves ambience 4k",
     "seasons": ("summer",), "holidays": ()},
    {"id": "aquarium", "title": "Aquarium", "query": "coral reef aquarium 4k relaxing",
     "seasons": ("winter", "spring", "summer", "autumn"), "holidays": ()},
)
_CATS = {c["id"]: c for c in CATEGORIES}


class SceneError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def video_id(text: object) -> str | None:
    """An 11-character id from an id or any YouTube link."""
    if not isinstance(text, str):
        return None
    text = text.strip()
    if VIDEO_ID.fullmatch(text):
        return text
    try:
        from .youtube import parse_link

        link = parse_link(text)
    except Exception:  # noqa: BLE001
        return None
    return link["id"] if link.get("kind") == "video" and VIDEO_ID.fullmatch(link.get("id") or "") else None


def season_category(moment: datetime, festive: bool = True) -> str:
    from .ambient import holiday_of, season_of

    holiday, season = holiday_of(moment, festive), season_of(moment)
    if holiday:
        for c in CATEGORIES:
            if holiday in c["holidays"]:
                return c["id"]
    for c in CATEGORIES:
        if season in c["seasons"] and not c["holidays"] and c["id"] != "cafe":
            return c["id"]
    return "aquarium"


def _reason(moment: datetime, festive: bool = True) -> str:
    from .ambient import holiday_of, season_of

    holiday = holiday_of(moment, festive)
    if holiday == "christmas":
        return "For the holidays"
    if holiday == "halloween":
        return "For Halloween"
    return {"winter": "For a winter evening", "spring": "For spring", "summer": "For summer",
            "autumn": "For autumn"}[season_of(moment)]


class Scenes:
    def __init__(self, hub: Any):
        self.hub = hub
        self.current: dict[str, Any] | None = None     # the clip being saved
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._refreshing = False

    # -- settings -------------------------------------------------------------
    @property
    def cfg(self) -> Any:
        return self.hub.config.ambient

    @property
    def root(self) -> Path:
        return Path(self.hub.youtube.root) / "ambient"

    def saving_on(self) -> bool:
        return bool(self.cfg.save) and bool(getattr(self.hub.youtube, "enabled", False))

    def _saved(self) -> dict[str, Any]:
        raw = self.hub.db.kv_get(KV) or {}
        return raw if isinstance(raw, dict) else {}

    def _store(self, saved: dict[str, Any]) -> None:
        self.hub.db.kv_set(KV, saved)

    def _clips(self) -> dict[str, Any]:
        raw = self.hub.db.kv_get(KV_CLIPS) or {}
        return raw if isinstance(raw, dict) else {}

    def _store_clips(self, clips: dict[str, Any]) -> None:
        self.hub.db.kv_set(KV_CLIPS, clips)

    def _favs(self) -> dict[str, list[dict[str, Any]]]:
        raw = self.hub.db.kv_get(KV_FAVS) or {}
        return {k: [v for v in rows if isinstance(v, dict)] for k, rows in raw.items() if isinstance(rows, list)} \
            if isinstance(raw, dict) else {}

    # -- favorites --------------------------------------------------------------
    def favorites(self, owner: str | None) -> list[dict[str, Any]]:
        """One person's (or one TV's) favorite scenes, newest first, as scenes the apps draw."""
        if not owner:
            return []
        hidden = set(self._saved().get("hidden") or [])
        clips = self._clips()
        return [{**self._out({**v, "category": "favorites"}, clips), "favorite": True}
                for v in self._favs().get(owner, []) if v.get("id") not in hidden and not self._out_of_season(v)]

    def favorite_ids(self, owner: str | None) -> set[str]:
        return {str(v.get("id")) for v in self._favs().get(owner or "", [])} if owner else set()

    def house_favorites(self) -> list[dict[str, Any]]:
        """Everyone's favorites, newest first, one row per scene: what the AI plans from."""
        rows = sorted((v for vs in self._favs().values() for v in vs), key=lambda v: -float(v.get("at") or 0))
        seen: set[str] = set()
        out = []
        for v in rows:
            if v.get("id") not in seen and not self._out_of_season(v):
                seen.add(str(v.get("id")))
                out.append(v)
        return out

    async def set_favorite(self, owner: str, vid: str, on: bool, child: bool = False) -> dict[str, Any]:
        """Star or unstar a scene. A star saves its clip, so a favorite always loops here."""
        if not VIDEO_ID.fullmatch(vid or ""):
            raise SceneError(404, "gone", "That isn't a scene.")
        favs = self._favs()
        rows = [v for v in favs.get(owner, []) if v.get("id") != vid]
        if on:
            found = self.find(vid)
            if found is None:
                if child:
                    raise SceneError(404, "gone", "That scene isn't in the list.")
                found = {"id": vid, **(await self._lookup(vid))}
            if _NOT_FOR_US.search(str(found.get("title") or "")):
                raise SceneError(403, "not_allowed", "That one can't be a family scene.")
            info = {k: found[k] for k in ("id", "title", "channel", "duration_s", "picture") if found.get(k)}
            rows.insert(0, {**info, "at": time.time()})
            self.want(vid)
        favs[owner] = rows[:MAX_FAVS]
        self.hub.db.kv_set(KV_FAVS, favs)
        self.hub.bus.publish({"type": "ambient", "data": {"favorites": owner}})
        item = self.item(vid) or {"id": vid}
        return {**item, "favorite": on}
    # -- the catalog ----------------------------------------------------------
    def page(self, device: str | None, child: bool, can_edit: bool, now: datetime,
             owner: str | None = None) -> dict[str, Any]:
        """The Ambiance section: this person's favorites, the hub's shelves for the moment (AI, or the plain
        table without it), then every fixed category with the season's first, and the idle settings for this TV.

        Every shelf has `kind` ("favorites", "ai" or "category"); an AI shelf has a one-line `why`.
        """
        self.maybe_refresh()
        saved, clips = self._saved(), self._clips()
        stars = self.favorite_ids(owner)
        categories: list[dict[str, Any]] = []
        favs = self.favorites(owner)
        if favs:
            categories.append({"id": "favorites", "title": "Your favorites", "kind": "favorites", "items": favs})
        for shelf in self.ai_shelves(child):
            hidden = set(saved.get("hidden") or [])
            items = [self._out(v, clips) for v in shelf["items"] if v.get("id") not in hidden]
            if items:
                categories.append({"id": shelf["id"], "title": shelf["title"], "kind": "ai",
                                   "why": shelf.get("why") or "", "items": items})
        featured_cat = season_category(now, not self._put_away())
        order = [featured_cat] + [c["id"] for c in CATEGORIES if c["id"] != featured_cat]
        for cid in order:
            items = [self._out(v, clips) for v in self._scenes(cid, saved, child)]
            if items:
                categories.append({"id": cid, "title": _CATS[cid]["title"], "kind": "category", "items": items})
        for shelf in categories:
            for item in shelf["items"]:
                if item["id"] in stars:
                    item["favorite"] = True
        featured = self._featured([c for c in categories if c["kind"] != "favorites"])
        out: dict[str, Any] = {
            "featured": featured,
            "reason": _reason(now, not self._put_away()),
            "categories": categories,
            "idle": self.idle(device),
            "can_edit": can_edit,
            "saving_on": self.saving_on(),
            "can_search": bool(getattr(self.hub.youtube, "enabled", False)),
            "planned_by": (saved.get("ai") or {}).get("by") or "plain",
        }
        if can_edit and self.current:
            out["saving"] = dict(self.current)
        return out

    def _featured(self, categories: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not categories:
            return None
        items = categories[0]["items"]
        return next((i for i in items if i["state"] == "ready"), items[0] if items else None)

    def _put_away(self) -> bool:
        return bool(self.hub.holidays.away())

    def offered(self) -> list[dict[str, Any]]:
        """The categories on offer now: every one but the Christmas one while that is put away."""
        return [c for c in CATEGORIES if not (self._put_away() and "christmas" in c["holidays"])]

    def _out_of_season(self, v: dict[str, Any]) -> bool:
        """A Christmas scene while Christmas is put away (hub/holidays.py): kept, and not offered."""
        return self._put_away() and bool(FESTIVE.search(str(v.get("title") or "")))

    def _scenes(self, cid: str, saved: dict[str, Any], child: bool) -> list[dict[str, Any]]:
        if self._put_away() and "christmas" in _CATS[cid]["holidays"]:
            return []
        hidden = set(saved.get("hidden") or [])
        added = [v for v in (saved.get("added") or {}).values() if isinstance(v, dict) and v.get("category") == cid]
        added.sort(key=lambda v: v.get("added_at") or 0)
        clips = self._clips()
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for v in added:
            if v["id"] not in hidden and v["id"] not in seen and not self._out_of_season(v):
                rows.append({**v, "added": True})
                seen.add(v["id"])
        for v in ((saved.get("suggested") or {}).get(cid) or {}).get("items") or []:
            if not isinstance(v, dict) or v.get("id") in hidden or v.get("id") in seen:
                continue
            if child and _NOT_FOR_US.search(str(v.get("title") or "")):
                continue
            if self._black(v, clips) or self._out_of_season(v):
                continue
            rows.append({**v, "category": cid})
            seen.add(v["id"])
            if len(rows) >= PER_CATEGORY + len(added):
                break
        return rows

    @staticmethod
    def _black(v: dict[str, Any], clips: dict[str, Any]) -> bool:
        """Nothing to see: its title says so, or its saved clip was looked at and is black."""
        return bool(_NO_PICTURE.search(str(v.get("title") or "")) or (clips.get(str(v.get("id"))) or {}).get("dark"))

    def find(self, vid: str) -> dict[str, Any] | None:
        saved = self._saved()
        hit = (saved.get("added") or {}).get(vid)
        if isinstance(hit, dict):
            return {**hit, "added": True}
        for cid, block in (saved.get("suggested") or {}).items():
            for v in (block or {}).get("items") or []:
                if isinstance(v, dict) and v.get("id") == vid:
                    return {**v, "category": cid}
        for shelf in (saved.get("ai") or {}).get("shelves") or []:
            for v in shelf.get("items") or []:
                if isinstance(v, dict) and v.get("id") == vid:
                    return {**v, "category": shelf.get("id")}
        for rows in self._favs().values():
            for v in rows:
                if v.get("id") == vid:
                    return {**v, "category": "favorites"}
        hit = (saved.get("seen") or {}).get(vid)
        if isinstance(hit, dict):
            return {**hit, "category": "search"}
        return None

    def _out(self, v: dict[str, Any], clips: dict[str, Any]) -> dict[str, Any]:
        vid = v["id"]
        clip = clips.get(vid) or {}
        status = clip.get("status")
        item: dict[str, Any] = {
            "id": vid, "video_id": vid, "title": v.get("title") or vid, "category": v.get("category"),
            "youtube_url": f"https://www.youtube.com/watch?v={vid}",
        }
        for key in ("channel", "duration_s"):
            if v.get(key):
                item[key] = v[key]
        if v.get("picture"):
            item["picture_url"] = v["picture"]
        if v.get("added"):
            item["added"] = True
        if status == "ready" and self._file(vid) is not None:
            item["state"] = "ready"
            item["stream_url"] = f"/v1/ambient/videos/{vid}.mp4"
            if (self.root / f"{vid}.jpg").exists():
                item["picture_url"] = f"/v1/ambient/pictures/{vid}.jpg"
        elif self.current and self.current.get("id") == vid:
            item["state"] = "saving"
        elif status == "queued":
            item["state"] = "queued"
        elif status == "failed":
            item["state"] = "failed"
            item["error"] = clip.get("error") or "YouTube didn't give it to the hub."
        else:
            item["state"] = "online"
        return item

    def item(self, vid: str) -> dict[str, Any] | None:
        v = self.find(vid)
        return self._out(v, self._clips()) if v else None

    # -- what parents change --------------------------------------------------
    async def add(self, text: str, category: str, person: str | None, title: str | None = None) -> dict[str, Any]:
        vid = video_id(text)
        if vid is None:
            raise SceneError(400, "bad_link", "That isn't a YouTube video link.")
        if category not in _CATS:
            raise SceneError(400, "bad_category", "Pick one of the categories.")
        found = self.find(vid)
        info: dict[str, Any] = {k: found[k] for k in ("title", "channel", "duration_s", "picture") if found and found.get(k)}
        if not info.get("title"):
            info.update(await self._lookup(vid))
        if title:
            info["title"] = title.strip()[:200]
        saved = self._saved()
        added = dict(saved.get("added") or {})
        added[vid] = {"id": vid, "category": category, "title": info.get("title") or vid, "channel": info.get("channel"),
                      "duration_s": info.get("duration_s"), "picture": info.get("picture"),
                      "added_by": person, "added_at": time.time()}
        saved["added"] = added
        saved["hidden"] = [h for h in saved.get("hidden") or [] if h != vid]
        self._store(saved)
        self.want(vid)
        return self.item(vid) or {}

    def remove(self, vid: str) -> None:
        if not VIDEO_ID.fullmatch(vid or ""):
            raise SceneError(404, "gone", "That scene isn't in the list.")
        saved = self._saved()
        added = dict(saved.get("added") or {})
        added.pop(vid, None)
        saved["added"] = added
        hidden = [h for h in saved.get("hidden") or [] if h != vid] + [vid]
        saved["hidden"] = hidden[-500:]
        idle = dict(saved.get("idle") or {})
        if idle.get("choice") == vid:
            idle["choice"] = "season"
            saved["idle"] = idle
        per = {d: ({**row, "choice": "season"} if row.get("choice") == vid else row)
               for d, row in (saved.get("idle_devices") or {}).items() if isinstance(row, dict)}
        saved["idle_devices"] = per
        self._store(saved)
        clips = self._clips()
        if clips.pop(vid, None) is not None:
            self._store_clips(clips)
        for f in self.root.glob(f"{vid}.*"):
            f.unlink(missing_ok=True)

    def idle(self, device: str | None = None) -> dict[str, Any]:
        saved = self._saved()
        # screensaver: an Android TV also uses ambiance as its own screen saver (hub/tvscreensaver.py)
        base = {"enabled": True, "after_min": int(self.cfg.idle_after_min), "sound": False, "choice": "season",
                "screensaver": True}
        base.update({k: v for k, v in (saved.get("idle") or {}).items() if k in base})
        if device:
            base.update({k: v for k, v in ((saved.get("idle_devices") or {}).get(device) or {}).items() if k in base})
        return base

    def set_idle(self, body: dict[str, Any]) -> dict[str, Any]:
        clean: dict[str, Any] = {}
        if "enabled" in body:
            if not isinstance(body["enabled"], bool):
                raise SceneError(400, "bad_request", "enabled is true or false.")
            clean["enabled"] = body["enabled"]
        if "sound" in body:
            if not isinstance(body["sound"], bool):
                raise SceneError(400, "bad_request", "sound is true or false.")
            clean["sound"] = body["sound"]
        if "screensaver" in body:
            if not isinstance(body["screensaver"], bool):
                raise SceneError(400, "bad_request", "screensaver is true or false.")
            clean["screensaver"] = body["screensaver"]
        if "after_min" in body:
            n = body["after_min"]
            if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= 240:
                raise SceneError(400, "bad_request", "after_min is between 1 and 240 minutes.")
            clean["after_min"] = n
        if "choice" in body:
            choice = body["choice"]
            if choice not in IDLE_CHOICES and not (isinstance(choice, str) and self.find(choice)):
                raise SceneError(400, "bad_request", "Pick the season, shuffle, or a scene in the list.")
            clean["choice"] = choice
            if choice not in IDLE_CHOICES:
                self.want(choice)
        device = body.get("device")
        saved = self._saved()
        if isinstance(device, str) and device.strip() and len(device) <= 80 and "://" not in device:
            per = dict(saved.get("idle_devices") or {})
            if body.get("reset") is True:
                per.pop(device.strip(), None)
            else:
                per[device.strip()] = {**(per.get(device.strip()) or {}), **clean}
            saved["idle_devices"] = per
        else:
            saved["idle"] = {**(saved.get("idle") or {}), **clean}
            device = None
        self._store(saved)
        return self.idle(device)

    def idle_scene(self, device: str | None, now: datetime) -> dict[str, Any] | None:
        """The scene an idle TV loops: only a saved clip, because an idle screen can't open another app."""
        settings = self.idle(device)
        if not settings["enabled"]:
            return None
        clips = self._clips()
        choice = settings["choice"]
        if choice not in IDLE_CHOICES:
            v = self.find(choice)
            if v and not self._out_of_season(v):
                out = self._out(v, clips)
                if out["state"] == "ready":
                    return out
        saved = self._saved()
        cid = season_category(now, not self._put_away())
        pool = [self._out(v, clips) for v in self._scenes(cid, saved, child=True)]
        if choice == "shuffle":
            pool = [self._out(v, clips) for c in CATEGORIES for v in self._scenes(c["id"], saved, child=True)]
        ready = [i for i in pool if i["state"] == "ready" and not self._black(i, clips)]
        if not ready:
            # The day the season's category changes, its clips are still being saved: until then another saved scene.
            return self._stand_in(now, saved, clips)
        if choice == "shuffle":
            return ready[(now.timetuple().tm_yday * 24 + now.hour) % len(ready)]
        return ready[0]

    def _stand_in(self, now: datetime, saved: dict[str, Any], clips: dict[str, Any]) -> dict[str, Any] | None:
        """A saved scene that still fits: this season's other categories, the hub's shelves, then this season's holiday.
        Never another season's: a summer night doesn't get the Christmas cabin."""
        from .ambient import season_of

        fits = [c for c in CATEGORIES if season_of(now) in c["seasons"]]
        pool = [v for c in fits if not c["holidays"] for v in self._scenes(c["id"], saved, child=True)]
        pool += [v for s in self.ai_shelves(child=True) for v in s["items"]]
        pool += [v for c in fits if c["holidays"] for v in self._scenes(c["id"], saved, child=True)]
        items = (self._out(v, clips) for v in pool)
        return next((i for i in items if i["state"] == "ready" and not self._black(i, clips)), None)

    # -- search ---------------------------------------------------------------
    async def search(self, q: str, child: bool = False, long_only: bool = False) -> list[dict[str, Any]]:
        """YouTube for a grown-up (a pasted link finds that one video); for a child, only the hub's own list."""
        q = " ".join((q or "").split())[:100]
        if not q:
            return []
        if child:
            return self.search_catalog(q)
        direct = video_id(q)
        if direct:
            found = self.find(direct)
            info = found or {"id": direct, **(await self._lookup(direct))}
            if _NOT_FOR_US.search(str(info.get("title") or "")):
                return []
            self._remember_seen([{**info, "id": direct}])
            return [self._out({**info, "id": direct}, self._clips())]
        rows = await self._search(q, 12, min_s=MIN_SCENE_S if long_only else 0)
        self._remember_seen(rows)
        return [self._out(v, self._clips()) for v in rows]

    def search_catalog(self, q: str) -> list[dict[str, Any]]:
        words = [w for w in re.split(r"\W+", q.lower()) if w]
        saved, clips = self._saved(), self._clips()
        pool = [v for s in self.ai_shelves(child=True) for v in s["items"]]
        pool += [v for c in CATEGORIES for v in self._scenes(c["id"], saved, child=True)]
        out, seen = [], set()
        for v in pool:
            text = f"{v.get('title') or ''} {v.get('channel') or ''}".lower()
            if v["id"] not in seen and all(w in text for w in words):
                seen.add(v["id"])
                out.append(self._out(v, clips))
        return out[:24]

    def _remember_seen(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        saved = self._saved()
        seen = dict(saved.get("seen") or {})
        for v in rows:
            info = {k: v[k] for k in ("id", "title", "channel", "duration_s", "picture") if v.get(k)}
            seen.pop(v["id"], None)
            seen[v["id"]] = {**info, "at": time.time()}
        saved["seen"] = dict(list(seen.items())[-MAX_SEEN:])
        self._store(saved)

    async def _search(self, q: str, limit: int, min_s: int = MIN_SCENE_S,
                      picture: bool = False) -> list[dict[str, Any]]:
        yt = self.hub.youtube
        url = f"https://www.youtube.com/results?search_query={quote_plus(q)}&sp={FILTERS['video']}"
        info = await yt.find._flat(url, limit + 6)
        out = []
        for e in info.get("entries") or []:
            v = _entry(e)
            if v is None or _NOT_FOR_US.search(v["title"]):
                continue
            if picture and _NO_PICTURE.search(v["title"]):
                continue
            if min_s and (v.get("duration_s") or 0) < min_s:
                continue
            if yt.blocked(e.get("channel_id")):
                continue
            out.append(v)
            if len(out) >= limit:
                break
        return out

    async def _lookup(self, vid: str) -> dict[str, Any]:
        try:
            raw = await self.hub.youtube._run(["-J", "--no-playlist", "--skip-download",
                                               f"https://www.youtube.com/watch?v={vid}"], 60)
            import json

            v = _entry(json.loads(raw)) or {}
            return {k: v[k] for k in ("title", "channel", "duration_s", "picture") if v.get(k)}
        except Exception as exc:  # noqa: BLE001
            log.info("ambient lookup %s: %s", vid, exc)
            return {}

    def maybe_refresh(self) -> None:
        """Fill stale categories in the background, so a page load never waits on YouTube."""
        if self._refreshing or not getattr(self.hub.youtube, "enabled", False):
            return
        if not self._stale() and not self._ai_stale(self.hub.ambient._now(None)):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._refreshing = True
        loop.create_task(self._refresh_safely())

    def _stale(self) -> list[str]:
        sugg = self._saved().get("suggested") or {}
        limit = int(self.cfg.suggest_every_h) * 3600
        return [c["id"] for c in self.offered()
                if time.time() - float((sugg.get(c["id"]) or {}).get("at") or 0) > limit]

    async def _refresh_safely(self) -> None:
        try:
            await self.refresh()
        except Exception as exc:  # noqa: BLE001
            log.warning("ambient suggestions: %s", exc)
        finally:
            self._refreshing = False

    async def refresh(self, now: datetime | None = None) -> int:
        """Search each stale category. A search that fails keeps the old list and tries again next time."""
        filled = 0
        for cid in self._stale():
            try:
                rows = await self._search(_CATS[cid]["query"], PER_CATEGORY + 4, picture=True)
            except Exception as exc:  # noqa: BLE001
                log.info("ambient search %s: %s", cid, exc)
                continue
            saved = self._saved()
            sugg = dict(saved.get("suggested") or {})
            old = (sugg.get(cid) or {}).get("items") or []
            sugg[cid] = {"at": time.time(), "items": rows or old}
            saved["suggested"] = sugg
            self._store(saved)
            filled += 1
        try:
            filled += await self.refresh_ai(now)
        except Exception as exc:  # noqa: BLE001
            log.info("ambient shelves: %s", exc)
        self.auto_save(now)
        return filled

    # -- the hub's shelves for the moment (hub/ambient_ai.py) -----------------
    def ai_shelves(self, child: bool) -> list[dict[str, Any]]:
        out = []
        clips = self._clips()
        for shelf in (self._saved().get("ai") or {}).get("shelves") or []:
            if not isinstance(shelf, dict) or (child and not shelf.get("kid_ok", True)):
                continue
            if self._put_away() and FESTIVE.search(f"{shelf.get('title')} {shelf.get('query')}"):
                continue
            items = [v for v in shelf.get("items") or [] if isinstance(v, dict) and not self._black(v, clips)
                     and not self._out_of_season(v)]
            if child:
                items = [v for v in items if not _NOT_FOR_US.search(str(v.get("title") or ""))]
            if items:
                out.append({**shelf, "items": [{**v, "category": shelf["id"]} for v in items]})
        return out

    def _ai_stale(self, moment: datetime) -> bool:
        from .ambient_ai import PLAN_EVERY_S, plan_key

        block = self._saved().get("ai") or {}
        if block.get("key") != plan_key(moment, self.house_favorites()):
            return True
        if time.time() - float(block.get("planned_at") or 0) > PLAN_EVERY_S:
            return True
        return time.time() - float(block.get("at") or 0) > int(self.cfg.suggest_every_h) * 3600

    async def refresh_ai(self, now: datetime | None = None, force: bool = False) -> int:
        """Plan this week's shelves (AI, plain fallback) and fill each from YouTube. Returns shelves filled."""
        from . import ambient_ai
        from .ambient import season_of

        moment = self.hub.ambient._now(now)
        if not force and not self._ai_stale(moment):
            return 0
        favs = self.house_favorites()
        key = ambient_ai.plan_key(moment, favs)
        block = dict(self._saved().get("ai") or {})
        old_plan = time.time() - float(block.get("planned_at") or 0) > ambient_ai.PLAN_EVERY_S
        if force or block.get("key") != key or old_plan:
            season = season_of(moment)
            fixed = [c["title"] for c in self.offered()]
            plan = await ambient_ai.ai_plan(self.hub, moment, favs, season, fixed, _NOT_FOR_US) \
                or ambient_ai.plain_plan(moment, favs, season)
            mine = [{**plan["for_you"], "kid_ok": True, "for_you": True}] if plan.get("for_you") else []
            wanted = mine + plan["shelves"]
            old = {s.get("id"): s for s in block.get("shelves") or []}
            shelves = []
            for s in wanted:
                sid = ambient_ai.slug(s["title"])
                keep = old.get(sid) if (old.get(sid) or {}).get("query") == s["query"] else None
                shelves.append({**s, "id": sid, "items": (keep or {}).get("items") or [],
                                "at": (keep or {}).get("at") or 0})
            block = {"key": key, "planned_at": time.time(), "by": plan["by"], "shelves": shelves, "at": 0}
        filled = 0
        for shelf in block.get("shelves") or []:
            if time.time() - float(shelf.get("at") or 0) < int(self.cfg.suggest_every_h) * 3600 and shelf.get("items"):
                continue
            try:
                rows = await self._search(shelf["query"], PER_CATEGORY, picture=True)
            except Exception as exc:  # noqa: BLE001
                log.info("ambient shelf %s: %s", shelf.get("id"), exc)
                continue
            shelf["items"] = rows or shelf.get("items") or []
            shelf["at"] = time.time()
            filled += 1
        block["at"] = time.time()
        saved = self._saved()
        saved["ai"] = block
        self._store(saved)
        return filled

    # -- saved clips ----------------------------------------------------------
    def want(self, vid: str) -> str:
        """Ask for a scene's clip. Returns its state; a no-op when it's there or on its way."""
        if not VIDEO_ID.fullmatch(vid or "") or not self.saving_on():
            return "online"
        clips = self._clips()
        clip = clips.get(vid) or {}
        if clip.get("status") == "ready" and self._file(vid):
            return "ready"
        if clip.get("status") in ("queued", "saving"):
            return str(clip["status"])
        if clip.get("status") == "failed" and time.time() - float(clip.get("at") or 0) < 6 * 3600:
            return "failed"
        clips[vid] = {"status": "queued", "at": time.time()}
        self._store_clips(clips)
        self._wake.set()
        return "queued"

    def auto_save(self, now: datetime | None = None) -> None:
        if not self.saving_on():
            return
        moment = self.hub.ambient._now(now)
        saved = self._saved()
        for v in self._scenes(season_category(moment, not self._put_away()), saved, child=True)[:AUTO_SAVE]:
            self.want(v["id"])
        for v in (saved.get("added") or {}).values():
            if isinstance(v, dict):
                self.want(v["id"])
        for v in self.house_favorites():
            self.want(str(v.get("id")))
        shelves = self.ai_shelves(child=True)
        if shelves:
            for v in shelves[0]["items"][:AUTO_SAVE]:
                self.want(v["id"])

    def _file(self, vid: str) -> Path | None:
        p = self.root / f"{vid}.mp4"
        return p if VIDEO_ID.fullmatch(vid or "") and p.exists() else None

    def file(self, vid: str) -> Path | None:
        clip = self._clips().get(vid) or {}
        return self._file(vid) if clip.get("status") == "ready" else None

    def picture(self, vid: str) -> Path | None:
        p = self.root / f"{vid}.jpg"
        return p if VIDEO_ID.fullmatch(vid or "") and p.exists() else None

    def played(self, vid: str) -> None:
        clips = self._clips()
        if vid in clips:
            clips[vid]["played_at"] = time.time()
            self._store_clips(clips)

    def start(self) -> None:
        if self._task is None and self.saving_on():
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
        await asyncio.sleep(30)
        clips = self._clips()
        for clip in clips.values():
            if clip.get("status") == "saving":
                clip["status"] = "queued"
        self._store_clips(clips)
        while True:
            try:
                if self._stale() or self._ai_stale(self.hub.ambient._now(None)):
                    await self.refresh()
                else:
                    self.auto_save()
                while await self.save_next():
                    pass
                await self.look_at_clips()
                self.trim()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("ambient loop: %s", exc)
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=3600)
            except asyncio.TimeoutError:
                pass

    async def save_next(self) -> bool:
        clips = self._clips()
        waiting = sorted((c.get("at") or 0, vid) for vid, c in clips.items() if c.get("status") == "queued")
        if not waiting:
            return False
        await self.save(waiting[0][1])
        return True

    async def save(self, vid: str) -> None:
        """The first clip_min minutes, H.264 MP4 both TVs play, with a picture beside it."""
        from .youtube import PLAYABLE, YouTubeError, _plain_error, _probe, _to_h264

        yt = self.hub.youtube
        self.root.mkdir(parents=True, exist_ok=True)
        self._set_clip(vid, status="saving", error=None)
        v = self.find(vid) or {}
        self.current = {"id": vid, "title": v.get("title") or vid}
        h = int(self.cfg.clip_height)
        secs = int(self.cfg.clip_min) * 60
        fmt = (f"bv*[vcodec^=avc1][height<={h}]+ba[ext=m4a]/b[ext=mp4][vcodec^=avc1][height<={h}]"
               f"/bv*[height<={h}]+ba/b[height<={h}]/b")
        args = ["-f", fmt, "--merge-output-format", "mp4", "--no-playlist", "--no-part",
                "--download-sections", f"*0-{secs}",
                "--write-thumbnail", "--convert-thumbnails", "jpg",
                "--match-filter", "!is_live & live_status!=is_upcoming",
                "-o", str(self.root / f"{vid}.%(ext)s"), "-o", f"thumbnail:{self.root / vid}.%(ext)s",
                f"https://www.youtube.com/watch?v={vid}"]
        try:
            code, err = await self._fetch([*yt._cmd(), *args], vid)
            out = self.root / f"{vid}.mp4"
            if code != 0 or not out.exists():
                raise YouTubeError(_plain_error(err.decode(errors="ignore")))
            probe = await _probe(out)
            if probe.get("video") not in PLAYABLE:
                await _to_h264(out)
            dark = await _is_dark(out, probe.get("duration"))
            self._set_clip(vid, status="ready", bytes=out.stat().st_size, ready_at=time.time(), error=None,
                           dark=dark)
            self.hub.bus.publish({"type": "ambient", "data": {"id": vid, "status": "ready"}})
        except asyncio.CancelledError:
            self._set_clip(vid, status="queued")
            raise
        except Exception as exc:  # noqa: BLE001
            msg = str(exc) if isinstance(exc, YouTubeError) else "Couldn't save it."
            log.warning("ambient clip %s failed: %s", vid, exc)
            self._set_clip(vid, status="failed", error=msg[:200], at=time.time())
            for f in self.root.glob(f"{vid}.*"):
                if f.suffix != ".jpg":
                    f.unlink(missing_ok=True)
        finally:
            self.current = None

    async def _fetch(self, cmd: list[str], vid: str) -> tuple[int | None, bytes]:
        """Run the download while its files grow. One that stalls or only trickles is stopped, so the next scene
        gets its turn. yt-dlp leaves the reading to ffmpeg, which can wait on a silent connection for ever."""
        from .youtube import YouTubeError

        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL,
                                                    stderr=asyncio.subprocess.PIPE, start_new_session=True)
        talk = asyncio.ensure_future(proc.communicate())
        began = moved = time.monotonic()
        seen: dict[str, int] = {}
        try:
            while not (await asyncio.wait({talk}, timeout=min(10.0, STALLED_S / 4)))[0]:
                now, sizes = time.monotonic(), self._sizes(vid)
                if sizes != seen:
                    seen, moved = sizes, now
                if now - moved > STALLED_S or now - began > SAVE_MAX_S:
                    raise YouTubeError("YouTube stopped sending it.")
            return proc.returncode, talk.result()[1] or b""
        finally:
            if not talk.done():
                try:
                    os.killpg(proc.pid, signal.SIGKILL)     # its ffmpeg too
                except ProcessLookupError:
                    pass
                talk.cancel()

    def _sizes(self, vid: str) -> dict[str, int]:
        sizes = {}
        for f in self.root.glob(f"{vid}.*"):
            try:
                sizes[f.name] = f.stat().st_size
            except FileNotFoundError:       # yt-dlp moved it just now
                pass
        return sizes

    async def look_at_clips(self) -> None:
        """Clips saved before the hub looked at their picture: look once."""
        from .youtube import _probe

        for vid, clip in self._clips().items():
            path = self._file(vid)
            if clip.get("status") != "ready" or clip.get("dark") is not None or path is None:
                continue
            dark = await _is_dark(path, (await _probe(path)).get("duration"))
            if vid in self._clips():
                self._set_clip(vid, dark=dark)

    def _set_clip(self, vid: str, **fields: Any) -> None:
        clips = self._clips()
        clips[vid] = {**(clips.get(vid) or {}), **fields}
        self._store_clips(clips)

    def trim(self) -> int:
        """Under the cap: suggestions nobody played lately go first; added scenes and the idle choice go last."""
        cap = int(float(self.cfg.cap_gb) * 1_000_000_000)
        clips = self._clips()
        ready = [(vid, c) for vid, c in clips.items() if c.get("status") == "ready"]
        used = sum(int(c.get("bytes") or 0) for _, c in ready)
        if used <= cap:
            return 0
        saved = self._saved()
        keep = set((saved.get("added") or {}).keys()) | {str(v.get("id")) for v in self.house_favorites()}
        keep.add(str((saved.get("idle") or {}).get("choice")))
        ready.sort(key=lambda r: (r[0] in keep, r[1].get("played_at") or 0, r[1].get("ready_at") or 0))
        gone = 0
        for vid, c in ready:
            if used <= cap:
                break
            for f in self.root.glob(f"{vid}.*"):
                f.unlink(missing_ok=True)
            used -= int(c.get("bytes") or 0)
            clips.pop(vid, None)
            gone += 1
        self._store_clips(clips)
        return gone


async def _is_dark(path: Path, duration: Any) -> bool | None:
    """Whether a clip is black for half of it or more, from a few tiny frames. None when it couldn't be looked at."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    length = float(duration) if isinstance(duration, (int, float)) and duration > 0 else 60.0
    seen = black = 0
    for n in range(DARK_LOOKS):
        proc = await asyncio.create_subprocess_exec(
            ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-ss", f"{length * (n + 0.5) / DARK_LOOKS:.1f}",
            "-i", str(path), "-frames:v", "1", "-vf", "scale=32:18,format=rgb24", "-f", "rawvideo", "pipe:1",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        frame, _ = await proc.communicate()
        if frame:
            seen += 1
            black += sum(frame) / len(frame) < DARK_MEAN
    return black * 2 >= seen if seen else None


def _entry(e: dict[str, Any]) -> dict[str, Any] | None:
    """A search result or a lookup, as a scene. Live streams can't be saved or looped, so they're left out."""
    if not isinstance(e, dict):
        return None
    vid = e.get("id")
    if not isinstance(vid, str) or not VIDEO_ID.fullmatch(vid):
        return None
    if e.get("live_status") in ("is_live", "is_upcoming", "post_live") or e.get("is_live"):
        return None
    dur = e.get("duration")
    picture = _best(e.get("thumbnails") or [])
    if picture is None and isinstance(e.get("thumbnail"), str):
        picture = picture_path(e["thumbnail"])
    return {"id": vid, "title": str(e.get("title") or vid)[:200],
            "channel": e.get("channel") or e.get("uploader"),
            "duration_s": int(dur) if isinstance(dur, (int, float)) and dur > 0 else None,
            "picture": picture}
