"""The wall tablets' camera tile (Dec 2026): which cameras, which one leads, what each just saw, and pictures to size.

The panels are small and slow, so the hub does the work: a picture comes no taller than the tile that shows it, tablets
asking for the same one share it, and `every_s` says how often it is worth asking (often while something is happening,
seldom while nothing is). Live video is only ever the one camera somebody opened.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime
from typing import Any

from .adapters.base import AdapterError
from .camerasense import kind_of
from .policy import Subject

log = logging.getLogger("hub.wallcameras")

STYLES = ("grid", "one_big", "single")
MAX_CAMERAS = 6                 # on a part of the screen
MAX_CAMERAS_PAGE = 12           # on a tile that fills it
PAGE_CELLS = 72                 # of 96
ONE_CELLS = 6                   # a tile this small shows one camera

EVERY_S = 10
EVERY_ACTIVE_S = 2
OPEN_EVERY_S = 1                # an opened camera whose live video doesn't play

ACTIVE_S = {"person": 600, "package": 120, "animal": 120}   # an event Frigate hasn't ended counts this long at most
ACTIVE_OTHER_S = 60             # a parked car is one event for hours
AFTER_S = 30                    # and this long after it ended
LEADERS = ("person", "package", "animal")   # traffic never takes over the big picture
NUDGE_S = 5.0
SEEN_S = 12 * 3600

HEIGHTS = (180, 270, 360, 540, 720, 1080)
QUALITY = 70
SHARE_S = 0.8
INFO_AGE_S = 60
WAIT_S = 4.0
SMALL = "_sub"                  # go2rtc's name for a camera's small stream: the camera's own name and this
SMALL_WAIT_S = 2.5
RECENT = 8

WORDS = {"person": "Someone", "package": "Package", "car": "Car", "animal": "Animal"}


def step(height: int, native: Any = None) -> int:
    """The size to ask Frigate for: the first step that fills the tile, never more than the camera itself has."""
    want = next((h for h in HEIGHTS if h >= height), HEIGHTS[-1])
    return min(want, int(native)) if isinstance(native, (int, float)) and native > 0 else want


def _ts(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() if value else None
    except ValueError:
        return None


def short(name: str) -> str:
    """"140 Front House" is the Front House on the house's own wall."""
    return re.sub(r"^\d+\s+(?=\D)", "", name)


def what(event: dict[str, Any]) -> str:
    """"Someone", "Package", or the name Frigate knows them by."""
    label = str(event.get("label") or "")
    return str(event.get("sub_label") or WORDS.get(kind_of(label)) or label.replace("_", " ").capitalize() or "Motion")


