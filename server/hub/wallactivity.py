"""Views that follow what is going on in a room (Dec 2026): a wall tablet shows its film view while something plays, its
PlayStation view while the console is on, the kitchen its recipe while the oven is on for dinner, and its own screen
again when that is over.

Dylan, Dec 23 2026: "Have views based on things going on. Like a view for when a movie or show is playing. A view when
the ps5 is on. For basement." A screen lists them in `activities`, the most important first:

    [{"when": "playing", "player": "Basement Apple TV", "screen": "basement_movie"},
     {"when": "console", "console": "PS5", "screen": "basement_game"}]

The kitchen has `{"when": "oven", "screen": "kitchen_cooking"}`: an oven is on around dinner time and tonight's dinner
has a recipe (hub/wallkitchen.py). The basement has `{"when": "steam", "screen": "steam_shower"}` last: while the steam
shower is on and nothing is watched or played, its controls are up. Home Assistant did that through Fully Kiosk before.

What plays is the Watch tile's own answer (hub/wallmedia.py). A PlayStation says by itself whether it is on: it answers
a search on the home network (UDP 9302, the one its own phone app uses), with no sign-in and nothing sent to Sony.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from typing import Any

from .policy import Subject
from .wallkitchen import cooking
from .wallpicture import NAMED

log = logging.getLogger("hub.wallactivity")

HOLD_S = 120.0          # between two episodes the film view stays; an oven that drops out for a moment is still on
STOPPING_S = 30.0       # a TV that was told to stop still says that it plays for this long
HELD = {"playing": "Something was just playing", "oven": "The oven was just on"}
PAUSED_S = 30 * 60.0    # paused longer than this, nobody is watching: the film view gives the wall back
WAY_BACK_S = 4 * 3600.0     # but a film left for dinner or a game keeps its line on the other pages this long
LOOK_S = 15.0           # how often a console is asked, while a tablet wants to know
LISTEN_S = 1.5
MISSED_S = 60.0         # a console that stopped answering is off after this long
KV_SINCE = "wall.console_since"

SEARCHES = ((9302, "00030010"), (987, "00020020"))      # PlayStation 5, PlayStation 4
LOCAL_PORTS = range(9304, 9320)                         # a console answers only to these; 9303 is the helper's
WORDS = {"PS5": "PlayStation 5", "PS4": "PlayStation 4"}


def answer(data: bytes) -> dict[str, Any] | None:
    """A console's answer: `HTTP/1.1 200 Ok` is on, `620 Server Standby` is resting."""
    lines = data[:2048].decode("utf-8", "replace").splitlines()
    head = lines[0].split() if lines else []
    if len(head) < 2 or not head[0].startswith("HTTP/") or head[1] not in ("200", "620"):
        return None
    said = {k.strip().lower(): v.strip()[:80] for k, _, v in (ln.partition(":") for ln in lines[1:])}
    if said.get("host-type") not in WORDS or not said.get("host-id"):
        return None
    return {"id": said["host-id"], "type": said["host-type"], "name": said.get("host-name") or said["host-type"],
            "on": head[1] == "200", "game": said.get("running-app-name") or None}


