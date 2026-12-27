"""The basement's PlayStation from the wall: on, rest mode, its picture and its buttons (Dec 2026).

Dylan, Dec 25 2026: "I still want to control the ps5 tho". Its HDMI Device Link can stay off: everything here goes over
the home network. Whether it is on is its own answer to a search (hub/wallactivity.py). Switching it is Sony's Remote
Play protocol, which a small service beside the hub speaks (`playstation/` in this repository, GPL, only on the NAS's
own loopback). It keeps nothing; the hub hands it the console's address and keys with each call.

Linking it is once, on the Connections page: sign in at Sony, paste the address it ends on, type the console's 8 digits.
The vault keeps the account's id and the console's keys. No password reaches the hub, and none of it is logged.

Turning it on also turns on the projector and puts the receiver on the console's input, since somebody asked for it.
"All off" rests it and turns off the projector and the receiver with it.
Nothing here runs by itself: every switch and press comes from a button.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import TYPE_CHECKING, Any

import httpx

from .projector import ProjectorError

if TYPE_CHECKING:
    from .policy import Subject

log = logging.getLogger("hub.playstation")

ACCOUNT, KEYS = "playstation.account", "playstation.keys"      # names in the vault
ACTIONS = ("console.power", "console.show", "console.press", "console.play")
NOT_LINKED = "The PlayStation isn't linked yet. That is on the hub's Connections page"
# What a hand on the wall needs to start or stop something. A game is played with its own controller.
BUTTONS = {"ps": "PS", "up": "▲", "options": "Options", "cross": "✕", "circle": "◯",
           "left": "◀", "down": "▼", "right": "▶", "square": "□", "triangle": "△"}

CALL_S = 45.0           # resting takes the console a while
SOON_S = 0.7            # a press that takes longer than this is told as on its way
WAKING_S = 60.0
TROUBLE_S = 60.0        # how long a failure stays on the tile
PRESS_QUEUE = 4         # an impatient hand never plays on for a minute
CHECK_S = 3.0
SETTLE_S = 8.0          # it answers "on" a while before it takes buttons
PLAY_TRIES = 3
UP_TTL_S, DOWN_TTL_S = 60.0, 15.0


class ConsoleError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class PlayStation:
    pause = staticmethod(asyncio.sleep)     # tests make the waits instant

    def __init__(self, hub: Any):
        self.hub = hub
        self._up: tuple[float, bool] | None = None
        self._looking: asyncio.Task[bool] | None = None
        self._job: asyncio.Task[None] | None = None         # turning on or off
        self._doing: tuple[str, float] | None = None        # "on" or "off", since when
        self._trouble: tuple[str, float] | None = None
        self._presses: set[asyncio.Task[None]] = set()
        self._order = asyncio.Lock()                        # presses arrive in the order they were made

    # ------------------------------------------------------------ is it there

    @property
    def paired(self) -> bool:
        return bool(self.hub.vault.has(KEYS))

    def ready(self) -> bool:
        """Linked, and the helper answers. Known from the last look, which this renews behind the answer."""
        if not self.paired or not self.hub.config.playstation.enabled:
            return False
        fresh = self._up and time.monotonic() - self._up[0] < (UP_TTL_S if self._up[1] else DOWN_TTL_S)
        if not fresh and (self._looking is None or self._looking.done()):
            try:
                self._looking = asyncio.get_running_loop().create_task(self.answers())
            except RuntimeError:
                pass
        return bool(self._up and self._up[1])

    async def answers(self) -> bool:
        was = self._up[1] if self._up else None
        try:
            up = bool((await self._call("GET", "/health", wait=2.0)).get("ok"))
        except ConsoleError:
            up = False
        self._up = (time.monotonic(), up)
        if up != was:
            if was:
                log.warning("the PlayStation helper stopped answering; its buttons go away until it does")
            self._changed(True)
        return up

    async def _call(self, method: str, path: str, body: dict[str, Any] | None = None,
                    wait: float = CALL_S) -> dict[str, Any]:
        cfg = self.hub.config.playstation
        try:
            async with httpx.AsyncClient(timeout=wait, trust_env=False) as client:
                r = await client.request(method, f"http://{cfg.host}:{cfg.port}{path}", json=body)
                got = r.json()
        except (httpx.HTTPError, ValueError):
            raise ConsoleError(503, "unavailable", "The hub's PlayStation helper isn't running") from None
        if not isinstance(got, dict):
            got = {}
        if r.status_code != 200:
            raise ConsoleError(503 if r.status_code >= 500 else 409, "refused",
                               str(got.get("error") or "The PlayStation didn't take that")[:300])
        return got

    def _console(self) -> dict[str, Any] | None:
        """The linked console, on or resting, as it last answered."""
        keys = self._keys()
        return self.hub.wall_activity.known(keys["id"]) if keys else None

    def _keys(self) -> dict[str, Any] | None:
        secret = self.hub.vault.get(KEYS)
        if secret is None:
            return None
        try:
            keys = json.loads(str(secret))
        except ValueError:
            return None
        return keys if isinstance(keys, dict) and keys.get("id") else None

    async def _there(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """The keys and the console, looked for once more when it hasn't answered lately."""
        keys = self._keys()
        if keys is None:
            raise ConsoleError(409, "not_linked", NOT_LINKED)
        console = self._console()
        if console is None:
            await self.hub.wall_activity.refresh()
            console = self._console()
        if console is None:
            raise ConsoleError(503, "unavailable", "The PlayStation doesn't answer. If its light is off, press its "
                                                   "power button once")
        return keys, console

    def _changed(self, tiles_too: bool = False) -> None:
        """The tablets read their tiles again, and with `tiles_too` which tiles there are."""
        if tiles_too:
            self.hub.bus.publish({"type": "wall_screen", "data": {"reason": "console"}})
        self.hub.bus.publish({"type": "wall_data", "data": {}})

    # ------------------------------------------------------------ linking it

    async def sign_in_url(self) -> str:
        return str((await self._call("GET", "/sign-in", wait=5.0)).get("url") or "")

    async def signed_in(self, address: str) -> str:
        """The page Sony ended on. Gives the account's own name."""
        got = await self._call("POST", "/account", {"address": address}, wait=20.0)
        self.hub.vault.set(ACCOUNT, str(got["account"]))
        return str(got.get("name") or "your account")

    async def link(self, pin: str) -> None:
        account = self.hub.vault.get(ACCOUNT)
        if account is None:
            raise ConsoleError(409, "not_signed_in", "Sign in at Sony first")
        digits = "".join(c for c in pin if c.isdigit())
        if len(digits) != 8:
            raise ConsoleError(400, "bad_params", "The code on the PlayStation has 8 digits")
        await self.hub.wall_activity.refresh()
        on = [c for c in self.hub.wall_activity.answering() if c["on"]]
        if len(on) != 1:
            raise ConsoleError(409, "not_found", "No PlayStation that is on was found on the home network" if not on
                               else "More than one PlayStation is on. Leave on only the one to link")
        got = await self._call("POST", "/pair", {"host": on[0]["host"], "account": str(account), "pin": digits})
        self.hub.vault.set(KEYS, json.dumps(got["keys"]))
        await self.answers()
        self._changed(True)

    def unlink(self) -> None:
        self.hub.vault.delete(KEYS)
        self.hub.vault.delete(ACCOUNT)
        self._changed(True)

    # ------------------------------------------------------------ what the wall shows

    def shown(self) -> dict[str, Any]:
        """{state: on|off|starting|resting|silent, line?}: what the tile says besides the console's own words."""
        console, now = self._console(), time.time()
        if console is None and not self.hub.wall_activity.asked:
            return {"state": "looking"}     # the hub has just started
        out: dict[str, Any] = {"state": "silent" if console is None else "on" if console["on"] else "off"}
        if self._doing and now - self._doing[1] < WAKING_S:
            if self._doing[0] == "on" and out["state"] != "on":
                out["state"] = "starting"
            elif self._doing[0] == "off" and out["state"] == "on":
                out["state"] = "resting"
        if self._trouble and now - self._trouble[1] < TROUBLE_S:
            out["line"] = self._trouble[0]
        return out

    # ------------------------------------------------------------ switching it

    def check(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """The params this action takes, or a refusal."""
        if not self.paired:
            raise ConsoleError(409, "not_linked", NOT_LINKED)
        if action == "console.power":
            if not isinstance(params.get("on"), bool):
                raise ConsoleError(400, "bad_params", "Say on or off")
            return {"on": params["on"], **({"all": True} if params.get("all") is True and not params["on"] else {})}
        if action == "console.press":
            if params.get("button") not in BUTTONS:
                raise ConsoleError(400, "bad_params", "That button isn't on the wall")
            return {"button": params["button"]}
        return {}

    async def run(self, action: str, params: dict[str, Any]) -> str | None:
        """What to say, or None when the screen itself is the answer."""
        self._trouble = None
        if action == "console.play":
            return await self._play()
        if action == "console.power":
            return await (self._wake() if params["on"] else self._rest(everything=params.get("all") is True))
        if action == "console.show":
            if not await self.hub.wall_picture.to_console():
                raise ConsoleError(503, "unavailable",
                                   "The receiver didn't switch. Choose the PlayStation with its remote")
            self._changed()
            return "Switching the picture to the PlayStation"
        return await self._press(params["button"])

    async def _wake(self) -> str:
        keys, console = await self._there()
        await self._call("POST", "/wake", {"host": console["host"], "keys": keys}, wait=5.0)
        self._start("on", self._bring(keys, console))
        return "Turning on the PlayStation"

    async def _bring(self, keys: dict[str, Any], console: dict[str, Any]) -> None:
        """The projector and the picture, while it wakes. One that slept deeply gets the call again."""
        # A film's own watch would take the picture back to the Apple TV.
        self.hub.wall_picture.let_go()
        await asyncio.gather(self._lamp(), self._picture())
        end = time.monotonic() + WAKING_S
        tries = 0
        while time.monotonic() < end and tries < int(WAKING_S / CHECK_S):
            tries += 1
            await self.hub.wall_activity.refresh()
            now = self._console()
            if now and now["on"]:
                return
            if tries % 4 == 0:
                await self._call("POST", "/wake", {"host": console["host"], "keys": keys}, wait=5.0)
            await self.pause(CHECK_S)
        raise ConsoleError(504, "slow", "The PlayStation didn't wake. In its settings, Features Available in Rest "
                                        "Mode, turn on both network options")

    async def _play(self) -> str:
        """On if it rests, its picture on the projector, and the game its home screen has selected."""
        keys, console = await self._there()
        if console["on"]:
            self._start("play", self._open_game(keys, self._picture()))
            return "Opening the game"
        await self._call("POST", "/wake", {"host": console["host"], "keys": keys}, wait=5.0)
        self._start("on", self._open_game(keys, self._bring(keys, console), woken=True))
        return "Turning on the PlayStation, then its game"

    async def _open_game(self, keys: dict[str, Any], first: Any, *, woken: bool = False) -> None:
        await first
        for left in reversed(range(PLAY_TRIES if woken else 1)):
            if woken:
                await self.pause(SETTLE_S)
            _, console = await self._there()
            try:
                async with self._order:
                    await self._call("POST", "/play", {"host": console["host"], "keys": keys})
                return
            except ConsoleError:
                if not left:
                    raise

    async def _lamp(self) -> None:
        lamp = self.hub.projector
        if not lamp.enabled:
            return
        lamp.forget_wish()
        try:
            if await lamp.look() == "off":
                await lamp.turn(True)
        except ProjectorError as exc:
            log.info("the projector stayed as it was: %s", exc)

    async def _picture(self) -> None:
        try:
            if not await self.hub.wall_picture.to_console():
                log.info("no receiver input is the console's")
                return
            self.hub.wall_picture.keep_console(self.hub.wall_media.starting)
        except Exception as exc:  # noqa: BLE001  the wall still offers the switch
            log.warning("picture not switched: %s", type(exc).__name__)

    async def _rest(self, *, everything: bool = False) -> str:
        keys, console = await self._there()
        self.hub.wall_picture.let_go()
        self._start("off", self._to_rest(keys, console, everything=everything))
        return "Turning everything off" if everything else "The PlayStation is going to rest mode"

    async def _to_rest(self, keys: dict[str, Any], console: dict[str, Any], *, everything: bool = False) -> None:
        try:
            await self._call("POST", "/rest", {"host": console["host"], "keys": keys})
        finally:
            # A console that won't rest is said on the tile; the lamp needn't burn for it.
            if everything and not self.hub.wall_picture.elsewhere():
                await self.dark()
        await self.hub.wall_activity.refresh()

    async def dark(self) -> None:
        """The receiver and the lamp off. The evening is over: the tablets go back to the room's own page."""
        self.hub.wall_activity.over()
        lamp = self.hub.projector
        try:
            await self.hub.wall_picture.off()
        except Exception as exc:  # noqa: BLE001  the projector still goes off
            log.warning("receiver not turned off: %s", type(exc).__name__)
        if not lamp.enabled:
            return
        lamp.forget_wish()
        try:
            if await lamp.look() == "on":
                await lamp.turn(False)
                self.hub.bus.publish({"type": "wall_screen", "data": {"reason": "projector"}})
        except ProjectorError as exc:
            log.info("the projector stayed as it was: %s", exc)

    def _start(self, what: str, work: Any) -> None:
        """One at a time: the newest wish wins."""
        if self._job is not None and not self._job.done():
            self._job.cancel()

        async def go() -> None:
            mine = self._doing
            try:
                await work
            except ConsoleError as exc:
                self._failed(exc)
            except Exception as exc:  # noqa: BLE001  its text can hold an address
                log.warning("playstation %s: %s", what, type(exc).__name__)
                self._failed(ConsoleError(500, "failed", "The PlayStation didn't do that. Try again"))
            finally:
                if self._doing is mine:
                    self._doing = None
                    self._changed()

        self._doing = (what, time.time())
        self._job = asyncio.get_running_loop().create_task(go())
        self._changed()

    def _failed(self, exc: ConsoleError) -> None:
        log.info("playstation: %s", exc.code)
        self._trouble = (exc.message, time.time())
        self._changed()

    async def _press(self, button: str) -> str | None:
        keys, console = await self._there()
        if not console["on"]:
            raise ConsoleError(409, "not_now", "The PlayStation is resting. Turn it on first")
        if len(self._presses) >= PRESS_QUEUE:
            raise ConsoleError(429, "busy", "Still on the last presses")

        async def go() -> None:
            async with self._order:
                await self._call("POST", "/press", {"host": console["host"], "keys": keys, "button": button})

        task = asyncio.get_running_loop().create_task(go())
        self._presses.add(task)
        done, _ = await asyncio.wait({task}, timeout=SOON_S)
        if done:
            self._presses.discard(task)
            task.result()       # a refusal is said at once
            return None

        def later(t: asyncio.Task[None]) -> None:
            self._presses.discard(t)
            if not t.cancelled() and isinstance(exc := t.exception(), ConsoleError):
                self._failed(exc)

        task.add_done_callback(later)
        return "Connecting to the PlayStation"

    # ------------------------------------------------------------ the tile's buttons

    def buttons(self, s: "Subject", make: Any, small: bool = False) -> list[dict[str, Any]]:
        """`make` is the cards' own: it leaves out what this caller may not press. A `small` tile has room for two."""
        state = self.shown()["state"]
        out = []
        if state == "off":
            out.append(make(s, "Turn on", "console.power", None, {"on": True}))
            out.append(make(s, "Play game", "console.play", None, {}))
        elif state == "on":
            if not small:
                out.append(make(s, "Open game", "console.play", None, {}))
            # Rest mode keeps its place: it slid under the finger that had just pressed "Show it" (Dec 26 2026).
            if rest := make(s, "Rest mode", "console.power", None, {"on": False}):
                out.append({**rest, "confirm": "Tap again"})
            if self.hub.wall_picture.elsewhere():
                out.append(make(s, "Show it", "console.show", None, {}))
            if not self.hub.wall_picture.elsewhere() and \
                    (dark := make(s, "All off", "console.power", None, {"on": False, "all": True})):
                out.append({**dark, "confirm": "Tap again"})
        return [b for b in out if b]
