"""The kitchen's own cards (Dec 2026): tonight's dinner with when to start, and its recipe to cook from.

Dylan, Dec 23 2026: "Have views based on things going on ... Then we will work on the main floor kitchen". Read only: a
wall tablet doesn't run the ovens.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from .kitchen import _iso_minutes
from .policy import Subject
from .smart import clock, hm

if TYPE_CHECKING:
    from .state import Hub

COOK_BEFORE_MIN = 210       # an oven this long before dinner is dinner; earlier it is a cake
COOK_AFTER_MIN = 60
STEPS_MOST = 4000


def cooking_time(hub: "Hub", now: datetime) -> bool:
    at = hm(hub.config.smart.dinner_time, 1095)
    return -COOK_BEFORE_MIN <= now.hour * 60 + now.minute - at <= COOK_AFTER_MIN


def cooking(hub: "Hub") -> str | None:
    """What the oven is on for: tonight's recipe, around dinner time. None when no oven is on or there is nothing to
    cook from, so the kitchen never swaps its screen for an empty one."""
    dinner = hub.home.dinner or {}
    if not dinner.get("slug") or not cooking_time(hub, hub.policy.now()):
        return None
    if not any(hub.kitchen.oven_out(eid)["on"] for eid in hub.kitchen.ovens()):
        return None
    return str(dinner.get("title") or "dinner")


class KitchenCards:
    if TYPE_CHECKING:
        hub: Any

        async def _kept(self, key: str, fresh_s: float, keep_s: float, make: Any, sorry: str) -> Any: ...
        def _now(self) -> datetime: ...

    async def _recipe(self) -> dict[str, Any] | None:
        slug = (self.hub.home.dinner or {}).get("slug")
        if not slug or not self.hub.mealie.enabled:
            return None
        got: dict[str, Any] = await self._kept(f"recipe:{slug}", 900, 86400, lambda: self.hub.mealie.recipe(slug),
                                               "The recipe didn't answer. It is asked again shortly.")
        return got

    def _opens(self, s: Subject) -> dict[str, str]:
        """A tap opens the whole recipe: step by step, with a button for each time a step names."""
        ref = f"recipe:{(self.hub.home.dinner or {}).get('slug') or ''}"
        return {"open": ref} if ref != "recipe:" and self.hub.wall_pages.may_open(s, ref) else {}

    async def tonight(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        dinner = self.hub.home.dinner
        if not dinner or not dinner.get("title"):
            return {"line": "Nothing planned for tonight"}
        at = hm(self.hub.config.smart.dinner_time, 1095)
        sub = f"At {clock(at)}"
        try:
            recipe = await self._recipe()
        except Exception:  # noqa: BLE001  what's for dinner is known without its recipe
            recipe = None
        takes = _iso_minutes((recipe or {}).get("total_time"))
        now = self._now()
        if takes and takes < at:
            begin = at - takes
            sub += f" · takes {takes // 60} h {takes % 60:02d}" if takes >= 60 else f" · takes {takes} min"
            if now.hour * 60 + now.minute <= begin:
                sub += f", so start by {clock(begin)}"
        return {"card": {"icon": "🍽️", "big": dinner["title"], "sub": sub}, **self._opens(s)}

    async def recipe(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """Tonight's recipe: `params.part` is `steps` or `ingredients`."""
        part = (tile.get("params") or {}).get("part")
        r = await self._recipe()
        if r is None:
            planned = (self.hub.home.dinner or {}).get("title")
            return {"title": "Ingredients" if part == "ingredients" else "Recipe",
                    "line": "No recipe with tonight's dinner" if planned else "Nothing planned for tonight"}
        if part == "ingredients":
            rows = [{"name": str(i).strip()} for i in r.get("ingredients") or [] if str(i or "").strip()]
            serves = str(r.get("servings") or "").strip()
            return {"title": "Ingredients", "line": (f"For {serves}" if serves.isdigit() else None) if rows
                    else "The recipe lists no ingredients", "card": {"rows": rows[:40]}, **self._opens(s)}
        steps = [" ".join(str(x).split()) for x in r.get("steps") or [] if str(x or "").strip()]
        text = "\n\n".join(f"{n}. {x}" for n, x in enumerate(steps, 1))
        return {"title": r.get("title") or "Recipe", "line": None if text else "The recipe has no steps written down",
                "card": {"text": text[:STEPS_MOST]} if text else {}, **self._opens(s)}
