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

    def _ideas(self) -> list[dict[str, Any]]:
        """Today's few recipes to pick from (hub/smart.py, the same ones the phones offer). Only while nothing is
        planned."""
        got = self.hub.smart.dinner_ideas
        if (self.hub.home.dinner or {}).get("title") or got.get("day") != self._now().date().isoformat():
            return []
        return list(got.get("items") or [])

    async def _recipe(self, slug: str | None) -> dict[str, Any] | None:
        if not slug or not self.hub.mealie.enabled:
            return None
        got: dict[str, Any] = await self._kept(f"recipe:{slug}", 900, 86400, lambda: self.hub.mealie.recipe(slug),
                                               "The recipe didn't answer. It is asked again shortly.")
        return got

    def _opens(self, s: Subject, slug: str | None) -> dict[str, str]:
        """A tap opens the whole recipe: step by step, with a button for each time a step names."""
        return {"open": f"recipe:{slug}"} if slug and self.hub.wall_pages.may_open(s, f"recipe:{slug}") else {}

    async def _begin(self, dinner: dict[str, Any], at: int) -> int | None:
        """The minute of the day to start cooking for dinner at `at`, where the recipe says how long it takes."""
        try:
            recipe = await self._recipe(dinner.get("slug"))
        except Exception:  # noqa: BLE001  what's for dinner is known without its recipe
            return None
        takes = _iso_minutes((recipe or {}).get("total_time"))
        return at - takes if takes and takes < at else None

    async def tonight(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        dinner = self.hub.home.dinner
        if not dinner or not dinner.get("title"):
            ideas = [{"name": i["title"], **self._opens(s, i["slug"])} for i in self._ideas()]
            if ideas:
                return {"title": "Nothing planned tonight. Some ideas", "card": {"rows": ideas}}
            return {"line": "Nothing planned for tonight"}
        at = hm(self.hub.config.smart.dinner_time, 1095)
        sub = f"At {clock(at)}"
        begin, now = await self._begin(dinner, at), self._now()
        if begin is not None:
            takes = at - begin
            sub += f" · takes {takes // 60} h {takes % 60:02d}" if takes >= 60 else f" · takes {takes} min"
            if now.hour * 60 + now.minute <= begin:
                sub += f", so start by {clock(begin)}"
        return {"card": {"icon": "🍽️", "big": dinner["title"], "sub": sub}, **self._opens(s, dinner.get("slug"))}

    async def recipe(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """Tonight's recipe, or the first idea while nothing is planned. `params.part` is `steps` or `ingredients`."""
        part = (tile.get("params") or {}).get("part")
        ideas = self._ideas()
        slug = ideas[0]["slug"] if ideas else (self.hub.home.dinner or {}).get("slug")
        r = await self._recipe(slug)
        if r is None:
            planned = (self.hub.home.dinner or {}).get("title")
            return {"title": "Ingredients" if part == "ingredients" else "Recipe",
                    "line": "No recipe with tonight's dinner" if planned else "Nothing planned for tonight"}
        if part == "ingredients":
            rows = [{"name": str(i).strip()} for i in r.get("ingredients") or [] if str(i or "").strip()]
            serves = str(r.get("servings") or "").strip()
            line = (f"For {serves}" if serves.isdigit() else None) if rows else "The recipe lists no ingredients"
            return {"title": "Ingredients", "line": line, "card": {"rows": rows[:40]}, **self._opens(s, slug)}
        steps = [" ".join(str(x).split()) for x in r.get("steps") or [] if str(x or "").strip()]
        text = "\n\n".join(f"{n}. {x}" for n, x in enumerate(steps, 1))
        title = r.get("title") or "Recipe"
        return {"title": f"An idea for tonight: {title}" if ideas else title,
                "line": None if text else "The recipe has no steps written down",
                "card": {"text": text[:STEPS_MOST]} if text else {}, **self._opens(s, slug)}
