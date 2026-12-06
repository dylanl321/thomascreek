"""The Christmas tree: a WLED controller with one strand per output (Dec 2026).

The hub decides what the house app shows: the quick buttons, the vibes, the colours, a short list of effects with
friendly names, and the controller's saved presets. The app draws that list and sends back ids. The hub turns ids
into WLED's own effect and palette numbers (read from the controller, so a firmware update can't shift them).

Every strand starts at the bottom of the tree and spirals up, so LED order is bottom to top: an effect that runs
from the first LED to the last climbs the tree, and the same effect reversed falls from the top. Each output gets
its own WLED segment, so a look can go to one strand or both.

A light show that streams to the tree (E1.31/DDP from the show player) wins while it plays; the body says so and
the app shows a line rather than fighting it.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import re
import time
from typing import Any

from .adapters.base import Adapter, AdapterError
from .config import TreeLightsConfig

log = logging.getLogger("hub.tree")

LAYOUT_TTL_S = 600.0
STATE_TTL_S = 2.0
PRESETS_TTL_S = 30.0

# -- the menu the app draws -------------------------------------------------------------------------------------
WARM = [255, 147, 41, 0]
BRIGHT_WHITE = [255, 190, 120, 255]  # RGBW strands: the white LEDs plus a warm tint from the colour ones
OFF = [0, 0, 0, 0]

COLORS: list[dict[str, Any]] = [
    {"id": "warm", "name": "Warm white", "rgbw": WARM},
    {"id": "white", "name": "Bright white", "rgbw": BRIGHT_WHITE},
    {"id": "red", "name": "Red", "rgbw": [255, 0, 0, 0]},
    {"id": "green", "name": "Green", "rgbw": [0, 200, 20, 0]},
    {"id": "blue", "name": "Blue", "rgbw": [0, 40, 255, 0]},
    {"id": "gold", "name": "Gold", "rgbw": [255, 120, 0, 0]},
    {"id": "orange", "name": "Orange", "rgbw": [255, 60, 0, 0]},
    {"id": "purple", "name": "Purple", "rgbw": [120, 0, 255, 0]},
    {"id": "pink", "name": "Pink", "rgbw": [255, 20, 90, 0]},
    {"id": "ice", "name": "Icy blue", "rgbw": [60, 160, 255, 0]},
]
COLOR_BY_ID = {c["id"]: c for c in COLORS}

# (id, name the app shows, WLED effect name, group, climbs: runs bottom to top so it has a direction)
EFFECTS: list[tuple[str, str, str, str, bool]] = [
    ("solid", "Steady", "Solid", "Still", False),
    ("bulbs", "Bulb colors", "Colorful", "Still", True),
    ("bands", "Palette bands", "Palette", "Still", True),
    ("twinkle", "Twinkle", "Twinklefox", "Twinkle", False),
    ("twinkle_cat", "Soft twinkle", "Twinklecat", "Twinkle", False),
    ("color_twinkle", "Color twinkle", "Colortwinkles", "Twinkle", False),
    ("twinkle_up", "Twinkle on", "Twinkleup", "Twinkle", False),
    ("fairy", "Fairy lights", "Fairy", "Twinkle", False),
    ("sparkle", "Sparkle", "Sparkle", "Twinkle", False),
    ("glitter", "Glitter", "Glitter", "Twinkle", False),
    ("fill_up", "Fill up", "Wipe", "Climb the tree", True),
    ("sweep", "Rising sweep", "Sweep", "Climb the tree", True),
    ("stripes", "Spiral stripes", "Running", "Climb the tree", True),
    ("rainbow", "Rainbow climb", "Rainbow", "Climb the tree", True),
    ("meteor", "Shooting star", "Meteor", "Climb the tree", True),
    ("rockets", "Rockets", "Fireworks 1D", "Climb the tree", True),
    ("drip", "Drip", "Drip", "Climb the tree", True),
    ("firefly", "Firefly", "Sinelon", "Climb the tree", True),
    ("chase", "Chase", "Theater", "Climb the tree", True),
    ("breathe", "Breathe", "Breathe", "Glow", False),
    ("candle", "Candlelight", "Candle Multi", "Glow", False),
    ("fire", "Fire", "Fire 2012", "Glow", True),
    ("aurora", "Northern lights", "Aurora", "Glow", False),
    ("waves", "Color waves", "Colorwaves", "Glow", True),
    ("ocean", "Ocean", "Pacifica", "Glow", True),
    ("cycle", "Color cycle", "Colorloop", "Glow", False),
    ("drift", "Color drift", "Pride 2015", "Glow", True),
    ("fireworks", "Fireworks", "Fireworks", "Party", False),
    ("ripple", "Ripple", "Ripple", "Party", False),
    ("juggle", "Juggle", "Juggle", "Party", True),
    ("popcorn", "Popcorn", "Popcorn", "Party", True),
]
EFFECT_BY_ID = {e[0]: e for e in EFFECTS}

# (id, name the app shows, WLED palette name)
PALETTES: list[tuple[str, str, str]] = [
    ("colors", "My colors", "* Colors 1&2"),
    ("classic", "Classic C9", "C9"),
    ("classic_new", "Classic bright", "C9 New"),
    ("christmas", "Christmas", "C9 2"),
    ("party", "Party", "Party"),
    ("rainbow", "Rainbow", "Rainbow"),
    ("candy", "Candy", "Candy"),
    ("fire", "Fire", "Fire"),
    ("icefire", "Ice and fire", "Icefire"),
    ("ocean", "Ocean", "Ocean"),
    ("forest", "Forest", "Forest"),
    ("aurora", "Aurora", "Aurora"),
    ("sunset", "Sunset", "Sunset"),
    ("pastel", "Pastel", "Pastel"),
]
PALETTE_BY_ID = {p[0]: p for p in PALETTES}


# Effects that draw only their palette: a color picked on one of them switches to a steady color.
PALETTE_ONLY = ("Colorful", "Palette", "Rainbow", "Colorloop", "Aurora")


def _look(effect: str, palette: str | None = None, colors: list[list[int]] | None = None, speed: int = 128,
          size: int = 128, down: bool = False) -> dict[str, Any]:
    return {"effect": effect, "palette": palette, "colors": colors, "sx": speed, "ix": size, "down": down}


# A vibe is a look for each output ("*" for both). The pebbles and the C9s can do different things.
VIBES: list[dict[str, Any]] = [
    {"id": "classic", "name": "Classic", "symbol": "sparkles", "detail": "Old-fashioned bulb colors, holding still",
     "swatch": ["#FF0000", "#EEBB00", "#00EE00", "#0077CC"], "looks": {"*": _look("bulbs", speed=0)}},
    # Dylan's own two looks (Dec 6 2026): his "Fairy" preset and the slow drift he had on the tree, both in the
    # C9 2 palette at a quarter brightness.
    {"id": "classic_fairy", "name": "Classic fairy", "symbol": "sparkles.rectangle.stack",
     "detail": "Old bulb colors with a slow fairy-light shimmer",
     "swatch": ["#B80400", "#902C02", "#046002", "#070758"],
     "brightness": 25, "looks": {"*": _look("fairy", "christmas", [WARM], speed=28, size=128)}},
    {"id": "classic_glow", "name": "Classic glow", "symbol": "light.recessed",
     "detail": "Old bulb colors drifting slowly around the tree",
     "swatch": ["#B80400", "#902C02", "#046002", "#070758"],
     "brightness": 25, "looks": {"*": _look("drift", "christmas", [WARM], speed=7, size=128)}},
    {"id": "twinkle", "name": "Twinkle", "symbol": "sparkle", "detail": "Pebbles twinkle, the big bulbs stay steady",
     "swatch": ["#B80400", "#902C02", "#046002", "#070758"],
     "looks": {"pebbles": _look("twinkle", "classic_new", speed=100, size=170), "c9": _look("bulbs", speed=0)}},
    {"id": "warm", "name": "Warm white", "symbol": "lightbulb.fill", "detail": "Soft white, like old incandescents",
     "swatch": ["#FF9329"], "looks": {"*": _look("solid", colors=[WARM])}},
    {"id": "candy_cane", "name": "Candy cane", "symbol": "arrow.up.right",
     "detail": "Red and white stripes climbing the spiral",
     "swatch": ["#FF0000", "#FFFFFF"],
     "looks": {"*": _look("stripes", "colors", [[255, 0, 0, 0], [255, 190, 120, 200]], speed=60, size=200)}},
    {"id": "rising", "name": "Rising glow", "symbol": "arrow.up",
     "detail": "Red then green fills the tree from the bottom up",
     "swatch": ["#FF0000", "#00C814"],
     "looks": {"*": _look("fill_up", colors=[[255, 0, 0, 0], [0, 200, 20, 0]], speed=90)}},
    {"id": "snowfall", "name": "Snowfall", "symbol": "snowflake",
     "detail": "White flakes falling from the top over icy blue",
     "swatch": ["#FFFFFF", "#3CA0FF"],
     "looks": {"pebbles": _look("meteor", colors=[[255, 255, 255, 255], [0, 0, 0, 0]], speed=110, size=140, down=True),
               "c9": _look("solid", colors=[[60, 160, 255, 0]])}},
    {"id": "fireside", "name": "Fireside", "symbol": "flame.fill", "detail": "Flickering candle glow",
     "swatch": ["#FF6E14", "#FF9329"],
     "looks": {"*": _look("candle", colors=[[255, 100, 10, 0], [40, 10, 0, 0]], speed=90, size=120)}},
    {"id": "frosty", "name": "Frosty", "symbol": "thermometer.snowflake", "detail": "White and icy blue twinkles",
     "swatch": ["#FFFFFF", "#3CA0FF"],
     "looks": {"*": _look("color_twinkle", "colors", [[255, 255, 255, 120], [30, 120, 255, 0]], speed=90, size=150)}},
    {"id": "rainbow", "name": "Rainbow climb", "symbol": "rainbow", "detail": "A rainbow winding up the tree",
     "swatch": ["#FF0000", "#FFDD00", "#00DD00", "#0066FF", "#8800FF"],
     "looks": {"*": _look("rainbow", speed=90, size=160)}},
    {"id": "rockets", "name": "Rockets", "symbol": "fireworks",
     "detail": "Rockets launch up the pebbles, the big bulbs twinkle",
     "swatch": ["#FFD000", "#FF3000", "#00A0FF"],
     "looks": {"pebbles": _look("rockets", "party", speed=140, size=160),
               "c9": _look("twinkle_cat", "classic", speed=90, size=120)}},
    {"id": "aurora", "name": "Northern lights", "symbol": "wind", "detail": "Slow green and purple curtains",
     "swatch": ["#00FF80", "#6000FF"], "looks": {"*": _look("aurora", "aurora", speed=90, size=140)}},
    {"id": "bedtime", "name": "Bedtime", "symbol": "moon.stars.fill", "detail": "A dim, slow warm breath",
     "swatch": ["#FF9329"], "brightness": 25, "looks": {"*": _look("breathe", colors=[WARM], speed=20)}},
]
VIBE_BY_ID = {v["id"]: v for v in VIBES}

QUICK = [
    {"id": "on", "name": "On", "symbol": "power"},
    {"id": "off", "name": "Off", "symbol": "power.dotted"},
    {"id": "warm", "name": "Warm white", "symbol": "lightbulb.fill"},
    {"id": "classic", "name": "Classic", "symbol": "sparkles"},
    {"id": "twinkle", "name": "Twinkle", "symbol": "sparkle"},
    {"id": "dim", "name": "Dim", "symbol": "sun.min.fill"},
    {"id": "bright", "name": "Bright", "symbol": "sun.max.fill"},
]


class TreeError(Exception):
    def __init__(self, status: int, error: str, message: str):
        super().__init__(message)
        self.status, self.error, self.message = status, error, message


def hexcolor(rgbw: list[int] | None) -> str | None:
    if not rgbw or len(rgbw) < 3:
        return None
    r, g, b = (max(0, min(255, int(x))) for x in rgbw[:3])
    w = int(rgbw[3]) if len(rgbw) > 3 else 0
    # White LEDs read as a warm white on the swatch.
    r, g, b = (min(255, r + w), min(255, g + w * 3 // 4), min(255, b + w // 2))
    return f"#{r:02X}{g:02X}{b:02X}"


def parse_hex(value: str) -> list[int]:
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", value.strip())
    if not m:
        raise TreeError(400, "bad_color", "Pick a color")
    v = m.group(1)
    r, g, b = int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)
    # A pure white from the picker uses the strands' white LEDs.
    if r > 240 and g > 240 and b > 240:
        return list(BRIGHT_WHITE)
    return [r, g, b, 0]


def pct(v: int | None) -> int | None:
    return None if v is None else round(max(0, min(255, int(v))) * 100 / 255)


def from_pct(v: int) -> int:
    return max(0, min(255, round(int(v) * 255 / 100)))


def outputs_from_cfg(cfg_json: dict[str, Any], names: list[dict[str, str]]) -> list[dict[str, Any]]:
    """The controller's LED buses, in order, with the names the hub was given (bottom to top on each)."""
    buses = (((cfg_json.get("hw") or {}).get("led") or {}).get("ins")) or []
    out = []
    for i, b in enumerate(buses):
        start, n = int(b.get("start", 0)), int(b.get("len", 0))
        if n <= 0:
            continue
        name = names[i] if i < len(names) else {"id": f"output{i + 1}", "name": f"Output {i + 1}"}
        out.append({"id": name["id"], "name": name["name"], "start": start, "stop": start + n, "leds": n})
    return out


