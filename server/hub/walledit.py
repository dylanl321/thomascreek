"""Changing a wall tablet's screen on the tablet itself (Dec 24 2026).

The Wall tablets page (/admin/wall) has a drag editor; this is the same screen, changed by finger where it hangs. Both
save through `wallscreens.save_screen`, so there is one set of rules, one store and one list of earlier versions.

- Locked until a grown-up says yes. Anyone can stand at a wall tablet, a small child too, so a press and hold only
  asks: every grown-up's phone gets Approve and Not now, or an admin allows it on the Wall tablets page. A yes counts
  for that one tablet, for OPEN_S or until Done. A tablet in a child's room can't even ask.
- The tablet says where tiles go and which one from the gallery; it never sends a tile's settings. A tile already on
  the screen goes by its `ref`, a new one by its gallery `key`, and the hub fills in the rest. Whatever the tablet
  can't draw or doesn't know stays as it was.
- It changes the tablet's own screen, never the one a house moment swapped in. A screen that belongs to another room, or
  to every room, is copied for this room first, so nobody else's wall changes.

Contract: server/docs/wall-edit.md.
"""

from __future__ import annotations

import copy
import hashlib
import json
import time
from typing import Any

from . import wallphotos
from . import wallscreens as ws
from .db import new_id
from .policy import Subject
from .wallcards import CARDS
from .wallscreens import WallError

KV_EDIT = "wall.edit"           # {device id: {id, state: waiting|open|declined, until}}
ASK = "wall:edit:"              # the inbox group of one ask; its id follows
ASK_S = 5 * 60                  # an unanswered ask, or a "Not now", holds this long
OPEN_S = 30 * 60                # how long a yes counts, from the last save
PAGE_ICONS = ["🏠", "☀️", "📷", "🎵", "🎬", "📅", "🍽️", "🛒", "💡", "🗺️", "👨‍👩‍👧‍👦", "🧹", "🎄", "🏈", "🌡️", "⭐"]
PREVIEWS = 24                   # tiles filled in one read

# Not offered on the wall: a child's own tiles belong in their room, whose tablet isn't edited here, and a note needs
# its words typed on the Wall tablets page. The rest are offered set up and ready (see `_ready_made`).
NOT_OFFERED = {"my_day", "my_lights", "sleep", "call_grownup", "note", "room", "countdown", "cameras"}


