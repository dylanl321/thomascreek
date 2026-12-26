"""The PlayStation helper: wake, rest and buttons over the home network, for the hub (server/hub/playstation.py).

Copyright (C) 2026 the Thomas Creek contributors. This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by the Free Software Foundation, version 3 or later.
It comes without any warranty. See LICENSE. Only this folder is under that licence; it is built on pyremoteplay.

It listens on the NAS itself only, keeps nothing on disk and logs no address, account, key or PIN.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from typing import Any

from aiohttp import web
from pyremoteplay.controller import Controller
from pyremoteplay.ddp import async_get_status, wakeup
from pyremoteplay.oauth import async_get_user_account, get_login_url
from pyremoteplay.profile import UserProfile
from pyremoteplay.register import async_register
from pyremoteplay.session import Session
from pyremoteplay.util import add_regist_data, format_regist_key

log = logging.getLogger("playstation")

PORT = int(os.environ.get("PORT", "10311"))
BUTTONS = frozenset(Controller.buttons())
LEAVE_S = 45.0      # a session closes this long after its last press: nothing of ours stays on somebody's console
READY_S = 15.0
REST_S = 25.0
HOLD_S = 0.1        # how long a button is down
HOME_HOLD_S = 1.5   # PS held this long is the home screen; tapped, it is the control center
HOME_S = 4.0        # until the home screen stands with its game selected
NAME = "Thomas Creek"

RESTING = "It is in rest mode. Turn it on first."
SILENT = "The PlayStation doesn't answer. Check that it isn't fully off."


class Refused(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.message, self.status = message, status


def why_not(error: Any) -> str:
    """The library's own words, as something to do."""
    text = str(error or "")
    if "Another Remote Play" in text:
        return "Something else is using Remote Play on it. Close that first."
    if "restart" in text:
        return "Remote Play stopped working on the PlayStation. Restart the console."
    if "versions" in text:
        return "The PlayStation wants a newer version of Remote Play than the hub speaks."
    if "not registered" in text:
        return "The PlayStation no longer knows the hub. Link it again on the Connections page."
    return ("The PlayStation didn't let the hub in. Check that Remote Play is on in its settings, "
            "and that your user on it has no passcode.")


