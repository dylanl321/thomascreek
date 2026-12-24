"""Weather radar pictures for the wall tablets (Dec 2026).

The tablets draw pictures, not maps, so the hub makes each radar picture whole: a dark map, the radar scan over it, the
house in the middle and the time of the scan in the corner. A picture's address holds the scan's time, so it never
changes and a tablet reads each one once; a loop costs one new picture every five minutes.

- Radar: the same source and tile cache as the Weather page (hub/forecast.py).
- Map: the U.S. Geological Survey's National Map (public domain), turned dark here. Outside its reach, or when it
  doesn't answer, the radar is drawn on a plain ground with distance rings.

- The map to move (`/v1/wall/radar/map`): the same pictures around any spot near the house, without words, for six zoom
  levels. The tablet moves the one it has and asks for a new one where the hand stops. Past scans, then the hours ahead
  from NOAA's HRRR model. Where the house and any warning's outline are, the tablet draws itself.
- Ahead of time: while a wall tablet is in use, `warm` makes the pictures of every radar tile on the wall screens, the
  newest first. Made only when asked for, the first look at the Weather page waited up to 12 seconds (Dec 24 2026).

A picture shows where the house is. Only the house's own grown-up devices and wall tablets read it (routes/wall.py).
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from .forecast import miles
from .smart import clock

log = logging.getLogger("hub.wallradar")

BASE = "https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/{z}/{y}/{x}"
TILE = 256
# name on the tablet, map zoom: about 190 and 760 miles across on a tile half a screen wide
VIEWS: dict[str, tuple[str, int]] = {"near": ("Nearby", 8), "region": ("Region", 6)}
# The map to move: how far in and out, and how far from the house its middle may go.
ZOOM_MIN, ZOOM_MAX, ZOOM_START = 5, 10, 8
REACH_MILES = 700
SNAP = 64               # pixels: the middle of a picture is a whole number of these, so two hands share pictures
MIN_PX, MAX_W, MAX_H, STEP = 160, 1280, 1280, 20
FRAME_MS, HOLD_MS = 400, 2500
STAMP = "%Y%m%d%H%M"
KEEP_BASES = 16
AT_ONCE = 5             # tiles read together: a few open connections beat many new ones on a free service
WARM_S = 60             # how often the hub looks for a new scan
IN_USE_S = 1800         # a wall tablet heard from this lately is in use
SEEN_S = 180            # how long the last list of scans answers a tablet without asking the radar again
GROUND = (18, 26, 30)
RING_MILES = (25, 50, 100, 200, 400)


OVER_HOME_WAIT_S = 0.4  # a tile has a second in all (hub/walltiles.py)
OVER_HOME_OLD_S = 1200  # a scan older than this says nothing about now
NEAR_PX = 2             # pixels each way around the house, about half a mile
# The colors of IEM's N0Q pictures, every 2 dBZ from 0 (mesonet.agron.iastate.edu/GIS/rasters.php?rid=2).
ECHOES = tuple((i * 2, tuple(bytes.fromhex(c))) for i, c in enumerate((
    "9098b4 7c89af 6c7daa 5b70a6 4761a0 4568a6 4f84b6 5ba6cb 65c2dc 68d6d7 43d67e 11d117 0fbc15 0eab13 0c9911 0b840e "
    "09730c 08620a 5b8807 adb205 ffe200 ffc900 ffb600 ffa200 ff8a00 f80000 d50000 b80000 9b0000 780000 ffeaff ffbeff "
    "ff75ff f34bf4 e720e9 a400f7 8300e8 05ecf0 05dce0").split()))


def echo(raw: bytes, x: int, y: int) -> int:
    """The echo around a pixel of one radar picture, in dBZ: the middle value, so one stray pixel is no rain."""
    with Image.open(io.BytesIO(raw)) as t:
        near = t.convert("RGBA").crop((max(0, x - NEAR_PX), max(0, y - NEAR_PX),
                                       min(TILE, x + NEAR_PX + 1), min(TILE, y + NEAR_PX + 1)))
    data = near.tobytes()
    found = sorted(0 if data[i + 3] < 128 else min(
        ECHOES, key=lambda e: sum((a - b) ** 2 for a, b in zip(e[1], data[i:i + 3], strict=True)))[0]
        for i in range(0, len(data), 4))
    return found[len(found) // 2]


def inches(dbz: int) -> float:
    """Rain in 15 minutes from an echo, by the National Weather Service's usual relation Z = 300 R^1.4 (R in mm/h)."""
    return float((10 ** (dbz / 10) / 300) ** (1 / 1.4) / 25.4 / 4) if dbz else 0.0


