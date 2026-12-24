"""The list of visits over every camera. The wall app draws it itself, like an opened camera (hub/wallfootage.py)."""

from __future__ import annotations

from typing import Any

from . import Page


def pages(hub: Any) -> dict[str, Page | None]:
    return {"visits": None}
