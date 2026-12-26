"""What the room's projector shows, whose colour that is, and a main page that helps while it is on (Dec 2026).

Dylan, Dec 26 2026: "I like the blue accents and led when its on. Do we do the same to apple, plex, or any other
service" and "How can we make the main page more usable or useful when the projector is on?"

- Every service has one colour: the tablet's edge light, its buttons and the ground of the film view take it. Dim while
  a film runs, brighter while it is paused. Nothing for the app to know: it draws a theme and a light as before.
- While the projector is on, a main page with the PlayStation's switch gives that corner to what is on: the title, the
  volume, the other box one press away, and everything off. The house stays beside it for the lights.
- A PlayStation says on the home network that it is on, never which game (current ones leave it out). Home Assistant's
  PlayStation Network integration knows, where somebody signed in to it; its player is read here.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .playstation import ConsoleError
from .upnext import _episode_line

if TYPE_CHECKING:
    from .policy import Subject

log = logging.getLogger("hub.wallon")

FILM_LEVEL, PAUSED_LEVEL, ON_LEVEL = 0.12, 0.35, 0.35      # beside a screen in the dark, and otherwise
KNOWN_S = 90.0      # a projector that doesn't answer for a moment is still what it was
PLAIN = {"clock", "console", "coming_up", "floor"}          # the main page as it ships
LIGHTS = "media_lights"
ACTIONS = ("projector.show", "projector.off")
AWAY = ("off", "standby", "unavailable", "unknown")


@dataclass(frozen=True)
class Service:
    id: str
    name: str
    color: str

    @property
    def accent(self) -> str:
        """The same colour, light enough for words and buttons on a dark page."""
        r, g, b = _rgb(self.color)
        for _ in range(12):
            if 0.2126 * r + 0.7152 * g + 0.0722 * b >= 118:
                break
            r, g, b = (c + (255 - c) * 0.12 for c in (r, g, b))
        return _hex(r, g, b)

    @property
    def ground(self) -> list[str]:
        """Nearly black to a hint of it."""
        return [_mix("#08090d", self.color, 0.05), _mix("#0b0c12", self.color, 0.24)]


HOUSE = Service("house", "Thomas Creek", "#5FD0B2")
PLEX = Service("plex", "Plex", "#E5A00D")
CONSOLE = Service("playstation", "PlayStation", "#4F6BFF")
APPLE = Service("appletv", "Apple TV", "#A9B8D6")
# What the Apple TV says is in front: its app's id, or the name it lists it by. The first that fits wins.
SERVICES: tuple[tuple[str, Service], ...] = (
    (r"thomas ?creek", HOUSE), (r"plex", PLEX), (r"netflix", Service("netflix", "Netflix", "#E50914")),
    (r"youtube", Service("youtube", "YouTube", "#FF3B30")), (r"disney", Service("disney", "Disney+", "#1FB5D6")),
    (r"hulu", Service("hulu", "Hulu", "#1CE783")), (r"peacock", Service("peacock", "Peacock", "#F5C518")),
    (r"prime ?video|aiv", Service("prime", "Prime Video", "#1A98FF")),
    (r"paramount|cbsvideo", Service("paramount", "Paramount+", "#2F6BFF")),
    (r"\b(hbo ?)?max\b|hbo", Service("max", "HBO Max", "#8A5CF6")), (r"espn", Service("espn", "ESPN", "#E4002B")),
    (r"spotify", Service("spotify", "Spotify", "#1DB954")), (r"twitch", Service("twitch", "Twitch", "#9146FF")),
    (r"tvmusic|apple music|^music$", Service("music", "Apple Music", "#FA2D48")))


def _rgb(color: str) -> tuple[float, float, float]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def _hex(r: float, g: float, b: float) -> str:
    return f"#{round(r):02x}{round(g):02x}{round(b):02x}"


def _mix(base: str, with_: str, part: float) -> str:
    a, b = _rgb(base), _rgb(with_)
    return _hex(*(x + (y - x) * part for x, y in zip(a, b, strict=True)))


def service(attrs: dict[str, Any], on: dict[str, Any] | None = None) -> Service:
    """Whose this is: our own app says what it plays, any other is told by its name."""
    if on:
        ids = [str(on.get(k) or "") for k in ("movie_id", "episode_id", "series_id")]
        return PLEX if any(":plex:" in i or i.startswith("plex:") for i in ids) else HOUSE
    for said in (str(attrs.get("app_name") or ""), str(attrs.get("app_id") or "")):
        for shape, found in SERVICES:
            if said and re.search(shape, said, re.I):
                return found
    return APPLE


@dataclass
class On:
    """What a room's projector is at."""
    front: str                      # "tv", "console" or "other"
    title: str | None
    state: str                      # playing, paused, working, idle or on
    service: Service
    now: dict[str, Any]             # the Watch tile's own answer
    console: dict[str, Any] | None  # the PlayStation, where it is on