class Consoles:
    """One console at a time, one call at a time."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.session: Session | None = None
        self.controller: Controller | None = None
        self.whose = ""
        self._leaving: asyncio.TimerHandle | None = None

    @staticmethod
    async def status(host: str) -> dict[str, Any]:
        for _ in range(2):
            if got := await async_get_status(host):
                return got
        return {}

    async def pair(self, host: str, account: str, pin: str) -> dict[str, Any]:
        status = await self.status(host)
        if not status:
            raise Refused(SILENT, 503)
        if status.get("status-code") != 200:
            raise Refused(RESTING)
        got = await async_register(host, account, pin, timeout=5.0)
        if not got:
            raise Refused("The PlayStation didn't take the code. Open Pair Device there again for a new one: each works once, "
                          "for a few minutes, and only for the account that is signed in there.")
        profile = add_regist_data({"hosts": {}}, status, got)
        host_id = status["host-id"]
        kept = profile["hosts"][host_id]
        return {"id": host_id, "type": kept["type"],
                "data": {k: kept["data"][k] for k in ("RegistKey", "RP-Key")}}

    async def wake(self, host: str, keys: dict[str, Any]) -> None:
        wakeup(host, format_regist_key(keys["data"]["RegistKey"]), host_type=keys["type"])

    async def open(self, host: str, keys: dict[str, Any]) -> Session:
        if self.session is not None and self.session.is_ready and self.whose == keys["id"]:
            return self.session
        self.leave()
        status = await self.status(host)
        if not status:
            raise Refused(SILENT, 503)
        if status.get("status-code") != 200:
            raise Refused(RESTING)
        profile = UserProfile(NAME, {"id": NAME, "hosts": {keys["id"]: {"type": keys["type"], "data": keys["data"]}}})
        # No receiver: the picture it sends is thrown away, at the smallest size there is.
        session, controller = Session(host, profile), Controller()
        controller.connect(session)
        try:
            async with asyncio.timeout(READY_S):
                ok = await session.start(wakeup=False) and await session.async_wait(READY_S)
        except (OSError, TimeoutError) as exc:
            log.info("no session: %s", type(exc).__name__)
            ok = False
        if not ok:
            error = session.error
            session.stop()
            raise Refused(why_not(error), 502)
        self.session, self.controller, self.whose = session, controller, keys["id"]
        return session

    async def press(self, host: str, keys: dict[str, Any], button: str) -> None:
        await self.open(host, keys)
        assert self.controller is not None
        await self.controller.async_button(button, "tap", HOLD_S)
        self._later()

    async def play(self, host: str, keys: dict[str, Any]) -> None:
        """The game its home screen has selected: home first, from wherever it is, then X."""
        await self.open(host, keys)
        assert self.controller is not None
        await self.controller.async_button("PS", "tap", HOME_HOLD_S)
        await asyncio.sleep(HOME_S)
        await self.controller.async_button("CROSS", "tap", HOLD_S)
        self._later()

    async def rest(self, host: str, keys: dict[str, Any]) -> None:
        session = await self.open(host, keys)
        try:
            await session.async_standby()
            end = time.monotonic() + REST_S
            while time.monotonic() < end:
                if (await self.status(host)).get("status-code") == 620:
                    return
                await asyncio.sleep(1)
        finally:
            self.leave()
        raise Refused("The PlayStation is still on. A game may be asking something on the screen.", 504)

    def _later(self) -> None:
        if self._leaving is not None:
            self._leaving.cancel()
        self._leaving = asyncio.get_running_loop().call_later(LEAVE_S, self.leave)

    def leave(self) -> None:
        if self._leaving is not None:
            self._leaving.cancel()
        session, self.session, self._leaving, self.whose = self.session, None, None, ""
        if self.controller is not None:
            self.controller.disconnect()
            self.controller = None
        if session is not None:
            session.stop()


# ------------------------------------------------------------ the calls

HOST = re.compile(r"\d{1,3}(\.\d{1,3}){3}")
HEX = re.compile(r"[0-9a-fA-F]{8,128}")


def text(body: dict[str, Any], key: str, shape: str) -> str:
    value = body.get(key)
    if not isinstance(value, str) or not re.fullmatch(shape, value):
        raise Refused(f"{key} is missing or isn't one", 400)
    return value


def keys_of(body: dict[str, Any]) -> dict[str, Any]:
    keys = body.get("keys")
    data = keys.get("data") if isinstance(keys, dict) else None
    if not isinstance(keys, dict) or not isinstance(data, dict) or keys.get("type") not in ("PS4", "PS5") or \
            not isinstance(keys.get("id"), str) or \
            not all(isinstance(data.get(k), str) and HEX.fullmatch(data[k]) for k in ("RegistKey", "RP-Key")):
        raise Refused("keys are missing or aren't a console's", 400)
    return keys


def app() -> web.Application:
    consoles = Consoles()

    @web.middleware
    async def words(request: web.Request, handler: Any) -> web.StreamResponse:
        try:
            return await handler(request)
        except Refused as exc:
            return web.json_response({"error": exc.message}, status=exc.status)
        except web.HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001  its text can hold an address or a key: the kind is enough
            log.warning("%s: %s", request.path, type(exc).__name__)
            return web.json_response({"error": "The PlayStation helper stumbled. Try again."}, status=500)

    async def read(request: web.Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise Refused("Send a JSON object", 400)
        return body

    async def health(_: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def sign_in(_: web.Request) -> web.Response:
        return web.json_response({"url": get_login_url()})

    async def account(request: web.Request) -> web.Response:
        address = str((await read(request)).get("address") or "").strip()
        got = await async_get_user_account(address)
        if not got or not got.get("user_rpid"):
            raise Refused("Sony didn't take that address. Each one works once and only for a few minutes: sign in again "
                          "and copy the whole address of the page that says redirect.", 400)
        return web.json_response({"account": got["user_rpid"], "name": got.get("online_id") or ""})

    async def pair(request: web.Request) -> web.Response:
        body = await read(request)
        host, who = text(body, "host", HOST.pattern), text(body, "account", r"[A-Za-z0-9+/=]{8,24}")
        pin = text(body, "pin", r"\d{8}")
        async with consoles.lock:
            return web.json_response({"keys": await consoles.pair(host, who, pin)})

    async def wake(request: web.Request) -> web.Response:
        body = await read(request)
        await consoles.wake(text(body, "host", HOST.pattern), keys_of(body))
        return web.json_response({"ok": True})

    async def rest(request: web.Request) -> web.Response:
        body = await read(request)
        async with consoles.lock:
            await consoles.rest(text(body, "host", HOST.pattern), keys_of(body))
        return web.json_response({"ok": True})

    async def press(request: web.Request) -> web.Response:
        body = await read(request)
        button = str(body.get("button") or "").upper()
        if button not in BUTTONS:
            raise Refused("A PlayStation has no such button", 400)
        async with consoles.lock:
            await consoles.press(text(body, "host", HOST.pattern), keys_of(body), button)
        return web.json_response({"ok": True})

    async def play(request: web.Request) -> web.Response:
        body = await read(request)
        async with consoles.lock:
            await consoles.play(text(body, "host", HOST.pattern), keys_of(body))
        return web.json_response({"ok": True})

    async def leave(_: web.Request) -> web.Response:
        async with consoles.lock:
            consoles.leave()
        return web.json_response({"ok": True})

    async def closing(_: web.Application) -> None:
        consoles.leave()

    out = web.Application(middlewares=[words], client_max_size=16 * 1024)
    out.add_routes([web.get("/health", health), web.get("/sign-in", sign_in), web.post("/account", account),
                    web.post("/pair", pair), web.post("/wake", wake), web.post("/rest", rest),
                    web.post("/press", press), web.post("/play", play),
                    web.post("/leave", leave)])
    out.on_cleanup.append(closing)
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("pyremoteplay").setLevel(logging.CRITICAL)    # its lines name hosts and accounts
    web.run_app(app(), host="127.0.0.1", port=PORT, access_log=None)
