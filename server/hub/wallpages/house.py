"""The kinds the wall app draws itself without a hub page: another page or screen, Ask, Watch and an opened camera."""

from __future__ import annotations

from typing import Any

from . import Page

CHILDREN = ("page", "screen", "ask")


def pages(hub: Any) -> dict[str, Page | None]:
    return dict.fromkeys(("page", "screen", "ask", "watch", "camera"))
