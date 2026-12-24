"""`device:<entity id>`, `room:<area id>` and `devices:` on the wall tablets. What they say is hub/walldevices.py."""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any

from ..policy import Subject
from ..walldevices import DeviceError
from . import Ask, Page, PageError

CHILDREN = ("device", "room", "devices")  # their own rooms only, without doors or movement (WallDevices.may)


def pages(hub: Any) -> dict[str, Page]:
    async def told(made: Awaitable[dict[str, Any]]) -> dict[str, Any]:
        try:
            return await made
        except DeviceError as exc:
            raise PageError(exc.status, exc.code, exc.message) from None

    async def device(s: Subject, id: str, ask: Ask) -> dict[str, Any]:
        return await told(hub.wall_devices.device(s, id, ask.range))

    async def room(s: Subject, id: str, ask: Ask) -> dict[str, Any]:
        return await told(hub.wall_devices.room(s, id, ask.tab, ask.range))

    async def devices(s: Subject, id: str, ask: Ask) -> dict[str, Any]:
        """The id names a tab, so a tile can open straight on `devices:batteries`."""
        return await told(hub.wall_devices.house(s, ask.tab or id or None))

    return {"device": device, "room": room, "devices": devices}
