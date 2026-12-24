"""Subpages of the wall tablets: one thing in full, opened from a tile (server/docs/wall.md "Subpages").

Whatever opens is named by a ref, `kind:id` (`device:light.kitchen`, `weather:days`). `GET /v1/wall/page?ref=` answers
with sections the app draws without knowing what they are about: a new kind of subpage is a new file here, no app build.

A module in this package offers its kinds with `pages(hub) -> {kind: Page | None}`. None is a kind the app draws itself
(the map). A child-like caller opens only the kinds a module names in `CHILDREN`; whatever forgets to say is for the
grown-ups. Such a page still checks what of it that child may see, since a ref can be sent by hand.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from ..policy import Subject

log = logging.getLogger("hub.wallpages")

SLOW_S = 0.3
REF_RE = re.compile(r"^([a-z][a-z_]{0,29}):(.{0,160})$")
TABS_MAX = 9

# What a tap on a whole tile opens. A tile's own body (`open` in /v1/wall/data) wins over this. A kind nobody offers
# yet opens nothing, so a line here may come before its page does.
TILE_OPENS: dict[str, str] = {
    "summary": "map:", "house_3d": "map:",
    "weather": "weather:hours", "outside": "weather:hours", "wear": "weather:hours", "hourly": "weather:hours",
    "sun": "weather:hours", "forecast": "weather:days", "outlook": "weather:days", "rain": "weather:rain",
    "warnings": "weather:warnings", "radar": "radar:",
    "today": "calendar:", "calendar": "calendar:", "people": "family:", "chores": "family:chores",
    "dinner": "meals:", "meals": "meals:", "shopping": "shopping:", "timers": "timers:", "notes": "notes:",
    "doors": "devices:doors", "open_things": "devices:", "lights_on": "devices:lights",
    "batteries": "devices:batteries", "thermostats": "devices:climate", "room_temps": "devices:climate",
    "appliances": "devices:appliances", "now_playing": "music:",
}


@dataclass(frozen=True)
class Ask:
    """What the tablet asked for besides the ref. Both are None on the first look."""

    tab: str | None = None
    range: str | None = None


Page = Callable[[Subject, str, Ask], Awaitable[dict[str, Any]]]


class PageError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def split(ref: str) -> tuple[str, str]:
    m = REF_RE.match(ref)
    if m is None:
        raise PageError(400, "bad_ref", "That isn't something a tablet can open")
    return m.group(1), m.group(2)


class WallPages:
    def __init__(self, hub: Any):
        self.hub = hub
        self.kinds: dict[str, Page | None] = {}
        self.children: set[str] = set()
        for info in pkgutil.iter_modules(__path__):
            module = importlib.import_module(f"{__name__}.{info.name}")
            offered: dict[str, Page | None] = module.pages(hub)
            if twice := self.kinds.keys() & offered.keys():
                raise RuntimeError(f"wall pages: {', '.join(sorted(twice))} is offered twice, again in {info.name}")
            self.kinds.update(offered)
            self.children |= set(getattr(module, "CHILDREN", ()))

    def kinds_for(self, s: Subject) -> list[str]:
        return sorted(k for k in self.kinds if not s.is_child_like or k in self.children)

    def may_open(self, s: Subject, ref: str | None) -> bool:
        """Whether a tile may offer this caller `ref`."""
        m = REF_RE.match(ref or "")
        return m is not None and m.group(1) in self.kinds_for(s)

    def opens(self, s: Subject, tile: dict[str, Any]) -> str | None:
        """What a tap on this tile of a layout opens for this caller, or None."""
        ref = TILE_OPENS.get(tile["tile"])
        if tile["tile"] == "room" and isinstance(area := (tile.get("params") or {}).get("area"), str):
            ref = f"room:{area}"
        return ref if self.may_open(s, ref) else None

    async def page(self, s: Subject, ref: str, ask: Ask) -> dict[str, Any]:
        kind, ident = split(ref)
        make = self.kinds.get(kind)
        if make is None:
            raise PageError(404, "not_found", "The hub has no page for that yet")
        if s.is_child_like and kind not in self.children:
            raise PageError(403, "forbidden", "That page is for the grown-ups")
        began = time.monotonic()
        try:
            body = await make(s, ident, ask)
        except PageError:
            raise
        except Exception as exc:  # noqa: BLE001  the tablet gets words it can show, and a Back that works
            log.warning("wall page %s failed: %s", kind, type(exc).__name__)
            raise PageError(502, "unread", "The hub couldn't read this just now. Try again in a moment.") from None
        if (took := time.monotonic() - began) > SLOW_S:
            log.info("wall page %s took %.1f s", kind, took)
        return {"refresh_s": 30, "hold_s": 0, **body, "ref": ref}

    def changed(self, ref: str) -> None:
        """Tablets that show `ref` read it again."""
        self.hub.bus.publish({"type": "wall_page", "data": {"ref": ref}})


# ---------------------------------------------------------------- what a page may hold

CONTROLS = {"toggle", "slider", "stepper", "choice"}
LOOKS = {"lamp": ("toggle", "slider"), "dial": ("stepper",), "slide": ("toggle",)}
HUES = {"light", "heat", "cool", "shut", "open", "doors", "camera", "water", "media", "music", "food", "family",
        "weather",
        "energy", "chores", "game"}
PLANS = {"all", "light", "heat", "doors"}
SERIES = {"line", "step", "bars", "band"}
POINTS_MAX = 300
HOLD_MAX_S = 1800


def check(body: dict[str, Any]) -> dict[str, Any]:
    """Raises ValueError with the place of anything the app couldn't draw. For the tests of every page."""

    def need(ok: Any, what: str) -> None:
        if not ok:
            raise ValueError(what)

    need(isinstance(body.get("title"), str) and body["title"], "a page has a title")
    need(0 <= body.get("hold_s", 0) <= HOLD_MAX_S, "hold_s is 0 to 1800")
    need(5 <= body.get("refresh_s", 30) <= 3600, "refresh_s is 5 to 3600")
    tabs = body.get("tabs") or []
    need(len(tabs) <= TABS_MAX and all(t.get("id") and t.get("title") for t in tabs), "tabs are up to nine {id, title}")
    need(not tabs or body.get("tab") in [t["id"] for t in tabs], "tab is one of the tabs")
    need("plan" not in body or body["plan"].get("show") in PLANS, f"plan shows one of {sorted(PLANS)}")
    need(isinstance(body.get("sections"), list), "sections is a list")
    for i, section in enumerate(body["sections"]):
        at = f"section {i + 1}"
        inside = [k for k in ("card", "controls", "chart", "picture") if k in section]
        need(len(inside) == 1 or not inside and section.get("line"), f"{at} holds one part, or a line: {inside}")
        for c in section.get("controls") or []:
            need(c.get("kind") in CONTROLS and c.get("id") and c.get("title") and c.get("action") and c.get("param"),
                 f"{at}: control {c.get('id')}")
            if look := c.get("look"):
                need(c["kind"] in LOOKS.get(look, ()), f"{at}: a {c['kind']} can't look like a {look}")
                need(look != "slide" or bool(c.get("slide")) != bool(c.get("press")),
                     f"{at}: {c['id']} slides or is pressed")
            need(c.get("hue") is None or c["hue"] in HUES, f"{at}: {c['id']} has the colour of nothing: {c.get('hue')}")
            if c["kind"] in ("slider", "stepper"):
                need(c["min"] < c["max"] and c["step"] > 0, f"{at}: {c['id']} needs min below max and a step")
            if c["kind"] == "choice":
                need(c.get("options") and all(o.get("id") and o.get("title") for o in c["options"]), f"{at}: options")
        if chart := section.get("chart"):
            need(chart["from"] < chart["to"], f"{at}: from is before to")
            for line in chart.get("series") or []:
                kind = line.get("kind", "line")
                need(kind in SERIES and line.get("name") is not None, f"{at}: series {line.get('name')}")
                need(len(line["points"]) <= POINTS_MAX, f"{at}: {line['name']} has {len(line['points'])} points")
                need(all(len(p) == (3 if kind == "band" else 2) for p in line["points"]), f"{at}: points of {kind}")
                times = [p[0] for p in line["points"]]
                need(times == sorted(times), f"{at}: {line['name']} runs back in time")
            for strip in chart.get("spans") or []:
                need(all(len(x) == 4 and x[0] <= x[1] for x in strip["items"]), f"{at}: spans of {strip.get('name')}")
        if picture := section.get("picture"):
            need(str(picture["path"]).startswith("/v1/") and picture["w"] > 0 and picture["h"] > 0, f"{at}: picture")
    return body
