"""Lights for a film, a show or the PlayStation, picked on the wall (Dec 2026).

Dylan, Dec 26 2026: "Can we add lighting scenairos or scenes to selecte also when we are starting a media thing like a
show or ps5".

A room gets four scenes made from the lamps it has, told apart by their names (overhead, steps, colour, any other
lamp), and its own Home Assistant scenes. They are the card tile `media_lights` and a row on a title's page.

What was picked last for a film, a show or a game is kept per room, and a start from the wall sets it again: a film once
it really plays, a game as the console is turned on. Until somebody picks one, nothing changes by itself, and a start
with another remote never does. When it is over the lamps go back to how they were, but for those changed by hand
since. A scene is first our guess; "Save as Cozy" keeps the room's lamps as they stand as that scene, for that room
(Dylan, Dec 26 2026: "Lets set one and we can refine"). A screen's `lights_with` names rooms that are open to this one:
their lamps belong to its scenes ("the entry, office. They are all visable from the main room").
In a room where the film only stands paused the lamps stay as they are: whoever fell asleep there isn't woken.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from .actions import ActionError, can_dim
from .policy import Subject, Target
from .tvonnow import on_now
from .wallplay import COLOR_MODES

log = logging.getLogger("hub.walllights")

ACTION = "lights.scene"
AS_WAS = "as_it_was"
KV_PICKED = "wall.lights_picked"    # {area: {kind: scene}}
KV_NOW = "wall.lights_now"          # {area: {kind, scene, before, put, at, tv}}: scenes that are on

KV_LOOKS = "wall.lights_looks"      # {area: {scene: {entity: look}}}: scenes a hand has set and saved

KINDS = {"movie": "a film", "show": "a show", "game": "a game"}
# id: (name, picture, how bright each sort of lamp is, colour of those that have one)
SCENES: dict[str, tuple[str, str, dict[str, int], str]] = {
    "movie": ("Movie", "🎬", {"overhead": 0, "lamp": 0, "steps": 10, "color": 8}, "#ffb066"),
    "cozy": ("Cozy", "🛋️", {"overhead": 0, "lamp": 25, "steps": 20, "color": 35}, "#ff9a4d"),
    "game": ("Game", "🎮", {"overhead": 0, "lamp": 15, "steps": 20, "color": 70}, "#2f6bff"),
    "bright": ("Bright", "💡", {"overhead": 100, "lamp": 100, "steps": 100, "color": 100}, "#ffd9a8"),
}
FIRST = {"movie": "movie", "show": "cozy", "game": "game"}      # the one that comes first for each

OVERHEAD = re.compile(r"overhead|ceiling|chandelier|recessed|hallway|\bcans?\b", re.I)
STEPS = re.compile(r"seating|\bsteps?\b|stair", re.I)
GLOW = re.compile(r"screen|shel(f|ves)|\bstrip\b|\bleds?\b", re.I)
PLUG = re.compile(r"\b(lamps?|lights?|shelves)\b", re.I)       # a switch that is a lamp
NOT_PLUG = re.compile(r"fan|disturb|sensor", re.I)
PART = re.compile(r"^(.*?) (main|segment \d+)$", re.I)  # a strip's pieces, next to the strip itself
WHOLE = re.compile(r"\ball (on|off)\b", re.I)           # a room's switch, not a mood

FADE_S = 2
BACK_S = 4
STARTS_S = 240.0        # a console waking up, a film buffering: not over yet
OVER_S = 120.0          # between two episodes nothing changes
TOLD_S = 300.0          # what the TV app said longer ago counts only while Home Assistant agrees
KEEP_S = 12 * 3600.0
NEAR = 8                # lamps report their brightness a few percent off
SAVE_NEAR = 3           # a lamp this far from the scene was changed by hand: the scene can be saved anew
SAVE_AFTER_S = 20.0     # until then the lamps are still on their way
LATE_PCT = 40           # at bedtime the lamps don't come back brighter than this


class WallLights:
    def __init__(self, hub: Any):
        self.hub = hub
        self._quiet: dict[str, float] = {}      # room -> since when nothing goes on there
        self._tasks: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------ the room

    def area(self, s: Subject, want: Any = None) -> str | None:
        from .wallscreens import _slug

        rooms = self.hub.home.areas
        if want and (named := _slug(str(want))) in rooms:
            return named
        return next((a for a in s.areas if a in rooms), None)

    def _name(self, eid: str) -> str:
        return str(((self.hub.home.states.get(eid) or {}).get("attributes") or {}).get("friendly_name") or eid)

    def lamps(self, s: Subject, area: str) -> dict[str, str]:
        """{entity: overhead, steps, color, lamp or plug} for what answers and this caller may switch, in the room and
        in those open to it."""
        out: dict[str, str] = {}
        for room in [area, *self._open_to(area)]:
            out.update(self._lamps_in(s, room))
        return out

    def _open_to(self, area: str) -> list[str]:
        from .wallscreens import STARTERS, _slug

        rooms = self.hub.home.areas
        ids = {_slug(str(x)): k for k, a in rooms.items() for x in (k, a.get("name") or k)}
        for screen in [*self.hub.wall.screens().values(), *STARTERS.values()]:
            if screen.get("lights_with") and ids.get(_slug(str(screen.get("room") or ""))) == area:
                return [r for x in screen["lights_with"] if (r := ids.get(_slug(x))) and r != area]
        return []

    def _lamps_in(self, s: Subject, area: str) -> dict[str, str]:
        home, out = self.hub.home, {}
        here = [e for e, a in home.entity_area.items() if a == area and e.startswith(("light.", "switch."))
                and (home.states.get(e) or {}).get("state") in ("on", "off") and home.listed(e, s)]
        names = {self._name(e).casefold() for e in here if e.startswith("light.")}
        for eid in sorted(here):
            name, light = self._name(eid), eid.startswith("light.")
            if (part := PART.match(name)) and part[1].casefold() in names:
                continue
            if not light and (not PLUG.search(name) or NOT_PLUG.search(name)):
                continue
            action = "light.set" if light else "switch.set"
            if not self.hub.policy.decide(s, action, Target(entity_id=eid, area=area, kind=action[:-4]),
                                          {"on": True}).allowed:
                continue
            attrs = home.states[eid].get("attributes") or {}
            colored = COLOR_MODES & set(attrs.get("supported_color_modes") or [])
            out[eid] = "plug" if not light else "overhead" if OVERHEAD.search(name) else \
                "steps" if STEPS.search(name) else "color" if colored or GLOW.search(name) else "lamp"
        return out

    def own(self, s: Subject, area: str) -> dict[str, str]:
        """The room's Home Assistant scenes by id, without the room's name in front and without its on and off."""
        words = set(str(self.hub.home.areas[area].get("name") or area).casefold().split())
        taken = {v[0].casefold() for v in SCENES.values()}
        out: dict[str, str] = {}
        for x in self.hub.home.scenes(area, s):
            rest = str(x["name"]).split()
            while len(rest) > 1 and rest[0].casefold() in words:
                rest.pop(0)
            name = " ".join(rest)[:24]
            if not WHOLE.search(name) and name.casefold() not in taken:
                taken.add(name.casefold())
                out[x["id"]] = name
        return out

    def options(self, s: Subject, area: str, kind: str | None) -> list[dict[str, str]]:
        """The scenes for this room, the usual one for what is starting first. Empty in a room without lamps."""
        if not self.lamps(s, area):
            return []
        first = FIRST.get(kind or "")
        ids = sorted(SCENES, key=lambda k: k != first)
        return [{"id": k, "name": SCENES[k][0], "icon": SCENES[k][1]} for k in ids] + \
               [{"id": k, "name": v, "icon": "✨"} for k, v in self.own(s, area).items()]

    # ------------------------------------------------------------ what is kept

    def picked(self, area: str, kind: str) -> str | None:
        return ((self.hub.db.kv_get(KV_PICKED) or {}).get(area) or {}).get(kind)

    def pick(self, area: str, kind: str, scene: str) -> None:
        rows = dict(self.hub.db.kv_get(KV_PICKED) or {})
        rows[area] = {**(rows.get(area) or {}), kind: scene}
        self.hub.db.kv_set(KV_PICKED, rows)

    def on(self, area: str) -> dict[str, Any] | None:
        return (self.hub.db.kv_get(KV_NOW) or {}).get(area)

    def _keep(self, area: str, row: dict[str, Any] | None) -> None:
        rows = {k: v for k, v in (self.hub.db.kv_get(KV_NOW) or {}).items() if k != area}
        if row:
            rows[area] = row
        self.hub.db.kv_set(KV_NOW, rows)

    # ------------------------------------------------------------ what goes on

    def _film(self, tv_id: str | None, entity: str | None) -> tuple[str | None, bool]:
        """(movie or show, paused) on that TV, by its app or by Home Assistant; (None, …) when nothing is."""
        st = self.hub.home.states.get(entity or "") or {}
        state, attrs = st.get("state"), st.get("attributes") or {}
        if state in ("off", "standby"):
            return None, False
        tv = self.hub.tv_app.tvs().get(tv_id or "") or {}
        on = tv.get("playing")
        old = tv.get("foreground") is False or (
            time.time() - float(tv.get("state_at") or 0) > TOLD_S and on_now(self.hub, tv) is None)
        busy = state in ("playing", "paused", "buffering")
        if isinstance(on, dict) and (busy or not old) and any(on.get(k) for k in ("movie_id", "episode_id", "title")):
            return "show" if on.get("episode_id") else "movie", on.get("paused") is True or state == "paused"
        if busy:
            show = attrs.get("media_series_title") or attrs.get("media_content_type") in ("tvshow", "episode")
            return "show" if show else "movie", state == "paused"
        return None, False

    def going(self, s: Subject, params: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
        """What the room is at (movie, show or game) and where to look whether it is over. A game goes before a film
        that only stands paused."""
        from .wallscreens import WallError
        from .walltiles import TileError

        kind, paused, there = None, False, {}
        try:
            media = self.hub.wall_media
            sc = media.screen(s, media.params(s, s.device_id, None))
            there = {"tv": sc.tv_id, "entity": sc.entity}
            kind, paused = self._film(sc.tv_id, sc.entity)
            job = media.jobs.get(sc.tv_id or "")
            if kind is None and job is not None and job.phase == "working":
                kind = _kind(job.ref)
        except (TileError, WallError):
            pass    # this screen has no Watch tile
        want = params.get("kind")       # a page that is about one of them says which: "film" or "game"
        if want == "game" or want != "film" and (kind is None or paused) and self.hub.wall_activity.console(None):
            kind = "game"
        return kind, there

    # ------------------------------------------------------------ setting one

    def _steps(self, s: Subject, area: str, scene: str) -> list[dict[str, Any]]:
        _, _, levels, color = SCENES[scene]
        saved = self.looks(area).get(scene) or {}
        out = []
        for eid, sort in self.lamps(s, area).items():
            if (look := saved.get(eid)) is not None:
                out.append(_as_step(eid, look))
                continue
            if sort == "plug":
                out.append({"action": "switch.set", "target": eid, "params": {"on": levels["lamp"] >= 25}})
                continue
            st, level = self.hub.home.states[eid], levels[sort]
            p: dict[str, Any] = {"on": level > 0, "fade_s": FADE_S}
            if not can_dim(st):
                p["on"] = level >= 50
            elif level:
                p["brightness"] = level
                if COLOR_MODES & set((st.get("attributes") or {}).get("supported_color_modes") or []):
                    p["color"] = color
            out.append({"action": "light.set", "target": eid, "params": p})
        return out

    def looks(self, area: str) -> dict[str, Any]:
        return (self.hub.db.kv_get(KV_LOOKS) or {}).get(area) or {}

    def save(self, s: Subject, area: str, scene: str, kind: str | None) -> str:
        """The room's lamps as they are now become that scene. A lamp that doesn't answer keeps what it had."""
        now = {e: x for e in self.lamps(s, area) if (x := self._look(e))}
        if not any(x["on"] for x in now.values()):
            raise ActionError(409, "all_off", "The lights are all off. Set them first, then save.")
        looks = self.looks(area)
        rows = {**(self.hub.db.kv_get(KV_LOOKS) or {}), area: {**looks, scene: {**(looks.get(scene) or {}), **now}}}
        self.hub.db.kv_set(KV_LOOKS, rows)
        if was := self.on(area):
            put = {e: {"on": x["on"], "pct": x.get("pct")} for e, x in now.items()}
            self._keep(area, {**was, "scene": scene, "put": {**(was.get("put") or {}), **put}})
        if kind and scene != "bright":
            self.pick(area, kind, scene)
        self._changed()
        return f"Saved as {SCENES[scene][0]}"

    def _touched_up(self, row: dict[str, Any]) -> bool:
        """Whether a hand has changed a lamp since the scene was set."""
        if row["scene"] not in SCENES or time.time() - float(row.get("at") or 0) < SAVE_AFTER_S:
            return False
        return any((now := self._look(e)) is not None and _moved(now, put, SAVE_NEAR)
                   for e, put in (row.get("put") or {}).items())

    def _look(self, eid: str) -> dict[str, Any] | None:
        """How a lamp is now, enough to put it back."""
        st = self.hub.home.states.get(eid) or {}
        if st.get("state") not in ("on", "off"):
            return None
        a, out = st.get("attributes") or {}, {"on": st["state"] == "on"}
        if out["on"] and a.get("brightness") is not None:
            out["pct"] = max(1, round(float(a["brightness"]) / 2.55))
            if a.get("color_mode") == "color_temp" and a.get("color_temp_kelvin"):
                out["kelvin"] = int(a["color_temp_kelvin"])
            elif a.get("color_mode") in COLOR_MODES and a.get("rgb_color"):
                out["rgb"] = [int(x) for x in a["rgb_color"]]
        return out

    def plan(self, s: Subject, params: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
        """(room, the params this takes, the scene's name), or a refusal."""
        area, scene, kind = self.area(s, params.get("area")), params.get("scene"), params.get("kind")
        if area is None:
            raise ActionError(404, "not_found", "This tablet has no room yet")
        if kind is not None and kind not in KINDS:
            raise ActionError(400, "bad_params", "Say what the lights are for")
        names = {x["id"]: x["name"] for x in self.options(s, area, None)} | {AS_WAS: "As it was"}
        if scene not in names:
            raise ActionError(404, "not_found", "That scene isn't in this room")
        out = {"scene": scene, "area": area, **({"kind": kind} if kind else {})}
        if params.get("save") is True:
            if scene not in SCENES:
                raise ActionError(400, "bad_params", "That scene is changed in Home Assistant")
            if s.is_child_like:
                raise ActionError(403, "forbidden", "A grown-up saves the scenes")
            out["save"] = True
        return area, out, names[scene]

    async def run(self, s: Subject, p: dict[str, Any], *, by_hand: bool = True) -> str:
        """Set a scene, and keep it for the next film, show or game when a hand picked it."""
        area, scene, kind = p["area"], p["scene"], p.get("kind")
        if p.get("save"):
            return self.save(s, area, scene, kind)
        now_kind, there = self.going(s, {})
        # Bright in the middle of a film is for finding the popcorn, not for the next one.
        if by_hand and kind and not (scene == "bright" and now_kind == kind):
            self.pick(area, kind, scene)
        was = self.on(area)
        if scene == AS_WAS:
            if was:
                self._keep(area, None)
                self._changed()
                await self._back(area, was, all_of_them=True)
            self._changed()
            return "The lights are as they were" if was else "The lights stay as they are"
        own = scene.startswith("scene.")
        steps = [{}] if own else self._steps(s, area, scene)
        touched = set(self.lamps(s, area))
        if own:
            held = ((self.hub.home.states.get(scene) or {}).get("attributes") or {}).get("entity_id") or []
            touched |= {str(e) for e in ([held] if isinstance(held, str) else held)
                        if str(e).startswith(("light.", "switch."))}
        actions = self.hub.actions
        plan = actions.plan(s, "scene.run", scene, {}) if own else \
            actions.plan(s, "steps.run", None, {"label": f"{SCENES[scene][0]} lights", "together": True,
                                                "steps": steps})
        if not plan.decision.allowed:
            raise ActionError(403, "forbidden", "This tablet can't set those lights")
        if (kind or was) and actions.is_live(plan.action):
            before = {e: x for e in sorted(touched) if (x := self._look(e))}
            put = {} if own else {x["target"]: {"on": x["params"]["on"], "pct": x["params"].get("brightness")}
                                  for x in steps}
            old = was or {}
            self._keep(area, {**there, "kind": kind or old.get("kind"), "scene": scene, "put": put, "at": time.time(),
                              "before": {**before, **(old.get("before") or {})}})
            self._quiet.pop(area, None)
            self._changed()     # the tick shows at once; a slow lamp may take ten seconds
        try:
            got = await actions.run(s, plan, source="wall")
        except ActionError:
            if (kind or was) and actions.is_live(plan.action):
                self._keep(area, was)
                self._changed()
            raise
        self._changed()
        said = str(got.get("message") or "")
        return said if said not in ("", "Done") else f"{self.name(s, area, scene)} lights"

    def name(self, s: Subject, area: str, scene: str) -> str:
        return SCENES[scene][0] if scene in SCENES else self.own(s, area).get(scene, "The")

    def _changed(self) -> None:
        self.hub.bus.publish({"type": "wall_data", "data": {}})

    # ------------------------------------------------------------ a start on the wall

    def started(self, s: Subject, kind: str) -> None:
        """A film, a show or a game was started from the wall. Answers at once and never raises."""
        try:
            area = self.area(s) if s.wall else None
            scene = self.picked(area, kind) if area else None
            if area is None or scene in (None, AS_WAS):
                return
            was = self.on(area)
            if was and was.get("kind") == kind and scene == was.get("scene"):
                return      # the next episode: what somebody has changed since stays
            if was and was.get("kind") == kind and was.get("scene") == "bright":
                return
            task = asyncio.get_running_loop().create_task(self._start(s, area, kind, scene))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        except Exception as exc:  # noqa: BLE001  the film goes on without its lights
            log.warning("lights for a start: %s", type(exc).__name__)

    def ended(self, s: Subject) -> None:
        """"All off" on the wall: with the projector dark the room needs its lamps now, not in two minutes."""
        area = self.area(s) if s.wall else None
        row = self.on(area) if area else None
        if area is None or row is None:
            return
        self._quiet.pop(area, None)
        self._keep(area, None)
        if self.hub.wall.mode() != "away":
            task = asyncio.get_running_loop().create_task(self._back(area, row))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        self._changed()

    async def _start(self, s: Subject, area: str, kind: str, scene: str) -> None:
        try:
            _, p, _ = self.plan(s, {"scene": scene, "area": area, "kind": kind})
            await self.run(s, p, by_hand=False)
        except Exception as exc:  # noqa: BLE001  a scene that is gone, or a lamp that doesn't answer
            log.warning("lights for a start: %s", type(exc).__name__)

    # ------------------------------------------------------------ and its end

    async def tick(self) -> None:
        for area, row in list((self.hub.db.kv_get(KV_NOW) or {}).items()):
            now = time.time()
            if now - row["at"] > KEEP_S:
                self._keep(area, None)      # nobody wants last night's lights back at noon
                continue
            if self._goes_on(row):
                self._quiet.pop(area, None)
                continue
            since = self._quiet.setdefault(area, now)
            if now - row["at"] < STARTS_S or now - since < OVER_S and not self._off(row):
                continue
            self._quiet.pop(area, None)
            self._keep(area, None)
            if self.hub.wall.mode() != "away":
                await self._back(area, row)
            self._changed()

    def _goes_on(self, row: dict[str, Any]) -> bool:
        """A film's lights end with the film: a console left on beside it doesn't keep the room dark."""
        return self._film(row.get("tv"), row.get("entity"))[0] is not None or \
            row.get("kind") == "game" and self.hub.wall_activity.console(None) is not None

    def _off(self, row: dict[str, Any]) -> bool:
        """The TV was turned off: no next episode is coming, and somebody wants to see the stairs."""
        return row.get("kind") != "game" and \
            (self.hub.home.states.get(row.get("entity") or "") or {}).get("state") in ("off", "standby")

    async def _back(self, area: str, row: dict[str, Any], *, all_of_them: bool = False) -> None:
        """Every lamp as it was, but for those a hand has changed since the scene was set."""
        if not self.hub.actions.is_live("light.set"):
            return
        most = LATE_PCT if self.hub.wall.mode() == "bedtime" and not all_of_them else 100
        calls = []
        for eid, was in (row.get("before") or {}).items():
            now, put = self._look(eid), (row.get("put") or {}).get(eid)
            if now is None or not all_of_them and put and _moved(now, put):
                continue
            domain = eid.split(".", 1)[0]
            data: dict[str, Any] = {"entity_id": eid}
            if domain == "light":
                data["transition"] = BACK_S
                if was["on"] and was.get("pct"):
                    data["brightness_pct"] = min(was["pct"], most)
                    if was.get("kelvin"):
                        data["color_temp_kelvin"] = was["kelvin"]
                    elif was.get("rgb"):
                        data["rgb_color"] = was["rgb"]
            calls.append(self.hub.actions._call(domain, "turn_on" if was["on"] else "turn_off", data))
        got = await asyncio.gather(*calls, return_exceptions=True)
        missed = sum(isinstance(x, BaseException) for x in got)
        self.hub.db.log("wall.lights", "error" if missed else "ok", target=area,
                        params={"back": len(got) - missed, "missed": missed}, source="wall")

    # ------------------------------------------------------------ on the wall

    def tile(self, s: Subject, params: dict[str, Any], make: Any) -> dict[str, Any]:
        """The scenes as buttons, while there is something to light for. `make` leaves out what isn't allowed."""
        area = self.area(s, params.get("area"))
        kind, _ = self.going(s, params)
        if area is None or kind is None:
            return {"hide": True, "card": {}}
        row = self.on(area)
        buttons = []
        for x in self.options(s, area, kind):
            b = make(s, x["name"], ACTION, None, {"scene": x["id"], "kind": kind})
            if b:
                buttons.append({**b, "icon": "✅" if row and row["scene"] == x["id"] else x["icon"]})
        if row and buttons and (b := make(s, "As it was", ACTION, None, {"scene": AS_WAS, "kind": kind})):
            buttons.append({**b, "icon": "↩️"})
        if row and buttons and self._touched_up(row):
            name = SCENES[row["scene"]][0]
            if b := make(s, f"Save as {name}", ACTION, None, {"scene": row["scene"], "kind": kind, "save": True}):
                buttons.append({**b, "icon": "💾", "confirm": "Tap again to save"})
        if not buttons:
            return {"hide": True, "card": {}}
        return {"title": "Lights", "card": {"choices": True, "buttons": buttons}}

    def offer(self, s: Subject, ref: str) -> dict[str, Any] | None:
        """The row on a title's page: `{title, on, options [{id, name}]}`. `on` is what Play will set."""
        area = self.area(s) if s.wall else None
        kind = _kind(ref)
        options = self.options(s, area, kind) if area else []
        if not area or not options:
            return None
        rows = [{"id": x["id"], "name": x["name"]} for x in options] + [{"id": AS_WAS, "name": "Leave as is"}]
        want = self.picked(area, kind)
        return {"title": "Lights", "on": want if want in {r["id"] for r in rows} else AS_WAS, "options": rows}

    def choose(self, s: Subject, ref: str, scene: str) -> None:
        """What the title's page was left at when Play was pressed."""
        area = self.area(s) if s.wall else None
        if area:
            _, p, _ = self.plan(s, {"scene": scene, "kind": _kind(ref)})
            self.pick(area, p["kind"], scene)


def _kind(ref: str) -> str:
    return "movie" if ref.startswith("vod:") else "show"


def _as_step(eid: str, look: dict[str, Any]) -> dict[str, Any]:
    """A saved lamp as the action that sets it."""
    if not eid.startswith("light."):
        return {"action": "switch.set", "target": eid, "params": {"on": look["on"]}}
    p: dict[str, Any] = {"on": look["on"], "fade_s": FADE_S}
    if look["on"] and look.get("pct"):
        p["brightness"] = look["pct"]
        if look.get("rgb"):
            p["color"] = "#" + "".join(f"{int(x):02x}" for x in look["rgb"][:3])
        elif look.get("kelvin"):
            p["kelvin"] = look["kelvin"]
    return {"action": "light.set", "target": eid, "params": p}


def _moved(now: dict[str, Any], put: dict[str, Any], near: float = NEAR) -> bool:
    if now["on"] != put["on"]:
        return True
    return bool(now["on"] and put.get("pct") and now.get("pct") and abs(now["pct"] - put["pct"]) > near)