def split_segments(state: dict[str, Any], outputs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Segment changes that give each output its own segment (id = output index), carrying over the look each
    part of the tree has now so nothing visibly changes. Empty when the segments already match."""
    segs = [s for s in state.get("seg") or [] if isinstance(s, dict)]
    want = [(i, o["start"], o["stop"]) for i, o in enumerate(outputs)]
    if sorted((s.get("id", 0), s.get("start"), s.get("stop")) for s in segs) == want:
        return []
    changes: list[dict[str, Any]] = []
    for i, o in enumerate(outputs):
        src = next((s for s in segs if s.get("start", 0) <= o["start"] < s.get("stop", 0)), segs[0] if segs else {})
        seg: dict[str, Any] = {"id": i, "start": o["start"], "stop": o["stop"], "n": o["name"]}
        for k in ("on", "bri", "col", "fx", "sx", "ix", "pal", "rev", "c1", "c2", "c3"):
            if k in src:
                seg[k] = copy.deepcopy(src[k])
        changes.append(seg)
    for s in segs:
        if s.get("id", 0) >= len(outputs):
            changes.append({"id": s["id"], "stop": 0})
    return changes


def _seg_for(state: dict[str, Any], o: dict[str, Any]) -> dict[str, Any]:
    segs = [s for s in state.get("seg") or [] if isinstance(s, dict)]
    exact = next((s for s in segs if s.get("start") == o["start"] and s.get("stop") == o["stop"]), None)
    if exact:
        return exact
    return next((s for s in segs if s.get("start", 0) <= o["start"] < s.get("stop", 0)), {})


class TreeLights(Adapter):
    """The tree's WLED controller, and the menu the house app draws for it."""

    name = "tree_lights"
    title = "Christmas tree"
    ping_path = "/json/info"
    cfg: TreeLightsConfig

    def __init__(self, cfg: TreeLightsConfig, vault: Any):
        super().__init__(cfg, vault)
        self._layout: tuple[float, list[dict[str, Any]]] = (0.0, [])
        self._fx: tuple[float, list[str], list[str]] = (0.0, [], [])
        self._si: tuple[float, dict[str, Any]] = (0.0, {})
        self._presets: tuple[float, list[dict[str, Any]]] = (0.0, [])
        self._lock = asyncio.Lock()
        # The vibe last picked here, until something else changes the look.
        self.vibe: str | None = None
        self.summary: str | None = None

    # -- reading the controller -----------------------------------------------------------------------------
    async def layout(self) -> list[dict[str, Any]]:
        at, outs = self._layout
        if outs and time.time() - at < LAYOUT_TTL_S:
            return outs
        cfg = await self.get_json("/json/cfg")
        outs = outputs_from_cfg(cfg, [o.model_dump() for o in self.cfg.outputs])
        if not outs:
            raise TreeError(503, "no_outputs", "The tree's controller has no lights set up")
        self._layout = (time.time(), outs)
        return outs

    async def names(self) -> tuple[list[str], list[str]]:
        at, fx, pal = self._fx
        if fx and time.time() - at < LAYOUT_TTL_S:
            return fx, pal
        fx = await self.get_json("/json/eff")
        pal = await self.get_json("/json/pal")
        self._fx = (time.time(), list(fx), list(pal))
        return self._fx[1], self._fx[2]

    async def state_info(self, fresh: bool = False) -> dict[str, Any]:
        at, si = self._si
        if si and not fresh and time.time() - at < STATE_TTL_S:
            return si
        si = await self.get_json("/json/si")
        self._si = (time.time(), si)
        return si

    async def ping(self) -> None:
        """The hub's regular check also keeps the outputs and the effect names warm, so a tap never waits for them."""
        await super().ping()
        await self.layout()
        await self.names()

    async def presets(self, fresh: bool = False) -> list[dict[str, Any]]:
        at, cached = self._presets
        if not fresh and at and time.time() - at < PRESETS_TTL_S:
            return cached
        raw = await self.get_json("/presets.json")
        out: list[dict[str, Any]] = []
        for k, v in (raw or {}).items():
            if not str(k).isdigit() or int(k) == 0 or not isinstance(v, dict) or not v:
                continue
            if "playlist" in v:
                continue
            out.append({"id": int(k), "name": str(v.get("n") or f"Preset {k}")[:40]})
        out.sort(key=lambda p: p["id"])
        self._presets = (time.time(), out)
        return out

    async def _post(self, body: dict[str, Any]) -> None:
        """One write. WLED answers with its new state ("v"), which becomes the cached state, so the body sent back
        to the app needs no second read."""
        resp = await self.request("POST", "/json/state", json={**body, "v": True})
        try:
            new = resp.json()
        except ValueError:
            new = None
        at, si = self._si
        if isinstance(new, dict) and "seg" in new and si:
            self._si = (time.time(), {**si, "state": new})
        else:
            self._si = (0.0, {})
        if {"psave", "pdel"} & body.keys():
            self._presets = (0.0, [])

    # -- the body the app draws -----------------------------------------------------------------------------
    async def view(self, *, can_save: bool) -> dict[str, Any]:
        outs = await self.layout()
        si, (fx, pal), presets = await asyncio.gather(self.state_info(), self.names(), self.presets())
        st, info = si.get("state") or {}, si.get("info") or {}
        fx_name = {i: n for i, n in enumerate(fx)}
        pal_name = {i: n for i, n in enumerate(pal)}
        fx_friendly = {e[2]: (e[0], e[1]) for e in EFFECTS}
        pal_friendly = {p[2]: (p[0], p[1]) for p in PALETTES}
        outputs = []
        for o in outs:
            s = _seg_for(st, o)
            wled_fx = fx_name.get(s.get("fx", 0), "")
            eid, ename = fx_friendly.get(wled_fx, (None, wled_fx or None))
            wled_pal = pal_name.get(s.get("pal", 0), "")
            pid, pname = pal_friendly.get(wled_pal, (None, None))
            cols = [hexcolor(c) for c in (s.get("col") or []) if isinstance(c, list)]
            outputs.append({
                "id": o["id"], "name": o["name"], "leds": o["leds"], "on": bool(s.get("on", True)),
                "brightness": pct(s.get("bri", 255)), "effect": eid, "effect_name": ename,
                "palette": pid, "palette_name": pname, "colors": [c for c in cols if c][:3],
                "speed": pct(s.get("sx")), "size": pct(s.get("ix")), "down": bool(s.get("rev", False)),
            })
        live = bool(info.get("live"))
        on = bool(st.get("on"))
        if not on:
            summary = "Off"
        elif self.vibe and self.vibe in VIBE_BY_ID:
            summary = VIBE_BY_ID[self.vibe]["name"]
        else:
            names = {o["effect_name"] for o in outputs if o["on"] and o["effect_name"]}
            summary = names.pop() if len(names) == 1 else "On"
        self.summary = summary
        have_fx, have_pal = set(fx), set(pal)
        return {
            "name": self.cfg.name,
            "online": True,
            "on": on,
            "brightness": pct(st.get("bri")),
            "summary": summary,
            "vibe": self.vibe if on else None,
            "live": live,
            "note": "The light show is playing on the tree. Changes show once it stops." if live else None,
            "outputs": outputs,
            "quick": QUICK,
            "vibes": [{k: v[k] for k in ("id", "name", "symbol", "detail", "swatch")} for v in VIBES],
            "colors": [{"id": c["id"], "name": c["name"], "hex": hexcolor(c["rgbw"])} for c in COLORS],
            "effects": [{"id": e[0], "name": e[1], "group": e[3], "climbs": e[4]} for e in EFFECTS if e[2] in have_fx],
            "palettes": [{"id": p[0], "name": p[1]} for p in PALETTES if p[2] in have_pal],
            "presets": presets,
            "can_save": can_save,
        }

    # -- changing it ----------------------------------------------------------------------------------------
    def _targets(self, outs: list[dict[str, Any]], output: str | None) -> list[int]:
        if not output or output == "all":
            return list(range(len(outs)))
        for i, o in enumerate(outs):
            if o["id"] == output:
                return [i]
        raise TreeError(404, "no_output", "That part of the tree isn't there")

    async def _seg_update(self, per_output: dict[int, dict[str, Any]], extra: dict[str, Any] | None = None) -> None:
        """One write: split the tree into one segment per output if needed, then apply each output's change."""
        outs = await self.layout()
        st = (await self.state_info(fresh=True)).get("state") or {}
        segs = {s["id"]: s for s in split_segments(st, outs)}
        for i, change in per_output.items():
            segs.setdefault(i, {"id": i})
            segs[i].update(change)
        body: dict[str, Any] = {"seg": [segs[k] for k in sorted(segs)]}
        if extra:
            body.update(extra)
        await self._post(body)

    async def _seg_look(self, look: dict[str, Any]) -> dict[str, Any]:
        fx, pal = await self.names()
        e = EFFECT_BY_ID[look["effect"]]
        if e[2] not in fx:
            raise TreeError(409, "no_effect", f"The tree's controller doesn't have {e[1]}")
        seg: dict[str, Any] = {"on": True, "fx": fx.index(e[2]), "sx": look["sx"], "ix": look["ix"],
                               "rev": bool(look["down"])}
        if look.get("palette"):
            p = PALETTE_BY_ID[look["palette"]]
            seg["pal"] = pal.index(p[2]) if p[2] in pal else 0
        else:
            seg["pal"] = 0
        if look.get("colors"):
            cols = [list(c) for c in look["colors"]][:3]
            while len(cols) < 3:
                cols.append(list(OFF))
            seg["col"] = cols
        return seg

    async def quick(self, action: str) -> None:
        if action == "on":
            await self._post({"on": True})
        elif action == "off":
            await self._post({"on": False})
        elif action == "dim":
            await self._post({"on": True, "bri": from_pct(25)})
        elif action == "bright":
            await self._post({"on": True, "bri": 255})
        elif action in VIBE_BY_ID:
            await self.apply_vibe(action)
        else:
            raise TreeError(404, "no_action", "That button isn't there")

    async def apply_vibe(self, vibe_id: str, output: str | None = None) -> None:
        v = VIBE_BY_ID.get(vibe_id)
        if not v:
            raise TreeError(404, "no_vibe", "That vibe isn't there")
        outs = await self.layout()
        per: dict[int, dict[str, Any]] = {}
        for i in self._targets(outs, output):
            look = v["looks"].get(outs[i]["id"]) or v["looks"].get("*")
            if look is None:  # a vibe made for named outputs: an unnamed one gets the first look
                look = next(iter(v["looks"].values()))
            per[i] = {**await self._seg_look(look), "bri": 255}
        extra: dict[str, Any] = {"on": True}
        if v.get("brightness") is not None:
            extra["bri"] = from_pct(v["brightness"])
        await self._seg_update(per, extra)
        self.vibe = vibe_id if output in (None, "all") else None

    async def set_power(self, on: bool, output: str | None = None) -> None:
        if not output or output == "all":
            await self._post({"on": on})
            return
        outs = await self.layout()
        extra = {"on": True} if on else None
        await self._seg_update({i: {"on": on} for i in self._targets(outs, output)}, extra)

    async def set_brightness(self, percent: int, output: str | None = None) -> None:
        if not output or output == "all":
            await self._post({"on": percent > 0, "bri": max(1, from_pct(percent))} if percent > 0 else {"on": False})
            return
        outs = await self.layout()
        await self._seg_update({i: {"bri": from_pct(percent), "on": percent > 0} for i in self._targets(outs, output)},
                               {"on": True})

    async def set_color(self, color: str, output: str | None = None, slot: int = 0) -> None:
        rgbw = list(COLOR_BY_ID[color]["rgbw"]) if color in COLOR_BY_ID else parse_hex(color)
        outs = await self.layout()
        st = (await self.state_info(fresh=True)).get("state") or {}
        fx, _ = await self.names()
        per = {}
        for i in self._targets(outs, output):
            seg = _seg_for(st, outs[i])
            cols = [list(c) for c in (seg.get("col") or [])][:3]
            while len(cols) < 3:
                cols.append(list(OFF))
            cols[max(0, min(2, slot))] = rgbw
            change: dict[str, Any] = {"col": cols, "on": True}
            # A color on an effect that only draws a palette would not show: a first color makes it steady.
            cur_fx = fx[seg.get("fx", 0)] if seg.get("fx", 0) < len(fx) else ""
            if slot == 0 and cur_fx in PALETTE_ONLY:
                change["fx"] = 0
            if slot == 0 and seg.get("pal", 0) not in (0, 2, 3, 4, 5):
                change["pal"] = 0
            per[i] = change
        await self._seg_update(per, {"on": True})
        if output in (None, "all"):
            self.vibe = None

    async def set_effect(self, *, effect: str | None, palette: str | None, speed: int | None, size: int | None,
                         down: bool | None, output: str | None) -> None:
        fx, pal = await self.names()
        change: dict[str, Any] = {}
        if effect is not None:
            e = EFFECT_BY_ID.get(effect)
            if not e or e[2] not in fx:
                raise TreeError(404, "no_effect", "That effect isn't there")
            change["fx"] = fx.index(e[2])
            change["on"] = True
        if palette is not None:
            p = PALETTE_BY_ID.get(palette)
            if not p or p[2] not in pal:
                raise TreeError(404, "no_palette", "That palette isn't there")
            change["pal"] = pal.index(p[2])
        if speed is not None:
            change["sx"] = from_pct(speed)
        if size is not None:
            change["ix"] = from_pct(size)
        if down is not None:
            change["rev"] = bool(down)
        elif effect is not None:
            # A new effect starts climbing on every strand it goes to (a vibe like Snowfall may have left one falling).
            change["rev"] = False
        if not change:
            raise TreeError(400, "nothing", "Nothing to change")
        outs = await self.layout()
        await self._seg_update({i: dict(change) for i in self._targets(outs, output)}, {"on": True} if effect else None)
        if effect is not None or palette is not None:
            self.vibe = None

    async def apply_preset(self, pid: int) -> None:
        if pid not in {p["id"] for p in await self.presets(fresh=True)}:
            raise TreeError(404, "no_preset", "That preset isn't there anymore")
        await self._post({"ps": pid})
        self.vibe = None

    async def save_preset(self, name: str) -> dict[str, Any]:
        async with self._lock:
            have = await self.presets(fresh=True)
            used = {p["id"] for p in have}
            existing = next((p for p in have if p["name"].lower() == name.lower()), None)
            pid = existing["id"] if existing else next((i for i in range(1, 251) if i not in used), None)
            if pid is None:
                raise TreeError(409, "full", "The controller has no room for another preset")
            await self._post({"psave": pid, "n": name, "ib": True, "sb": True})
            return {"id": pid, "name": name}

    async def delete_preset(self, pid: int) -> None:
        if pid not in {p["id"] for p in await self.presets(fresh=True)}:
            raise TreeError(404, "no_preset", "That preset isn't there anymore")
        await self._post({"pdel": pid})


def wrap(exc: Exception) -> TreeError:
    """A short reason the app can show for a controller that didn't answer."""
    if isinstance(exc, TreeError):
        return exc
    if isinstance(exc, AdapterError):
        log.info("tree: %s", exc)
        return TreeError(503, "unavailable", "The tree isn't answering. Check its controller is plugged in.")
    raise exc
