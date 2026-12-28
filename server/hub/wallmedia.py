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

from . import playback

import asyncio
import logging
import random
import time
import zlib
from dataclasses import dataclass, field
from typing import Any

from . import (
    adultcontent,
    catalogdb,
    episodenames,
    episodewords,
    kidcerts,
    kidratings,
    together,
    tvask,
    tvexplore,
    tvfind,
    tvhome,
    tvnames,
    tvpicks,
    tvs,
    tvwho,
    upnext,
    wallactivity,
)
from .actions import ActionError
from .adapters.base import AdapterError
from .policy import Subject, Target
from .projector import ProjectorError
from .tvapp_common import TvAppError
from .tvonnow import on_now
from .wallon import service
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
KV_PUT_ON = "wall_media.put_on"     # what "Put something on" started lately on each TV, so it doesn't repeat itself
PUT_ON_KEPT = 40
PUT_ON_TRIES = 5
SHUFFLE_KEPT = 500  # episodes sent to the TV in one go: weeks of watching

POWER_S = 12.0      # Home Assistant to see the TV on
REOPEN_S = 10.0     # the app not asking for its title yet: open it once more
APPS_S = 4.0        # Home Assistant to list the Apple TV's apps
TAKE_S = 50.0       # the app to take the title
START_S = 35.0      # and to play it
KEEP_S = 120.0      # how long a failure stays on the wall
TICK_S = 1.0

BACK_S, FORWARD_S = 10, 30     # as the TV apps' own buttons

# The player's buttons on the wall, in order. Only those this TV takes right now are sent.
BUTTONS = (("rewind", "Back a bit"), ("skip_back", f"Back {BACK_S} s"), ("play_pause", "Play or pause"),
           ("pause", "Pause"), ("play", "Play"), ("skip_forward", f"Forward {FORWARD_S} s"),
           ("fast_forward", "Forward a bit"), ("next", "Next episode"), ("show_here", "Switch to the Apple TV"),
           ("another", "Something else"),
           ("stop", "Stop"), ("volume_down", "Quieter"),
           ("mute", "Mute"), ("volume_up", "Louder"), ("power_on", "Turn on"), ("power_off", "Turn off"))
# The TV's own remote, for its menus and for another app on the same box.
PAD = (("up", "Up"), ("left", "Left"), ("select", "OK"), ("right", "Right"), ("down", "Down"), ("back", "Back"),
       ("home", "Home"))
PRESSES = frozenset(key for key, _ in (*BUTTONS, *PAD)) | {"seek", "track", "all_off"}
# What these do shows by itself, on the wall or on the TV: the answer needs no words.
QUIET = PRESSES - {"stop", "power_on", "power_off", "all_off", "next", "another"}
OFF = ("off", "standby", "unavailable", "unknown")
LOUD = {"volume_down": -1, "mute": 0, "volume_up": 1}


def _year(value: object) -> str:
    """"2006" from a year or a whole date: providers send "2006" for one copy and "2006-07-07" for the next."""
    return str(catalogdb._year(value) or "")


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
    input: str | None = None    # the receiver's name for this TV's input, when the hub can't tell by itself

    @property
    def projector(self) -> bool:
        """The tile's own name for its screen says whether that is the house's projector."""
        return "projector" in self.name.casefold()

    @property
    def tv_name(self) -> str:
        return str(self.tv.get("name") or self.name)


@dataclass
class Job:
    title: str
    ref: str
    line: str
    series: str | None = None
    phase: str = "working"              # working, playing, failed
    at: float = 0.0
    why: str | None = None              # set when the hub picked it ("Put something on"): the reason, in a few words
    command: str | None = None
    task: asyncio.Task[None] | None = None


