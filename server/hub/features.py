"""Which house-app features have something behind them (Dec 2026 review: no empty screens).

Each feature has a ``state`` the apps draw from:

- ``ready``: set up and has content. Show it.
- ``empty``: set up, nothing in it yet. Show it with ``detail`` (what to do first).
- ``setup``: needs a key or a setting on the hub page. Grown-ups who run the hub (admins) see it with ``detail``
  saying what is missing; everyone else gets ``hidden: true``.
- ``off``: turned off on the hub. Hidden for everyone.

``hidden`` is the hub's decision; the apps only follow it. ``detail`` is one short line for the tile.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

log = logging.getLogger("hub.features")

RECIPES_TTL_S = 600.0


class Features:
    def __init__(self, hub: Any):
        self.hub = hub
        self._recipes: tuple[float, int | None] = (0.0, None)
        self._recipes_task: asyncio.Task | None = None

    # -- recipe count, cached for the house -----------------------------------
    def recipe_count(self) -> int | None:
        """The number of recipes in Mealie, refreshed in the background; None until the first answer."""
        at, n = self._recipes
        if time.time() - at > RECIPES_TTL_S and (self._recipes_task is None or self._recipes_task.done()):
            try:
                self._recipes_task = asyncio.get_running_loop().create_task(self._count_recipes())
            except RuntimeError:  # no loop (a plain test): keep the last answer
                pass
        return n

    async def _count_recipes(self) -> None:
        m = self.hub.mealie
        if not m.enabled:
            self._recipes = (time.time(), None)
            return
        try:
            r = await m.recipes(per_page=1)
            self._recipes = (time.time(), int(r.get("total") or 0))
        except Exception as exc:  # noqa: BLE001
            log.info("features: recipe count failed: %s", type(exc).__name__)
            self._recipes = (time.time(), self._recipes[1])

    # -- the list -------------------------------------------------------------
    def for_subject(self, s: Any) -> dict[str, dict[str, Any]]:
        admin = s.role == "admin"
        out = {
            "inventory": self._inventory(admin),
            "workshop": self._workshop(admin),
            "youtube": self._youtube(s),
            "recipes": self._recipes_state(admin),
            "tree": self._tree(s),
            "house_guide": self._house_guide(s),
        }
        for f in out.values():
            f["hidden"] = f["state"] == "off" or (f["state"] == "setup" and not admin)
            if f["hidden"]:
                f.pop("detail", None)
        return out

    def setup_list(self) -> list[dict[str, Any]]:
        """What only an admin can add on the hub page, for the admin page and the app's Systems screen."""
        out = []
        for fid, f in self.for_subject(_Admin()).items():
            if f["state"] == "setup":
                out.append({"id": fid, "title": f["title"], "detail": f.get("detail"), "keys": f.get("keys", [])})
        return out

    def _inventory(self, admin: bool) -> dict[str, Any]:
        hb = self.hub.homebox
        title = "Inventory"
        has_pw = bool(hb.cfg.password_secret and hb.secret(hb.cfg.password_secret))
        if hb.enabled and has_pw:
            if hb.last_error:
                return {"state": "ready", "title": title, "detail": "Not answering right now"}
            return {"state": "ready", "title": title, "detail": "Where is it?"}
        keys = [] if has_pw else [hb.cfg.password_secret or "homebox.password"]
        if not has_pw and not hb.enabled:
            detail = "Needs Homebox turned on and its password added on the hub page"
        elif not has_pw:
            detail = "Needs the Homebox password on the hub page"
        else:
            detail = "Needs Homebox turned on in the hub settings"
        return {"state": "setup", "title": title, "keys": keys, "detail": detail}

    def _workshop(self, admin: bool) -> dict[str, Any]:
        ws = self.hub.workshop
        title = "Workshop"
        if not ws.enabled:
            return {"state": "off", "title": title}
        printers = list(ws.printers.values())
        ready = [p for p in printers if not p.missing()]
        if ready:
            return {"state": "ready", "title": title, "count": len(ready)}
        keys = sorted({k for p in printers for k in p.missing()})
        return {"state": "setup", "title": title, "keys": keys,
                "detail": "Needs the printer's access code, serial and address on the hub page"}

    def _youtube(self, s: Any) -> dict[str, Any]:
        yt = self.hub.youtube
        title = "Kids' YouTube"
        if not yt.enabled:
            return {"state": "off", "title": title}
        n = len(self.hub.db.all("SELECT id FROM yt_sources"))
        if n == 0:
            detail = "Add a channel to start" if s.role in ("admin", "adult", "child") else "Nothing added yet"
            return {"state": "empty", "title": title, "count": 0, "detail": detail}
        return {"state": "ready", "title": title, "count": n}

    def _recipes_state(self, admin: bool) -> dict[str, Any]:
        m = self.hub.mealie
        title = "Recipes"
        if not m.enabled:
            return {"state": "setup", "title": title, "keys": [m.cfg.token_secret] if m.cfg.token_secret else [],
                    "detail": "Needs Mealie on the hub page"}
        n = self.recipe_count()
        if n == 0:
            return {"state": "empty", "title": title, "count": 0, "detail": "Add a recipe from a link"}
        f: dict[str, Any] = {"state": "ready", "title": title}
        if n is not None:
            f["count"] = n
        return f


    def _tree(self, s: Any) -> dict[str, Any]:
        t = self.hub.tree_lights
        title = t.cfg.name
        if not t.enabled or s.role not in ("admin", "adult", "child", "tablet"):
            return {"state": "off", "title": title}
        if t.last_error:
            return {"state": "ready", "title": title, "detail": "Not answering right now"}
        return {"state": "ready", "title": title, "detail": t.summary or "Lights, vibes and colors"}

    def _house_guide(self, s: Any) -> dict[str, Any]:
        g = self.hub.house_guide
        if not g.enabled or s.role not in ("admin", "adult", "child"):
            return {"state": "off", "title": g.title}
        return {"state": "ready", "title": g.title, "detail": "Fix it, breakers, water"}


class _Admin:
    role = "admin"
