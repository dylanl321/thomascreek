"""Mealie (meals, shopping), Homebox (inventory), Family Command Center
(chores, rewards, calendar) and the holiday show player.
"""

from __future__ import annotations

import asyncio
import time
from datetime import date, timedelta
from typing import Any

import httpx

from ..config import ShowPlayerConfig
from .base import Adapter, AdapterError, ServiceError, log

FAVORITE_TAG = "Favorite"
OVEN_TAG = "Oven"
TODAY_FRESH_S = 15.0   # a board day this new is used as is
TODAY_STALE_S = 600.0  # older than fresh but this new: shown at once, refreshed behind


def _servings(r: dict[str, Any]) -> str | None:
    v = r.get("recipeServings") or r.get("recipeYield") or r.get("recipeYieldQuantity")
    if v in (None, "", 0):
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v)


class Mealie(Adapter):
    name = "mealie"
    title = "Meals"
    ping_path = "/api/users/self"

    def auth_headers(self) -> dict[str, str]:
        token = self.secret(self.cfg.token_secret)
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _recipe(self, entry: dict[str, Any]) -> dict[str, Any]:
        r = entry.get("recipe") or {}
        rid = r.get("id")
        return {
            "date": entry.get("date"),
            "meal": entry.get("entryType"),
            "title": r.get("name") or entry.get("title"),
            "slug": r.get("slug"),
            "image_url": f"/v1/meals/image/{rid}" if rid else None,
            "recipe_id": rid, "total_time": r.get("totalTime"),
        }

    async def today(self) -> list[dict[str, Any]]:
        data = await self.get_json("/api/households/mealplans/today")
        return [self._recipe(e) for e in (data or [])]

    async def week(self) -> list[dict[str, Any]]:
        start = date.today()
        data = await self.get_json(
            "/api/households/mealplans",
            params={"start_date": start.isoformat(), "end_date": (start + timedelta(days=6)).isoformat(), "perPage": 50},
        )
        return [self._recipe(e) for e in data.get("items", [])]

    async def image(self, recipe_id: str) -> tuple[bytes, str]:
        resp = await self.request("GET", f"/api/media/recipes/{recipe_id}/images/min-original.webp")
        return resp.content, resp.headers.get("content-type", "image/webp")

    async def shopping(self) -> list[dict[str, Any]]:
        lists = await self.get_json("/api/households/shopping/lists", params={"perPage": 20})
        out = []
        for sl in lists.get("items", []):
            detail = await self.get_json(f"/api/households/shopping/lists/{sl['id']}")
            out.append({
                "id": sl["id"],
                "name": sl.get("name"),
                "items": [
                    {"id": i["id"], "text": i.get("display") or i.get("note") or "", "done": bool(i.get("checked"))}
                    for i in detail.get("listItems", [])
                ],
            })
        return out

    async def set_item_done(self, item_id: str, done: bool) -> Any:
        item = await self.get_json(f"/api/households/shopping/items/{item_id}")
        item["checked"] = bool(done)
        resp = await self.request("PUT", f"/api/households/shopping/items/{item_id}", json=item)
        return resp.json() if resp.content else None

    # -- recipes ---------------------------------------------------------------
    def _summary(self, r: dict[str, Any]) -> dict[str, Any]:
        from ..feasts import sections_of

        rid = r.get("id")
        tags = [t.get("name") for t in (r.get("tags") or []) if t.get("name")]
        cats = [c.get("name") for c in (r.get("recipeCategory") or []) if c.get("name")]
        return {
            "id": rid, "slug": r.get("slug"), "title": r.get("name"),
            "image_url": f"/v1/meals/image/{rid}" if rid and r.get("image") else None,
            "total_time": r.get("totalTime"), "tags": tags, "sections": sections_of(cats, tags),
            "favorite": FAVORITE_TAG in tags, "oven": OVEN_TAG in tags,
            "last_made": r.get("lastMade"), "rating": r.get("rating"),
        }

    async def recipes(self, search: str = "", tag: str | None = None, page: int = 1, per_page: int = 60) -> dict[str, Any]:
        params: dict[str, Any] = {"page": page, "perPage": per_page, "orderBy": "name", "orderDirection": "asc"}
        if search:
            params["search"] = search
        if tag:
            params["tags"] = [tag]
        data = await self.get_json("/api/recipes", params=params)
        return {"items": [self._summary(r) for r in data.get("items", [])], "total": data.get("total", 0),
                "page": data.get("page", page), "pages": data.get("total_pages", 1)}

    async def tags(self) -> list[dict[str, Any]]:
        data = await self.get_json("/api/organizers/tags", params={"perPage": 200})
        return [{"id": t["id"], "name": t["name"], "slug": t["slug"]} for t in data.get("items", [])]

    async def recipe(self, slug: str) -> dict[str, Any]:
        from ..kitchen import oven_plan, saved_oven

        r = await self.get_json(f"/api/recipes/{slug}")
        steps = [s.get("text", "") for s in r.get("recipeInstructions") or []]
        oven = saved_oven(r.get("extras") or {}, r.get("name")) or \
            oven_plan(steps, r.get("performTime") or r.get("cookTime"), r.get("name"))
        return {
            **self._summary(r),
            "oven": oven,
            "image_url": f"/v1/meals/image/{r['id']}" if r.get("id") else None,
            "total_time": r.get("totalTime"), "prep_time": r.get("prepTime"), "cook_time": r.get("performTime"),
            "servings": _servings(r),
            "ingredients": [i.get("display") or i.get("note") or i.get("originalText") or ""
                            for i in r.get("recipeIngredient") or []],
            "steps": steps,
            "description": r.get("description"), "source_url": r.get("orgURL"),
        }

    async def create_from_url(self, url: str) -> str:
        resp = await self.request("POST", "/api/recipes/create/url", json={"url": url, "includeTags": True},
                                  timeout=90)
        return str(resp.json()).strip('"')

    async def create(self, name: str) -> str:
        resp = await self.request("POST", "/api/recipes", json={"name": name})
        return str(resp.json()).strip('"')

    async def update(self, slug: str, fields: dict[str, Any]) -> str:
        """Change the parts the app edits, keeping everything else Mealie knows."""
        import uuid

        r = await self.get_json(f"/api/recipes/{slug}")
        if "title" in fields and fields["title"]:
            r["name"] = fields["title"]
        for ours, theirs in (("prep_time", "prepTime"), ("cook_time", "performTime"), ("total_time", "totalTime"),
                             ("description", "description")):
            if ours in fields:
                r[theirs] = fields[ours] or None
        if fields.get("servings") is not None:
            try:
                r["recipeServings"] = float(fields["servings"])
            except (TypeError, ValueError):
                r["recipeYield"] = str(fields["servings"])
        if "ingredients" in fields:
            old = {(i.get("display") or i.get("note") or i.get("originalText") or ""): i
                   for i in r.get("recipeIngredient") or []}
            out = []
            for text in fields["ingredients"]:
                text = str(text).strip()
                if not text:
                    continue
                if text in old:
                    out.append(old[text])
                else:
                    out.append({"note": text, "originalText": text, "display": text, "quantity": 0,
                                "unit": None, "food": None, "referenceId": str(uuid.uuid4())})
            r["recipeIngredient"] = out
        if "steps" in fields:
            r["recipeInstructions"] = [{"id": str(uuid.uuid4()), "title": "", "summary": "", "text": str(t).strip(),
                                        "ingredientReferences": []} for t in fields["steps"] if str(t).strip()]
        if "tags" in fields:
            r["tags"] = await self._tag_objs(fields["tags"])
        if "sections" in fields:
            from ..feasts import section_name

            names = []
            for n in fields["sections"] or []:
                n = section_name(n) or str(n).strip()[:40]
                if n and n not in names:
                    names.append(n)
            r["recipeCategory"] = await self._category_objs(names)
            # Old course tags ("Dessert", "Side") would bring a removed section back; the category is the record now.
            old = r.get("tags") or []
            kept = [t for t in old if not section_name(t.get("name") or "")]
            if len(kept) != len(old):
                r["tags"] = kept
        extras = dict(r.get("extras") or {})
        if "oven" in fields:
            for k in ("tc_oven_mode", "tc_oven_temp", "tc_oven_minutes", "tc_oven_none"):
                extras.pop(k, None)
            o = fields["oven"]
            if o is None:
                extras["tc_oven_none"] = "1"
            elif isinstance(o, dict) and o.get("mode"):
                extras["tc_oven_mode"] = str(o["mode"])
                if o.get("temp"):
                    extras["tc_oven_temp"] = str(int(o["temp"]))
                if o.get("minutes"):
                    extras["tc_oven_minutes"] = str(int(o["minutes"]))
        r["extras"] = extras
        # Keep the "Oven" tag in step with the oven setting, so the Recipes filter works.
        from ..kitchen import oven_plan, saved_oven

        steps = [s.get("text", "") for s in r.get("recipeInstructions") or []]
        has_oven = extras.get("tc_oven_none") != "1" and bool(
            saved_oven(extras, r.get("name")) or oven_plan(steps, r.get("performTime"), r.get("name")))
        names = [t["name"] for t in r.get("tags") or []]
        if has_oven != (OVEN_TAG in names):
            names = [n for n in names if n != OVEN_TAG] + ([OVEN_TAG] if has_oven else [])
            r["tags"] = await self._tag_objs(names)
        resp = await self.request("PUT", f"/api/recipes/{slug}", json=r)
        body = resp.json() if resp.content else {}
        return (body or {}).get("slug") or slug

    async def _tag_objs(self, names: list[str]) -> list[dict[str, Any]]:
        existing = {t["name"].lower(): t for t in await self.tags()}
        out = []
        for n in names:
            n = str(n).strip()[:40]
            if not n:
                continue
            t = existing.get(n.lower())
            if t is None:
                made = await self.post_json("/api/organizers/tags", {"name": n})
                t = {"id": made["id"], "name": made["name"], "slug": made["slug"]}
                existing[n.lower()] = t
            out.append({"id": t["id"], "name": t["name"], "slug": t["slug"]})
        return out

    async def categories(self) -> list[dict[str, Any]]:
        data = await self.get_json("/api/organizers/categories", params={"perPage": 200})
        return [{"id": t["id"], "name": t["name"], "slug": t["slug"]} for t in data.get("items", [])]

    async def _category_objs(self, names: list[str]) -> list[dict[str, Any]]:
        existing = {t["name"].lower(): t for t in await self.categories()}
        out = []
        for n in names:
            t = existing.get(n.lower())
            if t is None:
                made = await self.post_json("/api/organizers/categories", {"name": n})
                t = {"id": made["id"], "name": made["name"], "slug": made["slug"]}
                existing[n.lower()] = t
            out.append({"id": t["id"], "name": t["name"], "slug": t["slug"]})
        return out

    async def recipe_parts(self, slug: str) -> dict[str, Any]:
        """A recipe's ingredients as amounts, units and foods, for the merged shopping list."""
        from ..feasts import from_mealie

        r = await self.get_json(f"/api/recipes/{slug}")
        return {"id": r.get("id"), "slug": r.get("slug") or slug, "title": r.get("name"),
                "servings": _servings(r), "image_url": f"/v1/meals/image/{r['id']}" if r.get("id") else None,
                "ingredients": [from_mealie(i) for i in r.get("recipeIngredient") or []
                                if i.get("food") or i.get("note") or i.get("originalText") or i.get("display")]}

    async def delete(self, slug: str) -> None:
        await self.request("DELETE", f"/api/recipes/{slug}")

    async def set_image(self, slug: str, data: bytes, ext: str) -> None:
        await self.request("PUT", f"/api/recipes/{slug}/image", files={"image": (f"image.{ext}", data)},
                           data={"extension": ext}, timeout=60)

    async def made(self, slug: str) -> None:
        from datetime import datetime, timezone

        await self.request("PATCH", f"/api/recipes/{slug}/last-made",
                           json={"timestamp": datetime.now(timezone.utc).isoformat()})

    # -- meal plan -------------------------------------------------------------
    async def plan(self, start: date, days: int = 7) -> list[dict[str, Any]]:
        data = await self.get_json(
            "/api/households/mealplans",
            params={"start_date": start.isoformat(), "end_date": (start + timedelta(days=days - 1)).isoformat(),
                    "perPage": 100},
        )
        out = []
        for e in data.get("items", []):
            row = self._recipe(e)
            row["id"] = e.get("id")
            row["note"] = e.get("text") or None
            out.append(row)
        return out

    async def plan_set(self, day: date, recipe_id: str | None, title: str | None, meal: str = "dinner") -> None:
        for e in await self.plan(day, 1):
            if e.get("meal") == meal and e.get("id") is not None:
                await self.request("DELETE", f"/api/households/mealplans/{e['id']}")
        if recipe_id or title:
            body: dict[str, Any] = {"date": day.isoformat(), "entryType": meal}
            if recipe_id:
                body["recipeId"] = recipe_id
            if title:
                body["title"] = title
                body["text"] = ""
            await self.post_json("/api/households/mealplans", body)

    async def plan_add(self, day: date, recipe_id: str, meal: str = "side") -> None:
        """Adds a meal plan entry without replacing what is there (a feast has many dishes a day)."""
        await self.post_json("/api/households/mealplans",
                             {"date": day.isoformat(), "entryType": meal, "recipeId": recipe_id})

    async def lists(self) -> list[dict[str, Any]]:
        data = await self.get_json("/api/households/shopping/lists", params={"perPage": 50})
        return [{"id": sl["id"], "name": sl.get("name")} for sl in data.get("items", [])]

    async def create_list(self, name: str) -> str:
        made = await self.post_json("/api/households/shopping/lists", {"name": name[:80]})
        return made["id"]

    async def add_items(self, list_id: str, texts: list[str]) -> int:
        """Adds many lines at once (in this order); falls back to one at a time on older Mealie."""
        body = [{"shoppingListId": list_id, "note": t, "isFood": False, "quantity": 0, "position": i}
                for i, t in enumerate(texts)]
        try:
            await self.post_json("/api/households/shopping/items/create-bulk", body)
        except ServiceError as exc:
            if exc.status not in (404, 405):
                raise
            for b in body:
                await self.post_json("/api/households/shopping/items", b)
        return len(body)

    async def add_recipe_to_list(self, list_id: str, recipe_id: str) -> None:
        await self.post_json(f"/api/households/shopping/lists/{list_id}/recipe",
                             [{"recipeId": recipe_id, "recipeIncrementQuantity": 1}])

    async def first_list(self) -> str | None:
        data = await self.get_json("/api/households/shopping/lists", params={"perPage": 20})
        items = data.get("items", [])
        return items[0]["id"] if items else None

    async def add_item(self, list_id: str, text: str) -> Any:
        return await self.post_json("/api/households/shopping/items", {"shoppingListId": list_id, "note": text, "isFood": False})


