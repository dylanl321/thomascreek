"""Whose picture is on the projector: the Apple TV's, or another box's on the same receiver (Dec 2026).

Dylan, Dec 25 2026: "there is no way to make sure we are on the Apple TV. When the projector turns on it will turn
on the ps5 and then the source changes to that".

The boxes meet in the receiver, and Home Assistant knows its inputs by name. The wall says when the picture isn't the
Apple TV's and offers to switch. After a start on the wall the hub watches for a while and switches back by itself what
only woke up. It never takes the picture from somebody: a PlayStation with a game or an app open is in use.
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
CHECK_S = 5.0
SETTLE_S = 15.0     # what Home Assistant needs to report a switch
RECEIVER_S = 12.0   # what a receiver takes to come on before it takes an input
MOST = 2            # after that somebody means it


@dataclass
class Picture:
    entity: str
    source: str     # the receiver's own name for the input it shows
    here: str       # and for the Apple TV's

    @property
    def ours(self) -> bool:
        return self.source == self.here

    @property
    def words(self) -> str:
        if self.ours:
            return "Apple TV"
        return "PlayStation" if CONSOLE.search(self.source) else self.source


class WallPicture:
    pause = staticmethod(asyncio.sleep)     # tests make the waits instant

    def __init__(self, hub: Any):
        self.hub = hub
        self._switched: dict[str, float] = {}
        self._watch: asyncio.Task[None] | None = None

    def _receivers(self) -> list[tuple[str, str, dict[str, Any]]]:
        return [(eid, str(st.get("state")), st.get("attributes") or {}) for eid, st in self.hub.home.states.items()
                if eid.startswith("media_player.") and
                (st.get("attributes") or {}).get("device_class") == "receiver"]

    @staticmethod
    def _console_input(attrs: dict[str, Any]) -> str | None:
        names = [str(x) for x in attrs.get("source_list") or []]
        for shape in (NAMED, CONSOLE):
            if len(got := [n for n in names if shape.search(n)]) == 1:
                return got[0]
        return None

    def elsewhere(self) -> bool:
        """The receiver is on, has an input for the console and shows another one."""
        rows = [(state, a, self._console_input(a)) for _, state, a in self._receivers()]
        rows = [r for r in rows if r[2]]
        if len(rows) != 1:
            return False
        state, attrs, mine = rows[0]
        return state not in AWAY and bool(attrs.get("source")) and attrs["source"] != mine

    async def to_console(self) -> bool:
        """The console's picture, because somebody asked for it: the receiver comes on for it where it is off."""
        rows = [(eid, state, a, self._console_input(a)) for eid, state, a in self._receivers()]
        rows = [r for r in rows if r[3]]
        if len(rows) != 1:
            return False
        eid, state, attrs, mine = rows[0]
        self.let_go()
        self._switched.pop(eid, None)   # what the Apple TV was promised a moment ago no longer counts
        if state in AWAY:
            await self.hub.ha.call_service("media_player", "turn_on", {"entity_id": eid})
            waited = 0.0
            while waited < RECEIVER_S and str((self.hub.home.states.get(eid) or {}).get("state")) in AWAY:
                await self.pause(1.0)
                waited += 1.0
        elif attrs.get("source") == mine:
            return True
        await self.hub.ha.call_service("media_player", "select_source", {"entity_id": eid, "source": mine})
        self.hub.db.log("wall.picture", "ok", target=eid, params={"from": attrs.get("source"), "to": mine})
        return True

    def look(self, called: str | None = None) -> Picture | None:
        """What the house's receiver shows, or None when that can't be told: it is off, there is none, or more than one
        input could be the Apple TV's. `called` is the receiver's name for that input, where a screen gives it."""
        found = []
        for eid, st in self.hub.home.states.items():
            attrs = st.get("attributes") or {}
            if not eid.startswith("media_player.") or attrs.get("device_class") != "receiver":
                continue
            names = [str(x) for x in attrs.get("source_list") or []]
            here = [n for n in names if (n.casefold() == called.casefold() if called else OURS.search(n))]
            if len(here) == 1:
                found.append((eid, st.get("state"), attrs.get("source"), here[0]))
        if len(found) != 1:
            return None
        eid, state, source, mine = found[0]
        if state in AWAY or not source:
            return None
        if time.time() - self._switched.get(eid, 0) < SETTLE_S:
            source = mine
        return Picture(eid, str(source), mine)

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

    async def _keep(self, still: Any, called: str | None) -> None:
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
