"""The house in 3D on a wall tablet, lit as it really is (docs/wall-idle.md, "The house").

Dylan, Dec 24 2026: "Include the 3d models of the house on it in a very performant way. Be creative and novel in your
ideas. Think about how we can make someone go wow that's cool when they walk in".

The tablets are slow, so nothing is worked out in 3D on them. The rooms and the outside were drawn beforehand, one
picture per lamp, window and place of the sun (tools/wall_house.py, tools/wall_outside.py). Light adds up: laid over
each other, each as strong as that lamp really is, they are the room as it is now.

- The outside is put together here, into one picture whose address says what is in it. A tablet with an old app shows it
  as a photo, windows lit where lights are on.
- A room goes to the tablet as its picture in this daylight and one more per lamp, so the lamps can come up one by one
  as somebody walks in, and follow the real ones.

The outside is a real house, so its pictures are not in this repository: they live in the data folder
(`wall_house/outside/`). Without them the tablet shows the drawn seasons (hub/wallidle.py) and still opens its room.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import math
import re
import shutil
import threading
import time
from collections import OrderedDict
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops

from . import wallidle
from .config import data_dir
from .policy import Subject

log = logging.getLogger("hub.wallhouse")

ROOMS = Path(__file__).with_name("wall_house")
WARM = "#ffd29a"                    # a lamp that doesn't say its colour
HOOD = {"off": 0.0, "dim": 0.4, "high": 1.0}
EMPTY_S = 600                       # a room this long without movement: the next one is somebody walking in
AGAIN_S = 900                       # and a tablet makes a show of it no more often than this
KNOWN_S = 1800                      # a tablet that hasn't asked for this long isn't told
MOTION = {"motion", "occupancy", "presence"}
KEEP = 24
NAME_RE = re.compile(r"^(far|near\d|room-[a-z_]+)-(\d{1,2})-(\d{1,2}|n)-([0-4])-([0-9a-f]{1,8})-([0-9a-f]{6}|n)-([dst])"
                     r"\.([0-9a-f]{8})\.webp$")
LAMP_RE = re.compile(r"^lamp-([a-z_]+)-([a-z0-9_]+)\.([0-9a-f]{8})\.webp$")
Colour = tuple[float, float, float]
Row = dict[str, Any]

# How high the sun stands (degrees): the light of the whole sky on the house, the sky at the top and at the trees, and
# the sun's own colour. Between two rows everything is mixed.
SKY: list[tuple[float, Colour, Colour, Colour, Colour]] = [
    (-14, (.10, .135, .235), (.020, .035, .080), (.075, .110, .200), (0, 0, 0)),
    (-7, (.17, .19, .32), (.055, .085, .190), (.260, .200, .330), (0, 0, 0)),
    (-2, (.33, .31, .43), (.150, .195, .400), (.850, .520, .420), (.30, .12, .05)),
    (3, (.47, .44, .50), (.230, .340, .580), (.970, .710, .490), (1, .52, .26)),
    (10, (.62, .64, .69), (.300, .500, .740), (.850, .840, .790), (1, .78, .53)),
    (28, (.72, .77, .84), (.270, .510, .760), (.760, .870, .920), (1, .93, .82)),
    (90, (.76, .81, .87), (.230, .480, .750), (.740, .860, .930), (1, .97, .91)),
]
MOON: Colour = (.19, .23, .37)      # the least light in a room: with every lamp off it is still a room
STEP = 4                            # one picture for every so many degrees
DRAWING = "3"                       # goes up when `draw` puts the same pictures together differently: a new address


def by_day(high: float, dull: bool, least: float) -> float:
    """How strongly a lamp shows from the garden: all of it once the sun is down, and next to nothing at noon."""
    k = min(1.0, max(0.0, high / 20)) * (0.6 if dull else 1.0)
    return 1 - (1 - least) * k


def sun_at(when: datetime, lat: float, lon: float) -> tuple[float, float]:
    """Where the sun is: degrees round the compass and how high. Good to about half a degree, plenty for a shadow."""
    d = when.timestamp() / 86400 + 2440587.5 - 2451545.0
    g = math.radians((357.529 + 0.98560028 * d) % 360)
    long = math.radians((280.459 + 0.98564736 * d + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g)) % 360)
    tilt = math.radians(23.439 - 0.00000036 * d)
    up = math.asin(math.sin(tilt) * math.sin(long))
    across = math.atan2(math.cos(tilt) * math.sin(long), math.cos(long))
    here = math.radians((280.46061837 + 360.98564736629 * d + lon) % 360) - across
    at = math.radians(lat)
    high = math.asin(math.sin(at) * math.sin(up) + math.cos(at) * math.cos(up) * math.cos(here))
    turn = math.atan2(-math.sin(here), math.tan(up) * math.cos(at) - math.sin(at) * math.cos(here))
    return math.degrees(turn) % 360, math.degrees(high)


def _mixed(high: float) -> tuple[Colour, Colour, Colour, Colour]:
    lo = max((r for r in SKY if r[0] <= high), key=lambda r: r[0], default=SKY[0])
    hi = min((r for r in SKY if r[0] > high), key=lambda r: r[0], default=SKY[-1])
    k = 0.0 if hi[0] <= lo[0] else min(1.0, max(0.0, (high - lo[0]) / (hi[0] - lo[0])))
    a, b, c, d = (tuple(x * (1 - k) + y * k for x, y in zip(p, q, strict=True))
                  for p, q in zip(lo[1:], hi[1:], strict=True))
    return a, b, c, d  # type: ignore[return-value]


def nearest_sun(suns: list[Row], turn: float, high: float) -> int | None:
    """The drawn sun closest to the real one, or None when none is near enough to be true (the sun behind the house)."""
    def off(s: Row) -> float:
        a, b, c, d = (math.radians(v) for v in (turn, high, s["turn"], s["height"]))
        dot = math.sin(b) * math.sin(d) + math.cos(b) * math.cos(d) * math.cos(a - c)
        return math.degrees(math.acos(max(-1.0, min(1.0, dot))))
    best = min(range(len(suns)), key=lambda i: off(suns[i]), default=None)
    return best if best is not None and off(suns[best]) <= 32 else None


@lru_cache(maxsize=8)
def _meta(folder: Path, stamp: float) -> Row:
    f = next((p for p in (folder / "room.json", folder / "outside.json") if p.is_file()))
    body: Row = json.loads(f.read_text())
    digest = hashlib.sha256(DRAWING.encode())
    for p in sorted(folder.rglob("*.*")):
        digest.update(f"{p.relative_to(folder)}{p.stat().st_size}".encode())
        if p.suffix == ".webp" and p.parent == folder:
            digest.update(p.read_bytes())
    return {**body, "version": digest.hexdigest()[:8]}


def meta(folder: Path) -> Row | None:
    """What is in a folder of pictures, with a version that changes when they are drawn again."""
    for name in ("room.json", "outside.json"):
        f = folder / name
        if f.is_file():
            try:
                return _meta(folder, f.stat().st_mtime)
            except (OSError, ValueError) as exc:
                log.warning("the pictures in %s can't be read: %s", folder.name, type(exc).__name__)
    return None


def outside_folder() -> Path:
    return data_dir() / "wall_house" / "outside"


PICTURE_RE = re.compile(r"(?:near[0-9]/)?[a-z]+[0-9]{0,2}\.webp")
PICTURES, PICTURES_MOST = 200, 12_000_000


def _is_shape(shape: Any) -> bool:
    """Five lines across the picture, all as long, each value a part of its height (tools/wall_outside.py)."""
    if not isinstance(shape, dict) or set(shape) != {"trees", "roof", "foot", "far_bank", "near_bank"}:
        return False
    return len({len(v) for v in shape.values()}) == 1 and 12 <= len(shape["roof"]) <= 400 and \
        all(isinstance(y, (int, float)) and 0 <= y <= 1 for v in shape.values() for y in v)


def keep_outside(files: dict[str, str]) -> int:
    """Pictures of the real house stay in this hub's data folder, never in the repository. `files` is name to base64;
    all of them are checked before the old set gives way, so a bad upload changes nothing. Returns the bytes kept."""
    if not 1 < len(files) <= PICTURES or "outside.json" not in files:
        raise ValueError("outside.json and its pictures are needed")
    if bad := [n for n in files if n != "outside.json" and not PICTURE_RE.fullmatch(n)]:
        raise ValueError(f"not a picture of the house: {bad[0][:40]}")
    raw = {n: base64.b64decode(v, validate=True) for n, v in files.items()}
    if sum(map(len, raw.values())) > PICTURES_MOST:
        raise ValueError("the pictures are too large")
    info = json.loads(raw["outside.json"])
    if "shape" in info and not _is_shape(info["shape"]):
        raise ValueError("the shape of the house can't be read")
    needed = {"day.webp", *(f"{row['file']}.webp" for part in ("suns", "windows") for row in info[part])}
    if missing := needed - set(raw):
        raise ValueError(f"missing: {sorted(missing)[0]}")
    if any(not (v[:4] == b"RIFF" and v[8:12] == b"WEBP") for n, v in raw.items() if n != "outside.json"):
        raise ValueError("a picture isn't a WebP")
    folder = outside_folder()
    fresh, old = folder.with_name("outside.new"), folder.with_name("outside.old")
    for f in (fresh, old):
        shutil.rmtree(f, ignore_errors=True)
    for name, body in raw.items():
        (fresh / name).parent.mkdir(parents=True, exist_ok=True)
        (fresh / name).write_bytes(body)
    if folder.exists():
        folder.rename(old)
    fresh.rename(folder)
    shutil.rmtree(old, ignore_errors=True)
    return sum(map(len, raw.values()))


def forget_outside() -> bool:
    """Back to the drawn seasons."""
    folder = outside_folder()
    had = folder.exists()
    shutil.rmtree(folder, ignore_errors=True)
    return had


@lru_cache(maxsize=1)
def rooms() -> dict[str, Path]:
    """The rooms that were drawn: hub room id to folder."""
    out = {}
    for f in sorted(ROOMS.glob("*/room.json")):
        out[str(json.loads(f.read_text())["room"])] = f.parent
    return out


# ---------------------------------------------------------------- one picture out of many

def _bytes(c: Colour) -> tuple[int, int, int]:
    r, g, b = (round(min(1.0, max(0.0, v)) * 255) for v in c)
    return r, g, b


def _tint(im: Image.Image, c: Colour) -> Image.Image:
    flat = Image.new("RGB", im.size, _bytes(c))
    return ImageChops.multiply(im.convert("RGB"), flat)


def _hex(c: str) -> Colour:
    return int(c[0:2], 16) / 255, int(c[2:4], 16) / 255, int(c[4:6], 16) / 255


def _sky(size: tuple[int, int], top: Colour, low: Colour) -> Image.Image:
    a, b = (Image.new("RGB", size, _bytes(c)) for c in (top, low))
    # the trees begin a third of the way down: the glow sits on them
    slope = Image.linear_gradient("L").resize((size[0], max(2, int(size[1] * 0.42))), Image.Resampling.BILINEAR)
    mask = Image.new("L", size, 255)
    mask.paste(slope, (0, 0))
    return Image.composite(b, a, mask)


def _nearer(im: Image.Image, at: list[float], times: float, size: tuple[int, int]) -> Image.Image:
    """The part of the wider view the longer lens sees: soft, which is all the light of a lamp further off needs."""
    w, h = im.width / times, im.height / times
    x, y = at[0] * im.width - w / 2, at[1] * im.height - h / 2
    return im.convert("RGB").transform(size, Image.Transform.EXTENT, (x, y, x + w, y + h), Image.Resampling.BICUBIC)


def _soft_edge(size: tuple[int, int]) -> Image.Image:
    across, down = (Image.new("L", (n, 1)) for n in size)
    for line, n in ((across, size[0]), (down, size[1])):
        edge = n * 0.06
        line.putdata([round(255 * min(1.0, i / edge, (n - 1 - i) / edge)) for i in range(n)])
    return ImageChops.multiply(across.resize(size), down.rotate(90, expand=True).resize(size))


def draw(name: str) -> bytes | None:
    """The picture an address asks for. Everything in it is in the address, so any hub can draw it at any time."""
    m = NAME_RE.match(name)
    if not m:
        return None
    what, tone, sun, bright, lit, eaves, kind = m[1], int(m[2]), m[3], int(m[4]), int(m[5], 16), m[6], m[7]
    room = what.startswith("room-")
    folder = ROOMS / what[5:] if room else outside_folder()
    info = meta(folder)
    if info is None or info["version"] != m[8]:
        return None
    part = folder if room or what == "far" else folder / what
    close = next((f["at"] for f in info["fly"] if f["folder"] == what), None) if not room else None
    snow = kind == "s" and (part / "snow.webp").is_file()
    base = part / ("snow.webp" if snow else "day.webp")
    if not base.is_file():
        return None
    sky, top, low, ray = _mixed(tone * STEP - 14)
    if kind != "d":                 # under cloud the sky is one soft grey, and there is no sun to see
        grey = sum(low) / 3
        top = tuple(v * 0.35 + grey * 0.62 for v in top)  # type: ignore[assignment]
        low = tuple(v * 0.3 + grey * 0.66 for v in low)  # type: ignore[assignment]
    if room:                        # indoors the night is darker than the garden, but never black
        sky = tuple(max(v * (0.62 if v < 0.45 else 1.2), m) for v, m in zip(sky, MOON, strict=True))  # type: ignore[assignment]
    day = Image.open(base).convert("RGBA")
    out = _tint(day, sky)

    def add(file: str, colour: Colour) -> None:
        nonlocal out
        if (part / file).is_file():
            out = ImageChops.screen(out, _tint(Image.open(part / file), colour))
        elif close and (folder / file).is_file():
            wider = _nearer(Image.open(folder / file), close, info["closer"], out.size)
            out = ImageChops.screen(out, _tint(wider, colour))
    if sun != "n" and bright:
        add(f"sun{int(sun)}.webp", tuple(v * bright / 4 for v in ray))  # type: ignore[arg-type]
    if not room:
        high = tone * STEP - 14
        warm, trim = (tuple(v * by_day(high, kind != "d", least) for v in _hex(c))
                      for c, least in ((WARM[1:], 0.3), (eaves if eaves != "n" else "000000", 0.12)))
        for i, _ in enumerate(info["windows"]):
            if lit >> i & 1:
                add(f"w{i}.webp", warm)  # type: ignore[arg-type]
        if eaves != "n":
            add("eaves.webp", trim)  # type: ignore[arg-type]
        back = _sky(day.size, top, low)
        back.paste(out, (0, 0), day.getchannel("A"))
        out = back
        if close:                   # it lies over the wider view for a moment: no edge may show
            out.putalpha(_soft_edge(out.size))
    else:
        out.putalpha(day.getchannel("A"))
    buf = io.BytesIO()
    out.save(buf, "WEBP", quality=84, method=2)
    return buf.getvalue()


class Drawn:
    """The last few pictures put together. A change of light asks for the same one from every tablet at once."""

    def __init__(self) -> None:
        self._had: OrderedDict[str, bytes] = OrderedDict()
        self._one = threading.Lock()

    def get(self, name: str) -> bytes | None:
        with self._one:
            if name in self._had:
                self._had.move_to_end(name)
                return self._had[name]
            try:
                got = draw(name)
            except (OSError, ValueError) as exc:
                log.warning("couldn't put %s together: %s", name.split("-")[0], type(exc).__name__)
                return None
            if got:
                self._had[name] = got
                while len(self._had) > KEEP:
                    self._had.popitem(last=False)
            return got


def lamp_file(name: str) -> Path | None:
    m = LAMP_RE.match(name)
    f = ROOMS / m[1] / f"{m[2]}.webp" if m else None
    return f if f and f.is_file() else None


# ---------------------------------------------------------------- the house as it is now

class WallHouse:
    def __init__(self, hub: Any):
        self.hub = hub
        self.drawn = Drawn()
        self._asked: dict[str, tuple[str | None, float]] = {}   # tablet: its room, and when it last asked
        self._moved: dict[str, float] = {}                      # room: when somebody last moved in it
        self._eaves: tuple[float, str | None] = (0.0, None)

    # ------------------------------------------------------------ light

    def _place(self) -> tuple[float, float] | None:
        cfg = self.hub.config.smart
        if cfg.latitude is not None and cfg.longitude is not None:
            return cfg.latitude, cfg.longitude
        at = self.hub.smart.weather._latlon      # Home Assistant's, once the forecast has been read
        return (float(at[0]), float(at[1])) if at else None

    def sky(self) -> Row:
        """The sun and the weather, coarse enough that the picture changes a few times an hour, not every minute."""
        now = wallidle.clock(self.hub)
        here = self._place()
        if here:
            turn, high = sun_at(now, *here)
        else:                       # no forecast yet: a plain day from six to half past six
            k = (now.hour * 60 + now.minute - 360) / 750
            turn, high = 90 + 180 * k, 40 * math.sin(math.pi * k) if -0.2 < k < 1.2 else -14
        data = self.hub.smart.weather.data or {}
        clouds = data.get("clouds")
        said = f"{data.get('symbol') or ''} {data.get('condition') or ''}".lower()
        cover = clouds if isinstance(clouds, (int, float)) else 0
        kind = "s" if "snow" in said else "t" if cover > 80 else "d"
        bright = 0 if kind != "d" or high < -1 else max(1, round(4 - cover / 28))
        tone = max(0, min(26, round((high + 14) / STEP)))
        return {"turn": turn, "high": high, "tone": tone, "kind": kind, "bright": bright}

    def _lit(self, room: str) -> bool:
        """A light on in the room behind a window. The hub's room ids differ per house, so a name in it is enough."""
        home = self.hub.home
        want = room.lower()
        for eid, area in home.entity_area.items():
            if not eid.startswith("light.") or home.camera_light(eid):
                continue
            if (home.states.get(eid) or {}).get("state") != "on":
                continue
            name = str((home.areas.get(area) or {}).get("name") or "").lower()
            if area == want or want in name.replace("'s", "").split() or want == name.replace(" ", "_"):
                return True
        return False

    def outside(self, room: str | None = None) -> Row | None:
        """The house from the garden now, and closer to this room's window when there is one to fly to."""
        info = meta(outside_folder())
        if info is None:
            return None
        sky = self.sky()
        sun = nearest_sun(info["suns"], sky["turn"], sky["high"]) if sky["bright"] else None
        lit = sum(1 << i for i, w in enumerate(info["windows"]) if w.get("room") and self._lit(str(w["room"])))
        eaves = self._eaves[1]

        def name(what: str) -> str:
            return (f"/v1/wall/house/{what}-{sky['tone']}-{'n' if sun is None else sun}-{sky['bright']}-{lit:x}-"
                    f"{eaves or 'n'}-{sky['kind']}.{info['version']}.webp")
        out: Row = {"picture": name("far")}
        if info.get("shape"):       # where the roofs, the lawn and the creek are: the clock and the words fit to them
            out["shape"] = info["shape"]
        fly = next((f for f in info["fly"] if room and f.get("room") and f["room"] in (room, *room.split("_"))), None) \
            or next((f for f in info["fly"] if f.get("room") == "entry"), None)
        if fly:
            out["closer"] = {"picture": name(str(fly["folder"])), "at": fly["at"], "times": info["closer"]}
        return out

    # ------------------------------------------------------------ a room and its lamps

    def _level(self, eid: str, s: Subject) -> tuple[float, str | None] | None:
        """How bright a lamp is, 0 to 1, and its colour. None for one this caller can't see or that doesn't answer."""
        d = self.hub.home.device(eid, s)
        raw = (self.hub.home.states.get(eid) or {}).get("state")
        if d is None or raw in (None, "unavailable", "unknown"):
            return None
        st = d.get("state") or {}
        if eid.startswith("select."):
            return HOOD.get(str(raw).lower(), 0.0), None
        if eid.startswith("media_player."):
            return (1.0 if raw not in ("off", "standby") else 0.0), None
        if not st.get("on"):
            return 0.0, None
        colour = st.get("color")
        return max(0.08, float(st.get("brightness") or 100) / 100), colour if isinstance(colour, str) else None

    def room(self, s: Subject, room: str) -> Row | None:
        folder = rooms().get(room)
        info = meta(folder) if folder else None
        if folder is None or info is None:
            return None
        sky = self.sky()
        faces = info.get("windows")
        sun = None
        if sky["bright"] and faces is not None:
            sun = nearest_sun(info["suns"], sky["turn"] - float(faces), sky["high"])
        lamps = []
        for lamp in info["lamps"]:
            got = [(e, v) for e in lamp.get("entities") or [] if (v := self._level(e, s)) is not None]
            level = sum(v[0] for _, v in got) / len(got) if got else 0.0
            row = {"id": lamp["lamp"], "name": lamp["label"], "at": lamp["at"], "level": round(level, 2),
                   "color": next((v[1] for _, v in got if v[1]), None) or WARM,
                   "picture": f"/v1/wall/house/lamp-{folder.name}-{lamp['lamp']}.{info['version']}.webp"}
            switch = [e for e, _ in got if e.startswith("light.")]
            if switch:
                row["switch"] = switch
            if got:                 # a lamp the hub knows nothing about stays dark, and isn't sent
                lamps.append(row)
        name = (self.hub.home.areas.get(room) or {}).get("name") or room.replace("_", " ").capitalize()
        ref = f"map:{room}"
        return {"id": room, "name": name, "lamps": lamps,
                "picture": (f"/v1/wall/house/room-{folder.name}-{sky['tone']}-{'n' if sun is None else sun}-"
                            f"{sky['bright']}-0-n-{sky['kind'] if sky['kind'] != 's' else 't'}.{info['version']}.webp"),
                **({"open": ref} if self.hub.wall_pages.may_open(s, ref) else {})}

    # ------------------------------------------------------------ what a tablet gets

    async def body(self, s: Subject, device_id: str | None, screen: Row, line: Row | None = None) -> Row:
        from .wallscreens import _slug

        await self._look_at_eaves()
        # A screen may name its room in words ("Basement Main Room"); what is drawn goes by the room's id.
        mine = [_slug(str(a)) for a in (screen.get("room"), *s.areas) if a]
        room = next((a for a in mine if a in rooms()), mine[0] if mine else None)
        if device_id:
            self._asked[device_id] = (room, time.time())
        hour = wallidle.clock(self.hub).hour
        hello = "Good morning" if 4 <= hour < 12 else "Good afternoon" if 12 <= hour < 17 else "Good evening"
        out: Row = {"hello": hello, "again_s": AGAIN_S, "empty_s": EMPTY_S, "arrive": not self.quiet(screen)}
        if seen := self.outside(room):
            out["outside"] = seen
        if room and (inside := self.room(s, room)):
            out["room"] = inside
        if line:
            out["line"] = line
        return out

    def quiet(self, screen: Row) -> bool:
        """No show at night: the screen's own night, else the house's quiet hours."""
        return wallidle.covers(wallidle.night_window(self.hub, screen), wallidle.clock(self.hub))

    async def _look_at_eaves(self) -> None:
        """The lights along the roof, once a minute at most. Not knowing means off."""
        at, was = self._eaves
        if time.time() - at < 60:
            return
        self._eaves = (time.time(), was)
        sp = self.hub.show_player
        if not sp.enabled:
            return
        try:
            self._eaves = (time.time(), eaves_colour(await sp.get_json("/status")))
        except Exception as exc:  # noqa: BLE001  the show player being off never costs the picture
            log.info("no word from the holiday lights: %s", type(exc).__name__)
            self._eaves = (time.time(), None)

    # ------------------------------------------------------------ what happens

    def note(self, eids: list[str] | set[str]) -> None:
        """Something in the house changed: a lamp a tablet is drawing, or somebody moving in a tablet's room."""
        now = time.time()
        asked = {d: room for d, (room, at) in self._asked.items() if now - at < KNOWN_S}
        if not asked:
            return
        home = self.hub.home
        lights, walked = False, set()
        for eid in eids:
            if eid.startswith("light."):
                lights = True
            elif eid.startswith("binary_sensor."):
                st = home.states.get(eid) or {}
                room = home.entity_area.get(eid)
                if room and st.get("state") == "on" and (st.get("attributes") or {}).get("device_class") in MOTION:
                    if now - self._moved.get(room, 0.0) > EMPTY_S:
                        walked.add(room)
                    self._moved[room] = now
            elif eid.startswith(("select.", "media_player.", "switch.")):
                lights = lights or eid in _drawn_entities()
        for device, room in asked.items():
            # Only the tablet in that room hears of it: who moves where is nobody else's business.
            if room in walked:
                self.hub.bus.publish({"type": "wall_arrive", "data": {}}, device_id=device)
            if lights:
                self.hub.bus.publish({"type": "wall_house", "data": {}}, device_id=device)


@lru_cache(maxsize=1)
def _drawn_entities() -> frozenset[str]:
    lamps = [lamp for f in rooms().values() for lamp in (meta(f) or {}).get("lamps", [])]
    return frozenset(e for lamp in lamps for e in lamp.get("entities") or [])


def eaves_colour(status: Any) -> str | None:
    """The colour of the lights along the roof from the show player's own words, or None when they are off."""
    if not isinstance(status, dict):
        return None
    look = str(status.get("look") or "off").lower()
    return "ffd9a0" if status.get("running") or look != "off" else None