class Homebox(Adapter):
    name = "homebox"
    title = "Inventory"

    def __init__(self, cfg, vault):
        super().__init__(cfg, vault)
        self._token: str | None = None
        self._token_at = 0.0

    async def _login(self) -> None:
        if self._token and time.time() - self._token_at < 3600:
            return
        resp = await self.client().post(
            "/api/v1/users/login",
            json={"username": self.cfg.username, "password": self.secret(self.cfg.password_secret), "stayLoggedIn": True},
        )
        if resp.status_code != 200:
            self._fail("Homebox refused the hub's login")
            raise AdapterError(self.last_error)
        self._token, self._token_at = resp.json().get("token"), time.time()

    def auth_headers(self) -> dict[str, str]:
        if not self._token:
            return {}
        t = self._token
        return {"Authorization": t if t.lower().startswith("bearer") else f"Bearer {t}"}

    async def ping(self) -> None:
        await self._login()
        await self.request("GET", "/api/v1/groups/statistics")

    async def search(self, q: str) -> list[dict[str, Any]]:
        await self._login()
        data = await self.get_json("/api/v1/items", params={"q": q, "pageSize": 30})
        return [
            {"id": i["id"], "name": i.get("name"), "location": (i.get("location") or {}).get("name"),
             "quantity": i.get("quantity"), "description": i.get("description")}
            for i in data.get("items", [])
        ]


