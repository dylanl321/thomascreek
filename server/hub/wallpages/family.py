"""The family's pages (hub/wallfamily.py): calendar, chores, dinner, shopping, timers and notes."""

from __future__ import annotations

from typing import Any

from ..policy import Subject
from ..wallfamily import KINDS, FamilyError
from . import Ask, Page, PageError

CHILDREN = ("notes",)  # a child may read notes and leave one


def pages(hub: Any) -> dict[str, Page | None]:
    def one(kind: str) -> Page:
        async def page(s: Subject, id: str, ask: Ask) -> dict[str, Any]:
            try:
                return await hub.wall_family.page(s, kind, id, ask.tab, ask.range)  # type: ignore[no-any-return]
            except FamilyError as exc:
                raise PageError(exc.status, exc.code, exc.message) from None
        return page

    return {kind: one(kind) for kind in KINDS}