class WallCameras:
    def __init__(self, hub: Any):
        self.hub = hub
        self._frames: dict[tuple[str, int], tuple[float, bytes]] = {}
        self._locks: dict[tuple[str, int], asyncio.Lock] = {}
        self._nudged = 0.0

    # ------------------------------------------------------------ the tile

    async def _fresh(self) -> None:
        """Which cameras there are and which send a picture, at most a minute old (Frigate away: as last known)."""
        if not self.hub.frigate.enabled:
            return
        try:
            await asyncio.wait_for(self.hub.frigate.camera_info(INFO_AGE_S), WAIT_S)
        except (AdapterError, TimeoutError) as exc:
            log.info("wall cameras: %s", type(exc).__name__)

    def _activity(self, cam: str, now: float) -> tuple[str | None, bool, float]:
        """(plain words, happening now, when) for the last thing this camera saw."""
        e = self.hub.frigate.last_event.get(cam)
        start = _ts((e or {}).get("start"))
        if not e or start is None or now - start > SEEN_S:
            return None, False, 0.0
        end = _ts(e.get("end"))
        kind = kind_of(str(e.get("label") or ""))
        active = now - end <= AFTER_S if end is not None else now - start <= ACTIVE_S.get(kind, ACTIVE_OTHER_S)
        age = now - (end or start)
        if active:
            when = "now"
        elif age < 3600:
            when = f"{max(1, round(age / 60))} min ago"
        else:
            hours = round(age / 3600)
            when = f"{hours} hour{'s' if hours != 1 else ''} ago"
        return f"{what(e)}, {when}", active, start

    def _row(self, c: dict[str, Any], now: float) -> dict[str, Any]:
        seen, active, _ = self._activity(c["id"], now)
        return {"id": c["id"], "name": short(c["name"]), "online": c["online"] is not False,
                "snapshot_url": c["snapshot_url"], "frame_url": f"/v1/wall/cameras/{c['id']}/frame.jpg",
                "seen": seen, "active": active, "every_s": EVERY_ACTIVE_S if active else EVERY_S,
                "open": f"camera:{c['id']}"}

    async def tile(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        from .routes.cameras import camera_list

        await self._fresh()
        allowed = self.hub.camera_sense.allowed_cameras(s)
        if not allowed:
            return {"cameras": [], "line": "The doorbell shows here when it rings"}
        p = tile.get("params") or {}
        cells = int(tile.get("w") or 0) * int(tile.get("h") or 0)
        rows = [c for c in camera_list(self.hub) if c["id"] in allowed]
        want = p.get("cameras")
        if isinstance(want, list) and want:
            rows = [c for w in want for c in rows
                    if str(w).lower() in (c["id"].lower(), c["name"].lower(), short(c["name"]).lower())]
        else:
            # Nobody picked: the doors first, and the ones without a picture last, so they don't take a place.
            doors = set(self.hub.home_alerts.door_cameras())
            rows.sort(key=lambda c: (c["online"] is False, c["id"] not in doors))
        rows = list({c["id"]: c for c in rows}.values())
        style = p.get("style") if p.get("style") in STYLES else "grid"
        if cells and cells <= ONE_CELLS and len(rows) != 1:
            style = "single"
        now = time.time()
        # Before the cut, so a small tile still shows the camera where something is happening.
        lead = self._lead(rows, now)
        most = MAX_CAMERAS_PAGE if cells >= PAGE_CELLS else MAX_CAMERAS
        shown = rows[:most]
        if style != "grid" and lead and all(c["id"] != lead for c in shown):
            shown = [*shown[:most - 1], next(c for c in rows if c["id"] == lead)]
        return {"cameras": [self._row(c, now) for c in shown], "style": style, "lead": lead,
                "line": None if shown else "No cameras are answering"}

    def _lead(self, rows: list[dict[str, Any]], now: float) -> str | None:
        """The big picture: the newest visit while it lasts, else the first camera that has a picture."""
        best: tuple[float, str] | None = None
        for c in rows:
            _, active, start = self._activity(c["id"], now)
            kind = kind_of(str((self.hub.frigate.last_event.get(c["id"]) or {}).get("label") or ""))
            if active and kind in LEADERS and c["online"] is not False and (best is None or start > best[0]):
                best = (start, c["id"])
        if best:
            return best[1]
        return next((c["id"] for c in rows if c["online"] is not False), rows[0]["id"] if rows else None)

    def note(self, e: dict[str, Any]) -> None:
        """Frigate saw something: the walls read their tiles again now, not at the next half minute."""
        if e.get("false_positive") or kind_of(str(e.get("label") or "")) not in LEADERS:
            return
        now = time.time()
        if now - self._nudged >= NUDGE_S:
            self._nudged = now
            self.hub.bus.publish({"type": "wall_data", "data": {}})

    # ------------------------------------------------------------ one camera, opened

    async def opened(self, cam: str) -> dict[str, Any]:
        """The opened camera: its live video when there is one, and what it saw lately."""
        from .routes.cameras import camera_list, event_item

        await self._fresh()
        c = next(c for c in camera_list(self.hub) if c["id"] == cam)
        live = bool(self.hub.frigate.cfg.go2rtc_url) and c["online"] is not False
        try:
            events = await asyncio.wait_for(self.hub.frigate.events(cam, RECENT), WAIT_S)
        except (AdapterError, TimeoutError) as exc:
            log.info("wall camera events: %s", type(exc).__name__)
            events = []
        recent = []
        for e in self.hub.camera_sense.lines(events):
            it = event_item(self.hub, e)
            ready = it["clip_url"] and it["end"]
            recent.append({"id": it["id"], "what": what(it), "at": self._clock(e.get("start_time")),
                           "thumb_url": it["thumb_url"],
                           "clip_url": f"/v1/wall/cameras/{cam}/clips/{it['id']}" if ready else None})
        return {**self._row(c, time.time()), "every_s": OPEN_EVERY_S,
                "live_url": f"/v1/wall/cameras/{cam}/stream" if live else None,
                "live_full_url": f"/v1/wall/cameras/{cam}/stream?full=1" if live else None,
                "day_url": f"/v1/wall/cameras/{cam}/day",
                "recent": recent}

    async def playlist(self, cam: str, full: bool = False) -> str | None:
        """Live video for a wall: the camera's small stream when go2rtc has one (a wall is 1280x800, most cameras send
        4K), else the full one. A small stream that doesn't answer never keeps the full one waiting long.
        `full`: somebody zoomed in, and wants every pixel the camera has."""
        if full:
            return await self.hub.frigate.hls_playlist(cam)
        try:
            small = await asyncio.wait_for(self.hub.frigate.hls_playlist(cam + SMALL), SMALL_WAIT_S)
        except TimeoutError:
            log.info("wall camera %s: the small stream didn't answer", cam)
            small = None
        return small or await self.hub.frigate.hls_playlist(cam)

    def _clock(self, ts: Any) -> str:
        if not isinstance(ts, (int, float)):
            return ""
        at = datetime.fromtimestamp(ts, self.hub.policy.tz)
        text = f"{at.hour % 12 or 12}:{at.minute:02d} {'AM' if at.hour < 12 else 'PM'}"
        return text if at.date() == self.hub.policy.now().date() else f"{at:%a} {text}"

    async def frame(self, cam: str, height: int) -> bytes:
        """The latest picture about `height` tall. Asked again within a second (another tablet, or the same camera
        twice on one screen), it is the same one."""
        info = self.hub.frigate._info.get(cam) or {}
        if info.get("online") is False:
            # Frigate answers a camera without frames with a picture that says so, which would pass for a real one.
            raise AdapterError("the camera isn't sending a picture")
        key = (cam, step(height, info.get("height")))
        async with self._locks.setdefault(key, asyncio.Lock()):
            at, data = self._frames.get(key, (0.0, b""))
            if not data or time.monotonic() - at > SHARE_S:
                data = await self.hub.frigate.latest_jpg(cam, height=key[1], quality=QUALITY)
                self._frames[key] = (time.monotonic(), data)
            return data