class WallMedia:
    pause = staticmethod(asyncio.sleep)     # tests make the waits instant

    def __init__(self, hub: Any):
        self.hub = hub
        self.jobs: dict[str, Job] = {}
        # What a press here changed, until the TV itself reports again: its place, and whether it is paused.
        self._moved: dict[str, tuple[int, float]] = {}
        self._held: dict[str, tuple[bool, float]] = {}
        self._after: dict[tuple[str, str], tuple[str, str] | None] = {}     # (TV, episode) -> the next one: id, words
        self._asking: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------ which TV, and for whom

    def params(self, s: Subject, device_id: str | None, want: str | None) -> dict[str, Any]:
        """The Watch tile on the tablet's screen. While the house's moment shows another screen, its own still counts:
        the film goes on after the wall has turned to bedtime."""
        wall = self.hub.wall
        shown = wall.pick(s, device_id, want)
        screens = [shown, wall._home_screen(s, device_id, wall.screens())]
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
        if wanted in approved:
            hits = [wanted]
        elif wanted:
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
        out = Screen(name or str(tv.get("name") or "The TV"), tv_id, tv, entity,
                     input=str(params["input"])[:60] if params.get("input") else None)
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
        shelf = await asyncio.to_thread(upnext.shelf, h, profile, who=sc.who, allowed=sc.allowed)
        await asyncio.to_thread(tvpicks.warm_rows, h)
        body = tvhome.edit(h, tvpicks.personal_feed(h, profile, sc.who), sc.who, None, kids=sc.kids)
        going: list[dict[str, Any]] = []
        shows: set[str] = set()
        for i in (i for r in shelf["rows"] if r["id"] in ("continue", "next") for i in r["items"]):
            show = upnext._show_key(i)
            if show and show in shows:
                continue    # stopped in the middle of one episode: the next one isn't a second card
            shows.add(show or "")
            going.append(i)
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
        title, line, play = item.get("title"), _year(item.get("year")) or None, None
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

    async def picks(self, sc: Screen, skip: list[str], *, wait: bool) -> dict[str, Any]:
        """"Pick for me": a few titles for right now, each with its reason. The plain picks come at once with `pending`;
        asked again with `wait`, the model's own (a child's are never put to a model)."""
        allow, level = None, ""
        if sc.allowed is not None:
            allowed, certs = sc.allowed, kidcerts.store(self.hub)
            level = ",".join(sorted(allowed))

            def allow(card: dict[str, Any]) -> bool:
                return kidratings.allows_item(allowed, card, certs)

        got = await tvfind.find(self.hub, {}, kids=sc.kids, child=sc.kids, who=sc.who, skip=skip, allow=allow,
                                allow_key=level, plain=not wait)
        rows = got.get("items") or []
        if sc.allowed is not None:
            rows = kidratings.narrow(rows, sc.allowed, kidcerts.store(self.hub))
        items = []
        for r in rows:
            if card := self._card(r):
                why = str(r.get("reason") or "")[:90] or None
                items.append({k: v for k, v in {**card, "why": why, "key": r.get("key")}.items() if v is not None})
        line = got.get("reply") if items else "Nothing to pick from yet. The library is still loading."
        return {"title": "Picked for you", "line": line, "items": items, "more": bool(got.get("more")),
                "pending": bool(got.get("pending"))}

    async def something(self, s: Subject, params: dict[str, Any]) -> dict[str, Any]:
        """"Put something on": start the best title for right now, from what the hub chose for this TV's viewer. What
        it put on lately, and what is on now, waits until the rest has had a turn."""
        h, sc = self.hub, self._ready(s, params)
        assert sc.tv_id
        profile = "kids" if sc.kids else "adult"

        await asyncio.to_thread(tvpicks.warm_rows, h)
        found = tvask.choices(tvpicks.personal_feed(h, profile, sc.who))
        if sc.allowed is not None:
            certs = kidcerts.store(h)
            found = [(k, c) for k, c in found if kidratings.allows_item(sc.allowed, c, certs)]
        every = [(k, card, c) for k, c in found if (card := self._card(c))]
        kept = h.db.kv_get(KV_PUT_ON) or {}
        lately = [str(k) for k in kept.get(sc.tv_id) or []]
        on = (h.tv_app.tvs().get(sc.tv_id) or {}).get("playing") or {}
        showing = {on.get("movie_id"), on.get("series_id")}
        every = [e for e in every if e[1]["id"] not in showing]
        # Not tried lately first; then the one put on longest ago.
        every.sort(key=lambda e: lately.index(e[0]) + 1 if e[0] in lately else 0)
        for key, card, raw in every[:PUT_ON_TRIES]:
            try:
                start = card.get("play") or card["id"]
                if start.startswith("series:"):
                    start = ((await self.title(sc, start)).get("play") or {}).get("id")
                if not start:
                    continue
                out = await self.play(s, params, start, why=str(raw.get("reason") or "")[:90] or "Picked for you")
            except TileError as exc:    # gone from the library, or Plex is away: the next one
                log.info("put something on: skipped one: %s", exc.code)
                continue
            if not out.get("dry_run"):
                lately = [k for k in lately if k != key] + [key]
                h.db.kv_set(KV_PUT_ON, {**kept, sc.tv_id: lately[-PUT_ON_KEPT:]})
            return out
        raise TileError(503, "nothing", "Nothing to put on just now. Pick something from the list.")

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
                mark = (str(r["kind"]), tvexplore._norm(card["title"]), _year(r.get("year")))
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
            # Each by its own name, as the player says it: the provider sends a file name.
            episodes = [{**ep, "title": episodewords.name(h.tv_catalog, {**ep, "series_id": ref,
                                                                         "series_name": got.get("name")})}
                        for ep in episodes]
            if series:
                episodenames.kick(h.tv_catalog)
        minutes = int(page.pop("duration_s") or 0) // 60
        facts = [_year(page.pop("year")), str(page.pop("rating") or ""), f"{minutes} min" if minutes else ""]
        out: dict[str, Any] = {"id": ref, "kind": "series" if series else "movie", **page,
                               "plot": str(page.get("plot") or "")[:PLOT] or None,
                               "line": " · ".join(f for f in facts if f) or None}
        if series:
            # Specials last.
            episodes.sort(key=lambda ep: (int(ep.get("season") or 0) or 999, int(ep.get("number") or 0)))
            out["seasons"], out["play"] = self._seasons(sc, ref, episodes)
            if sum(len(x["episodes"]) for x in out["seasons"]) > 1:
                out["shuffle"] = {"id": ref, "label": "Shuffle"}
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
                                 await episodewords.learn(self.hub, ref))
        got = await self._plex(sc, ref, "episode")
        return self._episode(ref, f"series:plex:{got['show_id']}" if got.get("show_id") else None,
                             str(got.get("show") or got.get("title") or ""), episodewords.remember(
                                 self.hub, ref, show=got.get("show"), season=got.get("season"),
                                 number=got.get("episode"),
                                 name=got.get("episode_title") or str(got.get("title") or "").split(": ", 1)[-1]))

    @staticmethod
    def _episode(ref: str, series: str | None, show: str, words: dict[str, Any] | None) -> dict[str, Any]:
        """`title` is what the TV's player shows until it asks for the words itself: the show, the number, the name."""
        named = " · ".join(p for p in (show[:100], (words or {}).get("line")) if p)
        return {"kind": "episode", "episode_id": ref, "series_id": series, "title": named or "Episode"}

    async def _shuffled(self, sc: Screen, ref: str) -> dict[str, Any]:
        """A show's episodes in a random order, each once, from the first of them. The TV app goes on in that order."""
        if not ref.startswith("series:"):
            raise TileError(400, "bad_request", "Only a show can be shuffled")
        seasons = (await self.title(sc, ref)).get("seasons") or []
        seasons = [x for x in seasons if x["number"]] or seasons     # specials only when there is nothing else
        order = [e["id"] for x in seasons for e in x["episodes"]]
        if not order:
            raise TileError(404, "not_found", "No episodes of this one can be played yet")
        random.shuffle(order)
        order = order[:SHUFFLE_KEPT]
        return {**await self._command(sc, order[0]),
                "shuffle": {"order": order, "seasons": [x["number"] for x in seasons]}}

    async def play(self, s: Subject, params: dict[str, Any], ref: str, *, shuffle: bool = False,
                   order: dict[str, Any] | None = None, why: str | None = None) -> dict[str, Any]:
        """Start it. Answers at once; `now` says how it is going."""
        sc = self._ready(s, params)
        assert sc.tv_id
        command = await (self._shuffled(sc, ref) if shuffle else self._command(sc, ref))
        if order:
            command["shuffle"] = order
        title = command["title"]
        live = self.hub.actions.is_live("tv.play")
        self.hub.db.log("wall.play", "ok" if live else "dry_run", person_id=s.person_id, device_id=s.device_id,
                        target=sc.tv_id, params={"title": title})
        if not live:
            return {"ok": True, "dry_run": True, "message": f"Practice mode: {title} was not started",
                    "now": self.now(s, sc)}
        self._drop(sc.tv_id)
        job = Job(title, ref, f"Starting {title}", at=time.time(), why=why)
        job.series = command.get("series_id")
        self.jobs[sc.tv_id] = job
        job.task = asyncio.get_running_loop().create_task(self._run(s, sc, job, command))
        self.hub.wall_signals.nudge()   # every tablet that shows this TV has it at once
        return {"ok": True, "message": f"Starting {title}", "now": self.now(s, sc)}

    def starting(self) -> bool:
        """A film was asked for on a wall and is on its way."""
        return any(j.phase == "working" for j in self.jobs.values())

    def _drop(self, tv_id: str) -> None:
        """The start before this one, if it is still under way: whoever pressed last wins."""
        old = self.jobs.pop(tv_id, None)
        if old is None:
            return
        if old.task is not None and not old.task.done():
            old.task.cancel()
        if old.command:
            playback.transition(self.hub.tv_app, tv_id, old.command, "superseded")

    async def _run(self, s: Subject, sc: Screen, job: Job, command: dict[str, Any]) -> None:
        if sc.projector:
            self.hub.projector.want(True, lambda: self._player(sc).get("state") not in OFF)
            self._hold_picture(sc)
        try:
            job.line = await self._start(s, sc, job, command)
            job.phase = "playing"
            self.hub.wall_lights.started(s, "movie" if command["kind"] == "movie" else "show")
        except TileError as exc:
            job.phase, job.line = "failed", exc.message
        except Exception as exc:  # noqa: BLE001  the wall always hears how it ended
            log.warning("wall play failed: %s", type(exc).__name__)
            job.phase, job.line = "failed", f"{job.title} didn't start. Try it again."
        job.at = time.time()
        self.hub.wall_signals.nudge()
        if job.phase == "failed":
            if job.command and sc.tv_id:
                playback.transition(self.hub.tv_app, sc.tv_id, job.command, "failed")
            self.hub.db.log("wall.play", "error", person_id=s.person_id, device_id=s.device_id, target=sc.tv_id,
                            params={"title": job.title}, detail=job.line)

    async def _start(self, s: Subject, sc: Screen, job: Job, command: dict[str, Any]) -> str:
        h = self.hub
        assert sc.tv_id
        if not self._in_front(sc):
            await self._wake(s, sc, job)
            job.line = f"Opening Thomas Creek TV on {sc.tv_name}"
            await self._open(sc)
        began = time.time()
        sent = h.tv_app.enqueue_command(sc.tv_id, {"action": "play", **{k: v for k, v in command.items() if v}},
                                        sc.who)
        job.command = str(sent["id"])
        h.bus.publish({"type": "tv_command", "data": sent}, device_id=f"tv:{sc.tv_id}")
        waited, opened, taken = 0.0, False, False
        while True:
            status = playback.current(h.tv_app, sc.tv_id)
            if status.get("id") != job.command or status["phase"] in ("timed_out", "failed", "superseded"):
                raise TileError(409, "no_start", f"Couldn’t confirm playback on {sc.tv_name}. Check the TV.")
            if status["phase"] == "started" and self._plays(sc.tv_id, command, began):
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
        return not off and self._online(sc) and bool(tv.get("foreground")) and on_now(self.hub, tv) is not None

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

    def playing(self, s: Subject, device_id: str | None) -> dict[str, Any] | None:
        """What this tablet's TV plays, for any page of the wall: {now, idle?}. A film left standing keeps its line, the
        way back to it, long after the film view and its screensaver (`idle`) gave the wall back."""
        h = self.hub
        if not s.at_home or not h.policy.has(s, "media.all"):
            return None
        try:
            params = self.params(s, device_id, None)
            player = str(params.get("player") or "")
            if not h.wall_activity.plays(s, player, wallactivity.WAY_BACK_S)[0]:
                return None
            sc = self.screen(s, params)
            if sc.why_not:
                return None
            out: dict[str, Any] = {"now": self.now(s, sc)}
            in_view = h.wall_activity.plays(s, player)[0] and not h.wall_activity.gives_way(player)
            if in_view and (idle := h.wall.film_idle(s, device_id)):
                out["idle"] = idle
            return out
        except TileError:       # this tablet has no Watch page
            return None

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
        controls = set(row["controls"])
        out["pad"] = [{"key": k, "title": t} for k, t in PAD if k in controls]
        st = self._player(sc)
        attrs = st.get("attributes") or {}
        on = row.get("now_playing")     # the app's own word, a minute or two old at most
        if on:
            title = on.get("title") or on.get("name") or "Something"
            paused = self._paused(sc.tv_id, tv, on)
            out["service"] = service(attrs, on).id
            if on.get("show") and on.get("episode_line"):
                # An episode: the show is the title, and the line under it says which one
                out.update(state="paused" if paused else "playing", title=on["show"],
                           line=f"Paused: {title}" if paused else title,
                           **{key: on[key] for key, _ in tvs.EPISODE_WORDS if key in on})
            else:
                out.update(state="paused" if paused else "playing", title=title,
                           line=f"Paused: {title}" if paused else f"Playing {title}")
            for k in ("poster_url", "position_s", "duration_s", "position_age_s"):
                if on.get(k) is not None:
                    out[k] = on[k]
            if (moved := self._moved.get(sc.tv_id)) and moved[1] > float(tv.get("state_at") or 0):
                out["position_s"], out["position_age_s"] = moved[0], 0 if paused else int(now - moved[1])
            if paused is not None and {"play", "pause"} <= controls:    # one button that says what it does
                controls -= {"play_pause", "pause" if paused else "play"}
            if "seek" in controls and out.get("duration_s") and (on.get("movie_id") or on.get("episode_id")):
                out["seek"] = True
                controls = controls - {"rewind", "fast_forward"} | {"skip_back", "skip_forward"}
            if after := self._next(s, sc, tv, on):
                controls.add("next")
                out["next"] = {"id": after[0], "title": after[1]}
            if about := self._about(tv, on):
                out["about"] = about
            tracks = tv.get("tracks") or []
            for kind in ("audio", "subtitles"):
                if rows := [{k: v for k, v in t.items() if k != "kind"} for t in tracks if t["kind"] == kind]:
                    out[kind] = rows
        elif st.get("state") in ("playing", "paused"):  # another app on the same box
            title = attrs.get("media_series_title") or attrs.get("media_title") or attrs.get("app_name")
            words = "Playing" if st["state"] == "playing" else "Paused:"
            out.update(state=st["state"], title=title, line=f"{words} {title}" if title else "Something is playing",
                       service=service(attrs).id)
            if str(attrs.get("entity_picture") or "").startswith("/api/") and sc.entity:
                # The address changes with the title, or a tablet would keep the last one's picture.
                out["poster_url"] = f"/v1/media/player-art/{sc.entity}?v={zlib.crc32(str(title).encode()):x}"
        elif st.get("state") not in OFF if st else row["online"]:
            out.update(state="idle", line="On, nothing playing")
        else:
            controls = set()
            out.pop("pad")
        if "play_pause" in controls:
            controls -= {"play", "pause"}
        controls.discard("power_on")
        lamp = h.projector.shown() if sc.projector else None
        if lamp:
            out["projector"] = lamp
            if out["state"] == "off":
                if lamp in ("on", "warming"):
                    out["line"] = "The projector is still on"
                    controls.add("power_off")
            elif lamp == "warming":
                out["line"] = "The projector is warming up"
            elif lamp in ("off", "cooling"):
                out["line"] = f"{out['line']}, but the projector is off"
                controls.add("power_on")
            elif on and tv.get("foreground") and ((pic := h.wall_picture.look(sc.input)) is None or pic.ours):
                h.projector.learn()
        if sc.projector and out["state"] != "off" and lamp not in ("off", "cooling", "warming") and \
                (pic := h.wall_picture.look(sc.input)):
            out["showing"] = {"name": pic.words, "ours": pic.ours}
            if not pic.ours:
                out["line"] = f"{out['line']}, but {_the(sc.name)} shows the {pic.words}"
                if self._may_switch(s, sc):
                    controls.add("show_here")
        if sc.projector and out["state"] != "off" and (sound := h.wall_picture.sound()):
            out["receiver"] = sound
            if self._may_switch(s, sc):
                controls |= {"volume_down", "mute", "volume_up"}
        if off := self._off(sc, controls, out):
            out["off"] = off
        job = self.jobs.get(sc.tv_id)
        if job is not None and job.why and (job.phase == "working" or self._still(job, on)):
            controls.add("another")
            out["why"] = job.why
        said = {"mute": volume_words(out["receiver"])} if out.get("receiver") else {}
        out["buttons"] = [{"key": k, "title": said.get(k, t)} for k, t in BUTTONS if k in controls]
        if job is not None and (job.phase == "working" or job.phase == "failed" and now - job.at < KEEP_S):
            out["buttons"] = [b for b in out["buttons"] if b["key"] not in ("next", "skip_back", "skip_forward")]
            for field in ("show", "season", "episode", "episode_title", "poster_url", "position_s",
                          "duration_s", "position_age_s", "about", "next", "seek",
                          "episode_line", "audio", "subtitles"):
                out.pop(field, None)
            out.update(state=job.phase, line=job.line, title=job.title)
        status = playback.snapshot(h.tv_app, sc.tv_id)
        if status and (not job or out["state"] not in ("working", "failed") or job.command == status["id"]):
            out["playback_command"] = status
        return {k: v for k, v in out.items() if v is not None}

    def _off(self, sc: Screen, controls: set[str], now: dict[str, Any]) -> list[dict[str, str]]:
        """What "Turn off" offers. Somebody may mean the film or the whole room: the wall asks instead of guessing."""
        what = {"series": "the show", "movie": "the film"}.get(str((now.get("about") or {}).get("kind")), "it")
        out = []
        if "stop" in controls and now["state"] in ("playing", "paused"):
            name = _the(sc.name)
            out.append({"key": "stop", "title": f"Stop {what}", "sub": f"{name[:1].upper()}{name[1:]} stays on"})
        if "power_off" in controls and not (now.get("showing") or {}).get("ours", True):
            # Somebody else's picture keeps the projector and the receiver (`press`).
            out.append({"key": "power_off", "title": "Turn off the Apple TV", "sub": "What is on screen stays on"})
        elif "power_off" in controls and sc.projector and self.hub.playstation.ready() \
                and self.hub.playstation.shown()["state"] == "on":
            out.append({"key": "all_off", "title": "Everything off", "sub": "The PlayStation too"})
        elif "power_off" in controls:
            out.append({"key": "power_off", "title": "Everything off",
                        "sub": "The Apple TV, the projector and the receiver"}
                       if sc.projector else {"key": "power_off", "title": f"Turn off {_the(sc.name)}"})
        return out

    def _about(self, tv: dict[str, Any], on: dict[str, Any]) -> dict[str, Any] | None:
        """The page of what plays, for a press on its picture: {id, kind, episode?, shuffled?}."""
        ep, film = str(on.get("episode_id") or ""), str(on.get("movie_id") or "")
        if ep:
            series = str(on.get("series_id") or (self.hub.tv_catalog.episode(ep) or {}).get("series_id") or "")
            if not series:
                return None
            order = ((tv.get("playing") or {}).get("shuffle") or {}).get("order") or []
            return {"id": f"series:plex:{series}" if series.isdigit() else series, "kind": "series", "episode": ep,
                    **({"shuffled": True} if ep in order else {})}
        return {"id": film, "kind": "movie"} if film.startswith("vod:") else None

    @staticmethod
    def _still(job: Job, on: dict[str, Any] | None) -> bool:
        """What the hub picked is what plays: the film, or that show, whichever episode it is at by now."""
        return bool(on) and job.phase == "playing" and any(
            ref and str((on or {}).get(key) or "") == ref
            for ref, key in ((job.ref, "movie_id"), (job.ref, "episode_id"), (job.series, "series_id")))

    def _paused(self, tv_id: str, tv: dict[str, Any], on: dict[str, Any]) -> bool | None:
        """None when this TV's app doesn't say: then nothing here may claim to know."""
        said = on.get("paused")
        held = self._held.get(tv_id)
        return held[0] if said is not None and held and held[1] > float(tv.get("state_at") or 0) else said

    def _next(self, s: Subject, sc: Screen, tv: dict[str, Any], on: dict[str, Any]) -> tuple[str, str] | None:
        """The episode after this one: its id and words. Looked up once per episode, behind the answer."""
        ep = on.get("episode_id")
        if not ep or not sc.tv_id:
            return None
        key = (sc.tv_id, str(ep))
        if key not in self._after:
            if len(self._after) > 50:
                self._after.clear()
            self._after[key] = None
            order = ((tv.get("playing") or {}).get("shuffle") or {}).get("order") or []

            async def look() -> None:
                await episodewords.learn(self.hub, ep)      # the one playing: a Plex one's name isn't at hand yet
                try:
                    self._after[key] = await self._following(sc, str(ep), str(on.get("series_id") or ""), order)
                except TileError as exc:    # no Next button yet; asked again with the next look
                    self._after.pop(key, None)
                    log.info("wall remote: the next episode: %s", exc.code)

            task = asyncio.get_running_loop().create_task(look())
            self._asking.add(task)
            task.add_done_callback(self._asking.discard)
        return self._after.get(key)

    async def _following(self, sc: Screen, ep: str, series: str, order: list[str]) -> tuple[str, str] | None:
        if ep in order:     # a shuffle goes on in its own order
            rest = order[order.index(ep) + 1:]
            row = self.hub.tv_catalog.episode(rest[0]) if rest else None
            if not row and rest and rest[0].isdigit():      # a Plex episode
                got = await self._plex(sc, rest[0], "episode")
                row = {"season": got.get("season"), "number": got.get("episode")}
            return (rest[0], f"Shuffle · S{row.get('season') or 0} E{row.get('number') or 0}") if row else None
        if series.isdigit():
            series = f"series:plex:{series}"
        if not series:
            row = self.hub.tv_catalog.episode(ep)
            series = str((row or {}).get("series_id") or "")
        if not series:
            return None
        page = await self.title(sc, series)
        every = [(season["number"], e) for season in page.get("seasons") or [] for e in season["episodes"]]
        at = next((i for i, (_, e) in enumerate(every) if e["id"] == ep), None)
        if at is None or at + 1 >= len(every):
            return None
        season, e = every[at + 1]
        if not season and every[at][0]:     # after the last episode come the specials: those aren't "next"
            return None
        return e["id"], f"S{season} E{e.get('number') or 0} · {e['title']}"

    async def press(self, s: Subject, params: dict[str, Any], key: str, *, position_s: int | None = None,
                    track: str | None = None) -> dict[str, Any]:
        from . import tvcontrol, tvpress  # they need hub.state, which imports this module

        if key not in PRESSES:
            raise TileError(400, "bad_request", "That button isn't on the wall")
        sc = self._ready(s, params)
        assert sc.tv_id
        if key in ("stop", "power_off"):
            self._drop(sc.tv_id)    # stop also means: don't start what was still on its way
            self.hub.wall_picture.let_go()
        if sc.projector and key in ("power_on", "power_off"):
            off = self._player(sc).get("state") in OFF
            if key == "power_on" or off and self.hub.projector.shown() in ("on", "warming"):
                return await self._lamp(s, sc, key == "power_on")
        if key == "all_off":
            words = await self.hub.wall_on.run(s, "projector.off", params)
            self.hub.wall_activity.over()
            return {"ok": True, "message": words, "now": self.now(s, sc)}
        if key == "show_here":
            return await self._show_here(s, sc)
        if key in LOUD and sc.projector and self.hub.wall_picture.sound():
            return await self._louder(s, sc, LOUD[key])
        if key == "next":
            after = self.now(s, sc).get("next")
            if not after:
                raise TileError(409, "not_now", "There is no next episode to play")
            return await self._go_on(s, params, sc, after["id"])
        if key == "another":
            return await self.something(s, params)
        body: dict[str, Any] = {"key": key}
        before = self.now(s, sc)
        pic = self.hub.wall_picture.look(sc.input) if sc.projector else None
        place: int | None = None
        if key in ("skip_back", "skip_forward", "seek"):
            place = self._place(before, key, position_s)
            body = {"key": "seek", "position_s": place}
        elif key in ("play", "pause") and before.get("position_s") is not None:
            place = _at(before)
        try:
            if key == "track":
                out = tvcontrol.send(self.hub, s, {"device": sc.tv_id, "command": "track", "track_id": track})
                out["message"] = None
            else:
                out = await tvpress.press(self.hub, s, sc.tv_id, body)
        except (tvpress.PressError, tvcontrol.RemoteError) as exc:
            raise TileError(exc.status, exc.code, exc.message) from None
        if out.get("ok"):
            self._note(sc.tv_id, key, place, track)
            # What shows the console, or anything else on the receiver, stays on.
            if key == "power_off" and sc.projector and (pic is None or pic.ours) \
                    and self.hub.actions.is_live("media.command"):
                if pic is not None:
                    self.hub.projector.learn()
                self.hub.projector.want(False, lambda: self._player(sc).get("state") in OFF)
                await self._receiver_off()
            if key in ("stop", "power_off"):
                self.hub.wall_activity.over()
        said = None if out.get("ok") and key in QUIET else out.get("message")
        return {"ok": bool(out.get("ok")), "message": said, "now": self.now(s, sc)}

    async def _lamp(self, s: Subject, sc: Screen, on: bool) -> dict[str, Any]:
        """The projector alone, when it and its Apple TV disagree."""
        h = self.hub
        if not self._may_switch(s, sc):
            raise TileError(403, "forbidden", "This tablet can't switch the projector")
        if not h.actions.is_live("media.command"):
            return {"ok": True, "dry_run": True, "message": "Practice mode: the projector was left as it is",
                    "now": self.now(s, sc)}
        h.projector.forget_wish()
        try:
            await h.projector.turn(on)
        except ProjectorError as exc:
            raise TileError(503, "unavailable", str(exc)) from None
        if on:
            self._hold_picture(sc)
        elif not await h.wall_picture.in_use():
            await self._receiver_off()
        said = "Turning on the projector. It takes about half a minute" if on else "Turning off the projector"
        return {"ok": True, "message": said, "now": self.now(s, sc)}

    async def _receiver_off(self) -> None:
        try:
            await self.hub.wall_picture.off()
        except Exception as exc:  # noqa: BLE001  the TV is off already: that is what was asked
            log.warning("receiver not turned off: %s", type(exc).__name__)

    async def _louder(self, s: Subject, sc: Screen, by: int) -> dict[str, Any]:
        h = self.hub
        if not self._may_switch(s, sc):
            raise TileError(403, "forbidden", "This tablet can't change the volume")
        if not h.actions.is_live("media.volume"):
            return {"ok": True, "dry_run": True, "message": "Practice mode: the volume was left as it is",
                    "now": self.now(s, sc)}
        try:
            await h.wall_picture.louder(by)
        except Exception as exc:  # noqa: BLE001  whatever Home Assistant says, the wall gets words
            log.warning("receiver volume: %s", type(exc).__name__)
            raise TileError(503, "unavailable", "The receiver didn't answer. Try again.") from None
        return {"ok": True, "message": None, "now": self.now(s, sc)}

    def _may_switch(self, s: Subject, sc: Screen) -> bool:
        """Whoever may switch this TV may switch what shows it, the projector and the receiver."""
        try:
            on = {"command": "power", "on": True}
            return bool(self.hub.actions.plan(s, "media.command", sc.entity, on).decision.allowed)
        except ActionError:
            return False

    def _hold_picture(self, sc: Screen) -> None:
        if self.hub.actions.is_live("media.command"):
            self.hub.wall_picture.keep(lambda: self._player(sc).get("state") not in OFF, sc.input)

    async def _show_here(self, s: Subject, sc: Screen) -> dict[str, Any]:
        """The Apple TV's picture back on the projector: somebody asked, so whatever else was on it."""
        h = self.hub
        if not sc.projector or not self._may_switch(s, sc):
            raise TileError(403, "forbidden", "This tablet can't switch the picture")
        if not h.actions.is_live("media.command"):
            return {"ok": True, "dry_run": True, "message": "Practice mode: the picture was left as it is",
                    "now": self.now(s, sc)}
        try:
            done = await h.wall_picture.switch(sc.input)
        except Exception as exc:  # noqa: BLE001  whatever Home Assistant says, the wall gets words
            log.warning("picture not switched: %s", type(exc).__name__)
            done = False
        if not done:
            raise TileError(503, "unavailable", "The receiver didn't switch. Choose the Apple TV with its own remote.")
        self._hold_picture(sc)
        return {"ok": True, "message": f"Switching {_the(sc.name)} to the Apple TV", "now": self.now(s, sc)}

    async def _go_on(self, s: Subject, params: dict[str, Any], sc: Screen, ref: str) -> dict[str, Any]:
        """The next episode. A shuffle stays a shuffle, and what the hub picked stays its pick."""
        assert sc.tv_id
        tv = self.hub.tv_app.tvs().get(sc.tv_id) or {}
        order = (tv.get("playing") or {}).get("shuffle") or {}
        job = self.jobs.get(sc.tv_id)
        return await self.play(s, params, ref, order=order if ref in (order.get("order") or []) else None,
                               why=job.why if job and self._still(job, tv.get("playing")) else None)

    @staticmethod
    def _place(now: dict[str, Any], key: str, want: int | None) -> int:
        """Where to skip to: never past the end, where a film would be over."""
        if not now.get("seek"):
            raise TileError(409, "not_now", "What is on can't be skipped through")
        if key == "seek" and want is None:
            raise TileError(400, "bad_request", "Say where to skip to")
        to = int(want or 0) if key == "seek" else _at(now) + (FORWARD_S if key == "skip_forward" else -BACK_S)
        return max(0, min(to, int(now["duration_s"]) - 5))

    def _note(self, tv_id: str, key: str, place: int | None, track: str | None) -> None:
        """What the press changed, for the wall until the TV's own next report."""
        at = time.time()
        if place is not None:
            self._moved[tv_id] = (place, at)
        if key in ("play", "pause"):
            self._held[tv_id] = (key == "pause", at)
        elif key == "track" and track:
            rows = self.hub.tv_app.tvs()
            for t in (rows.get(tv_id) or {}).get("tracks") or []:
                if t["id"][0] == track[0]:
                    t["on"] = t["id"] == track
            self.hub.tv_app._save_tvs(rows)

    # ------------------------------------------------------------ the tile

    async def tile(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """The tile itself: what is on, and the first things worth pressing."""
        sc = self.screen(s, dict(tile.get("params") or {}))
        now = self.now(s, sc)
        if sc.why_not:
            return {"title": sc.name, "line": sc.why_not, "media": {"now": now, "items": []}}
        if (tile.get("params") or {}).get("style") == "now":  # what plays and its buttons, nothing to pick from
            return {"title": sc.name, "line": now["line"], "style": "now", "media": {"now": now, "items": []},
                    **self.hub.wall_tiles.cards.beside(s, dict(tile.get("params") or {}))}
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


def volume_words(sound: dict[str, Any]) -> str:
    """Between quieter and louder, where a press mutes."""
    return "Muted" if sound["muted"] else f"Volume {sound['volume']}"


def _the(name: str) -> str:
    """"Projector" reads "the projector"; a name of several words stays as it is."""
    return f"the {name.lower()}" if name.isalpha() else name


def _at(now: dict[str, Any]) -> int:
    """Where the film is this second, from a `now`."""
    return int(now.get("position_s") or 0) + int(now.get("position_age_s") or 0)


def _clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"
