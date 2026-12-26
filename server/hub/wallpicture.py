"""Whose picture is on the projector: the Apple TV's, or another box's on the same receiver (Dec 2026).

Dylan, Dec 25 2026: "there is no way to make sure we are on the Apple TV. When the projector turns on it will turn
on the ps5 and then the source changes to that".

The boxes meet in the receiver, and Home Assistant knows its inputs by name. The wall says when the picture isn't the
Apple TV's and offers to switch. After a start on the wall the hub watches for a while and switches back by itself what
only woke up. It never takes the picture from somebody: a PlayStation with a game or an app open is in use.

Dec 26 2026: "We will now need to include the dennon reciever since we disabled the hdmi cec stuff". That is off on the
PlayStation; the Apple TV still wakes the receiver and the projector over HDMI. So the hub turns the receiver on for
both, off with them, and has its volume. Which input is the console's is read from its name, picked on the Connections
page, set in the config, or learned while a game runs: here it is called something else.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("hub.wallpicture")

OURS = re.compile(r"apple|\batv\b", re.I)
CONSOLE = re.compile(r"\bps ?[45]\b|play ?station|\bgame\b", re.I)
NAMED = re.compile(r"\bps ?[45]\b|play ?station", re.I)     # an input called after it wins over a plain "Game"
AWAY = ("off", "standby", "unavailable", "unknown")

WATCH_S = 150.0     # a console woken with the projector takes the picture within this
CONSOLE_WATCH_S = 75.0
CHECK_S = 5.0
SETTLE_S = 15.0     # what Home Assistant needs to report a switch
RECEIVER_S = 12.0   # what a receiver takes to come on before it takes an input
MOST = 2            # after that somebody means it

KV_CONSOLE = "wall.console_input"   # {"name", "picked"}: the receiver's name for the console's input
LEARN_S = 90.0      # a game ran and the receiver stood on one input this long: that is the console's
STEP = 0.02         # one press of the volume, as Home Assistant counts (0.54 is 54 on the receiver's own display)
LOUDEST = 0.8       # nobody goes past the receiver's reference level from a wall
HELD_S = 12.0       # what Home Assistant needs to report a new volume


@dataclass
class Picture:
    entity: str
    source: str     # the receiver's own name for the input it shows
    here: str       # and for the Apple TV's
    console: bool = False

    @property
    def ours(self) -> bool:
        return self.source == self.here

    @property
    def words(self) -> str:
        if self.ours:
            return "Apple TV"
        return "PlayStation" if self.console or CONSOLE.search(self.source) else self.source


class WallPicture:
    pause = staticmethod(asyncio.sleep)     # tests make the waits instant

    def __init__(self, hub: Any):
        self.hub = hub
        self._switched: dict[str, float] = {}
        self._watch: asyncio.Task[None] | None = None
        self._level: dict[str, tuple[float, float]] = {}    # what a press asked for, until the receiver says so
        self._muted: dict[str, tuple[bool, float]] = {}
        self._seen: tuple[str, float] | None = None         # the input a game was seen on, and since when

    def _receivers(self) -> list[tuple[str, str, dict[str, Any]]]:
        """Those with inputs: Home Assistant calls the player of a PlayStation Network account a receiver too."""
        return [(eid, str(st.get("state")), st.get("attributes") or {}) for eid, st in self.hub.home.states.items()
                if eid.startswith("media_player.") and
                (st.get("attributes") or {}).get("device_class") == "receiver" and
                (st.get("attributes") or {}).get("source_list")]

    def _console_input(self, attrs: dict[str, Any]) -> str | None:
        names = [str(x) for x in attrs.get("source_list") or []]
        kept = (self.hub.db.kv_get(KV_CONSOLE) or {}).get("name")
        if kept in names:
            return str(kept)
        for shape in (NAMED, CONSOLE):
            if len(got := [n for n in names if shape.search(n)]) == 1:
                return got[0]
        told = self.hub.config.playstation.receiver_input.casefold()
        return next((n for n in names if told and n.casefold() == told), None)

    def elsewhere(self) -> bool:
        """The receiver is on, has an input for the console and shows another one."""
        rows = [(state, a, self._console_input(a)) for _, state, a in self._receivers()]
        rows = [r for r in rows if r[2]]
        if len(rows) != 1:
            return False
        state, attrs, mine = rows[0]
        return state not in AWAY and bool(attrs.get("source")) and attrs["source"] != mine

    def console_up(self) -> bool:
        """The receiver shows the console's input."""
        rows = [(state, a) for _, state, a in self._receivers()]
        return len(rows) == 1 and rows[0][0] not in AWAY and bool(rows[0][1].get("source")) and \
            rows[0][1]["source"] == self._console_input(rows[0][1])

    async def to_console(self) -> bool:
        """The console's picture, because somebody asked for it: the receiver comes on for it where it is off."""
        self.let_go()
        return await self._select_console()

    async def _select_console(self) -> bool:
        rows = [(eid, state, a, self._console_input(a)) for eid, state, a in self._receivers()]
        rows = [r for r in rows if r[3]]
        if len(rows) != 1:
            return False
        eid, state, attrs, mine = rows[0]
        self._switched.pop(eid, None)   # what the Apple TV was promised a moment ago no longer counts
        if state in AWAY:
            await self._on(eid)
        elif attrs.get("source") == mine:
            return True
        await self.hub.ha.call_service("media_player", "select_source", {"entity_id": eid, "source": mine})
        self.hub.db.log("wall.picture", "ok", target=eid, params={"from": attrs.get("source"), "to": mine})
        return True

    async def _on(self, eid: str) -> None:
        await self.hub.ha.call_service("media_player", "turn_on", {"entity_id": eid})
        waited = 0.0
        while waited < RECEIVER_S and str((self.hub.home.states.get(eid) or {}).get("state")) in AWAY:
            await self.pause(1.0)
            waited += 1.0

    @staticmethod
    def _ours(attrs: dict[str, Any], called: str | None = None) -> str | None:
        names = [str(x) for x in attrs.get("source_list") or []]
        here = [n for n in names if (n.casefold() == called.casefold() if called else OURS.search(n))]
        return here[0] if len(here) == 1 else None

    async def wake(self, called: str | None = None) -> None:
        """The receiver on, and on the Apple TV, because a film is on its way. One that is on keeps its picture here:
        whether somebody is at the console is `keep`'s to find out."""
        rows = [(eid, state, mine) for eid, state, a in self._receivers() if (mine := self._ours(a, called))]
        if len(rows) != 1 or rows[0][1] not in AWAY:
            return
        eid, _, mine = rows[0]
        await self._on(eid)
        await self.hub.ha.call_service("media_player", "select_source", {"entity_id": eid, "source": mine})
        self._switched[eid] = time.time()
        self.hub.db.log("wall.receiver", "ok", target=eid, params={"on": True, "to": mine})

    async def off(self) -> bool:
        """The receiver off, where it shows the Apple TV or the console. Anything else on it is somebody's."""
        rows = [(eid, a) for eid, state, a in self._receivers() if state not in AWAY]
        if len(rows) != 1:
            return False
        eid, attrs = rows[0]
        if attrs.get("source") not in [n for n in (self._ours(attrs), self._console_input(attrs)) if n]:
            return False
        self.let_go()
        await self.hub.ha.call_service("media_player", "turn_off", {"entity_id": eid})
        self.hub.db.log("wall.receiver", "ok", target=eid, params={"on": False})
        return True

    # ------------------------------------------------------------ its volume

    def sound(self) -> dict[str, Any] | None:
        """{volume, muted, input} of the house's receiver while it is on. The volume reads as on its own display."""
        rows = [(eid, a) for eid, state, a in self._receivers() if state not in AWAY]
        if len(rows) != 1 or rows[0][1].get("volume_level") is None:
            return None
        eid, a = rows[0]
        now = time.time()
        level, muted = float(a["volume_level"]), bool(a.get("is_volume_muted"))
        if (asked := self._level.get(eid)) and now - asked[1] < HELD_S:
            level = asked[0]
        if (quiet := self._muted.get(eid)) and now - quiet[1] < HELD_S:
            muted = quiet[0]
        out: dict[str, Any] = {"volume": round(level * 100), "muted": muted}
        if a.get("source"):
            mine, shown = self._ours(a), str(a["source"])
            out["input"] = Picture(eid, shown, mine or "", shown == self._console_input(a)).words
        return out

    async def louder(self, by: int) -> dict[str, Any] | None:
        """One step up (1) or down (-1), or the sound off and on again (0). None: there is no receiver to ask."""
        was = self.sound()
        if was is None:
            return None
        eid = next(eid for eid, state, _ in self._receivers() if state not in AWAY)
        now = time.time()
        if by == 0:
            self._muted[eid] = (not was["muted"], now)
            await self.hub.ha.call_service("media_player", "volume_mute",
                                           {"entity_id": eid, "is_volume_muted": not was["muted"]})
            return self.sound()
        level = was["volume"] / 100
        to = round(max(0.0, min(level + by * STEP, max(LOUDEST, level) if by > 0 else 1.0)), 2)
        self._level[eid], self._muted[eid] = (to, now), (False, now)
        await self.hub.ha.call_service("media_player", "volume_set", {"entity_id": eid, "volume_level": to})
        if was["muted"]:
            await self.hub.ha.call_service("media_player", "volume_mute", {"entity_id": eid, "is_volume_muted": False})
        return self.sound()

    # ------------------------------------------------------------ which input is the console's

    def inputs(self) -> dict[str, Any] | None:
        """For the Connections page: the receiver's inputs, the one it shows, and the console's with how it is known."""
        rows = [a for _, _, a in self._receivers() if a.get("source_list")]
        if len(rows) != 1:
            return None
        a, kept = rows[0], self.hub.db.kv_get(KV_CONSOLE) or {}
        return {"names": [str(x) for x in a["source_list"]], "shows": a.get("source"),
                "console": self._console_input(a), "picked": bool(kept.get("picked"))}

    def choose(self, name: str) -> bool:
        """The console's input, by hand. An empty name goes back to telling by itself."""
        if not name:
            self.hub.db.kv_set(KV_CONSOLE, {})
            return True
        if name not in (self.inputs() or {}).get("names", []):
            return False
        self.hub.db.kv_set(KV_CONSOLE, {"name": name, "picked": True})
        return True

    def learn(self, playing: bool) -> None:
        """A game runs on the only console that is on, and the receiver has stood on one input: that one is its."""
        rows = [a for _, state, a in self._receivers() if state not in AWAY and a.get("source")]
        if not playing or len(rows) != 1 or self._console_input(rows[0]) or not (mine := self._ours(rows[0])) \
                or rows[0]["source"] == mine:
            self._seen = None
            return
        shown, now = str(rows[0]["source"]), time.time()
        if self._seen is None or self._seen[0] != shown:
            self._seen = (shown, now)
        elif now - self._seen[1] >= LEARN_S:
            self.hub.db.kv_set(KV_CONSOLE, {"name": shown, "picked": False})
            self.hub.db.log("wall.console_input", "ok", params={"input": shown})

    def look(self, called: str | None = None) -> Picture | None:
        """What the house's receiver shows, or None when that can't be told: it is off, there is none, or more than one
        input could be the Apple TV's. `called` is the receiver's name for that input, where a screen gives it."""
        found = [(eid, state, a, mine) for eid, state, a in self._receivers() if (mine := self._ours(a, called))]
        if len(found) != 1:
            return None
        eid, state, attrs, mine = found[0]
        source = attrs.get("source")
        if state in AWAY or not source:
            return None
        if time.time() - self._switched.get(eid, 0) < SETTLE_S:
            source = mine
        return Picture(eid, str(source), mine, source == self._console_input(attrs))

    async def switch(self, called: str | None = None) -> bool:
        """The Apple TV's picture, now. Who may ask is the caller's to check."""
        pic = self.look(called)
        if pic is None:
            return False
        if not pic.ours:
            data = {"entity_id": pic.entity, "source": pic.here}
            await self.hub.ha.call_service("media_player", "select_source", data)
            self._switched[pic.entity] = time.time()
            self.hub.db.log("wall.picture", "ok", target=pic.entity, params={"from": pic.source})
        return True

    async def in_use(self) -> bool:
        """Somebody is at the console: it runs something. One that only woke up shows its own menu."""
        await self.hub.wall_activity.refresh()
        console = self.hub.wall_activity.console("")
        return bool(console and console["game"])

    # ------------------------------------------------------------ after a start

    def keep(self, still: Any, called: str | None = None) -> None:
        """Hold the picture on the Apple TV while everything is waking up. `still()` False: that film is over."""
        self.let_go()
        self._watch = asyncio.get_running_loop().create_task(self._keep(still, called))

    def let_go(self) -> None:
        if self._watch is not None and not self._watch.done():
            self._watch.cancel()
        self._watch = None

    def keep_console(self, busy: Any) -> None:
        """The other way round: the console was asked for, and a projector that wakes can wake the Apple TV, which
        then takes the picture. `busy()` True: a film plays, so somebody wants that."""
        self.let_go()
        self._watch = asyncio.get_running_loop().create_task(self._keep_console(busy))

    async def _keep_console(self, busy: Any) -> None:
        waited, times = 0.0, 0
        while waited < CONSOLE_WATCH_S and times < MOST:
            await self.pause(SETTLE_S)      # Home Assistant tells of our own switch a while later
            waited += SETTLE_S
            if not self.elsewhere() or busy():
                continue
            try:
                await self._select_console()
            except Exception as exc:  # noqa: BLE001  the wall still offers the switch
                log.warning("picture not switched: %s", type(exc).__name__)
            times += 1

    async def _keep(self, still: Any, called: str | None) -> None:
        try:
            await self.wake(called)
        except Exception as exc:  # noqa: BLE001  the film goes on without it
            log.warning("receiver not turned on: %s", type(exc).__name__)
        waited, times = 0.0, 0
        while waited < WATCH_S and times < MOST:
            pic = self.look(called)
            if pic and not pic.ours and still() and not await self.in_use():
                try:
                    await self.switch(called)
                except Exception as exc:  # noqa: BLE001  the wall still offers the switch
                    log.warning("picture not switched: %s", type(exc).__name__)
                times += 1
            await self.pause(CHECK_S)
            waited += CHECK_S