class _Listener(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.got: dict[str, dict[str, Any]] = {}

    def datagram_received(self, data: bytes, addr: tuple[Any, ...]) -> None:
        if said := answer(data):
            self.got[said["id"]] = {**said, "host": str(addr[0])}


async def search() -> list[dict[str, Any]]:
    """Every PlayStation on the home network that answers."""
    loop = asyncio.get_running_loop()
    for port in LOCAL_PORTS:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            sock.bind(("", port))
            break
        except OSError:
            sock.close()
    else:
        return []
    transport, heard = await loop.create_datagram_endpoint(_Listener, sock=sock)
    try:
        for there, version in SEARCHES:
            ask = f"SRCH * HTTP/1.1\ndevice-discovery-protocol-version:{version}\n".encode()
            transport.sendto(ask, ("255.255.255.255", there))
        await asyncio.sleep(LISTEN_S)
    finally:
        transport.close()
    return list(heard.got.values())


class WallActivity:
    search = staticmethod(search)       # tests answer for the consoles

    def __init__(self, hub: Any):
        self.hub = hub
        self.consoles: dict[str, dict[str, Any]] = {}
        self._looked = 0.0
        self.asked = 0.0        # when the last search ended; a console is judged by that, not by when a tablet asks
        self._task: asyncio.Task[None] | None = None
        self._was_on: dict[tuple[str, int], float] = {}     # (screen, place in its list): last time it was going on
        self._paused: dict[str, float] = {}
        self._places: dict[str, tuple[tuple[Any, Any] | None, float]] = {}  # where a film stood, and since when
        self._shown: dict[str, str | None] = {}
        self._over = 0.0

    # ------------------------------------------------------------ consoles

    def _look(self) -> None:
        now = time.monotonic()
        if now - self._looked < LOOK_S or (self._task and not self._task.done()):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._looked = now
        self._task = loop.create_task(self.refresh())

    async def refresh(self) -> None:
        try:
            found = await self.search()
        except OSError as exc:
            log.info("looking for consoles: %s", type(exc).__name__)
            return
        now, before = time.time(), {k for k, c in self.consoles.items() if self._on(c)}
        known = {c["id"] for c in self.answering()}
        since = self.hub.db.kv_get(KV_SINCE) or {}
        if now - self.asked > MISSED_S:     # no tablet was awake: one lost answer now doesn't make it silent
            for old in self.answering():
                old["at"] = max(old["at"], now - MISSED_S / 2)
        self.asked = now
        for c in found:
            self.consoles[c["id"]] = {**c, "at": now}
        on = {k for k, c in self.consoles.items() if self._on(c)}
        keep = {k: since.get(k) or now for k in on}
        if keep != since:
            self.hub.db.kv_set(KV_SINCE, keep)      # a hub restart doesn't start an evening of playing over
        going = [self.consoles[k] for k in on]
        self.hub.wall_picture.learn(len(going) == 1 and bool(going[0]["game"] or self.game()))
        if on != before:
            self.hub.wall_signals.nudge()
        if on != before or known != {c["id"] for c in self.answering()}:
            self.hub.bus.publish({"type": "wall_data", "data": {}})      # its tile says something else now

    def _on(self, c: dict[str, Any]) -> bool:
        return bool(c["on"]) and self._heard(c)

    def _heard(self, c: dict[str, Any]) -> bool:
        return bool(self.asked - c["at"] < MISSED_S)

    def answering(self) -> list[dict[str, Any]]:
        """Every console that answered lately, on or resting."""
        return [c for c in self.consoles.values() if self._heard(c)]

    def known(self, console_id: str) -> dict[str, Any] | None:
        self._look()
        return next((c for c in self.answering() if c["id"] == console_id), None)

    def console(self, want: Any) -> dict[str, Any] | None:
        """The console a screen means (its kind or its own name) that is on, with `since`."""
        self._look()
        called = str(want or "").strip().casefold()
        for c in self.consoles.values():
            if self._on(c) and (not called or called in (c["type"].casefold(), c["name"].casefold())):
                since = (self.hub.db.kv_get(KV_SINCE) or {}).get(c["id"]) or c["at"]
                return {**c, "game": c["game"] or self.game(), "since": since, "words": WORDS[c["type"]]}
        return None

    def game(self) -> str | None:
        """What runs on it, from Home Assistant's PlayStation Network player where somebody signed in to it. The
        console itself doesn't say (a PlayStation 5 was on with system 14.42, Dec 26 2026)."""
        for eid, st in self.hub.home.states.items():
            a = st.get("attributes") or {}
            if eid.startswith("media_player.") and st.get("state") == "playing" and a.get("media_title") and \
                    not a.get("source_list") and a.get("media_content_type") == "game" and \
                    NAMED.search(f"{eid.replace('_', ' ')} {a.get('friendly_name') or ''}"):
                return str(a["media_title"])[:80]
        return None

    # ------------------------------------------------------------ what plays

    def plays(self, s: Subject, player: str, within: float = PAUSED_S) -> tuple[bool, str | None]:
        """Whether it plays, or stands still for less than `within`, and what."""
        media = self.hub.wall_media
        sc = media.screen(s, {"player": player})
        if sc.why_not:      # our app isn't on that box: Home Assistant still says what it does
            st = self.hub.home.states.get(sc.entity or "") or {}
            state, title = st.get("state"), (st.get("attributes") or {}).get("media_title")
        else:
            now = media.now(s, sc)
            state, title = now.get("state"), now.get("title")
            # Not every TV says that it is paused: a place that stays the same from report to report is a pause too.
            place = (title, now.get("position_s"))
            if place[1] is not None and state == "playing":
                was, since = self._places.get(player, (None, 0.0))
                if was != place:
                    self._places[player] = (place, time.time())
                elif time.time() - since > within:
                    return False, None
        if state != "paused":
            self._paused.pop(player, None)
        elif time.time() - self._paused.setdefault(player, time.time()) > within:
            return False, None
        return state in ("playing", "paused", "working"), title

    def over(self) -> None:
        """Somebody pressed Stop: no waiting for a next episode, the wall is the room's own again."""
        self._over = time.time()
        self.hub.bus.publish({"type": "wall_screen", "data": {"reason": "activity"}})

    def gives_way(self, player: str) -> bool:
        """It is paused, and the projector shows a console that is on."""
        return player in self._paused and self.hub.wall_picture.console_up() and self.console("") is not None

    def _dark(self, home: dict[str, Any]) -> bool:
        """This room watches on the projector and its lamp is off: whatever a box behind it says, nobody sees it.
        A film the wall is starting right now is still waiting for the lamp."""
        params = self.hub.wall_on._params(home) or {}
        return "projector" in str(params.get("name") or "").casefold() \
            and self.hub.projector.shown() in ("off", "cooling") \
            and not self.hub.wall_media.starting()

    # ------------------------------------------------------------ which view

    def now(self, s: Subject, home: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any] | None:
        """{when, screen, why} for what goes on in this screen's room, or None for its own screen."""
        at, found = time.time(), None
        for i, a in enumerate(rows):
            try:
                if a["when"] == "console":
                    c = self.console(a.get("console"))
                    on, why = c is not None, f"The {c['words']} is on" if c else None
                elif a["when"] == "oven":
                    dish = cooking(self.hub)
                    on, why = dish is not None, f"Tonight: {dish}"
                elif a["when"] == "steam":
                    on, why = bool(self.hub.wall_tiles.steam(s).get("on")), "The steam shower is on"
                else:
                    on, title = self.plays(s, str(a.get("player") or ""))
                    why = f"Playing {title}" if title else "Something is playing"
                    # A film left paused gives way to the console somebody switched to.
                    on = on and not (self.gives_way(str(a.get("player") or ""))
                                     and any(r["when"] == "console" for r in rows))
            except Exception as exc:  # noqa: BLE001  a view that can't be judged never blanks a wall
                log.warning("wall activity %s: %s", a["when"], type(exc).__name__)
                continue
            key = (home["id"], i)
            if a["when"] == "playing" and self._dark(home):
                self._was_on.pop(key, None)
                continue
            if on:
                self._was_on[key] = at
                found = {"when": a["when"], "screen": a["screen"], "why": why}
                break
            # Held only for the one that was up, and only while nothing else goes on.
            was = self._was_on.get(key, 0)
            stopped = a["when"] == "playing" and was < self._over + STOPPING_S
            if a["when"] in HELD and at - was < HOLD_S and not stopped and \
                    self._shown.get(home["id"]) == a["screen"]:
                later = self.now(s, {"id": f"{home['id']}+"}, rows[i + 1:])
                found = later or {"when": a["when"], "screen": a["screen"], "why": HELD[a["when"]]}
                break
        shown = found["screen"] if found else None
        if not home["id"].endswith("+") and self._shown.get(home["id"]) != shown:
            self._shown[home["id"]] = shown
            self.hub.bus.publish({"type": "wall_screen", "data": {"reason": "activity"}})
        return found