class WallEdit:
    def __init__(self, hub: Any):
        self.hub = hub

    # ------------------------------------------------------------ who may

    def _own_phone(self, s: Subject) -> bool:
        return s.role in ("admin", "adult") and not s.tv and not self.hub.wall_tiles.on_tablet(s)

    def can_ask(self, s: Subject) -> bool:
        """Is this a tablet (or an admin's device) that may be edited at all?"""
        return s.role == "admin" or (s.role == "tablet" and s.wall)

    def _grants(self) -> dict[str, dict[str, Any]]:
        rows = self.hub.db.kv_get(KV_EDIT) or {}
        return {k: v for k, v in rows.items() if float(v.get("until") or 0) > time.time()}

    def _set(self, device_id: str, row: dict[str, Any] | None) -> None:
        rows = self._grants()
        rows.pop(device_id, None)
        self.hub.db.kv_set(KV_EDIT, {**rows, device_id: row} if row else rows)

    def state(self, s: Subject) -> dict[str, Any]:
        """{state, line, left_s?}: off, locked, waiting, declined or open."""
        if not self.can_ask(s):
            return {"state": "off", "line": "This tablet's screen is changed on the hub's Wall tablets page"}
        if self._own_phone(s):
            return {"state": "open", "line": None}
        row = self._grants().get(s.device_id or "")
        if row is None:
            return {"state": "locked", "line": "A grown-up says yes on their phone first"}
        left = max(1, int(row["until"] - time.time()))
        line = {"waiting": "Waiting for a grown-up to say yes on their phone",
                "declined": "A grown-up said not now. Ask again in a few minutes."}.get(row["state"])
        return {"state": row["state"], "line": line, "left_s": left}

    def _need_open(self, s: Subject) -> None:
        now = self.state(s)
        if now["state"] != "open":
            raise WallError(403, "locked", now["line"] or "A grown-up says yes on their phone first")

    def _name(self, device_id: str | None) -> str:
        return str((self.hub.db.device(device_id or "") or {}).get("name") or "A wall tablet")

    async def ask(self, s: Subject) -> dict[str, Any]:
        now = self.state(s)
        if now["state"] == "off":
            raise WallError(403, "forbidden", now["line"])
        if now["state"] == "declined":
            raise WallError(409, "declined", now["line"])
        if now["state"] != "locked":
            return now
        row = {"id": new_id("wed"), "state": "waiting", "until": time.time() + ASK_S}
        self._set(str(s.device_id), row)
        sent = await self.hub.notify.send(
            title="Change a wall tablet's screen?", ref="thomascreek://inbox",
            body=f"Someone at {self._name(s.device_id)} wants to move its tiles around. Yes lasts "
                 f"{OPEN_S // 60} minutes.",
            cat="requests", level="decision", roles=("admin", "adult"), sort=False, rollup=False,
            actions=[{"id": "approve", "title": "Approve"}, {"id": "deny", "title": "Not now", "destructive": True}],
            group_key=f"{ASK}{row['id']}", push_category="REQUEST", interruption="time-sensitive")
        if not sent:
            self._set(str(s.device_id), None)
            raise WallError(503, "nobody", "No grown-up's phone takes this ask. An admin can allow it on the hub's "
                                           "Wall tablets page.")
        self.hub.db.log("wall.edit", "waiting", person_id=s.person_id, device_id=s.device_id)
        return self.state(s)

    def answer(self, s: Subject, ask_id: str, yes: bool) -> str:
        """Approve or Not now, pressed on a phone. Never from a wall tablet."""
        if not self._own_phone(s):
            raise WallError(403, "forbidden", "A grown-up answers this on their own phone")
        did = next((d for d, r in self._grants().items() if r["id"] == ask_id and r["state"] == "waiting"), None)
        if did is None:
            raise WallError(409, "expired", "That ask has run out. Ask again at the tablet.")
        if yes:
            self.allow(did, s.person_id, ask_id)
            return f"{self._name(did)} can be changed for {OPEN_S // 60} minutes"
        self._set(did, {"id": ask_id, "state": "declined", "until": time.time() + ASK_S})
        self.hub.db.log("wall.edit", "declined", person_id=s.person_id, device_id=did)
        return "Told the tablet not now"

    def allow(self, device_id: str, by: str | None, ask_id: str | None = None) -> None:
        self._set(device_id, {"id": ask_id or new_id("wed"), "state": "open", "until": time.time() + OPEN_S})
        self.hub.db.log("wall.edit", "allowed", person_id=by, device_id=device_id)

    async def done(self, s: Subject) -> None:
        """Done, or nobody touched it for a while: the next change needs a new yes. Takes back an open ask too."""
        row = self._grants().get(s.device_id or "")
        if row is None or row["state"] == "declined":  # walking away never clears a "Not now"
            return
        self._set(str(s.device_id), None)
        if row["state"] == "waiting":
            await self.hub.notify.clear_group(f"{ASK}{row['id']}", reason="taken back")

    # ------------------------------------------------------------ the gallery

    def _rooms(self) -> list[tuple[str, str]]:
        rows = [(str(i), str((a or {}).get("name") or i)) for i, a in self.hub.home.areas.items()]
        return sorted(rows, key=lambda r: r[1].lower())

    def _ready_made(self, s: Subject) -> dict[str, list[dict[str, Any]]]:
        """Tiles that mean nothing until they are set up, offered once for each way that makes sense."""
        cams: list[tuple[str, str]] = []
        if self.hub.policy.has(s, "cameras"):
            from .routes.cameras import camera_list
            try:
                cams = [(str(c["id"]), str(c["name"])) for c in camera_list(self.hub)]
            except Exception:  # noqa: BLE001  the gallery opens without them
                cams = []
        cameras: list[dict[str, Any]] = [
            {"key": "cameras:grid", "tile": "cameras", "name": "All cameras", "params": {"style": "grid"}},
            {"key": "cameras:one_big", "tile": "cameras", "name": "One big camera, the rest small",
             "params": {"style": "one_big"}}]
        cameras += [{"key": f"cameras:one:{i}", "tile": "cameras", "name": n, "w": 4, "h": 3,
                     "params": {"style": "single", "cameras": [i]}} for i, n in cams]
        if not cams:
            cameras = []
        return {
            "Time and weather": [],
            "Family": [
                {"key": "countdown:school_bus", "tile": "countdown", "name": "Out the door on school days",
                 "params": {"target": "school_bus"}},
                {"key": "countdown:first_kid_bedtime", "tile": "countdown", "name": "The first bedtime",
                 "params": {"target": "first_kid_bedtime"}}],
            "Rooms": [{"key": f"room:{i}", "tile": "room", "name": n, "params": {"area": i}} for i, n in self._rooms()],
            "Cameras": cameras,
        }

    def _absent(self, s: Subject) -> set[str]:
        """Tiles for things this house doesn't have (or this caller can't use)."""
        out = {k for k, (cap, _) in ws.NARROWED.items() if not self.hub.policy.has(s, cap)}
        if not self.hub.wall_tiles.steam(s).get("available"):
            out.add("steam")
        if not self.hub.tree_lights.enabled:
            out.add("tree")
        return out

    def gallery(self, s: Subject) -> list[dict[str, Any]]:
        """[{title, items[{key, tile, name, about?, w, h, params}]}], in the order the Wall tablets page uses."""
        from .routes import wall_editor as page  # its groups and sizes, so a new tile is listed in one place

        made, absent = self._ready_made(s), self._absent(s)
        listed = {k for _, ks in page.GROUPS for k in ks}
        groups = [*page.GROUPS, ("More", tuple(k for k in ws.TILES if k not in listed))]
        out = []
        for title, kinds in groups:
            plain = [{"key": k, "tile": k, "name": ws.TILES[k], "params": {}} for k in kinds
                     if k in ws.TILES and k not in NOT_OFFERED and k not in absent]
            out.append((title, plain + made.pop(title, [])))
        out += [(title, items) for title, items in made.items()]
        groups_out = []
        for title, items in out:
            rows = []
            for it in items:
                k = it["tile"]
                w, h = page.SIZES.get(k) or (CARDS[k][2:] if k in CARDS else (4, 2))
                about = {"about": CARDS[k][1]} if k in CARDS else {}
                rows.append(dict(w=w, h=h, access="full") | about | it)
            if rows:
                groups_out.append({"title": title, "items": rows})
        return groups_out

    def options(self) -> dict[str, list[dict[str, Any]]]:
        """What a tap can change on a tile: {tile: [{key, title, options[{id, title}]}]}. Anything that has to be typed
        stays on the Wall tablets page."""
        from .routes import wall_editor as page

        rooms = [{"id": i, "title": n} for i, n in self._rooms()]
        out: dict[str, list[dict[str, Any]]] = {}
        for tile in ws.TILES:
            rows = []
            for key, title, kind, choices in page.TILE_OPTIONS.get(tile, ()):
                if kind == "select":
                    rows.append({"key": key, "title": title,
                                 "options": [{"id": k, "title": v} for k, v in choices.items() if k != "my_bedtime"]})
                elif kind == "room" and rooms:
                    rows.append({"key": key, "title": title, "options": rooms})
            rows.append({"key": "bare", "title": "Its box", "options": [{"id": "", "title": "Shown"},
                                                                        {"id": "true", "title": "Left out"}]})
            out[tile] = rows
        return out

    def backgrounds(self) -> list[dict[str, Any]]:
        """[{key, name, background}]: ready-made ones and the family's own pictures. `theme` is none of its own."""
        from .routes import wall_editor as page

        out: list[dict[str, Any]] = [{"key": "theme", "name": "Plain", "background": None}]
        out += [{"key": f"preset:{n}", "name": n, "background": ws.check_background(b, n)}
                for n, b in page.PRESETS.items()]
        photos = list(wallphotos.files(self.hub))
        look = {"motion": "none", "dim": 0.25, "glass": 0.6}
        if photos:
            out.append({"key": "album", "name": "All our photos",
                        "background": ws.check_background({"kind": "album", "every_s": 30, **look}, "album")})
        out += [{"key": f"photo:{p}", "name": "Photo",
                 "background": ws.check_background({"kind": "photo", "photos": [p], **look}, "photo")} for p in photos]
        return out

    # ------------------------------------------------------------ the screen as it is

    def _screen(self, s: Subject, want: str | None) -> dict[str, Any]:
        """The tablet's own screen, whatever moment is up. An admin's own phone or test device may name another."""
        screens = self.hub.wall.screens()
        if want and s.role == "admin":
            if want not in screens:
                raise WallError(404, "not_found", "No such wall screen")
            return screens[want]
        return self.hub.wall._home_screen(s, s.device_id, screens)

    @staticmethod
    def _parts(screen: dict[str, Any]) -> list[dict[str, Any]]:
        first = {"name": screen.get("page_name") or "", "icon": screen.get("page_icon"), "layout": screen["layout"],
                 "background": screen.get("background")}
        return [first, *(screen.get("pages") or [])]

    def _rev(self, screen: dict[str, Any]) -> str:
        said = json.dumps([screen["id"], self._parts(screen)], sort_keys=True)
        return hashlib.sha256(said.encode()).hexdigest()[:16]

    def _is_theirs(self, s: Subject, screen: dict[str, Any], want: str | None) -> bool:
        """May this screen change where it is, or does this room get a copy first?"""
        if want and s.role == "admin" or not s.areas:
            return True
        return bool(screen.get("room")) and ws._slug(str(screen["room"])) == ws._slug(s.areas[0])

    def _shown(self, background: Any) -> dict[str, Any] | None:
        part = {"background": copy.deepcopy(ws.check_background(background, "The screen"))}
        self.hub.wall._pictures(part)
        return part.get("background")

    def doc(self, s: Subject, want: str | None = None) -> dict[str, Any]:
        """Everything the editor needs. While it is locked only the state, and nothing about the screen."""
        now = self.state(s)
        if now["state"] != "open":
            return now
        screen = self._screen(s, want)
        pages = []
        for n, p in enumerate(self._parts(screen)):
            tiles = self.hub.wall._for(s, copy.deepcopy(p["layout"]))
            for i, t in enumerate(tiles):
                t["ref"] = f"{n}:{i}"
            pages.append({"ref": n, "name": p.get("name") or "", "icon": p.get("icon") or "",
                          "background": self._shown(p.get("background")),
                          "tiles": tiles})
        mine = self._is_theirs(s, screen, want)
        return {
            **now, "id": screen["id"], "name": screen.get("name") or screen["id"], "rev": self._rev(screen),
            "grid": screen.get("grid") or {"cols": ws.COLS, "rows": ws.ROWS},
            "icons": PAGE_ICONS,
            "note": None if mine else "This tablet gets its own screen when you save. The others stay as they are.",
            "max_pages": ws.MAX_PAGES + 1, "max_tiles": ws.MAX_TILES, "pages": pages,
            "gallery": self.gallery(s), "options": self.options(),
            "backgrounds": [{**b, "background": self._shown(b["background"])} for b in self.backgrounds()],
            "versions": [{"id": v["id"], "at": v["at"], "by": v.get("by")}
                         for v in self.hub.wall.versions(screen["id"])] if mine else [],
        }

    # ------------------------------------------------------------ what the tablet sends back

    def _tile(self, raw: Any, parts: list[dict[str, Any]], items: dict[str, dict[str, Any]],
              options: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
        """A tile as it is kept: where the tablet put it, with the settings the hub knows for it."""
        if not isinstance(raw, dict):
            raise WallError(400, "bad_screen", "A tile is an object")
        if raw.get("ref") is not None:
            try:
                n, i = (int(v) for v in str(raw["ref"]).split(":"))
                if n < 0 or i < 0:
                    raise IndexError
                tile = copy.deepcopy(parts[n]["layout"][i])
            except (ValueError, IndexError):
                raise WallError(409, "changed", "That tile isn't on the screen any more. Start again.") from None
        else:
            item = items.get(str(raw.get("key")))
            if item is None:
                raise WallError(400, "bad_screen", "The hub doesn't have that tile any more. Pick another one.")
            tile = {"tile": item["tile"], "params": copy.deepcopy(item["params"])}
        chosen = raw.get("set") or {}
        if not isinstance(chosen, dict):
            raise WallError(400, "bad_screen", "A tile's choices are an object")
        params = dict(tile.get("params") or {})
        for key, value in chosen.items():
            option = next((o for o in options[tile["tile"]] if o["key"] == key), None)
            if option is None or value not in [o["id"] for o in option["options"]]:
                raise WallError(400, "bad_screen", f"{ws.TILES[tile['tile']]} can't be set to that")
            if value == "":
                params.pop(key, None)
            else:
                params[key] = True if key == "bare" else value
        tile.pop("params", None)
        if params:
            tile["params"] = params
        tile.update({k: raw.get(k) for k in ("x", "y", "w", "h")})
        return tile

    def _items(self, s: Subject) -> dict[str, dict[str, Any]]:
        return {it["key"]: it for g in self.gallery(s) for it in g["items"]}

    async def previews(self, app: Any, s: Subject, tiles: Any, want: str | None = None) -> dict[str, Any]:
        """What tiles of the draft or the gallery show right now, each under the `id` the tablet gave it."""
        self._need_open(s)
        if not isinstance(tiles, list) or len(tiles) > PREVIEWS:
            raise WallError(400, "bad_request", f"Up to {PREVIEWS} tiles at a time")
        parts, items, options = self._parts(self._screen(s, want)), self._items(s), self.options()
        layout = []
        for raw in tiles:
            t = self._tile(raw, parts, items, options)
            for side, most in (("w", 16), ("h", 16)):
                ws._int(t[side], 1, most, side)
            layout.append({**t, "x": 0, "y": 0, "data": str(raw.get("id") or "")[:80]})
        # The same rule as the screen itself: nothing is read for a tile this caller doesn't get.
        return await self.hub.wall_tiles.data(app, s, [self.hub.wall._for(s, layout)])

    def _own_copy(self, s: Subject, screen: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """This room's own screen, starting as the one it showed until now."""
        wall, area = self.hub.wall, str(s.areas[0])
        screens = wall.screens()
        base = ws._slug(area)[:34] or "wall"
        sid = next(i for i in (base, *(f"{base}-{n}" for n in range(2, 99))) if i not in screens)
        name = str((self.hub.home.areas.get(area) or {}).get("name") or area.replace("_", " ").capitalize())
        moments = screen.get("moments")
        if moments is None:
            moments = ws.STARTERS.get(screen["id"], {}).get("moments")
        out = {**screen, "name": name, "room": area, "links": wall._links(screen),
               "activities": wall._activities_of(screen),
               # One that stays up through a moment by naming itself keeps doing so.
               "moments": {k: sid if v == screen["id"] else v for k, v in (moments or {}).items()}}
        beside = screen.get("moment_pages") or ws.STARTERS.get(screen["id"], {}).get("moment_pages")
        if beside:
            out["moment_pages"] = beside
        out.pop("kids", None)
        return sid, out

    def save(self, s: Subject, body: dict[str, Any], want: str | None = None) -> dict[str, Any]:
        """The draft's pages over the screen as it was; its theme, moments, links, night and screensaver stay."""
        self._need_open(s)
        screen = self._screen(s, want)
        if body.get("rev") != self._rev(screen):
            raise WallError(409, "changed", "Someone else changed this screen meanwhile. Close this and start again.")
        raw = body.get("pages")
        if not isinstance(raw, list) or not 1 <= len(raw) <= ws.MAX_PAGES + 1 or \
                not all(isinstance(p, dict) for p in raw):
            raise WallError(400, "bad_screen", f"A screen has one to {ws.MAX_PAGES + 1} pages")
        parts, items, options = self._parts(screen), self._items(s), self.options()
        backgrounds = {b["key"]: b["background"] for b in self.backgrounds()}
        pages = []
        for n, p in enumerate(raw):
            if not isinstance(p.get("tiles"), list) or not p["tiles"]:
                raise WallError(400, "bad_screen", f"Page {n + 1} is empty. Add a tile, or remove the page.")
            page: dict[str, Any] = {"name": str(p.get("name") or "").strip()[:30],
                                    "layout": [self._tile(t, parts, items, options) for t in p["tiles"]]}
            if p.get("icon"):
                page["icon"] = str(p["icon"])[:ws.MAX_ICON]
            behind = None
            if p.get("background") is not None:
                if p["background"] not in backgrounds:
                    raise WallError(400, "bad_screen", "That background isn't on the hub any more. Pick another one.")
                behind = backgrounds[p["background"]]
            elif isinstance(p.get("ref"), int) and 0 <= p["ref"] < len(parts):
                behind = parts[p["ref"]].get("background")
            if behind:
                page["background"] = behind
            pages.append(page)
        sid, out = (screen["id"], dict(screen)) if self._is_theirs(s, screen, want) else self._own_copy(s, screen)
        for k in ("id", "updated_at", "page_name", "page_icon", "background", "pages"):
            out.pop(k, None)
        out["layout"] = pages[0]["layout"]
        if pages[0]["name"]:
            out["page_name"] = pages[0]["name"]
        if pages[0].get("icon"):
            out["page_icon"] = pages[0]["icon"]
        if pages[0].get("background"):
            out["background"] = pages[0]["background"]
        if pages[1:]:
            out["pages"] = pages[1:]
        saved = self.hub.wall.save_screen(sid, out, by=self._name(s.device_id))
        if sid != screen["id"] and self.hub.wall._home_screen(s, s.device_id, self.hub.wall.screens())["id"] != sid:
            self.hub.wall.assign(str(s.device_id), sid)  # it was given another screen by hand
        self._log_and_keep_open(s, "saved", sid)
        return {"ok": True, "id": sid, "rev": self._rev(saved), "message": "Saved"}

    def restore(self, s: Subject, version: str, want: str | None = None) -> dict[str, Any]:
        """Back to how this screen was. What it is now becomes an earlier version too, so this can be undone."""
        self._need_open(s)
        screen = self._screen(s, want)
        if not self._is_theirs(s, screen, want):
            raise WallError(409, "shared", "This screen is shown in other rooms too. Change it on the hub's Wall "
                                           "tablets page.")
        self.hub.wall.restore(screen["id"], version, by=self._name(s.device_id))
        self._log_and_keep_open(s, "restored", screen["id"])
        return {"ok": True, "id": screen["id"], "message": "Put back"}

    def _log_and_keep_open(self, s: Subject, outcome: str, sid: str) -> None:
        self.hub.db.log("wall.screen", outcome, person_id=s.person_id, device_id=s.device_id, target=sid)
        row = self._grants().get(s.device_id or "")
        if row and row["state"] == "open":
            self._set(str(s.device_id), {**row, "until": time.time() + OPEN_S})