class WallOn:
    def __init__(self, hub: Any):
        self.hub = hub
        self._lit: tuple[bool, float] | None = None
        self._was_lit = False
        self._told: dict[str, str] = {}     # {device: what was on when it last asked}

    # ------------------------------------------------------------ what is on

    def lit(self) -> bool:
        """The projector is on. The tablets read their pages again when that changes: a hub that has just started
        knows it a few seconds late, and the main page stood without its corner until then (Dec 26 2026)."""
        on = self._is_lit()
        if on != self._was_lit:
            self._was_lit = on
            self.hub.bus.publish({"type": "wall_screen", "data": {"reason": "projector"}})
        return on

    def _is_lit(self) -> bool:
        """One without network control is judged by its receiver."""
        lamp, now = self.hub.projector.shown(), time.time()
        if lamp is None and self.hub.projector.enabled:
            return bool(self._lit and self._lit[0] and now - self._lit[1] < KNOWN_S)
        on = lamp in ("on", "warming") if lamp else self.hub.wall_picture.sound() is not None
        self._lit = (on, now)
        return on

    def _params(self, home: dict[str, Any]) -> dict[str, Any] | None:
        """The room's Watch tile, or at least the player its film view follows."""
        for part in (home, *(home.get("pages") or [])):
            for t in part.get("layout") or []:
                if t["tile"] == "media":
                    return dict(t.get("params") or {})
        rows = [a for a in self.hub.wall._activities_of(home) if a["when"] == "playing"]
        return {"player": rows[0].get("player"), "name": "Projector"} if rows else None

    def _view(self, s: "Subject", params: dict[str, Any]) -> dict[str, Any]:
        media = self.hub.wall_media
        sc = media.screen(s, params)
        if not sc.why_not:
            return dict(media.now(s, sc))
        # Our app isn't on that box: Home Assistant still says what it does.
        st = self.hub.home.states.get(sc.entity or "") or {}
        attrs, state = st.get("attributes") or {}, str(st.get("state"))
        if state not in ("playing", "paused"):
            return {"state": "off" if state in AWAY else "idle"}
        title = attrs.get("media_series_title") or attrs.get("media_title") or attrs.get("app_name")
        out = {"state": state, "title": title, "service": service(attrs).id}
        if attrs.get("media_series_title"):     # the title is the show: which episode goes under it
            line = _episode_line({"season": attrs.get("media_season"), "number": attrs.get("media_episode"),
                                  "title": attrs.get("media_title") or ""})
            if line:
                out["episode_line"] = line
        return out

    def look(self, s: "Subject", params: dict[str, Any]) -> On:
        now = self._view(s, params)
        console = self.hub.wall_activity.console("")
        pic = self.hub.wall_picture.look(params.get("input"))
        going = now["state"] in ("playing", "paused", "working")
        front = "tv" if going or console is None else "console"
        if pic is not None:
            front = "tv" if pic.ours else "console" if pic.console or pic.words == "PlayStation" else "other"
        if front == "console":
            return On(front, (console or {}).get("game"), "on" if console else "idle", CONSOLE, now, console)
        if front == "other" and pic is not None:
            return On(front, pic.words, "on", APPLE, now, console)
        whose = by_id(now.get("service")) if going else APPLE
        return On(front, now.get("title") if going else None, str(now["state"]), whose, now, console)

    def _home(self, s: "Subject", device_id: str | None) -> dict[str, Any]:
        return dict(self.hub.wall._home_screen(s, device_id, self.hub.wall.screens()))

    def light(self, s: "Subject", device_id: str | None) -> dict[str, Any] | None:
        """The edge light of a tablet in that room, in the colour of what is on; None when nothing is."""
        if s.is_child_like:
            return None
        params = self._params(self._home(s, device_id))
        if params is None or not self.hub.policy.has(s, "media.all"):
            return None
        self.lit()
        on = self.look(s, params)
        self._tell(device_id, repr((on.front, on.state, on.title, on.now.get("episode_line"), on.console is not None)))
        if on.state not in ("playing", "paused", "on") or not (on.state != "on" or on.console):
            return None
        level = {"playing": FILM_LEVEL, "paused": PAUSED_LEVEL}.get(on.state, ON_LEVEL)
        why = f"{on.service.name} is {'paused' if on.state == 'paused' else 'on'}"
        return {"color": on.service.color, "level": level, "pulse": False, "why": why}

    def _tell(self, device_id: str | None, now: str) -> None:
        """Its tiles are read again as soon as something else is on. They stood 20 s behind the picture without."""
        was, self._told[device_id or ""] = self._told.get(device_id or ""), now
        if was not in (None, now):
            self.hub.bus.publish({"type": "wall_data", "data": {}})

    # ------------------------------------------------------------ the pages

    def dress(self, s: "Subject", screen: dict[str, Any], theme: dict[str, Any],
              starter: dict[str, Any] | None) -> dict[str, Any]:
        """The theme for this screen, and on it the room's own corner. `screen` is the caller's own copy."""
        if s.is_child_like or not self.hub.policy.has(s, "media.all"):
            return theme
        moment = screen.get("moment")
        if moment in ("console", "playing"):
            self._home_page(screen)
        if moment == "console":
            return _tinted(theme, CONSOLE)
        if moment == "playing":
            home = self.hub.wall.screens().get(screen.get("home_screen") or "") or screen
            params = self._params(home)
            whose = by_id(self._view(s, params).get("service")) if params else None
            if whose is None:
                return theme
            bg = screen.get("background") or {}
            # A ground somebody chose stays theirs.
            if starter and bg.get("kind") == "gradient" and bg == starter.get("background"):
                screen["background"] = {**bg, "colors": whose.ground}
            return _tinted(theme, whose)
        corner = next((t for t in screen["layout"] if t["tile"] == "console" and
                       (t.get("params") or {}).get("style") == "power"), None)
        params = self._params(screen)
        if corner is None or params is None or not self.lit():
            return theme
        self._corner(screen, corner, params)
        return _tinted(theme, self.look(s, params).service)

    def _home_page(self, screen: dict[str, Any]) -> None:
        """The room's own main page, one of the pages of the view of what is on, helps the same way there."""
        home = self.hub.wall.screens().get(screen.get("home_screen") or "")
        page = next((p for p in screen.get("pages") or [] if home and p.get("layout") == home["layout"]), None)
        corner = next((t for t in (page or {}).get("layout") or [] if t["tile"] == "console" and
                       (t.get("params") or {}).get("style") == "power"), None)
        params = self._params(home) if home else None
        if page is not None and corner is not None and params is not None and self.lit():
            self._corner(page, corner, params)

    def _corner(self, screen: dict[str, Any], corner: dict[str, Any], params: dict[str, Any]) -> None:
        from .wallcards import CARDS
        from .wallscreens import COLS, ROWS

        base = {"bare": True, "console": (corner.get("params") or {}).get("console"),
                **{k: params[k] for k in ("player", "name", "input") if params.get(k)}}
        grid = screen.get("grid") or {"cols": COLS, "rows": ROWS}
        if not {t["tile"] for t in screen["layout"]} <= PLAIN or (grid["cols"], grid["rows"]) != (COLS, ROWS):
            corner["params"] = {**base, "style": "room"}    # a page somebody laid out keeps its shape
            return

        def put(tile: str, x: int, y: int, w: int, h: int, more: dict[str, Any]) -> dict[str, Any]:
            return {"tile": tile, "x": x, "y": y, "w": w, "h": h, "params": more}

        was = {t["tile"]: t.get("params") or {} for t in screen["layout"]}
        screen["layout"] = [
            put("clock", 0, 0, 4, 2, was.get("clock") or {"bare": True}),
            put("console", 0, 2, 4, 2, {**base, "style": "room"}),
            put("console", 0, 4, 4, 1, {**base, "style": "keys"}),
            *([put(LIGHTS, 0, 5, 4, 3, {"bare": True})] if LIGHTS in CARDS else []),
            *([put("floor", 4, 0, 8, 8, was["floor"])] if "floor" in was else [])]

    def beside(self, s: "Subject", layout: list[dict[str, Any]], *, idle: bool = False) -> list[dict[str, Any]]:
        """The page of what is on for an app that can't draw the clock and the lights inside it. The lights get a line
        of their own while there are lamps to set, and the clock its place on the screensaver: nothing is kept empty."""
        out = []
        for t in layout:
            p = dict(t.get("params") or {})
            clock, lights = p.pop("clock", None), p.pop("lights", None)
            t = {**t, "params": p}
            out.append(t)
            if len(layout) > 1 or t["w"] < 9 or t["h"] < 8:
                continue        # somebody laid this page out
            x, y, bare = t["x"], t["y"], {"bare": True}
            if idle and clock:
                t["w"] -= 3
                out.append({"tile": "clock", "x": x + t["w"], "y": y + 3, "w": 3, "h": 2, "params": bare})
            elif not idle and lights and self._lamps(s, lights):
                t["h"] -= 1
                out.append({"tile": LIGHTS, "x": x, "y": y + t["h"], "w": t["w"], "h": 1, "params": dict(lights)})
        return out

    def _lamps(self, s: "Subject", lights: dict[str, Any]) -> bool:
        area = self.hub.wall_lights.area(s, lights.get("area"))
        return area is not None and bool(self.hub.wall_lights.lamps(s, area))

    # ------------------------------------------------------------ its cards

    def card(self, s: "Subject", params: dict[str, Any], make: Any) -> dict[str, Any]:
        on = self.look(s, params)
        if params.get("style") == "keys":
            keys = [b for b in self._keys(s, on, params, make) if b]
            return {"title": "", "hide": not keys, "card": {"choices": True, "buttons": keys}}
        sound = self.hub.wall_picture.sound()
        words = [self._words(on)]
        if sound:
            words.append("muted" if sound["muted"] else f"volume {sound['volume']}")
        trouble = self.hub.playstation.shown().get("line") if self.hub.playstation.paired else None
        card: dict[str, Any] = {"big": on.title or (on.service.name if on.state in ("on", "idle") else "Something"),
                                "sub": trouble or " · ".join(w for w in words if w)}
        length, place = on.now.get("duration_s"), on.now.get("position_s")
        if on.front == "tv" and on.state in ("playing", "paused") and length and place is not None:
            gone = place + (on.now.get("position_age_s") or 0 if on.state == "playing" else 0)
            card["progress"] = round(min(1.0, gone / length), 3)
        return {"title": f"On the {str(params.get('name') or 'projector').lower()}", "card": card}

    def _words(self, on: On) -> str:
        if on.front == "console":
            if on.console is None:
                return "Resting"
            minutes = max(0, int((time.time() - on.console["since"]) / 60))
            spent = f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"
            return f"{on.service.name}, on for {spent}" if on.title else f"On for {spent}"
        if on.state == "working":
            return str(on.now.get("line") or "Starting")
        if on.state in ("playing", "paused"):
            where = f"Paused on {on.service.name}" if on.state == "paused" else on.service.name
            return " · ".join(w for w in (on.now.get("episode_line"), where) if w)
        return "" if on.front == "other" else "Nothing playing"

    def _keys(self, s: "Subject", on: On, params: dict[str, Any], make: Any) -> list[dict[str, Any] | None]:
        out: list[dict[str, Any] | None] = []
        ps = self.hub.playstation
        if on.front == "console" and ps.ready() and ps.shown()["state"] == "off":
            out += ps.buttons(s, make)      # its input is up and it rests: waking it matters more than the volume
        elif self.hub.wall_picture.sound():
            out += [make(s, "Quieter", "receiver.volume", None, {"by": -1}),
                    make(s, "Louder", "receiver.volume", None, {"by": 1})]
        where = {k: params[k] for k in ("player", "name", "input") if params.get(k)}
        if on.front != "tv":
            out.append(make(s, "Apple TV", "projector.show", None, {**where, "to": "tv"}))
        elif ps.ready() and ps.shown()["state"] in ("on", "off"):
            out.append(make(s, "PlayStation", "projector.show", None, {**where, "to": "console"}))
        if dark := make(s, "All off", "projector.off", None, where):
            out.append({**dark, "confirm": "Tap again"})
        return out

    # ------------------------------------------------------------ its presses

    def check(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """The params this action takes. ValueError: it can't be meant."""
        out = {k: str(params[k])[:60] for k in ("player", "name", "input") if params.get(k)}
        if not out.get("player"):
            raise ValueError("Say which player")
        if action == "projector.show":
            if params.get("to") not in ("tv", "console"):
                raise ValueError("Say whose picture")
            out["to"] = params["to"]
        return out

    async def run(self, s: "Subject", action: str, params: dict[str, Any]) -> str | None:
        h, to = self.hub, params.pop("to", None)
        if action == "projector.off":
            return await self._all_off(s, params)
        if to == "console":
            resting = h.playstation.shown()["state"] != "on"
            said: str | None = await h.playstation.run(*(("console.power", {"on": True}) if resting else
                                                         ("console.show", {})))
            return said
        if self._view(s, params)["state"] == "off":
            await h.wall_media.press(s, params, "power_on")
        got = await h.wall_media.press(s, params, "show_here")
        h.bus.publish({"type": "wall_data", "data": {}})
        return got.get("message")

    async def _all_off(self, s: "Subject", params: dict[str, Any]) -> str:
        """The Apple TV and the PlayStation first, then the receiver and the lamp. One that won't is said, and never
        keeps the lamp burning."""
        from .wallmedia import TileError

        h, stuck = self.hub, []
        if self._view(s, params)["state"] != "off":
            try:
                await h.wall_media.press(s, params, "power_off")
            except TileError as exc:
                log.info("all off, the Apple TV: %s", exc.code)
                stuck.append("Apple TV")
        if h.playstation.ready() and h.playstation.shown()["state"] == "on":
            try:
                await h.playstation.run("console.power", {"on": False})
            except ConsoleError as exc:
                log.info("all off, the PlayStation: %s", exc.code)
                stuck.append("PlayStation")
        await h.playstation.dark()
        h.bus.publish({"type": "wall_data", "data": {}})
        return f"Turning off, but the {' and the '.join(stuck)} didn't answer" if stuck else "Turning everything off"


BY_ID = {x.id: x for x in (HOUSE, PLEX, CONSOLE, APPLE, *(found for _, found in SERVICES))}


def by_id(found: Any) -> Service:
    return BY_ID.get(str(found), APPLE)


def _tinted(theme: dict[str, Any], whose: Service) -> dict[str, Any]:
    return {**theme, "colors": {**theme["colors"], "accent": whose.accent}}
