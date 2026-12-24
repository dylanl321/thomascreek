"""The wall tablets' Watch tile (Dec 2026): pick a film or a show on the wall and it plays on the room's TV.

Dylan, Dec 23 2026: "Add a media section where we can press a show and have it play on the projector. Via Apple TV".

The tile names its TV (`params.player`, a Home Assistant media player or a TV's own name) and what the room calls it
(`params.name`, "Projector"); without one it is the only TV in the tablet's room. What it offers is that TV's own Home,
for whoever that TV plays for: the same rows, history and Continue watching, and a child's level when the TV is a kids'
one or a child is picked on it. The provider's grown-up section never shows on a wall, whatever is typed.

A press has to work with everything off. So the hub turns the Apple TV on through Home Assistant, opens Thomas Creek TV
from its list of apps, queues the title for the app and watches until the app says it plays, saying in `now` which
of those it is at. A title that never started is taken back, so it can't begin on its own later.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from . import adultcontent, kidcerts, kidratings, together, tvexplore, tvhome, tvnames, tvpicks, tvs, tvwho, upnext
from .actions import ActionError
from .adapters.base import AdapterError
from .policy import Subject, Target
from .tvapp_common import TvAppError
from .walltiles import TileError

log = logging.getLogger("hub.wallmedia")

TILE = "media"
APP_NAME = "Thomas Creek TV"        # as the Apple TV lists it
OPEN_LINK = "thomascreek://open"    # the last resort: tvOS asks "Open in Thomas Creek TV?" first
ROWS = 10
ROW_ITEMS = 20
TILE_ITEMS = 14
PLOT = 400
EP_PLOT = 160
FOUND = 30

POWER_S = 12.0      # Home Assistant to see the TV on
REOPEN_S = 10.0     # the app not asking for its title yet: open it once more
APPS_S = 4.0        # Home Assistant to list the Apple TV's apps
TAKE_S = 50.0       # the app to take the title
START_S = 35.0      # and to play it
KEEP_S = 120.0      # how long a failure stays on the wall
TICK_S = 1.0

# The player's buttons on the wall, in order. Only those this TV takes right now are sent.
BUTTONS = (("rewind", "Back a bit"), ("play_pause", "Play or pause"), ("pause", "Pause"), ("play", "Play"),
           ("fast_forward", "Forward a bit"), ("stop", "Stop"), ("volume_down", "Quieter"), ("volume_up", "Louder"),
           ("power_off", "Turn off"))
PRESSES = frozenset(key for key, _ in BUTTONS)
OFF = ("off", "standby", "unavailable", "unknown")


@dataclass
class Screen:
    """The TV one tile plays on, and who it plays for."""

    name: str
    tv_id: str | None = None
    tv: dict[str, Any] = field(default_factory=dict)
    entity: str | None = None
    who: str | None = None
    kids: bool = False
    allowed: set[str] | None = None     # a child's ratings; None for grown-ups
    why_not: str | None = None

    @property
    def tv_name(self) -> str:
        return str(self.tv.get("name") or self.name)


@dataclass
class Job:
    title: str
    ref: str
    line: str
    phase: str = "working"              # working, playing, failed
    at: float = 0.0
    command: str | None = None
    task: asyncio.Task[None] | None = None


class WallMedia:
    pause = staticmethod(asyncio.sleep)     # tests make the waits instant

    def __init__(self, hub: Any):
        self.hub = hub
        self.jobs: dict[str, Job] = {}

    # ------------------------------------------------------------ which TV, and for whom

    def params(self, s: Subject, device_id: str | None, want: str | None) -> dict[str, Any]:
        """The Watch tile on the tablet's screen. While the house's moment shows another screen, its own still counts:
        the film goes on after the wall has turned to bedtime."""
        wall = self.hub.wall
        shown = wall.pick(s, device_id, want)
        screens = [shown]
        if not want:
            screens.append(wall._home_screen(s, device_id, wall.screens()))
        for screen in screens:
            for layout in (screen.get("layout"), *(p.get("layout") for p in screen.get("pages") or [])):
                for t in layout or []:
                    if t["tile"] == TILE:
                        return dict(t.get("params") or {})
        raise TileError(404, "not_found", "This tablet's screen has no Watch tile")

    def screen(self, s: Subject, params: dict[str, Any]) -> Screen:
        """The tile's TV. `why_not` says in plain words what is missing when it can't play."""
        h = self.hub
        wanted = str(params.get("player") or "").strip()
        approved = {i: tv for i, tv in h.tv_app.tvs().items() if tv.get("status") == "approved"}
        entity: str | None = None
        hits: list[str] = []
        if wanted:
            entity = h.wall_tiles._entity(wanted, "media_player")
            hits = [i for i, tv in approved.items() if i == wanted or (entity and tv.get("media_entity") == entity)]
            called = wanted.casefold()
            hits = hits or [i for i, tv in approved.items() if str(tv.get("name") or "").casefold() == called]
        else:
            from .wallscreens import _slug

            rooms = {_slug(a) for a in [*s.areas, *s.shared_areas]}
            hits = [i for i, tv in approved.items() if tv.get("room") and _slug(str(tv["room"])) in rooms]
        name = str(params.get("name") or wanted or "")[:40]
        if len(hits) != 1:
            if not wanted:
                why = "Choose which TV this plays on, on the hub's Wall tablets page"
            elif len(hits) > 1:
                why = f"More than one TV answers to {wanted}"
            else:
                why = f"Thomas Creek TV on {wanted} hasn't joined the hub yet"
            return Screen(name or "The TV", entity=entity, why_not=why)
        tv_id, tv = hits[0], approved[hits[0]]
        entity = entity or tv.get("media_entity")
        target = Target(entity_id=tv.get("media_entity") or tv_id, area=tv.get("room"), kind="tv")
        out = Screen(name or str(tv.get("name") or "The TV"), tv_id, tv, entity)
        if not h.policy.decide(s, "tv.play", target, {}).allowed:
            out.why_not = "This tablet can't use that TV"
        return self._viewer(s, out)

    def _viewer(self, s: Subject, sc: Screen) -> Screen:
        """Who that TV plays for, by the rules its own Home follows."""
        h = self.hub
        assert sc.tv_id
        person = tvwho.current(h, sc.tv_id)
        group = tvwho.group(h, sc.tv_id, person["person_id"])
        if group:
            sc.who = upnext.who_key(group=[p["id"] for p in group])
        else:
            sc.who = upnext.who_key(person=person["person_id"], tv=sc.tv_id)
        child = person["role"] == "child"
        sc.kids = s.is_child_like or sc.tv.get("profile") == "kids" or child or together.kids(group)
        if sc.kids:
            sc.allowed = together.allowed(h, group) if group else None
            if sc.allowed is None:
                own = s.person_id if s.role == "child" else person["person_id"] if child else None
                sc.allowed = kidratings.for_person(h, own)
        return sc

    def _ready(self, s: Subject, params: dict[str, Any]) -> Screen:
        sc = self.screen(s, params)
        if sc.why_not:
            raise TileError(409, "no_tv", sc.why_not)
        return sc

    # ------------------------------------------------------------ what there is to watch

    async def rows(self, sc: Screen) -> list[dict[str, Any]]:
        """That TV's Home as rows of posters: Continue watching first, then its rows in the order it shows them. Only
        what can play now; a title to ask for has nothing to press here."""
        h = self.hub
        profile = "kids" if sc.kids else "adult"
        await upnext.warm_plex(h, sc.who, profile)
        shelf = await asyncio.to_thread(upnext.shelf, h, profile, who=sc.who)
        await asyncio.to_thread(tvpicks.warm_rows, h)
        body = tvhome.edit(h, tvpicks.personal_feed(h, profile, sc.who), sc.who, None, kids=sc.kids)
        going = [i for r in shelf["rows"] if r["id"] in ("continue", "next") for i in r["items"]]
        by_id = {str(r.get("id")): r for r in body.get("rows") or []}
        order = [i for i in body.get("layout") or list(by_id) if i in by_id]
        raw = [{"id": "continue", "title": "Continue watching", "items": going}] + [by_id[i] for i in order]
        if sc.allowed is not None:
            raw = kidratings.narrow(raw, sc.allowed, kidcerts.store(h))
        out = []
        for r in raw:
            cards = [c for c in map(self._card, r.get("items") or []) if c]
            if cards:
                out.append({"id": r["id"], "title": r.get("title") or "", "items": cards[:ROW_ITEMS]})
            if len(out) >= ROWS:
                break
        return out

    @staticmethod
    def _card(item: dict[str, Any]) -> dict[str, Any] | None:
        """One poster. `id` opens its page; an episode in Continue watching carries the show's, and itself as `play`."""
        if adultcontent.row(item) or item.get("availability", "play") != "play":
            return None
        kind = item.get("kind")
        title, line, play = item.get("title"), str(item.get("year") or "") or None, None
        if kind == "episode":
            ref, title = item.get("series_id"), item.get("subtitle") or title
            line, play = item.get("episode_line") or item.get("title"), item.get("episode_id")
            if ref and ":" not in str(ref):
                ref = f"series:plex:{ref}" if str(ref).isdigit() else None
        elif kind == "series":
            ref = item.get("series_id") or (f"series:plex:{item['plex_id']}" if item.get("plex_id") else None)
        elif kind == "movie":
            ref = item.get("movie_id") or (f"vod:plex:{item['plex_id']}" if item.get("plex_id") else None)
            line = item.get("subtitle") or line
        else:
            return None
        if not title or not (ref or play):
            return None
        out = {"id": str(ref or play), "title": tvnames.polish(str(title))[0], "line": line,
               "poster_url": item.get("poster_url"), "progress": item.get("progress"),
               "play": str(play) if play else None}
        return {k: v for k, v in out.items() if v is not None}

    async def search(self, sc: Screen, q: str) -> list[dict[str, Any]]:
        q = " ".join(q.split())
        if len(q) < 2:
            raise TileError(400, "bad_request", "Type at least two letters")
        h = self.hub
        try:
            await h.tv_catalog.ensure()
        except TvAppError as exc:
            log.info("wall search without the provider's list: %s", exc.code)

        def run() -> list[dict[str, Any]]:
            words = q.casefold()
            plex = [r for r in tvexplore._plex_index(h) if words in r["title"].casefold()]
            hide = h.tv_catalog.categories_matching(adultcontent.category)
            found = h.tv_catalog.search(q, kids_only=sc.kids, skip_categories=hide)
            rows = plex + [{**r, "kind": kind, "title": r.get("display_name") or r.get("name"), key: r.get("id")}
                           for kind, key, bucket in (("series", "series_id", "series"), ("movie", "movie_id", "movies"))
                           for r in found.get(bucket) or []]
            if sc.allowed is not None:
                rows = kidratings.narrow(rows, sc.allowed, kidcerts.store(h))
            out: list[dict[str, Any]] = []
            seen: set[tuple[str, str, str]] = set()
            for r in rows:
                if adultcontent.row(r):
                    continue
                card = self._card(r)
                if card is None:
                    continue
                if not card.get("poster_url"):
                    card["poster_url"] = h.tv_catalog._art("poster", card["id"])
                mark = (str(r["kind"]), tvexplore._norm(card["title"]), str(r.get("year") or ""))
                if mark not in seen:    # the same film from Plex and from the provider: Plex's copy, listed first
                    seen.add(mark)
                    out.append({k: v for k, v in card.items() if v is not None})

            def rank(card: dict[str, Any]) -> tuple[int, int]:
                name = card["title"].casefold()
                return (0 if name == words else 1 if name.startswith(words) else 2, len(name))

            return sorted(out, key=rank)[:FOUND]

        return await asyncio.to_thread(run)

    # ------------------------------------------------------------ one title

    def _refuse(self) -> TileError:
        return TileError(404, "not_found", "That isn't in the library any more")

    def _may(self, sc: Screen, row: dict[str, Any], *, provider: bool) -> bool:
        """Whether this TV's viewer may have it. The lists leave out the rest already; an id can still be sent."""
        if adultcontent.row(row):
            return False
        if sc.allowed is None:
            return True
        if not provider:
            return str(row.get("rating") or "") in sc.allowed
        return bool(self.hub.tv_catalog._is_kids(row.get("category"))) and \
            kidratings.allows_item(sc.allowed, row, kidcerts.store(self.hub))

    def _provider(self, sc: Screen, kind: str, ref: str) -> dict[str, Any]:
        row = self.hub.tv_catalog.known_row("series" if kind == "series" else "movies", ref)
        if row is None or not self._may(sc, {**row, "id": ref, "kind": kind}, provider=True):
            raise self._refuse()
        return dict(row)

    async def _plex(self, sc: Screen, ident: str, *kinds: str) -> dict[str, Any]:
        if not ident.isdigit():
            raise self._refuse()
        try:
            item = await self.hub.plex.metadata(ident)
        except AdapterError:
            raise TileError(503, "unavailable", "Plex isn't answering just now") from None
        if item is None or item.get("kind") not in kinds or not self._may(sc, item, provider=False):
            raise self._refuse()
        return dict(item)

    async def title(self, sc: Screen, ref: str) -> dict[str, Any]:
        """A film's or a show's page: what it is, and what Play starts (where this TV's viewer stopped)."""
        h = self.hub
        series = ref.startswith("series:")
        if not series and not ref.startswith("vod:"):
            raise self._refuse()
        episodes: list[dict[str, Any]] = []
        if ":plex:" in ref:
            ident = ref.rsplit(":", 1)[-1]
            got = await self._plex(sc, ident, *(("show", "series") if series else ("movie",)))
            page = {"title": got.get("title"), "plot": got.get("summary"), "poster_url": got.get("poster_url"),
                    "year": got.get("year"), "rating": got.get("rating"), "duration_s": got.get("duration_s")}
            if series:
                try:
                    rows = await h.plex.episodes(ident)
                except AdapterError:
                    raise TileError(503, "unavailable", "Plex isn't answering just now") from None
                episodes = [{"id": r["id"], "season": r["season"], "number": r["episode"],
                             "title": r.get("episode_title") or str(r.get("title") or "").split(": ", 1)[-1],
                             "plot": r.get("summary"), "duration_s": r.get("duration_s")}
                            for r in rows if r.get("season") is not None and r.get("episode") is not None]
        else:
            self._provider(sc, "series" if series else "movie", ref)
            try:
                got = await (h.tv_catalog.fetch_series(ref) if series else h.tv_catalog.fetch_movie(ref))
            except TvAppError as exc:
                raise TileError(exc.status, exc.code, exc.message) from None
            name, year = tvnames.polish(str(got.get("name") or ""))
            page = {"title": name, "plot": got.get("plot"), "poster_url": got.get("poster_url"),
                    "year": got.get("year") or year, "rating": None, "duration_s": got.get("duration_s")}
            episodes = [{**ep, "season": ep.get("season") if ep.get("season") is not None else season.get("number")}
                        for season in got.get("seasons") or [] for ep in season.get("episodes") or []]
        minutes = int(page.pop("duration_s") or 0) // 60
        facts = [str(page.pop("year") or ""), str(page.pop("rating") or ""), f"{minutes} min" if minutes else ""]
        out: dict[str, Any] = {"id": ref, "kind": "series" if series else "movie", **page,
                               "plot": str(page.get("plot") or "")[:PLOT] or None,
                               "line": " · ".join(f for f in facts if f) or None}
        if series:
            # Specials last.
            episodes.sort(key=lambda ep: (int(ep.get("season") or 0) or 999, int(ep.get("number") or 0)))
            out["seasons"], out["play"] = self._seasons(sc, ref, episodes)
            if out["play"] is None:
                out["note"] = "No episodes of this one can be played yet"
        else:
            back = upnext.resume_at(h, sc.who, movie_id=ref)["position_s"]
            out["play"] = {"id": ref, "label": f"Resume at {_clock(back)}" if back else "Play"}
        return {k: v for k, v in out.items() if v is not None}

    def _seasons(self, sc: Screen, ref: str, episodes: list[dict[str, Any]]
                 ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        history = (upnext._history(self.hub, sc.who) if sc.who else {}).get("series") or {}
        row = history.get(ref) or history.get(ref.rsplit(":", 1)[-1]) or {}
        last = str(row.get("episode_id") or "")
        ids = [str(ep["id"]) for ep in episodes]
        back = upnext.resume_at(self.hub, sc.who, episode_id=last)["position_s"] if last in ids else None
        if not ids:
            return [], None
        at = ids.index(last) if last in ids else -1
        at = at if back else min(at + 1, len(ids) - 1)  # stopped in the middle: that one; watched to the end: the next
        seasons: dict[int, list[dict[str, Any]]] = {}
        for ep in episodes:
            card = {"id": str(ep["id"]), "number": ep.get("number"), "title": str(ep.get("title") or "Episode")[:120],
                    "line": f"{int(ep['duration_s']) // 60} min" if ep.get("duration_s") else None,
                    "plot": str(ep.get("plot") or "")[:EP_PLOT] or None}
            if back and card["id"] == last and row.get("duration_s"):
                card["progress"] = upnext._progress(back, row["duration_s"])
            seasons.setdefault(int(ep.get("season") or 0), []).append({k: v for k, v in card.items() if v is not None})
        name = f"S{episodes[at].get('season') or 0} E{episodes[at].get('number') or 0}"
        play = {"id": ids[at], "label": f"{'Resume' if back else 'Play'} {name}"}
        return [{"number": n, "title": f"Season {n}" if n else "Specials", "episodes": eps}
                for n, eps in seasons.items()], play

    # ------------------------------------------------------------ play it

    async def _command(self, sc: Screen, ref: str) -> dict[str, Any]:
        """What the TV app is told, for a film or an episode this TV's viewer may have."""
        if ref.startswith("vod:plex:"):
            film = await self._plex(sc, ref.rsplit(":", 1)[-1], "movie")
            return {"kind": "movie", "movie_id": ref, "title": str(film.get("title") or "Film")[:120]}
        if ref.startswith("vod:"):
            row = self._provider(sc, "movie", ref)
            return {"kind": "movie", "movie_id": ref, "title": tvnames.polish(str(row.get("name") or "Film"))[0][:120]}
        if ref.startswith("ep:"):
            ep = self.hub.tv_catalog.episode(ref)
            if ep is None:
                raise self._refuse()
            show = self._provider(sc, "series", str(ep.get("series_id") or ""))
            return self._episode(ref, str(ep["series_id"]), tvnames.polish(str(show.get("name") or ""))[0],
                                 ep.get("season"), ep.get("number"))
        got = await self._plex(sc, ref, "episode")
        return self._episode(ref, f"series:plex:{got['show_id']}" if got.get("show_id") else None,
                             str(got.get("show") or got.get("title") or ""), got.get("season"), got.get("episode"))

    @staticmethod
    def _episode(ref: str, series: str | None, show: str, season: Any, number: Any) -> dict[str, Any]:
        where = f" · S{season}E{number}" if season is not None and number is not None else ""
        return {"kind": "episode", "episode_id": ref, "series_id": series, "title": f"{show[:100]}{where}" or "Episode"}

    async def play(self, s: Subject, params: dict[str, Any], ref: str) -> dict[str, Any]:
        """Start it. Answers at once; `now` says how it is going."""
        sc = self._ready(s, params)
        assert sc.tv_id
        command = await self._command(sc, ref)
        title = command["title"]
        live = self.hub.actions.is_live("tv.play")
        self.hub.db.log("wall.play", "ok" if live else "dry_run", person_id=s.person_id, device_id=s.device_id,
                        target=sc.tv_id, params={"title": title})
        if not live:
            return {"ok": True, "dry_run": True, "message": f"Practice mode: {title} was not started",
                    "now": self.now(s, sc)}
        self._drop(sc.tv_id)
        job = Job(title, ref, f"Starting {title}", at=time.time())
        self.jobs[sc.tv_id] = job
        job.task = asyncio.get_running_loop().create_task(self._run(s, sc, job, command))
        return {"ok": True, "message": f"Starting {title}", "now": self.now(s, sc)}

    def _drop(self, tv_id: str) -> None:
        """The start before this one, if it is still under way: whoever pressed last wins."""
        old = self.jobs.pop(tv_id, None)
        if old is None:
            return
        if old.task is not None and not old.task.done():
            old.task.cancel()
        if old.command:
            self.hub.tv_app.ack_commands(tv_id, [old.command])

    async def _run(self, s: Subject, sc: Screen, job: Job, command: dict[str, Any]) -> None:
        try:
            job.line = await self._start(s, sc, job, command)
            job.phase = "playing"
        except TileError as exc:
            job.phase, job.line = "failed", exc.message
        except Exception as exc:  # noqa: BLE001  the wall always hears how it ended
            log.warning("wall play failed: %s", type(exc).__name__)
            job.phase, job.line = "failed", f"{job.title} didn't start. Try it again."
        job.at = time.time()
        if job.phase == "failed":
            if job.command and sc.tv_id:
                self.hub.tv_app.ack_commands(sc.tv_id, [job.command])
            self.hub.db.log("wall.play", "error", person_id=s.person_id, device_id=s.device_id, target=sc.tv_id,
                            params={"title": job.title}, detail=job.line)

    async def _start(self, s: Subject, sc: Screen, job: Job, command: dict[str, Any]) -> str:
        h = self.hub
        assert sc.tv_id
        began = time.time()
        if not self._in_front(sc):
            await self._wake(s, sc, job)
            job.line = f"Opening Thomas Creek TV on {sc.tv_name}"
            await self._open(sc)
        sent = h.tv_app.enqueue_command(sc.tv_id, {"action": "play", **{k: v for k, v in command.items() if v}})
        job.command = str(sent["id"])
        h.bus.publish({"type": "tv_command", "data": sent}, device_id=f"tv:{sc.tv_id}")
        waited, opened, taken = 0.0, False, False
        while True:
            if self._plays(sc.tv_id, command, began):
                return f"Playing {job.title}"
            if not taken and all(c["id"] != job.command for c in h.tv_app.pending_commands(sc.tv_id)):
                taken, waited, job.line = True, 0.0, f"Starting {job.title}"
            if taken and waited >= START_S:
                raise TileError(504, "no_start", f"{sc.tv_name} has {job.title} but isn't playing it. Try it again, or "
                                "another copy from Search.")
            if not taken and waited >= TAKE_S:
                raise TileError(504, "no_app", f"Thomas Creek TV didn't open on {sc.tv_name}. Open it there with the "
                                "remote, then press this again.")
            if not taken and not opened and waited >= REOPEN_S:
                opened = True
                await self._open(sc)
            await self.pause(TICK_S)
            waited += TICK_S

    def _player(self, sc: Screen) -> dict[str, Any]:
        return self.hub.home.states.get(sc.entity or "") or {}

    def _online(self, sc: Screen) -> bool:
        from . import tvpress  # it needs hub.state, which imports this module

        assert sc.tv_id
        tv = self.hub.tv_app.tvs().get(sc.tv_id) or {}
        return tvpress._online(self.hub, sc.tv_id, tv, time.time())

    def _in_front(self, sc: Screen) -> bool:
        """Only when the app itself said so, and Home Assistant doesn't say the box is off."""
        assert sc.tv_id
        tv = self.hub.tv_app.tvs().get(sc.tv_id) or {}
        off = sc.entity and self._player(sc).get("state") in OFF
        return not off and self._online(sc) and bool(tv.get("foreground")) and isinstance(tv.get("playing"), dict)

    async def _wake(self, s: Subject, sc: Screen, job: Job) -> None:
        """On through Home Assistant, the way the remote's power button goes, repairs included."""
        h = self.hub
        if not sc.entity:
            if self._online(sc):
                return
            raise TileError(409, "offline", f"{sc.tv_name} is off, and the hub has no way to turn it on. "
                            "Turn it on with its remote first.")
        if self._player(sc).get("state") not in OFF:
            return
        job.line = f"Turning on {sc.tv_name}"
        try:
            plan = h.actions.plan(s, "media.command", sc.entity, {"command": "power", "on": True})
            if not plan.decision.allowed:
                raise TileError(403, "forbidden", "This tablet can't turn that TV on")
            await h.actions.run(s, plan, source="app")
        except ActionError as exc:
            log.info("wall play: power on failed: %s", exc.error)  # opening the app wakes an Apple TV as well
            return
        waited = 0.0
        while self._player(sc).get("state") in OFF and waited < POWER_S:
            await self.pause(TICK_S)
            waited += TICK_S

    async def _open(self, sc: Screen) -> None:
        """Bring Thomas Creek TV in front. Harmless when it already is. A failure isn't the end: the app may be open."""
        from .tvstate import is_apple

        assert sc.tv_id
        apple = is_apple(sc.tv, {})
        if apple or not tvs._can_adb(self.hub, sc.tv):
            if not sc.entity:
                return
            app = await self._listed(sc) if apple else None
            service, data = "play_media", {"media_content_type": "url" if apple else "app",
                                           "media_content_id": OPEN_LINK if apple else self.hub.tv_app.cfg.package}
            if app:
                service, data = "select_source", {"source": app}
            elif apple:
                log.info("wall play: the app isn't in the Apple TV's list; using the link")
            try:
                await self.hub.ha.call_service("media_player", service, {"entity_id": sc.entity, **data})
            except Exception as exc:  # noqa: BLE001
                log.info("wall play: opening the app failed: %s", type(exc).__name__)
            return
        try:
            await tvs._adb_launch(self.hub, sc.tv, restart=False)
        except Exception as exc:  # noqa: BLE001
            log.info("wall play: opening the app failed: %s", type(exc).__name__)

    async def _listed(self, sc: Screen) -> str | None:
        """The app's name in the Apple TV's own list. Opened from there it starts at once, with nothing to confirm."""
        waited = 0.0
        while True:
            apps = (self._player(sc).get("attributes") or {}).get("source_list") or []
            if apps or waited >= APPS_S:
                return next((str(a) for a in apps if str(a).strip().casefold() == APP_NAME.casefold()), None)
            await self.pause(TICK_S)
            waited += TICK_S

    def _plays(self, tv_id: str, command: dict[str, Any], since: float) -> bool:
        tv = self.hub.tv_app.tvs().get(tv_id) or {}
        on = tv.get("playing")
        if not isinstance(on, dict) or float(tv.get("state_at") or 0) < since:
            return False
        key = "episode_id" if command["kind"] == "episode" else "movie_id"
        return str(on.get(key) or "") == command[key]

    # ------------------------------------------------------------ what is on

    def now(self, s: Subject, sc: Screen) -> dict[str, Any]:
        """What that TV is doing, in words, with the buttons it takes right now."""
        from . import tvpress  # it needs hub.state, which imports this module

        out: dict[str, Any] = {"name": sc.name, "tv": sc.tv_name, "ready": sc.why_not is None, "state": "off",
                               "line": "Off", "buttons": []}
        if sc.why_not or not sc.tv_id:
            return {**out, "line": sc.why_not or "Not ready"}
        h, now = self.hub, time.time()
        tv = h.tv_app.tvs().get(sc.tv_id) or {}
        names = {a["id"]: a.get("name") for a in h.home.areas.values()}
        row = tvpress._row(h, s, sc.tv_id, tv, names, now, {}, tvpress.tvfleet._devices(h))
        out["buttons"] = [{"key": k, "title": t} for k, t in BUTTONS if k in row["controls"]]
        if any(b["key"] == "play_pause" for b in out["buttons"]):
            out["buttons"] = [b for b in out["buttons"] if b["key"] not in ("play", "pause")]
        st = self._player(sc)
        attrs = st.get("attributes") or {}
        on = row.get("now_playing")     # the app's own word, a minute or two old at most
        if on:
            title = on.get("title") or on.get("name") or "Something"
            out.update(state="playing", title=title, line=f"Playing {title}")
            for k in ("poster_url", "position_s", "duration_s", "position_age_s"):
                if on.get(k) is not None:
                    out[k] = on[k]
        elif st.get("state") in ("playing", "paused"):  # another app on the same box
            title = attrs.get("media_series_title") or attrs.get("media_title") or attrs.get("app_name")
            words = "Playing" if st["state"] == "playing" else "Paused:"
            out.update(state=st["state"], title=title, line=f"{words} {title}" if title else "Something is playing")
        elif st.get("state") not in OFF if st else row["online"]:
            out.update(state="idle", line="On, nothing playing")
        else:
            out["buttons"] = []
        job = self.jobs.get(sc.tv_id)
        if job is not None and (job.phase == "working" or job.phase == "failed" and now - job.at < KEEP_S):
            out.update(state=job.phase, line=job.line, title=job.title)
        return {k: v for k, v in out.items() if v is not None}

    async def press(self, s: Subject, params: dict[str, Any], key: str) -> dict[str, Any]:
        from . import tvpress  # it needs hub.state, which imports this module

        if key not in PRESSES:
            raise TileError(400, "bad_request", "That button isn't on the wall")
        sc = self._ready(s, params)
        assert sc.tv_id
        if key in ("stop", "power_off"):
            self._drop(sc.tv_id)    # stop also means: don't start what was still on its way
        try:
            out = await tvpress.press(self.hub, s, sc.tv_id, {"key": key})
        except tvpress.PressError as exc:
            raise TileError(exc.status, exc.code, exc.message) from None
        return {"ok": bool(out.get("ok")), "message": out.get("message"), "now": self.now(s, sc)}

    # ------------------------------------------------------------ the tile

    async def tile(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """The tile itself: what is on, and the first things worth pressing."""
        sc = self.screen(s, dict(tile.get("params") or {}))
        now = self.now(s, sc)
        if sc.why_not:
            return {"title": sc.name, "line": sc.why_not, "media": {"now": now, "items": []}}
        if (tile.get("params") or {}).get("style") == "now":  # what plays and its buttons, nothing to pick from
            return {"title": sc.name, "line": now["line"], "style": "now", "media": {"now": now, "items": []}}
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in await self.rows(sc):
            for card in row["items"]:
                if card["id"] not in seen and card.get("poster_url"):
                    seen.add(card["id"])
                    items.append(card)
        out: dict[str, Any] = {"title": f"Watch on {_the(sc.name)}",
                               "media": {"now": now, "items": items[:TILE_ITEMS]}}
        if not items:
            out["line"] = "Nothing to watch has come in yet"
        return out

    def viewer(self, s: Subject, tile: dict[str, Any]) -> str:
        """Whose picks a tile shows: one person's kept posters never stand in for another's, or a child's."""
        sc = self.screen(s, dict(tile.get("params") or {}))
        return repr((sc.tv_id, sc.who, sc.kids, None if sc.allowed is None else sorted(sc.allowed), sc.why_not))

    def renewed(self, s: Subject, tile: dict[str, Any], last: dict[str, Any]) -> dict[str, Any]:
        """The same posters, with what the TV does this second."""
        now = self.now(s, self.screen(s, dict(tile.get("params") or {})))
        return {**last, "media": {**(last.get("media") or {}), "now": now}}


def _the(name: str) -> str:
    """"Projector" reads "the projector"; a name of several words stays as it is."""
    return f"the {name.lower()}" if name.isalpha() else name


def _clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"
