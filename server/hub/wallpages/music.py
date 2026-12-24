"""`music:<speaker>`: the wall app draws the Music page itself (server/docs/wall-music.md, hub/wallmusic.py)."""

from __future__ import annotations

from typing import Any

from . import Page

GROWN_UPS = {"music"}


def pages(hub: Any) -> dict[str, Page | None]:
    return {"music": None}