def _dark() -> tuple[float, ...]:
    """The map with light and dark swapped and its hues kept, half as colorful, as one color matrix."""
    lum = (0.213, 0.715, 0.072)
    turn = ((-0.574, 1.430, 0.144), (0.426, 0.430, 0.144), (0.426, 1.430, -0.856))
    out: list[float] = []
    for row in turn:
        out += [-0.72 * (0.5 * row[i] + 0.5 * lum[i]) for i in range(3)] + [0.72 * 255 + 14]
    return tuple(out)


DARK = _dark()


def pixel(lat: float, lon: float, z: int) -> tuple[float, float]:
    """Where a place is on the whole web map at this zoom, in pixels."""
    size = TILE * 2 ** z
    s = min(0.9999, max(-0.9999, math.sin(math.radians(lat))))
    return (lon + 180) / 360 * size, (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * size


def place(x: float, y: float, z: int) -> tuple[float, float]:
    """The place at a pixel of the whole web map: `pixel` the other way."""
    size = TILE * 2 ** z
    return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / size)))), x / size * 360 - 180


def miles_wide(far: float, lat: float) -> float:
    """Miles at this height of the web map, as a part of the whole map."""
    return far / (24_901 * math.cos(math.radians(lat)))


def covering(cx: float, cy: float, z: int, w: int, h: int) -> list[tuple[int, int, int, int]]:
    """The tiles behind a picture with this pixel in the middle: (x, y, left, top)."""
    left, top = round(cx - w / 2), round(cy - h / 2)
    n = 2 ** z
    return [(x % n, y, x * TILE - left, y * TILE - top)
            for x in range(left // TILE, (left + w - 1) // TILE + 1)
            for y in range(max(0, top // TILE), min(n - 1, (top + h - 1) // TILE) + 1)]


def stamp(t: str) -> str:
    return datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(timezone.utc).strftime(STAMP)


def picture_size(tile: dict[str, Any]) -> tuple[int, int]:
    """Pixels for a tile of this many cells: a cell is about 106 x 100 on a 1280 x 800 panel."""
    def fit(px: int, most: int) -> int:
        return max(MIN_PX, min(most, px // STEP * STEP))

    return fit(int(tile.get("w") or 6) * 106, MAX_W), fit(int(tile.get("h") or 4) * 100, MAX_H)


def _size_ok(w: int, h: int) -> bool:
    return not (w % STEP or h % STEP) and MIN_PX <= w <= MAX_W and MIN_PX <= h <= MAX_H


def _font(px: int) -> Any:
    return ImageFont.load_default(px)


def rain_over(base: Image.Image, tiles: list[tuple[bytes, int, int]]) -> Image.Image:
    im = base.copy()
    for raw, left, top in tiles:
        with Image.open(io.BytesIO(raw)) as t:
            rain = t.convert("RGBA")
        rain.putalpha(rain.getchannel("A").point(lambda a: a * 85 // 100))
        im.paste(rain, (left, top), rain)
    return im


def plain(base: Image.Image, tiles: list[tuple[bytes, int, int]]) -> bytes:
    """A picture for the map to move: no words and no house, which would move with it."""
    out = io.BytesIO()
    rain_over(base, tiles).save(out, "JPEG", quality=82)
    return out.getvalue()


def draw(base: Image.Image, tiles: list[tuple[bytes, int, int]], when: str, view: str, credit: str) -> bytes:
    """One finished picture with the house in the middle."""
    im = rain_over(base, tiles)
    w, h = im.size
    d = ImageDraw.Draw(im, "RGBA")
    x, y = w // 2, h // 2
    d.ellipse((x - 9, y - 9, x + 9, y + 9), fill=(0, 0, 0, 150))
    d.ellipse((x - 5, y - 5, x + 5, y + 5), fill=(255, 255, 255, 255))
    # Set in from the edge: a tile a little wider or taller than the picture trims it.
    pad = max(12, min(w, h) // 22)
    big = _font(max(16, min(26, h // 16)))
    words = f"{when}  ·  {view}"
    box = d.textbbox((0, 0), words, font=big)
    d.rounded_rectangle((pad, pad, pad + box[2] + 22, pad + box[3] + 14), radius=12, fill=(0, 0, 0, 165))
    d.text((pad + 11, pad + 6), words, font=big, fill=(255, 255, 255, 255))
    small = _font(11)
    size = d.textbbox((0, 0), credit, font=small)
    if size[2] + 2 * pad < w:
        d.text((w - pad - size[2], h - pad - size[3]), credit, font=small, fill=(255, 255, 255, 150),
               stroke_width=1, stroke_fill=(0, 0, 0, 130))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=84)
    return out.getvalue()


def ground(tiles: list[tuple[bytes, int, int]], w: int, h: int, lat: float, z: int) -> Image.Image:
    """The map under the radar, dark; distance rings where there is no map."""
    im = Image.new("RGB", (w, h), GROUND)
    for raw, left, top in tiles:
        with Image.open(io.BytesIO(raw)) as t:
            im.paste(t.convert("RGB").convert("RGB", DARK), (left, top))
    if not tiles:
        d = ImageDraw.Draw(im)
        per_mile = 1609.34 / (156543.03 * math.cos(math.radians(lat)) / 2 ** z)
        for miles in RING_MILES:
            r = miles * per_mile
            if 30 < r < max(w, h):
                d.ellipse((w / 2 - r, h / 2 - r, w / 2 + r, h / 2 + r), outline=(70, 84, 90))
                d.text((w / 2 + 4, h / 2 - r + 3), f"{miles} mi", font=_font(12), fill=(130, 146, 152))
    return im


def _keep(path: Path, raw: bytes) -> None:
    """Beside it and moved into place, so nobody reads half a picture."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".part")
        part.write_bytes(raw)
        part.replace(path)
    except OSError as exc:
        log.info("radar picture not kept: %s", exc)


def _kept(path: Path) -> bytes | None:
    return path.read_bytes() if path.exists() else None


class WallRadar:
    def __init__(self, hub: Any, folder: Path):
        self.hub = hub
        self.pictures = folder / "wall"          # pruned with the radar's own tiles
        self.maps = folder.parent / "basemap"    # kept: the land doesn't move
        self._bases: dict[tuple[int, int, int, float, float], Image.Image] = {}
        self._gate = asyncio.Semaphore(AT_ONCE)
        self._locks: dict[Path, asyncio.Lock] = {}
        self._sizes_asked: dict[tuple[int, int], float] = {}     # of the map to move, and when
        self._over: tuple[datetime, tuple[float, float], float] | None = None    # the last scan read over the house
        self._reading: asyncio.Task[None] | None = None
        self._seen: tuple[float, tuple[float, float, dict[str, Any]]] | None = None

    async def _where(self) -> tuple[float, float, dict[str, Any]] | None:
        fc = self.hub.forecasts
        home = await fc.home()
        if not home:
            return None
        pt = await fc.nws_point(*home)
        country = "US" if pt else "DE" if fc.in_germany(*home) else "other"
        where = home[0], home[1], await fc.radar(country)
        self._seen = time.monotonic(), where
        return where

    def _lately(self) -> tuple[float, float, dict[str, Any]] | None:
        """The last answer while it is fresh, so a tablet never waits for the radar's list. Pictures say their time."""
        return self._seen[1] if self._seen and time.monotonic() - self._seen[0] < SEEN_S else None

    def _path(self, view: str, at: str, w: int, h: int, lat: float, lon: float) -> Path:
        return self.pictures / at / f"{view}-{w}x{h}-{lat:.3f},{lon:.3f}.jpg"

    async def loop(self, w: int, h: int, first: str = "near") -> dict[str, Any] | None:
        """The views a tablet can play, oldest scan first. None when the hub doesn't know where the house is."""
        where = self._lately() or await self._where()
        if where is None:
            return None
        stamps = [stamp(f["t"]) for f in where[2]["frames"]]
        order = sorted(VIEWS, key=lambda v: v != first)
        return {"ms": FRAME_MS, "hold_ms": HOLD_MS, "views": [
            {"name": VIEWS[v][0], "frames": [f"/v1/wall/radar/{v}/{s}/{w}x{h}.jpg" for s in stamps]} for v in order]}

    async def _all(self, reads: list[Any]) -> list[Any]:
        async def one(r: Any) -> Any:
            async with self._gate:
                return await r

        return await asyncio.gather(*(one(r) for r in reads))

    async def _map_tile(self, z: int, x: int, y: int) -> bytes:
        path = self.maps / str(z) / str(x) / f"{y}.jpg"
        if kept := _kept(path):
            return kept
        r = await self.hub.forecasts.client().get(BASE.format(z=z, x=x, y=y), timeout=8)
        r.raise_for_status()
        if not r.headers.get("content-type", "").startswith("image/"):
            raise ValueError("not a picture")
        _keep(path, r.content)
        return bytes(r.content)

    async def _base(self, z: int, cx: float, cy: float, w: int, h: int) -> tuple[Image.Image, bool]:
        """(the map, whether it is the real one)."""
        key = (z, w, h, cx, cy)
        if key in self._bases:
            return self._bases[key], True
        lat = place(cx, cy, z)[0]
        spots = covering(cx, cy, z, w, h)
        try:
            raws = await self._all([self._map_tile(z, x, y) for x, y, _, _ in spots])
            tiles = [(raw, s[2], s[3]) for raw, s in zip(raws, spots, strict=True)]
            im = await asyncio.to_thread(ground, tiles, w, h, lat, z)
        except Exception as exc:  # noqa: BLE001  the radar is worth showing without its map
            log.info("radar map: %s", type(exc).__name__)
            return ground([], w, h, lat, z), False
        while len(self._bases) >= KEEP_BASES:
            self._bases.pop(next(iter(self._bases)))
        self._bases[key] = im
        return im, True

    async def picture(self, view: str, at: str, w: int, h: int) -> bytes | None:
        """One picture, or None when that scan has passed or its radar didn't come: the tablet leaves it out rather than
        keep one with a hole in it."""
        if view not in VIEWS or not _size_ok(w, h):
            return None
        if (known := self._lately()) and any(stamp(f["t"]) == at for f in known[2]["frames"]) and \
                (kept := _kept(self._path(view, at, w, h, known[0], known[1]))):
            return kept
        where = await self._where()
        if where is None:
            return None
        lat, lon, radar = where
        frame = next((f for f in radar["frames"] if stamp(f["t"]) == at), None)
        if frame is None:
            return None
        path = self._path(view, at, w, h, lat, lon)
        lock = self._locks.setdefault(path, asyncio.Lock())
        try:
            async with lock:  # two tablets asking at once make one picture
                if kept := _kept(path):
                    return kept
                return await self._make(path, view, frame, radar, w, h, lat, lon)
        finally:
            if not lock.locked():
                self._locks.pop(path, None)

    async def _make(self, path: Path, view: str, frame: dict[str, Any], radar: dict[str, Any], w: int, h: int,
                    lat: float, lon: float) -> bytes | None:
        z = VIEWS[view][1]
        got = await self._parts(radar["provider"], frame["id"], z, *pixel(lat, lon, z), w, h)
        if got is None:
            return None
        base, real, tiles = got
        at = datetime.fromisoformat(frame["t"].replace("Z", "+00:00")).astimezone(self.hub.policy.tz)
        credit = radar["attribution"] + (" · Map: USGS" if real else "")
        when = clock(at.hour * 60 + at.minute)
        out = await asyncio.to_thread(draw, base, tiles, when, VIEWS[view][0], credit)
        if real:
            await asyncio.to_thread(_keep, path, out)
        return out

    async def _parts(self, provider: str, frame: str, z: int, cx: float, cy: float, w: int, h: int
                     ) -> tuple[Image.Image, bool, list[tuple[bytes, int, int]]] | None:
        """(the map, whether it is the real one, the rain's tiles), or None when some rain is missing."""
        spots = covering(cx, cy, z, w, h)
        (base, real), raws = await asyncio.gather(
            self._base(z, cx, cy, w, h),
            self._all([self.hub.forecasts.tile(provider, frame, z, x, y) for x, y, _, _ in spots]))
        if any(r is None for r in raws):
            return None
        return base, real, [(raw, s[2], s[3]) for raw, s in zip(raws, spots, strict=True)]

    # -- rain over the house -------------------------------------------------------
    async def over_home(self) -> dict[str, Any] | None:
        """How hard the newest scan says it rains at the house: `{inches: in 15 minutes, at: "1:10 am"}`. None without a
        fresh American scan: the forecast then stands alone. A tile waits only a moment for the read and has the last
        one meanwhile; `warm` keeps it ready."""
        if self._reading is None or self._reading.done():
            self._reading = asyncio.create_task(self._read_over_home())
        await asyncio.wait({self._reading}, timeout=OVER_HOME_WAIT_S)
        return self.last_over_home()

    def last_over_home(self) -> dict[str, Any] | None:
        """What [over_home] read last, without reading: for whoever can't wait."""
        if self._over is None or time.time() - self._over[0].timestamp() > OVER_HOME_OLD_S:
            return None
        at = self._over[0].astimezone(self.hub.policy.tz)
        return {"inches": self._over[2], "at": clock(at.hour * 60 + at.minute)}

    async def _read_over_home(self) -> None:
        try:
            where = self._lately() or await self._where()
            if where is None or where[2]["provider"] != "nexrad" or not where[2]["frames"]:
                return
            lat, lon, radar = where
            frame = radar["frames"][-1]
            t = datetime.fromisoformat(frame["t"].replace("Z", "+00:00"))
            if self._over and self._over[:2] == (t, (lat, lon)):
                return
            z = VIEWS["near"][1]        # the same pictures the radar tile is made of
            x, y = pixel(lat, lon, z)
            raw = await self.hub.forecasts.tile(radar["provider"], frame["id"], z, int(x // TILE), int(y // TILE))
            if raw is not None:
                dbz = await asyncio.to_thread(echo, raw, int(x % TILE), int(y % TILE))
                self._over = t, (lat, lon), inches(dbz)
        except Exception as exc:  # noqa: BLE001
            log.info("radar over the house: %s", type(exc).__name__)

    # -- the map to move ---------------------------------------------------------
    async def _ahead(self, provider: str) -> list[dict[str, Any]]:
        if provider != "nexrad":
            return []
        try:
            got: list[dict[str, Any]] = await self.hub.forecasts.radar_ahead()
            return got
        except Exception as exc:  # noqa: BLE001  the past is worth showing without the hours ahead
            log.info("radar ahead: %s", type(exc).__name__)
            return []

    async def map(self) -> dict[str, Any] | None:
        """What the tablet needs to move the radar and step through time. Places are parts of the whole web map, 0 to 1
        from the left and from the top, the same at every zoom."""
        where = self._lately() or await self._where()
        if where is None:
            return None
        lat, lon, radar = where
        ahead = await self._ahead(radar["provider"])
        x, y = pixel(lat, lon, 0)
        frames = []
        tz = self.hub.policy.tz
        for f, kind in [(f, "past") for f in radar["frames"] if not f.get("future")] + [(f, "ahead") for f in ahead]:
            t = datetime.fromisoformat(f["t"].replace("Z", "+00:00"))
            at = t.astimezone(tz)
            frames.append({"id": f["id"] if kind == "ahead" else stamp(f["t"]), "at": int(t.timestamp()), "kind": kind,
                           "label": clock(at.hour * 60 + at.minute)})
        if past := [f for f in frames if f["kind"] == "past"]:
            past[-1]["kind"] = "now"
        shapes = [{"name": a["event"], "tone": "alert" if a.get("level") == "warning" else "warn",
                   "points": [[round(v / TILE, 6) for v in pixel(la, lo, 0)] for lo, la in a["polygon"]]}
                  for a in self.hub.forecasts.cached_home_alerts() if a.get("polygon")]
        return {"home": [round(x / TILE, 6), round(y / TILE, 6)], "tile": TILE, "snap": SNAP, "step": STEP,
                "max": [MAX_W, MAX_H], "reach": round(miles_wide(REACH_MILES * 0.6, lat), 6),
                "zoom": {"min": ZOOM_MIN, "max": ZOOM_MAX, "start": ZOOM_START},
                "picture": "/v1/wall/radar/map/{id}/{z}/{x}/{y}/{w}x{h}.jpg", "frames": frames, "shapes": shapes,
                "ms": FRAME_MS, "hold_ms": HOLD_MS,
                "credit": radar["attribution"] + " · Map: USGS" + (" · Ahead: NOAA HRRR model" if ahead else "")}

    async def map_picture(self, at: str, z: int, x: int, y: int, w: int, h: int) -> bytes | None:
        """One picture of the map to move, with pixel (x, y) x SNAP of the whole web map in its middle."""
        if not ZOOM_MIN <= z <= ZOOM_MAX or not _size_ok(w, h):
            return None
        where = self._lately() or await self._where()
        if where is None:
            return None
        lat, lon, radar = where
        if miles((lat, lon), place(x * SNAP, y * SNAP, z)) > REACH_MILES:
            return None
        provider, frame = radar["provider"], next(
            (f["id"] for f in radar["frames"] if not f.get("future") and stamp(f["t"]) == at), None)
        if frame is None and any(f["id"] == at for f in await self._ahead(provider)):
            provider, frame = "hrrr", at
        if frame is None:
            return None
        self._sizes_asked[(w, h)] = time.monotonic()
        path = self.pictures / at / f"map-{z}-{x}-{y}-{w}x{h}.jpg"
        lock = self._locks.setdefault(path, asyncio.Lock())
        try:
            async with lock:
                if kept := _kept(path):
                    return kept
                got = await self._parts(provider, frame, z, x * SNAP, y * SNAP, w, h)
                if got is None:
                    return None
                # The rings of a missing map stand around the house, which is seldom the middle here.
                base = got[0] if got[1] else Image.new("RGB", (w, h), GROUND)
                out = await asyncio.to_thread(plain, base, got[2])
                if got[1]:
                    await asyncio.to_thread(_keep, path, out)
                return out
        finally:
            if not lock.locked():
                self._locks.pop(path, None)

    # -- ahead of time -----------------------------------------------------------
    def _in_use(self) -> bool:
        return self.hub.db.one("SELECT 1 FROM devices WHERE platform='android-wall' AND status='active' "
                               "AND last_seen_at > ?", (time.time() - IN_USE_S,)) is not None

    def _sizes(self) -> list[tuple[int, int]]:
        """The picture sizes of the radar tiles on every wall screen."""
        return sorted({picture_size(t) for screen in self.hub.wall.screens().values()
                       for part in (screen, screen.get("idle") or {}, *(screen.get("pages") or []))
                       for t in part.get("layout") or [] if t.get("tile") == "radar"})

    async def warm(self) -> int:
        """Makes the pictures no tablet has asked for yet, one at a time; how many it made."""
        if self._in_use():
            await self.over_home()
        if not self._in_use() or not (sizes := self._sizes()):
            return 0
        where = await self._where()
        if where is None:
            return 0
        made = 0
        for f in reversed(where[2]["frames"]):
            for w, h in sizes:
                for view in VIEWS:
                    at = stamp(f["t"])
                    if not self._path(view, at, w, h, where[0], where[1]).exists():
                        made += await self.picture(view, at, w, h) is not None
        return made + await self._warm_map()

    async def _warm_map(self) -> int:
        """The map to move as it opens, for the screens it was opened on in the last day."""
        sizes = [k for k, t in self._sizes_asked.items() if time.monotonic() - t < 86400]
        m = await self.map() if sizes else None
        if m is None:
            return 0
        made, z = 0, ZOOM_START
        x, y = (round(v * TILE * 2 ** z / SNAP) for v in m["home"])
        for f in sorted(m["frames"], key=lambda f: abs(f["at"] - time.time())):
            for w, h in sizes:
                asked = self._sizes_asked[(w, h)]
                if not (self.pictures / f["id"] / f"map-{z}-{x}-{y}-{w}x{h}.jpg").exists():
                    made += await self.map_picture(f["id"], z, x, y, w, h) is not None
                self._sizes_asked[(w, h)] = asked      # the hub's own reads don't count as asking
        return made

    async def run(self) -> None:
        while True:
            try:
                await self.warm()
            except Exception as exc:  # noqa: BLE001  a bad minute never stops the hub; a tablet can still ask
                log.info("wall radar ahead of time: %s", type(exc).__name__)
            await asyncio.sleep(WARM_S)
