"""When this tablet's screen is off: `sleep:`, opened from the moon on the bottom bar (hub/wallsleep.py)."""

from __future__ import annotations

from typing import Any

from ..policy import Subject
from ..wallsleep import SleepError
from . import Ask, Page, PageError


def pages(hub: Any) -> dict[str, Page | None]:
    async def sleep(s: Subject, ident: str, ask: Ask) -> dict[str, Any]:
        try:
            return hub.wall_sleep.page(s)
        except SleepError as exc:
            raise PageError(exc.status, exc.code, exc.message) from None

    return {"sleep": sleep}