class FamilyBoard(Adapter):
    """Family Command Center (github.com/dylanl321/family-command-center).

    Reads use its public routes (/api/today/{person}, /api/bootstrap,
    /api/export/calendar.ics). Completing a chore and redeeming a reward are
    its "family actions", which it allows from a private LAN address with no
    X-Forwarded-Proto, so the hub on the NAS needs no credential. If the hub
    ever reaches it through a proxy, store the parent PIN as
    family_board.admin_token and the hub sends it as X-Admin-Token.
    Parent approvals (a reported chore, a redeemed reward) need that key: the hub lists and answers
    them for adults (hub/familyapprovals.py), so a parent can approve from the iPhone.
    """

    name = "family_board"
    title = "Family board"
    ping_path = "/api/bootstrap"

    def auth_headers(self) -> dict[str, str]:
        token = self.secret(self.cfg.token_secret)
        return {"X-Admin-Token": token} if token else {}

    async def people(self) -> list[dict[str, Any]]:
        data = await self.get_json("/api/bootstrap")
        return [{"id": p.get("id"), "name": p.get("name"), "emoji": p.get("emoji"), "role": p.get("role")}
                for p in data.get("people", []) if not p.get("archived")]

    async def request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        if method.upper() != "GET":
            self.__dict__.pop("_today", None)  # a chore or reward changed: the next read asks the board
        return await super().request(method, path, **kw)

    async def today(self, board_person_id: str, day: str | None = None) -> dict[str, Any]:
        """A person's day on the board. Today's (no `day`) is kept TODAY_FRESH_S, then served while one read
        refreshes it behind, so Today and the Home cards never wait on the board twice (Nov 21 2026, `/v1/today`
        3-7 s with a board read per child). Any write through the hub drops what is kept."""
        if day:
            return await self.get_json(f"/api/today/{board_person_id}", params={"date": day})
        kept: dict[str, tuple[float, dict[str, Any]]] = self.__dict__.setdefault("_today", {})
        now = time.monotonic()
        row = kept.get(board_person_id)
        if row and now - row[0] < TODAY_FRESH_S:
            return row[1]
        if row and now - row[0] < TODAY_STALE_S:
            busy: dict[str, Any] = self.__dict__.setdefault("_today_busy", {})
            if busy.get(board_person_id) is None:
                busy[board_person_id] = asyncio.ensure_future(self._today_behind(board_person_id))
            return row[1]
        return await self._today_read(board_person_id)

    async def _today_read(self, board_person_id: str) -> dict[str, Any]:
        raw = await self.get_json(f"/api/today/{board_person_id}")
        self.__dict__.setdefault("_today", {})[board_person_id] = (time.monotonic(), raw)
        return raw

    async def _today_behind(self, board_person_id: str) -> None:
        try:
            await self._today_read(board_person_id)
        except Exception as exc:  # noqa: BLE001  the kept day stays until TODAY_STALE_S
            log.info("family board: refreshing a day failed (%s)", type(exc).__name__)
        finally:
            self.__dict__.get("_today_busy", {}).pop(board_person_id, None)

    @staticmethod
    def normalize_today(raw: dict[str, Any]) -> dict[str, Any]:
        rewards = raw.get("rewards") or {}
        eligibility = rewards.get("eligibility") or {}
        items = []
        for it in raw.get("items", []):
            if not it.get("trackable"):
                continue
            items.append({
                "id": it.get("id"), "title": it.get("title"), "icon": it.get("emoji") or it.get("word") or None,
                "word": it.get("word") or None, "done": bool(it.get("completed")), "points": int(it.get("points") or 0),
                "time": it.get("time") or None, "waiting": bool(it.get("reported")), "locked": bool(it.get("locked")),
                "kind": it.get("kind"),
            })
        streaks = raw.get("streaks") or {}
        streak = max((int((v or {}).get("count") or 0) for v in streaks.values() if isinstance(v, dict)), default=0)
        progress = raw.get("progress") or {}
        out_rewards = []
        for r in rewards.get("catalog", []):
            elig = eligibility.get(str(r.get("id"))) or {}
            row = {"id": r.get("id"), "title": r.get("title"), "icon": r.get("emoji"), "cost": int(r.get("cost") or 0)}
            if isinstance(elig, dict) and "eligible" in elig:
                row["available"] = bool(elig["eligible"])
            out_rewards.append(row)
        return {
            "date": raw.get("date"),
            "points": int(rewards.get("points") or 0),
            "streak": streak,
            "goal": int(progress.get("total") or 0),
            "done": int(progress.get("done") or 0),
            "items": items,
            "rewards": out_rewards,
        }

    async def chore_done(self, item_id: str, board_person_id: str, day: str | None = None) -> Any:
        body: dict[str, Any] = {"person_id": board_person_id, "completed": True}
        if day:
            body["date"] = day
        return await self.post_json(f"/api/items/{item_id}/complete", body)

    async def redeem(self, reward_id: str, board_person_id: str) -> Any:
        return await self.post_json(f"/api/rewards/{reward_id}/redeem", {"person_id": board_person_id})

    async def items(self) -> list[dict[str, Any]]:
        data = await self.get_json("/api/bootstrap")
        return [i for i in data.get("items", []) if not i.get("archived")]

    async def _write(self, method: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """A change on the board. Its 400/404 messages ("Weekly items require at least one weekday")
        come back as BoardRefused so the person, or the assistant, can fix the request."""
        try:
            resp = await self.client().request(method, path, json=body, headers=self.auth_headers())
        except httpx.HTTPError as exc:
            self._fail(f"cannot reach {self.title}: {type(exc).__name__}")
            raise AdapterError(self.last_error) from exc
        if resp.status_code in (401, 403):
            raise BoardRefused(503, "The family board turned the hub away. To add or change chores and calendar "
                                    "events, save the board's parent PIN on the hub's admin page (Family board).")
        if resp.status_code in (400, 404):
            try:
                msg = str(resp.json().get("error") or "")
            except ValueError:
                msg = ""
            raise BoardRefused(resp.status_code, msg or ("Not found" if resp.status_code == 404 else "Not accepted"))
        if resp.status_code >= 400:
            self._fail(f"{self.title} answered {resp.status_code} for {method} {path}")
            raise AdapterError(self.last_error)
        self.last_ok = time.time()
        return resp.json() if resp.content else {}

    def can_approve(self) -> bool:
        """Answering approvals needs the board's admin key (family_board.admin_token) saved on the hub."""
        return bool(self.secret(self.cfg.token_secret))

    async def admin_snapshot(self) -> dict[str, Any]:
        return await self._write("GET", "/api/admin", None)  # type: ignore[arg-type]

    async def review(self, kind: str, item_id: str, approve: bool) -> dict[str, Any]:
        """A parent's answer: a reported chore (`chore`) or a reward someone redeemed (`reward`)."""
        if kind == "chore":
            return await self._write("POST", f"/api/completions/{item_id}/{'approve' if approve else 'reject'}", {})
        if approve:
            return await self._write("POST", f"/api/redemptions/{item_id}/approve", {})
        return await self._write("POST", f"/api/redemptions/{item_id}/review", {"approved": False})

    async def create_item(self, body: dict[str, Any]) -> dict[str, Any]:
        return await self._write("POST", "/api/items", body)

    async def update_item(self, item_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return await self._write("PATCH", f"/api/items/{item_id}", body)

    async def archive_item(self, item_id: str) -> dict[str, Any]:
        return await self._write("POST", f"/api/items/{item_id}/archive", {})

    async def _plan(self) -> dict[str, Any]:
        """The board's own plan for today, or nothing when it can't be read."""
        try:
            return (await self.get_json("/api/bootstrap")).get("family_plan") or {}
        except Exception as exc:  # noqa: BLE001
            log.info("board plan read failed: %s", exc)
            return {}

    async def calendar(self, days: int, tz: str = "America/New_York") -> dict[str, Any]:
        # Both at once: the board's bootstrap alone takes over a second.
        plan = asyncio.create_task(self._plan())
        try:
            resp = await self.request("GET", "/api/export/calendar.ics", params={"days": days})
        except BaseException:
            plan.cancel()
            raise
        events = parse_ics(resp.text, tz)
        # The board's export leaves out a checkable item once someone ticks it off (it only lists
        # open work), so a 9 AM activity vanished from Today the moment it was done. Its own plan
        # for today still has it: put those back, marked done.
        events = merge_plan(events, await plan, tz)
        return {"events": events}


class BoardRefused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _ics_time(value: str) -> tuple[str | None, bool]:
    """ICS DATE or DATE-TIME to ISO 8601. Returns (iso, all_day)."""
    v = value.strip()
    try:
        if len(v) == 8:
            return f"{v[:4]}-{v[4:6]}-{v[6:8]}", True
        base = f"{v[:4]}-{v[4:6]}-{v[6:8]}T{v[9:11]}:{v[11:13]}:{v[13:15] or '00'}"
        return base + ("Z" if v.endswith("Z") else ""), False
    except IndexError:
        return None, False


def _sort_key(e: dict[str, Any], tz: str) -> tuple[str, int]:
    """When an event starts, in home time, so "6:00 AM Wake up" sorts before a 6 PM swim. The export
    mixes floating local times, TZID times and UTC ("Z") times, which don't sort as strings."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    start = e.get("start") or ""
    if e.get("all_day") or len(start) == 10:
        return (start[:10], 0)   # all-day events lead their day
    try:
        home = ZoneInfo(tz)
        d = datetime.fromisoformat(start.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=ZoneInfo(e.get("_tzid") or tz))
        local = d.astimezone(home)
        return (local.strftime("%Y-%m-%d"), 1 + local.hour * 60 + local.minute)
    except (ValueError, KeyError):
        return (start[:10], 1)


def parse_ics(text: str, tz: str = "America/New_York") -> list[dict[str, Any]]:
    # Unfold continuation lines first (RFC 5545 3.1).
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    events, cur = [], None
    for line in lines:
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT" and cur is not None:
            events.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            key, val = line.split(":", 1)
            name = key.split(";", 1)[0].upper()
            val = val.replace("\\,", ",").replace("\\;", ";").replace("\\n", "\n")
            if name in ("DTSTART", "DTEND"):
                iso, all_day = _ics_time(val)
                cur["start" if name == "DTSTART" else "end"] = iso
                if name == "DTSTART":
                    cur["all_day"] = all_day
                    tzid = next((p[5:] for p in key.split(";")[1:] if p.upper().startswith("TZID=")), None)
                    if tzid:
                        cur["_tzid"] = tzid
            elif name == "SUMMARY":
                cur["title"] = val
            elif name == "UID":
                cur["id"] = val
            elif name in ("DESCRIPTION", "LOCATION"):
                cur[name.lower()] = val
            elif name == "X-FCC-WHO" or name == "ATTENDEE":
                cur["who"] = val
    out = []
    for e in sorted(events, key=lambda e: _sort_key(e, tz)):
        title, who = e.get("title") or "", e.get("who")
        # The board's export appends assignees to the title: "Swim (Theo, Juni)".
        # A note in the entry's own name stays in it: "Swim (5-7 yrs)" is nobody's name.
        if not who and title.endswith(")") and " (" in title:
            name, last = title[:-1].rsplit(" (", 1)
            if not any(c.isdigit() for c in last):
                title, who = name, last
        out.append({"id": e.get("id"), "title": title, "start": e.get("start"), "end": e.get("end"),
                    "who": who, "all_day": e.get("all_day", False), "location": e.get("location")})
    return out


def merge_plan(events: list[dict[str, Any]], plan: dict[str, Any], tz: str = "America/New_York") -> list[dict[str, Any]]:
    """Add today's calendar and schedule rows from the board's plan that the ICS export left out
    (checked-off activities), keyed like the export's UIDs so nothing shows twice."""
    day = plan.get("date")
    if not day:
        return events
    seen = {e.get("id") for e in events}
    added = []
    for item in (plan.get("calendar") or []) + (plan.get("schedule") or []):
        uid = f"{item.get('id')}-{day}@family-command-center"
        if not item.get("id") or uid in seen:
            continue
        seen.add(uid)
        t = str(item.get("time") or "").strip()
        who = item.get("who")
        added.append({"id": uid, "title": item.get("title") or "Board item",
                      "start": f"{day}T{t[:5]}:00" if t else day, "end": None,
                      "who": None if who in (None, "", "Whole family") else who,
                      "all_day": not t, "location": None, "done": bool(item.get("completed"))})
    if not added:
        return events
    return sorted(events + added, key=lambda e: _sort_key(e, tz))


class ShowPlayer(Adapter):
    """The holiday lights show_player.py. It stays its own backend; the hub adds
    the app token and checks the path against the caller's role."""

    name = "show_player"
    title = "Holiday lights"
    ping_path = "/status"
    cfg: ShowPlayerConfig

    def auth_headers(self) -> dict[str, str]:
        token = self.secret(self.cfg.token_secret)
        return {self.cfg.token_header: f"{self.cfg.token_prefix}{token}"} if token else {}

    def path_allowed(self, role: str, path: str) -> bool:
        path = path.lstrip("/")
        if ".." in path:
            return False
        for prefix in self.cfg.allowed_paths.get(role, []):
            if prefix == "" or path == prefix or path.startswith(prefix + "/") or path.startswith(prefix + "?"):
                return True
        return False

    async def forward(self, method: str, path: str, params: Any, body: bytes | None, content_type: str | None) -> httpx.Response:
        headers = {}
        if content_type:
            headers["Content-Type"] = content_type
        return await self.request(method, "/" + path.lstrip("/"), params=params, content=body, headers=headers)
