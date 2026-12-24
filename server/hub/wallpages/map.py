"""The house in 3D (`map:`, `map:<floor or room>`). The app draws it from /v1/wall/map (server/docs/wall-map.md), so
there is no page here. It shows cameras, doors and movement, so it isn't among `CHILDREN`."""

from __future__ import annotations

from typing import Any

from . import Page


def pages(hub: Any) -> dict[str, Page | None]:
    return {"map": None}
