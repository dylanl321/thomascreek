"""The projector itself, over the home network (PJLink class 1, Dec 2026).

Dylan, Dec 24 2026: "The projector as of now turns on and off I assume from cec. But if this can make it better".

HDMI-CEC stays the one that switches it: the projector follows its Apple TV. The hub only looks, and steps in when the
two disagree after CEC has had its time: a film was started and the projector is still off, or the TV was turned off
here and the projector is still on. One wish at a time, the newest wins, so nothing here can wake what somebody just
turned off. It is never turned off while it shows another input than the Apple TV's: somebody may be on the console.

The address and the PJLink password are the admin page's `projector.host` and `projector.password`. Neither is logged.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from typing import Any

log = logging.getLogger("hub.projector")

HOST, PASSWORD = "projector.host", "projector.password"  # noqa: S105  names in the vault
PORT = 4352
ANSWER_S = 4.0
FRESH_S = 5.0       # a state this young is shown as it is
STALE_S = 60.0      # and one this old no longer counts
ON_AFTER_S = 20.0   # what CEC gets before the hub steps in
OFF_AFTER_S = 45.0
CHECK_S = 5.0
INPUT_KV = "projector.input"    # the input the Apple TV is on, learned while our app plays

STATES = {"0": "off", "1": "on", "2": "cooling", "3": "warming"}
ERRORS = {"ERR1": "doesn't know that command", "ERR2": "can't do that", "ERR3": "is busy warming up or cooling down",
          "ERR4": "reports a fault"}


class ProjectorError(Exception):
    """A short sentence to show or log. Never holds the address or the password."""


class Projector:
    pause = staticmethod(asyncio.sleep)     # tests make the waits instant

    def __init__(self, hub: Any):
        self.hub = hub
        self.port = PORT
        self.state: str | None = None
        self.input: str | None = None
        self.at = 0.0
        self.error: str | None = None
        self._tried = 0.0
        self._lock = asyncio.Lock()         # it takes one caller at a time
        self._looking: asyncio.Task[None] | None = None
        self._wish: asyncio.Task[None] | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.hub.vault.has(HOST))

    # ------------------------------------------------------------ talking to it

    async def _ask(self, *commands: str) -> list[str]:
        """The answers to `commands` ("POWR ?"), over one connection."""
        secret = self.hub.vault.get(HOST)
        if secret is None:
            raise ProjectorError("The projector's address isn't on the admin page yet")
        host = str(secret).strip()
        async with self._lock:
            writer = None
            try:
                async with asyncio.timeout(ANSWER_S):
                    reader, writer = await asyncio.open_connection(host, self.port)
                    hello = (await reader.readuntil(b"\r")).decode("ascii", "replace").split()
                    if hello[:1] != ["PJLINK"] or len(hello) < 2:
                        raise ProjectorError("What answers there isn't a projector")
                    prefix = self._sign(hello)
                    out = []
                    for command in commands:
                        writer.write(f"{prefix}%1{command}\r".encode("ascii"))
                        await writer.drain()
                        prefix = ""         # once per connection
                        said = (await reader.readuntil(b"\r")).decode("ascii", "replace").strip()
                        if said.upper().startswith("PJLINK ERRA"):
                            raise ProjectorError("The projector didn't take the password")
                        value = said.partition("=")[2]
                        if value in ERRORS:
                            raise ProjectorError(f"The projector {ERRORS[value]}")
                        out.append(value)
                    return out
            except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                raise ProjectorError("The projector doesn't answer") from None
            finally:
                if writer is not None:
                    writer.close()

    def _sign(self, hello: list[str]) -> str:
        if hello[1] == "0":
            return ""
        password = self.hub.vault.get(PASSWORD)
        if password is None or len(hello) < 3:
            raise ProjectorError("The projector wants its password")
        # The protocol's own digest: nothing to choose here.
        return hashlib.md5((hello[2] + str(password)).encode(), usedforsecurity=False).hexdigest()

    async def look(self) -> str:
        """Its state now: off, warming, on, cooling."""
        self._tried = time.time()
        try:
            power = STATES.get((await self._ask("POWR ?"))[0])
            if power is None:
                raise ProjectorError("The projector's answer couldn't be read")
            # It has no input to tell while it is off
            shown = (await self._ask("INPT ?"))[0] if power == "on" else None
        except ProjectorError as exc:
            if self.error != str(exc):
                log.info("projector: %s", exc)
            self.error = str(exc)
            raise
        self.state, self.input, self.at, self.error = power, shown, time.time(), None
        return power

    async def _look_quietly(self) -> str | None:
        try:
            return await self.look()
        except ProjectorError:
            return None

    async def turn(self, on: bool) -> None:
        await self._ask(f"POWR {int(on)}")
        self.state, self.at = "warming" if on else "cooling", time.time()
        self.hub.db.log("projector.power", "ok", params={"on": on})

    # ------------------------------------------------------------ what the wall shows

    def shown(self) -> str | None:
        """The last state worth showing. Asking for it looks again behind the answer when it is old."""
        if not self.enabled:
            return None
        now = time.time()
        if now - max(self.at, self._tried) > FRESH_S and (self._looking is None or self._looking.done()):
            self._tried = now
            try:
                self._looking = asyncio.get_running_loop().create_task(self._glance())
            except RuntimeError:
                pass
        return self.state if now - self.at < STALE_S else None

    async def _glance(self) -> None:
        await self._look_quietly()

    def learn(self) -> None:
        """Our app is playing on it right now, so what it shows is the Apple TV's input."""
        if self.state == "on" and self.input and time.time() - self.at < STALE_S \
                and self.hub.db.kv_get(INPUT_KV) != self.input:
            self.hub.db.kv_set(INPUT_KV, self.input)

    # ------------------------------------------------------------ stepping in

    def want(self, on: bool, still: Any = None, *, after: float | None = None) -> None:
        """Have it on, or off, once CEC had its time. `still()` False drops the wish: something else happened since."""
        self.forget_wish()
        if self.enabled:
            wait = after if after is not None else ON_AFTER_S if on else OFF_AFTER_S
            self._wish = asyncio.get_running_loop().create_task(self._settle(on, still or (lambda: True), wait))

    def forget_wish(self) -> None:
        if self._wish is not None and not self._wish.done():
            self._wish.cancel()
        self._wish = None

    async def _settle(self, on: bool, still: Any, wait: float) -> None:
        waited, there = 0.0, ("on", "warming") if on else ("off", "cooling")
        while waited < wait:
            if await self._look_quietly() in there:
                return
            await self.pause(CHECK_S)
            waited += CHECK_S
        state = await self._look_quietly()
        if state is None or state in there or not still():
            return
        if state in ("cooling", "warming"):     # on its way the other way: it takes no order until it is there
            for _ in range(30):
                await self.pause(CHECK_S)
                if await self._look_quietly() not in ("cooling", "warming"):
                    break
            if self.state in there or not still():
                return
        ours = self.hub.db.kv_get(INPUT_KV)
        if not on and (not ours or self.input != ours):
            log.info("projector: left on, it shows another input or the Apple TV's isn't known yet")
            return
        try:
            await self.turn(on)
        except ProjectorError as exc:
            log.warning("projector: not switched %s: %s", "on" if on else "off", exc)
