"""Music on the wall tablets (Dec 2026): what every speaker in the house plays, together or on its own, and the library
to pick from.

Two things in Home Assistant make one speaker here. The speaker's own integration (Sonos, HEOS) knows its volume, its
group, the TV or line-in on it, and what somebody started from a phone. Music Assistant has a second player for the
same speaker (the same unique id): it holds the playlists, the radio stations and the search, and plays them. So the
speaker is always the real one, and its twin is used to start music and to steer what Music Assistant itself plays.

The hub words, orders and groups all of it; the tablet draws `state()`, `rows()`, `item()` and `search()` and sends back
the refs it was given. Contract: docs/wall-music.md.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import ipaddress
import logging
import re
import socket
import time
from collections import OrderedDict
from datetime import datetime
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from PIL import Image

from .adapters.base import AdapterError, ServiceError
from .policy import Subject, Target
from .walltiles import TileError

log = logging.getLogger("hub.wallmusic")

TILE = "music"
MASS = "music_assistant"
# Integrations whose players are real speakers, each able to play together only with its own kind.
SPEAKERS = ("sonos", "heos", "bluesound", "linkplay", "yamaha_musiccast", "squeezebox")

KV_KEPT = "wall_music.kept"         # what somebody put on the wall to keep: [{ref, kind, title, line?, image?}]
KV_LATELY = "wall_music.lately"     # what walls started, newest first, in the same shape
KEPT_MAX, LATELY_MAX = 40, 20

SLEEP = "music.sleep"               # timers.py: the music stops by itself
SLEEP_MIN = (15, 30, 45, 60, 90)

FRESH_S = 10 * 60       # the library is read again after this; until then, and while it is, the last one shows
FIRST_S = 0.9           # a first look waits this long, then says `pending`
READ_S = 20.0
SEARCH_S = 10.0
ROW_MAX = 40
FOUND_MAX = 12
TRACKS_MAX = 200
RECENT_S = 2 * 3600     # paused longer ago than this isn't "on" any more
WISH_S = 4.0            # a press shows as done this long, until the speaker reports by itself
TELL_S = 0.3            # changes within this reach the tablets as one

ART_PX = 480
ART_BYTES = 6 * 2**20
ART_KEEP = 200
ART_KNOWN = 4000

KINDS = ("playlist", "album", "radio", "artist", "track")
WORDS = {"playlist": "Playlist", "album": "Album", "radio": "Radio", "artist": "Artist", "track": "Song"}
# row id, its title, what to ask Music Assistant for
LIBRARY: tuple[tuple[str, str, tuple[dict[str, Any], ...]], ...] = (
    ("favorites", "Favorites", tuple({"media_type": k, "favorite": True, "order_by": "last_played_desc"}
                                     for k in ("playlist", "radio", "album", "artist"))),
    ("playlists", "Playlists", ({"media_type": "playlist", "order_by": "last_played_desc"},)),
    ("radio", "Radio", ({"media_type": "radio", "order_by": "last_played_desc"},)),
    ("albums", "New albums", ({"media_type": "album", "order_by": "timestamp_added_desc"},)),
    ("artists", "Artists", ({"media_type": "artist", "order_by": "last_played_desc"},)),
)
HOWS = ("now", "shuffle", "next", "add", "like")
PRESSES = ("play", "pause", "next", "prev", "seek", "shuffle", "repeat", "mute", "everywhere", "apart", "line_in")
OFF = ("unavailable", "unknown", None)
PAUSE, SEEK, PREV, NEXT, SHUFFLE, PLAY, GROUP, REPEAT = 1, 2, 16, 32, 32768, 16384, 524288, 262144
REF_RE = re.compile(r"^[a-z0-9_.\-]+(--[A-Za-z0-9]+)?://(playlist|album|radio|artist|track)/\S{1,400}$")
MODEL_RE = re.compile(r"\b[A-Z]{2,}[-_ ]?[A-Z]?\d{2,}")     # "Denon AVR-S730H" is a model, not a place


def _ts(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _clean(value: Any, most: int = 120) -> str:
    return " ".join(str(value or "").split())[:most]


class WallMusic:
    def __init__(self, hub: Any):
        self.hub = hub
        self._rows: tuple[float, list[dict[str, Any]]] | None = None
        self._reading: asyncio.Task[None] | None = None
        self._failed_at = 0.0
        self._seen: OrderedDict[str, dict[str, Any]] = OrderedDict()    # ref -> item, so a press needs only the ref
        self._art: OrderedDict[str, str] = OrderedDict()                # key -> the picture's address
        self._pictures: OrderedDict[str, bytes] = OrderedDict()
        self._wish: dict[tuple[str, str], tuple[Any, float]] = {}       # (speaker, field) -> what a press made it
        self._telling = False
        self._told: list[Any] = []
        self._web: httpx.AsyncClient | None = None

    # ------------------------------------------------------------ the speakers

    def _attrs(self, eid: str | None) -> dict[str, Any]:
        return (self.hub.home.states.get(eid or "") or {}).get("attributes") or {}

    def _platform(self, eid: str) -> str | None:
        home = self.hub.home
        return (home.entity_meta.get(eid) or {}).get("platform") or home.platforms.get(eid)

    def speakers(self) -> dict[str, str | None]:
        """Every real speaker that answers, with its Music Assistant twin."""
        home = self.hub.home
        players = [e for e in home.states if e.startswith("media_player.")]
        meta = home.entity_meta
        twins = {str(uid): e for e in players
                 if self._platform(e) == MASS and (uid := (meta.get(e) or {}).get("unique_id"))}
        out: dict[str, str | None] = {}
        for e in players:
            if self._platform(e) not in SPEAKERS or home.states[e].get("state") in OFF or not home.listed(e):
                continue
            out[e] = twins.get(str((meta.get(e) or {}).get("unique_id") or ""))
        return out

    def _names(self, speakers: list[str]) -> dict[str, str]:
        """What the house calls each. Two with one name, or one named after its model, go by their room."""
        home = self.hub.home
        own = {e: _clean(self._attrs(e).get("friendly_name") or e, 60) for e in speakers}
        room = {e: (home.areas.get(home.entity_area.get(e) or "") or {}).get("name") for e in speakers}
        twice = {n for n in own.values() if list(own.values()).count(n) > 1}
        out = {}
        for e in speakers:
            name = own[e]
            if room[e] and (name in twice or MODEL_RE.search(name)):
                name = str(room[e])
            out[e] = name
        seen: dict[str, int] = {}
        for e in sorted(out):
            n = seen[out[e]] = seen.get(out[e], 0) + 1
            if n > 1:
                out[e] = f"{out[e]} {n}"
        return out

    def _may(self, s: Subject, eid: str, action: str = "media.command") -> bool:
        target = Target(entity_id=eid, area=self.hub.home.entity_area.get(eid), kind="speaker")
        return bool(self.hub.policy.decide(s, action, target, {}).allowed)

    def _mine(self, s: Subject) -> dict[str, str | None]:
        return {e: t for e, t in self.speakers().items() if self._may(s, e)}

    def _members(self, eid: str, among: dict[str, str | None]) -> list[str]:
        """The speakers playing together with this one, the leading one first."""
        got = [m for m in self._attrs(eid).get("group_members") or [] if m in among]
        return got if eid in got else [eid]

    def own(self, s: Subject, params: dict[str, Any], among: dict[str, str | None]) -> str | None:
        """This tablet's own speaker: the tile's, by name, else the one in its room."""
        want = _clean(params.get("player")).casefold()
        names = self._names(list(among))
        if want:
            hit = [e for e in among if e == want or names[e].casefold() == want
                   or _clean(self._attrs(e).get("friendly_name")).casefold() == want]
            if hit:
                return hit[0]
        from .wallscreens import _slug

        rooms = {_slug(a) for a in [*s.areas, *s.shared_areas]}
        area = self.hub.home.entity_area
        return next((e for e in among if _slug(str(area.get(e) or "")) in rooms or _slug(names[e]) in rooms), None)

    def params(self, s: Subject, device_id: str | None) -> dict[str, Any]:
        """The Music tile on this tablet's own screen, if it has one: it may name the speaker."""
        wall = self.hub.wall
        screen = wall._home_screen(s, device_id, wall.screens())
        for layout in (screen.get("layout"), *(p.get("layout") for p in screen.get("pages") or [])):
            for t in layout or []:
                if t["tile"] == TILE:
                    return dict(t.get("params") or {})
        return {}

    # ------------------------------------------------------------ what plays

    def _wished(self, eid: str, field: str, value: Any) -> Any:
        got = self._wish.get((eid, field))
        if got is None:
            return value
        told = _ts((self.hub.home.states.get(eid) or {}).get("last_updated")) or 0.0
        if time.time() - got[1] > WISH_S or told > got[1]:
            self._wish.pop((eid, field), None)
            return value
        return got[0]

    def _wants(self, eid: str, **fields: Any) -> None:
        for k, v in fields.items():
            self._wish[(eid, k)] = (v, time.time())

    def _volume(self, eid: str) -> int | None:
        raw = self._attrs(eid).get("volume_level")
        return self._wished(eid, "volume", None if raw is None else round(float(raw) * 100))

    def _voice(self, lead: str, twin: str | None) -> str:
        """Which of the two players speaks for what is on: the twin while Music Assistant plays there."""
        st = self.hub.home.states.get(twin or "") or {}
        if twin and st.get("state") in ("playing", "paused") and self._attrs(twin).get("app_id") == MASS \
                and self._attrs(twin).get("media_title"):
            return twin
        return lead

    def _group(self, lead: str, members: list[str], among: dict[str, str | None], names: dict[str, str]
               ) -> dict[str, Any]:
        now = time.time()
        voice = self._voice(lead, among[lead])
        st, a = self.hub.home.states[voice], self._attrs(voice)
        state = str(self._wished(lead, "state", st.get("state")))
        title = _clean(a.get("media_title"))
        source = str(a.get("source") or "")
        line_in = source.casefold() in ("line-in", "tv") or title.casefold() in ("line-in", "tv")
        if line_in:
            title = "TV sound" if "tv" in (source.casefold(), title.casefold()) else "Line-in"
        since = _ts(st.get("last_changed"))
        old = since is not None and now - since > RECENT_S
        shown = "playing" if state == "playing" else "paused" if state == "paused" and title and not old else "idle"
        rest = len(members) - 1
        out: dict[str, Any] = {"id": lead, "name": names[lead] + (f" + {rest}" if rest else ""), "members": members,
                               "state": shown}
        if title and state in ("playing", "paused"):
            out["title"] = title
            if not line_in:
                out["artist"] = _clean(a.get("media_artist")) or None
                out["album"] = _clean(a.get("media_album_name")) or None
                out["art_url"] = self._cover(voice)
        what = " · ".join(x for x in (out.get("title"), out.get("artist")) if x)
        out["line"] = (what or "Playing") if shown == "playing" else f"Paused: {what}" if shown == "paused" \
            else f"Last: {what}" if what else "Nothing playing"
        f = int(a.get("supported_features") or 0)
        keys: list[tuple[str, str]] = []
        if shown == "playing" and not line_in:
            if f & PREV:
                keys.append(("prev", "Previous song"))
            keys.append(("pause", "Pause"))
            if f & NEXT:
                keys.append(("next", "Next song"))
        elif state == "paused" and title and f & PLAY and not (line_in and title == "TV sound"):
            keys.append(("play", "Play"))
        out["buttons"] = [{"key": k, "title": t} for k, t in keys]
        length = a.get("media_duration")
        place = self._wished(lead, "place", a.get("media_position"))
        if shown != "idle" and not line_in and length and place is not None:
            at = _ts(a.get("media_position_updated_at"))
            wish = self._wish.get((lead, "place"))
            at = wish[1] if wish else at
            age = int(max(0.0, now - at)) if at and shown == "playing" else 0
            out.update(position_s=int(place), duration_s=int(length), position_age_s=min(age, int(length)))
            if f & SEEK:
                out["seek"] = True
        if shown != "idle" and not line_in:
            if f & SHUFFLE and a.get("shuffle") is not None:
                out["shuffle"] = bool(self._wished(lead, "shuffle", a["shuffle"]))
            if f & REPEAT and a.get("repeat") is not None:
                out["repeat"] = str(self._wished(lead, "repeat", a["repeat"]))
        levels = [v for v in (self._volume(m) for m in members) if v is not None]
        if levels:
            out["volume"] = round(sum(levels) / len(levels))
        more, _ = self._others(lead, members, among)
        if more and shown != "idle":
            out["everywhere"] = f"Play in {len(more)} more {'room' if len(more) == 1 else 'rooms'}?"
        ends = self._sleep_at(lead)
        if ends:
            out["sleep_s"] = max(0, int(ends - now))
        return {k: v for k, v in out.items() if v is not None}

    def state(self, s: Subject, device_id: str | None = None, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Every speaker, who plays together, and what. What plays comes first."""
        among = self._mine(s)
        names = self._names(list(among))
        groups: dict[str, dict[str, Any]] = {}
        for e in among:
            members = self._members(e, among)
            if members[0] not in groups:
                groups[members[0]] = self._group(members[0], members, among, names)
        rank = {"playing": 0, "paused": 1, "idle": 2}
        order = sorted(groups.values(), key=lambda g: (rank[g["state"]], g["name"].casefold()))
        rows = []
        for e in sorted(among, key=lambda e: names[e].casefold()):
            a = self._attrs(e)
            rows.append({k: v for k, v in {
                "id": e, "name": names[e], "room_id": self.hub.home.entity_area.get(e),
                "group": self._members(e, among)[0], "volume": self._volume(e),
                "muted": bool(self._wished(e, "muted", a.get("is_volume_muted"))),
                "kind": self._platform(e) if int(a.get("supported_features") or 0) & GROUP else None,
                "line_in": True if "Line-in" in (a.get("source_list") or []) else None,
                "library": among[e] is not None}.items() if v is not None})
        mine = self.own(s, self.params(s, device_id) if params is None else params, among)
        out: dict[str, Any] = {"title": "Music", "groups": order, "speakers": rows, "sleep_min": list(SLEEP_MIN)}
        if mine:
            out["mine"] = mine
        if not rows:
            out["line"] = "No speaker is answering"
        else:
            on = [g for g in order if g["state"] == "playing"]
            out["line"] = f"{on[0]['line']} in {on[0]['name']}" + (f", and {len(on) - 1} more" if len(on) > 1 else "") \
                if on else "Nothing is playing"
        return out

    # ------------------------------------------------------------ presses

    def _find(self, s: Subject, speaker: str) -> tuple[str, list[str], dict[str, str | None]]:
        """A speaker's leading one, everyone in its group, and all speakers this caller may use."""
        among = self._mine(s)
        if speaker not in among:
            raise TileError(404, "not_found", "That speaker isn't answering just now")
        members = self._members(speaker, among)
        return members[0], members, among

    async def _do(self, s: Subject, eid: str, domain: str, service: str, data: dict[str, Any], action: str) -> bool:
        """One call, by the same rules as every other press in the house. False in practice mode."""
        h = self.hub
        if not h.actions.is_live(action):
            h.db.log(action, "dry_run", person_id=s.person_id, device_id=s.device_id, target=eid)
            return False
        try:
            await h.ha.call_service(domain, service, {"entity_id": eid, **data})
        except ServiceError as exc:
            log.info("%s.%s refused (%s)", domain, service, exc.status)
            raise TileError(502, "refused", "The speaker didn't take that. Try again.") from None
        except AdapterError as exc:
            log.info("%s.%s: %s", domain, service, type(exc).__name__)
            raise TileError(503, "unavailable", "The speaker didn't answer. Try again.") from None
        return True

    def _said(self, s: Subject, device_id: str | None, live: bool, message: str | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": True, "now": self.state(s, device_id)}
        if not live:
            out.update(dry_run=True, message="Practice mode: nothing was changed")
        elif message:
            out["message"] = message
        if live:
            self.tell()
        return out

    def _logged(self, s: Subject, action: str, eid: str, **params: Any) -> None:
        self.hub.db.log(action, "ok", person_id=s.person_id, device_id=s.device_id, target=eid, params=params or None)

    async def press(self, s: Subject, device_id: str | None, speaker: str, key: str, *, position_s: int | None = None,
                    on: bool | None = None) -> dict[str, Any]:
        if key not in PRESSES:
            raise TileError(400, "bad_request", "That button isn't on the wall")
        lead, members, among = self._find(s, speaker)
        if key == "everywhere":
            return await self._everywhere(s, device_id, lead, among)
        if key == "apart":
            return await self.together(s, device_id, lead, [lead])
        if key == "mute":
            muted = (not self._attrs(speaker).get("is_volume_muted")) if on is None else on
            live = await self._do(s, speaker, "media_player", "volume_mute", {"is_volume_muted": muted},
                                  "media.command")
            if live:
                self._wants(speaker, muted=muted)
            return self._said(s, device_id, live)
        if key == "line_in":
            if "Line-in" not in (self._attrs(speaker).get("source_list") or []):
                raise TileError(409, "not_now", "That speaker has nothing plugged in")
            live = await self._do(s, speaker, "media_player", "select_source", {"source": "Line-in"}, "media.command")
            return self._said(s, device_id, live)
        voice = self._voice(lead, among[lead])
        data: dict[str, Any] = {}
        wish: dict[str, Any] = {}
        if key == "seek":
            length = self._attrs(voice).get("media_duration")
            if position_s is None or not length:
                raise TileError(409, "not_now", "What is on can't be skipped through")
            place = max(0, min(position_s, int(length) - 2))
            service, data, wish = "media_seek", {"seek_position": place}, {"place": place}
        elif key == "shuffle":
            turn = (not self._attrs(voice).get("shuffle")) if on is None else on
            service, data, wish = "shuffle_set", {"shuffle": turn}, {"shuffle": turn}
        elif key == "repeat":
            turn = (self._attrs(voice).get("repeat") in (None, "off")) if on is None else on
            data = {"repeat": "all" if turn else "off"}
            service, wish = "repeat_set", data
        else:
            service = {"play": "media_play", "pause": "media_pause", "next": "media_next_track",
                       "prev": "media_previous_track"}[key]
            wish = {"state": "playing"} if key == "play" else {"state": "paused"} if key == "pause" else {}
        live = await self._do(s, voice, "media_player", service, data, "media.command")
        if live:
            self._wants(lead, **wish)
            if key in ("play", "pause"):
                self._logged(s, f"music.{key}", lead)
        return self._said(s, device_id, live)

    async def volume(self, s: Subject, device_id: str | None, speaker: str, volume: int, *, whole: bool
                     ) -> dict[str, Any]:
        """One speaker's volume, or its whole group's: everyone moves by the same amount, so the mix stays."""
        _, members, _ = self._find(s, speaker)
        want = {speaker: volume}
        if whole and len(members) > 1:
            levels = {m: v for m in members if (v := self._volume(m)) is not None}
            if levels:
                by = volume - round(sum(levels.values()) / len(levels))
                want = {m: v + by for m, v in levels.items()}
        want = {m: max(0, min(100, v)) for m, v in want.items()}
        done = await asyncio.gather(*(self._do(s, m, "media_player", "volume_set", {"volume_level": v / 100},
                                               "media.volume") for m, v in want.items()), return_exceptions=True)
        for m, got in zip(want, done, strict=True):
            if got is True:
                self._wants(m, volume=want[m])
        failed = [e for e in done if isinstance(e, BaseException)]
        if len(failed) == len(done):
            raise failed[0]
        return self._said(s, device_id, True in done, "Not every speaker answered" if failed else None)

    async def together(self, s: Subject, device_id: str | None, speaker: str, want: list[str]) -> dict[str, Any]:
        """Exactly these speakers play what `speaker` plays. One that is left out goes quiet; the rest play on."""
        lead, members, among = self._find(s, speaker)
        want = list(dict.fromkeys(want))
        if not want:
            raise TileError(400, "bad_request", "Pick at least one speaker")
        for e in want:
            if e not in among or not self._may(s, e, "speaker.group"):
                raise TileError(404, "not_found", "That speaker isn't answering just now")
            if e != lead and self._platform(e) != self._platform(lead):
                raise TileError(409, "not_together", f"{self._names(list(among))[e]} can't play together with that one")
        add, drop = [e for e in want if e not in members], [e for e in members if e not in want]
        live = True
        if add:
            live = await self._do(s, lead, "media_player", "join", {"group_members": add}, "speaker.group")
        # The leading one leaves last: a speaker that takes over is then the only one that has to.
        for e in sorted(drop, key=lambda e: e == lead):
            live = await self._do(s, e, "media_player", "unjoin", {}, "speaker.group") and live
        if live and (add or drop):
            self._logged(s, "music.together", lead, speakers=len(want))
        return self._said(s, device_id, live)

    def _others(self, lead: str, members: list[str], among: dict[str, str | None]) -> tuple[list[str], int]:
        """The quiet speakers that can join in, and how many can but have their own sound on."""
        busy, more = 0, []
        for e in among:
            if e in members or self._platform(e) != self._platform(lead):
                continue
            head = self._members(e, among)[0]
            if self.hub.home.states[self._voice(head, among[head])].get("state") == "playing":
                busy += 1
            else:
                more.append(e)
        return more, busy

    async def _everywhere(self, s: Subject, device_id: str | None, lead: str, among: dict[str, str | None]
                          ) -> dict[str, Any]:
        """Every speaker that can and isn't busy: somebody's film or their own music stays as it is."""
        members = self._members(lead, among)
        more, busy = self._others(lead, members, among)
        out = await self.together(s, device_id, lead, [*members, *more])
        if busy and "message" not in out:
            rooms = "1 room that has its" if busy == 1 else f"{busy} rooms that have their"
            out["message"] = f"Playing everywhere but {rooms} own sound on"
        return out

    async def move(self, s: Subject, device_id: str | None, speaker: str, to: str) -> dict[str, Any]:
        """What plays goes along to another room and stops here."""
        lead, members, among = self._find(s, speaker)
        if to not in among:
            raise TileError(404, "not_found", "That speaker isn't answering just now")
        if to in members:
            return await self.together(s, device_id, speaker, [to])
        a, b = among[lead], among[to]
        if a and b and self._voice(lead, a) == a:
            # The queue is Music Assistant's, so it hands it over; this works between makes as well.
            live = await self._do(s, b, MASS, "transfer_queue", {"source_player": a, "auto_play": True}, "media.play")
            if live:
                self._logged(s, "music.move", to)
            return self._said(s, device_id, live)
        if self._platform(to) != self._platform(lead):
            raise TileError(409, "not_together", "That music was started somewhere else and can't move there")
        return await self.together(s, device_id, speaker, [to])

    # ------------------------------------------------------------ stopping by itself

    def _sleeps(self, lead: str) -> list[dict[str, Any]]:
        return [t for t in self.hub.timers.pending(SLEEP) if t["payload"].get("entity_id") == lead]

    def _sleep_at(self, lead: str) -> float | None:
        return next((float(t["due_at"]) for t in self._sleeps(lead)), None)

    async def sleep(self, s: Subject, device_id: str | None, speaker: str, minutes: int) -> dict[str, Any]:
        """The music stops after so many minutes; 0 takes that back."""
        if minutes and minutes not in SLEEP_MIN:
            raise TileError(400, "bad_request", "Pick one of the lengths shown")
        lead, _, _ = self._find(s, speaker)
        for t in self._sleeps(lead):
            self.hub.db.execute("DELETE FROM timers WHERE id=?", [t["id"]])
        if minutes:
            self.hub.timers.add(time.time() + minutes * 60, SLEEP, {"entity_id": lead})
        said = f"The music stops in {minutes} minutes" if minutes else "It keeps playing"
        return self._said(s, device_id, True, said)

    async def fire(self, payload: dict[str, Any]) -> None:
        """A sleep came due (timers.py). Its speaker may be led by another one by now."""
        among = self.speakers()
        eid = str(payload.get("entity_id") or "")
        if eid not in among:
            return
        lead = self._members(eid, among)[0]
        voice = self._voice(lead, among[lead])
        if self.hub.home.states[voice].get("state") != "playing":
            return
        live = self.hub.actions.is_live("media.command")
        if live:
            await self.hub.ha.call_service("media_player", "media_pause", {"entity_id": voice})
        self.hub.db.log(SLEEP, "ok" if live else "dry_run", target=lead, source="schedule")
        self.tell()

    # ------------------------------------------------------------ the library

    def _twin(self) -> str:
        """Any Music Assistant player: the library is the same behind each."""
        for twin in self.speakers().values():
            if twin and self.hub.home.states[twin].get("state") not in OFF:
                return twin
        raise TileError(503, "no_library", "Music Assistant isn't answering, so there is nothing to pick from just now")

    async def _entry(self) -> str:
        twin = self._twin()
        got = (self.hub.home.entity_meta.get(twin) or {}).get("config_entry_id")
        if not got:
            got = (await self.hub.ha.render("{{ config_entry_id('" + twin + "') }}")).strip()
        if not got or got == "None":
            raise TileError(503, "no_library", "Music Assistant isn't set up in Home Assistant")
        return str(got)

    async def _ask(self, service: str, data: dict[str, Any], wait: float) -> dict[str, Any]:
        """A Music Assistant service that answers with something."""
        ws = self.hub.ha.ws
        if ws is not None and ws.ready:
            got = await ws.request({"type": "call_service", "domain": MASS, "service": service, "service_data": data,
                                    "return_response": True}, timeout=wait)
            return dict((got or {}).get("response") or {})
        got = await self.hub.ha.post_json(f"/api/services/{MASS}/{service}?return_response", data, timeout=wait)
        return dict((got or {}).get("service_response") or {})

    def _item(self, raw: dict[str, Any]) -> dict[str, Any] | None:
        """One thing to press, from Music Assistant's own shape. Its picture stays behind the hub."""
        ref, kind, title = str(raw.get("uri") or ""), str(raw.get("media_type") or ""), _clean(raw.get("name"))
        if kind not in KINDS or not title or not REF_RE.match(ref):
            return None
        who = ", ".join(_clean(a.get("name"), 60) for a in (raw.get("artists") or [])[:2] if a.get("name"))
        line = who if kind in ("album", "track") else None
        if raw.get("explicit"):
            line = f"{line} · Explicit" if line else "Explicit"
        image = raw.get("image") or (raw.get("album") or {}).get("image")
        return self._known({"ref": ref, "kind": kind, "title": title, "line": line, "image": image or None})

    def _known(self, item: dict[str, Any]) -> dict[str, Any]:
        item = {k: v for k, v in item.items() if v is not None}
        self._seen[item["ref"]] = item
        self._seen.move_to_end(item["ref"])
        while len(self._seen) > ART_KNOWN:
            self._seen.popitem(last=False)
        return item

    def _public(self, item: dict[str, Any]) -> dict[str, Any]:
        """An item as the tablet gets it."""
        out = {k: item[k] for k in ("ref", "kind", "title", "line") if item.get(k)}
        out.setdefault("line", WORDS[item["kind"]])
        if item.get("image"):
            out["art_url"] = self._picture(str(item["image"]))
        return out

    async def _read(self) -> None:
        try:
            entry = await self._entry()

            async def one(ask: dict[str, Any]) -> list[dict[str, Any]]:
                got = await self._ask("get_library", {"config_entry_id": entry, "limit": ROW_MAX, **ask}, READ_S)
                return [i for raw in got.get("items") or [] if (i := self._item(raw))]

            asks = [(rid, title, ask) for rid, title, wants in LIBRARY for ask in wants]
            got = await asyncio.gather(*(one(a) for _, _, a in asks), return_exceptions=True)
            rows: dict[str, dict[str, Any]] = {}
            for (rid, title, _), items in zip(asks, got, strict=True):
                if isinstance(items, BaseException):
                    log.info("music library %s: %s", rid, type(items).__name__)
                    continue
                row = rows.setdefault(rid, {"id": rid, "title": title, "items": []})
                had = {(i["kind"], i["title"].casefold()) for i in row["items"]}
                for i in items:     # the same playlist from two accounts is one card
                    mark = (i["kind"], i["title"].casefold())
                    if mark not in had:
                        had.add(mark)
                        row["items"].append(i)
            if not rows:
                raise next(e for e in got if isinstance(e, BaseException))
            self._rows = (time.time(), [{**r, "items": r["items"][:ROW_MAX]} for r in rows.values() if r["items"]])
        except Exception as exc:  # noqa: BLE001  what was read before still shows
            self._failed_at = time.time()
            log.info("music library not read: %s", type(exc).__name__)

    async def rows(self) -> dict[str, Any]:
        """What to pick from: kept on the wall, started lately, then the library. Never waits long: `pending` says that
        the library is still on its way."""
        if (self._rows is None or time.time() - self._rows[0] > FRESH_S) and self._reading is None \
                and time.time() - self._failed_at > 15:
            self._reading = asyncio.create_task(self._read())
            self._reading.add_done_callback(lambda _t: setattr(self, "_reading", None))
        if self._rows is None and self._reading is not None:
            await asyncio.wait({self._reading}, timeout=FIRST_S)
        kept = [self._known(dict(i)) for i in self.hub.db.kv_get(KV_KEPT) or []]
        lately = [self._known(dict(i)) for i in self.hub.db.kv_get(KV_LATELY) or []]
        rows = [{"id": "kept", "title": "Kept on the wall", "items": kept},
                {"id": "lately", "title": "Played lately", "items": lately}, *(self._rows[1] if self._rows else [])]
        shown = [{**r, "items": [self._public(i) for i in r["items"]]} for r in rows if r["items"]]
        out: dict[str, Any] = {"rows": shown, "pending": self._rows is None and self._reading is not None}
        if self._rows is None and not out["pending"]:
            out["line"] = "Music Assistant isn't answering, so its playlists and stations aren't here just now"
        return out

    async def search(self, q: str) -> dict[str, Any]:
        q = _clean(q, 80)
        if len(q) < 2:
            raise TileError(400, "bad_request", "Type at least two letters")
        ask = {"config_entry_id": await self._entry(), "name": q, "media_type": list(KINDS), "limit": FOUND_MAX}
        note = None
        try:
            got = await self._ask("search", ask, SEARCH_S)
        except AdapterError as exc:
            log.info("music search: %s", type(exc).__name__)
            try:    # a music service that hangs: what the house has already
                got = await self._ask("search", {**ask, "library_only": True}, SEARCH_S / 2)
                note = "The music services were slow, so this is only what is in the library"
            except AdapterError:
                raise TileError(503, "unavailable", "The music search didn't answer. Try again.") from None
        rows = []
        for key, kind, title in (("tracks", "track", "Songs"), ("playlists", "playlist", "Playlists"),
                                 ("albums", "album", "Albums"), ("artists", "artist", "Artists"),
                                 ("radio", "radio", "Radio")):
            items, had = [], set()
            for raw in got.get(key) or []:
                i = self._item({**raw, "media_type": kind})
                if i and (mark := (i["title"].casefold(), i.get("line"))) not in had:
                    had.add(mark)
                    items.append(self._public(i))
            if items:
                rows.append({"id": key, "title": title, "items": items[:FOUND_MAX]})
        out = {"q": q, "rows": rows, "line": note or (None if rows else f"Nothing found for {q}")}
        return {k: v for k, v in out.items() if v is not None}

    def _get(self, ref: str) -> dict[str, Any]:
        item = self._seen.get(ref)
        if item is None:
            raise TileError(404, "not_found", "That isn't on the list any more. Go back and pick it again.")
        return item

    async def item(self, ref: str) -> dict[str, Any]:
        """One playlist, album, station, artist or song: what can be done with it, and its songs."""
        item = self._get(ref)
        kind = item["kind"]
        plays = [("now", "Play")]
        if kind in ("playlist", "album", "artist"):
            plays.append(("shuffle", "Shuffle"))
        if kind != "radio":
            plays += [("next", "Play next"), ("add", "Add to the end")]
        if kind in ("track", "artist", "album"):
            plays.append(("like", "More like this"))
        out: dict[str, Any] = {**self._public(item), "plays": [{"how": h, "title": t} for h, t in plays],
                               "kept": any(k["ref"] == ref for k in self.hub.db.kv_get(KV_KEPT) or [])}
        ws = self.hub.ha.ws
        if kind in ("playlist", "album", "artist") and ws is not None and ws.ready:
            try:
                got = await ws.request({"type": "media_player/browse_media", "entity_id": self._twin(),
                                        "media_content_id": ref, "media_content_type": kind}, timeout=SEARCH_S)
            except (AdapterError, TileError) as exc:    # the buttons work without the list
                log.info("music item: %s", type(exc).__name__)
                out["line"] = f"{out['line']} · The list didn't come"
                return out
            items = []
            for c in (got or {}).get("children") or []:
                r = str(c.get("media_content_id") or "")
                m = REF_RE.match(r)
                if m and c.get("can_play") and _clean(c.get("title")):
                    items.append(self._public(self._known({"ref": r, "kind": m.group(2), "title": _clean(c["title"]),
                                                           "line": None, "image": c.get("thumbnail") or None})))
            out["items"] = items[:TRACKS_MAX]
        return out

    async def play(self, s: Subject, device_id: str | None, speaker: str, ref: str, how: str, inside: str | None = None
                   ) -> dict[str, Any]:
        """Start it on that speaker and everyone playing together with it. `inside`: a song pressed in that playlist or
        album, which goes on after it."""
        if how not in HOWS:
            raise TileError(400, "bad_request", "That isn't a way to play it")
        item = self._get(ref)
        lead, _, among = self._find(s, speaker)
        if not self._may(s, lead, "media.play"):
            raise TileError(403, "forbidden", "This tablet can't play music there")
        twin = among[lead]
        if twin is None or self.hub.home.states[twin].get("state") in OFF:
            raise TileError(409, "no_library",
                            "Music Assistant doesn't have that speaker, so it can't be started from here")
        fresh = how in ("now", "shuffle", "like")
        data: dict[str, Any] = {"media_id": ref, "media_type": item["kind"],
                                "enqueue": "replace" if fresh else how}
        if how == "like":
            data["radio_mode"] = True
        around = self._seen.get(inside or "")
        if how in ("now", "shuffle") and self.hub.actions.is_live("media.play"):
            try:    # said each time, or an evening's shuffle would still mix up the next album
                await self.hub.ha.call_service("media_player", "shuffle_set",
                                               {"entity_id": twin, "shuffle": how == "shuffle"})
            except AdapterError as exc:
                log.info("music shuffle: %s", type(exc).__name__)
        live = None
        if how == "now" and around and around["kind"] in ("playlist", "album"):
            try:
                live = await self._do(s, twin, MASS, "play_media", {**data, "media_id": around["ref"],
                                      "media_type": around["kind"], "start_item": ref}, "media.play")
            except TileError as exc:
                if exc.status != 502:
                    raise
                log.info("this Home Assistant can't start inside a list; playing the song alone")
        if live is None:
            live = await self._do(s, twin, MASS, "play_media", data, "media.play")
        if live:
            self._logged(s, "music.play", lead, kind=item["kind"], how=how)
            if fresh:
                self._wants(lead, state="playing")
                whole = around if around and how == "now" else item
                rows = [i for i in self.hub.db.kv_get(KV_LATELY) or [] if i["ref"] != whole["ref"]]
                self.hub.db.kv_set(KV_LATELY, [whole, *rows][:LATELY_MAX])
        where = self._names(list(among))[lead]
        said = {"next": f"{item['title']} plays next in {where}", "add": f"{item['title']} is on the list in {where}"}
        return self._said(s, device_id, live, said.get(how, f"Starting {item['title']} in {where}"))

    def keep(self, s: Subject, ref: str, on: bool) -> dict[str, Any]:
        """The house's own favorites, for every tablet."""
        rows = [i for i in self.hub.db.kv_get(KV_KEPT) or [] if i["ref"] != ref]
        if on:
            rows.insert(0, self._get(ref))
        self.hub.db.kv_set(KV_KEPT, rows[:KEPT_MAX])
        self.hub.db.log("music.keep", "ok", person_id=s.person_id, device_id=s.device_id, params={"on": on})
        return {"ok": True, "kept": on, "message": "Kept on every tablet" if on else "Taken off the tablets"}

    # ------------------------------------------------------------ covers

    def _cover(self, eid: str) -> str | None:
        pic = str(self._attrs(eid).get("entity_picture") or "")
        if pic.startswith("/api/"):     # the address changes with the song, so a tablet may keep each picture
            return f"/v1/media/player-art/{eid}?v={hashlib.sha256(pic.encode()).hexdigest()[:12]}"
        return self._picture(pic) if pic.startswith("http") else None

    def _picture(self, url: str) -> str | None:
        if not url.startswith(("http://", "https://")):
            return None
        key = hashlib.sha256(url.encode()).hexdigest()[:24]
        self._art[key] = url
        self._art.move_to_end(key)
        while len(self._art) > ART_KNOWN * 2:
            self._art.popitem(last=False)
        return f"/v1/wall/music/art/{key}"

    async def art(self, key: str) -> bytes | None:
        """A cover, small. Only addresses Music Assistant gave; stations come with pictures strangers entered, so those
        may not point into the house."""
        if key in self._pictures:
            self._pictures.move_to_end(key)
            return self._pictures[key]
        url = self._art.get(key)
        if url is None:
            return None
        try:
            raw = await self._fetch(url)
            data = await asyncio.to_thread(self._small, raw)
        except Exception as exc:  # noqa: BLE001
            log.info("music cover: %s", type(exc).__name__)
            return None
        self._pictures[key] = data
        while len(self._pictures) > ART_KEEP:
            self._pictures.popitem(last=False)
        return data

    @staticmethod
    async def _outside(url: str) -> bool:
        """Whether an address may be asked: anything public, and in the house only Music Assistant's own pictures."""
        u = urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            return False
        if u.path == "/imageproxy":
            return True
        try:
            found = await asyncio.get_running_loop().getaddrinfo(u.hostname, None, type=socket.SOCK_STREAM)
        except OSError:
            return False
        return bool(found) and all(ipaddress.ip_address(str(f[4][0]).split("%")[0]).is_global for f in found)

    async def _fetch(self, url: str) -> bytes:
        if self._web is None:
            self._web = httpx.AsyncClient(timeout=8.0, follow_redirects=False)
        for _ in range(4):
            if not await self._outside(url):
                raise ValueError("not a picture's address")
            async with self._web.stream("GET", url) as r:
                if r.is_redirect:
                    url = urljoin(url, r.headers["location"])
                    if urlparse(url).path == "/imageproxy":
                        raise ValueError("a redirect into the house")
                    continue
                r.raise_for_status()
                got = bytearray()
                async for part in r.aiter_bytes():
                    got += part
                    if len(got) > ART_BYTES:
                        raise ValueError("too large")
                return bytes(got)
        raise ValueError("too many redirects")

    @staticmethod
    def _small(raw: bytes) -> bytes:
        with Image.open(io.BytesIO(raw)) as im:
            im.draft("RGB", (ART_PX, ART_PX))
            pic = im.convert("RGBA")
        pic.thumbnail((ART_PX, ART_PX))
        flat = Image.new("RGB", pic.size, (32, 36, 40))
        flat.paste(pic, mask=pic.getchannel("A"))
        out = io.BytesIO()
        flat.save(out, "JPEG", quality=82)
        return out.getvalue()

    # ------------------------------------------------------------ telling the tablets

    def on_state(self, eid: str) -> None:
        """A player changed (ha_ws.py). Cheap: most changes in the house are something else's."""
        if eid.startswith("media_player.") and self._platform(eid) in (*SPEAKERS, MASS):
            self.tell()

    def tell(self) -> None:
        if self._telling:
            return
        self._telling = True

        def go() -> None:
            self._telling = False
            self.hub.bus.publish({"type": "wall_music", "data": {}})
            on = [(e, st.get("state"), self._attrs(v).get("media_title")) for e, t in self.speakers().items()
                  for v in [self._voice(e, t)] for st in [self.hub.home.states[v]]]
            if on != self._told:    # another song, or it stopped: the small tiles on the pages change too
                self._told = on
                self.hub.bus.publish({"type": "wall_data", "data": {}})

        try:
            asyncio.get_running_loop().call_later(TELL_S, go)
        except RuntimeError:
            self._telling = False

    async def close(self) -> None:
        if self._web is not None:
            await self._web.aclose()
            self._web = None

    # ------------------------------------------------------------ the tile

    def tile(self, s: Subject, tile: dict[str, Any]) -> dict[str, Any]:
        """What this room hears, else what plays elsewhere, with its buttons. Drawn as a card (wallcards.py)."""
        st = self.state(s, params=dict(tile.get("params") or {}))
        groups = st["groups"]
        if not groups:
            return {"title": "Music", "line": st["line"], "card": {}}
        here = next((g for g in groups if st.get("mine") in g["members"]), None)
        g = here or groups[0]
        # A tile that names its speaker is about that one: the living room's TV is no news in a bedroom.
        named = here is not None and bool((tile.get("params") or {}).get("player"))
        if not named and g["state"] == "idle" and groups[0]["state"] == "playing":
            g = groups[0]
        card: dict[str, Any] = {"icon": "🎵"}
        if g["state"] == "idle":
            card.update(big="Pick some music", sub=f"{g['name']} · {g['line']}")
        else:
            card.update(big=g.get("title") or "Playing",
                        sub=" · ".join(x for x in (g.get("artist"), g["name"]) if x))
        voice = self._voice(g["id"], self.speakers().get(g["id"]))
        buttons = [{"title": b["title"], "action": "media.command", "target": voice,
                    "params": {"command": b["key"]}} for b in g["buttons"]]
        if buttons:
            card["buttons"] = buttons
        out: dict[str, Any] = {"title": "Music", "card": card, "open": f"music:{g['id']}"}
        # The app draws a card with a picture or rows without its words and buttons, so neither goes here.
        others = [o for o in groups if o is not g and o["state"] == "playing"]
        if others:
            out["line"] = f"Also in {others[0]['name']}" if len(others) == 1 else f"{len(others)} more playing"
        return out
