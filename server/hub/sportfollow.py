"""Follow my teams: each person picks the teams (or whole racing series) they follow, and the hub does the rest.

What a person follows rides in their settings (`sport.teams`, ids like ``NFL|23`` for the Steelers or
``Formula 1|*`` for the whole series), so it reaches every screen they use. With it the hub:

* lists the teams to pick from, per league, from ESPN's public team lists (kept a week; `teams`);
* puts a person's own games first in `/v1/tv/sport` and marks them `mine` (`personalize`);
* hides scores for someone who asked (`sport.hide_scores`): a score never leaves the hub for them;
* sends one push as a followed game starts, with the channel that shows it and a Watch on TV button
  (`sport.game_push`, on by default; the "sport" alert category can switch it off too; `loop`);
* plays that game on the person's usual TV from the button (`watch`).

Nothing here picks teams for anyone: the list starts empty.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo

import httpx

from . import tvsport

if TYPE_CHECKING:
    from .policy import Subject

log = logging.getLogger("hub.sportfollow")

KEY_TEAMS = "sport.teams"
KEY_HIDE = "sport.hide_scores"
KEY_PUSH = "sport.game_push"
MAX_TEAMS = 40
TEAMS_TTL_S = 7 * 86400
TEAMS_RETRY_S = 10 * 60
LOOP_S = 60
LEAD_S = 10 * 60      # push from ten minutes before the start...
LATE_S = 20 * 60      # ...until twenty minutes after, if the hub was down at the start
PUSHED_KEY = "sport.follow.pushed"
PUSHED_KEEP_S = 3 * 86400
REF = "thomascreek://sport/game/"
ROLES = ("admin", "adult", "child")
_ID = re.compile(r"^(?P<league>[A-Za-z0-9 '.]{2,40})\|(?P<team>\*|\d{1,10})$")
_LEAGUES = {row[0]: row for row in tvsport.LEAGUES}


def series(league: str) -> bool:
    """A league followed as a whole (races, fights, golf): there are no teams to pick."""
    row = _LEAGUES.get(league)
    return row is not None and row[3] != tvsport.TEAM


def check_ids(value: Any) -> list[str]:
    """The `sport.teams` setting: a list of ``League|team id`` (``League|*`` for a whole series)."""
    if not isinstance(value, list) or len(value) > MAX_TEAMS:
        raise ValueError(f"must be a list of up to {MAX_TEAMS} teams")
    out: list[str] = []
    for item in value:
        m = _ID.match(item) if isinstance(item, str) else None
        if m is None or m["league"] not in _LEAGUES:
            raise ValueError(f"unknown team {item!r}")
        if (m["team"] == "*") != series(m["league"]):
            raise ValueError(f"{item!r}: follow a team in {m['league']}" if m["team"] == "*" else
                             f"{item!r}: {m['league']} is followed as a whole ({m['league']}|*)")
        if item not in out:
            out.append(item)
    return out


def choices(h: Any, person_id: str | None) -> tuple[list[str], bool, bool]:
    """(followed ids, hide scores, game push) for one person; nothing for a caller without one."""
    if not person_id:
        return [], False, False
    rows = h.settings._rows(person_id)
    teams = rows.get(KEY_TEAMS)
    return (teams if isinstance(teams, list) else [], rows.get(KEY_HIDE) is True, rows.get(KEY_PUSH) is not False)


def followed(game: dict[str, Any], ids: list[str] | set[str]) -> bool:
    league = str(game.get("league") or "")
    if f"{league}|*" in ids:
        return True
    for side in ("home", "away"):
        team = game.get(side) or {}
        if team.get("id") and f"{league}|{team['id']}" in ids:
            return True
    return False


def _no_scores(game: dict[str, Any]) -> dict[str, Any]:
    out = dict(game)
    for side in ("home", "away"):
        if isinstance(out.get(side), dict):
            out[side] = {**out[side], "score": None, "winner": False}
    if out.get("state") in ("live", "final"):
        # The clock and "Final/OT" give the game away as much as the score does.
        out["detail"] = "On now" if out["state"] == "live" else "Finished"
        out["clock"], out["period"] = "", 0
    out["scores_hidden"] = True
    return out


def personalize(games: list[dict[str, Any]], ids: list[str], hide: bool) -> list[dict[str, Any]]:
    """A person's games marked `mine` and moved to the front of their state (live, upcoming, final); every score
    blanked when they hide scores. The matched list is shared between callers, so each game is copied."""
    if not ids and not hide:
        return games
    want = set(ids)
    out = []
    for game in games:
        item = _no_scores(game) if hide else dict(game)
        if want and followed(item, want):
            item["mine"] = True
        out.append(item)
    if want:
        rank = {"live": 0, "upcoming": 1, "final": 2}
        # Stable: the hub's own order stays within each group.
        out.sort(key=lambda g: (rank.get(str(g.get("state")), 1), 0 if g.get("mine") else 1))
    return out


def following(ids: list[str]) -> list[dict[str, Any]]:
    """What a screen needs to mark games on its own lists (ESPN boards through the relay): the ESPN league path
    and the team id ("*" for a whole series). The path, not the name: the TVs call F1 "Formel 1"."""
    out = []
    for ident in ids:
        league, _, team = ident.partition("|")
        row = _LEAGUES.get(league)
        if row is not None:
            out.append({"id": ident, "league": league, "path": row[1], "team": team})
    return out


# Keys whose values give a result away; dropped from ESPN bodies for someone who hides scores.
_SPOILERS = frozenset({"linescores", "scoringPlays", "plays", "drives", "winprobability", "boxscore", "leaders",
                       "situation", "lastPlay", "headlines", "statistics", "seasonseries", "againstTheSpread",
                       "predictor", "pickcenter", "odds"})


def spoils(url: str) -> bool:
    """ESPN bodies about games (a day's scoreboard, one game's summary); standings, leaders, teams, players and
    news pass through unchanged."""
    path = url.split("?", 1)[0].rstrip("/")
    return path.endswith("/scoreboard") or path.endswith("/summary")


def scrub_espn(body: Any) -> Any:
    """An ESPN scoreboard or game summary with no score, clock, result or play-by-play left in it. Team records
    stay: they are the season, not the game. Used on the relay (`/v1/tv/sport/espn`), where both TVs
    read other days, league pages and a game's details."""
    if isinstance(body, list):
        return [scrub_espn(v) for v in body]
    if not isinstance(body, dict):
        return body
    out: dict[str, Any] = {}
    for key, value in body.items():
        if key in _SPOILERS:
            continue
        if key == "score":
            out[key] = None if not isinstance(value, dict) else {}
        elif key == "winner":
            out[key] = False
        elif key == "status" and isinstance(value, dict):
            out[key] = _quiet_status(value)
        else:
            out[key] = scrub_espn(value)
    return out


def _quiet_status(status: dict[str, Any]) -> dict[str, Any]:
    kind = dict(status.get("type") or {})
    state = kind.get("state")
    if state not in ("in", "post"):
        return scrub_espn(status)
    words = "On now" if state == "in" else "Finished"
    for key in ("detail", "shortDetail", "description"):
        if key in kind:
            kind[key] = words
    out = {k: scrub_espn(v) for k, v in status.items() if k not in ("type", "displayClock", "period", "clock")}
    out.update({"type": kind, "displayClock": "", "period": 0, "clock": 0})
    return out


# -- team lists ------------------------------------------------------------------------------------------------------

def _parse_teams(body: dict[str, Any], league: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for sport in body.get("sports") or []:
        for lg in (sport or {}).get("leagues") or []:
            for row in (lg or {}).get("teams") or []:
                t = (row or {}).get("team") or {}
                ident = str(t.get("id") or "")
                name = str(t.get("displayName") or t.get("name") or "")
                if not ident.isdigit() or not name:
                    continue
                logo = (((t.get("logos") or [{}])[0]) or {}).get("href") or t.get("logo")
                rows.append({
                    "id": f"{league}|{ident}", "name": name, "short": str(t.get("shortDisplayName") or name),
                    "abbr": str(t.get("abbreviation") or ""), "color": t.get("color") or None,
                    "logo": logo if isinstance(logo, str) and logo.startswith("https://") else None,
                })
    rows.sort(key=lambda r: r["name"].casefold())
    return rows


class Teams:
    """ESPN's team list per league, kept on the hub for a week (teams rarely move)."""

    def __init__(self, hub: Any, *, transport: httpx.AsyncBaseTransport | None = None):
        self.hub = hub
        self._transport = transport
        self._lock = asyncio.Lock()

    def _saved(self, league: str) -> tuple[float, list[dict[str, Any]]] | None:
        try:
            got = self.hub.db.kv_get(f"sport.teams.{league}")
        except Exception:  # noqa: BLE001
            return None
        if isinstance(got, dict) and isinstance(got.get("teams"), list):
            return float(got.get("at") or 0), got["teams"]
        return None

    async def league(self, league: str, now: float | None = None) -> list[dict[str, Any]]:
        now = time.time() if now is None else now
        row = _LEAGUES.get(league)
        if row is None:
            raise tvsport.SportError("The hub doesn't follow that league")
        if series(league):
            return [{"id": f"{league}|*", "name": league, "short": league, "abbr": "", "color": None, "logo": None}]
        saved = self._saved(league)
        if saved is not None and now - saved[0] < (TEAMS_TTL_S if saved[1] else TEAMS_RETRY_S):
            return saved[1]
        async with self._lock:
            saved = self._saved(league)
            if saved is not None and now - saved[0] < (TEAMS_TTL_S if saved[1] else TEAMS_RETRY_S):
                return saved[1]
            try:
                async with httpx.AsyncClient(timeout=8, transport=self._transport,
                                             headers={"User-Agent": "ThomasCreekHub"}) as client:
                    resp = await client.get(f"{tvsport.ESPN}/{row[1]}/teams", params={"limit": 1000})
                    resp.raise_for_status()
                    teams = _parse_teams(resp.json(), league)
            except Exception as exc:  # noqa: BLE001
                log.info("sport teams %s: %s", league, type(exc).__name__)
                if saved is not None and saved[1]:
                    return saved[1]  # an old list beats none
                raise tvsport.SportError(f"The {league} team list didn't load. Try again in a minute.") from None
            self.hub.db.kv_set(f"sport.teams.{league}", {"at": now, "teams": teams})
            return teams

    def known(self, ids: list[str]) -> list[dict[str, Any]]:
        """Followed ids with names, from the saved lists only (no ESPN call). Unknown ones keep the bare id."""
        out = []
        cache: dict[str, dict[str, dict[str, Any]]] = {}
        for ident in ids:
            league = ident.split("|", 1)[0]
            if ident.endswith("|*"):
                out.append({"id": ident, "league": league, "name": league, "short": league, "abbr": "", "logo": None,
                            "color": None})
                continue
            if league not in cache:
                saved = self._saved(league)
                cache[league] = {t["id"]: t for t in (saved[1] if saved else [])}
            team = cache[league].get(ident)
            out.append({**(team or {"id": ident, "name": f"{league} team", "short": "", "abbr": "",
                                     "logo": None, "color": None}), "league": league})
        return out

    async def named(self, ids: list[str]) -> list[dict[str, Any]]:
        """`known`, after loading the list of any followed league the hub hasn't kept yet (best effort)."""
        missing = {i.split("|", 1)[0] for i in ids if not i.endswith("|*")}
        missing = {lg for lg in missing if self._saved(lg) is None}

        async def one(league: str) -> None:
            try:
                await self.league(league)
            except tvsport.SportError:
                pass

        if missing:
            await asyncio.gather(*(one(lg) for lg in sorted(missing)))
        return self.known(ids)


def teams(h: Any) -> Teams:
    got = h.__dict__.get("_sport_teams")
    if not isinstance(got, Teams):
        got = h.__dict__["_sport_teams"] = Teams(h)
    return got


def feed(h: Any) -> tvsport.Sport:
    got = getattr(h, "_sport", None)
    if got is None:
        got = h._sport = tvsport.Sport(h)
    return got


def leagues() -> list[dict[str, Any]]:
    return [{"name": name, "sport": sport, "whole": kind != tvsport.TEAM}
            for name, _p, sport, kind, _m in tvsport.LEAGUES]


async def matched(h: Any, kids: bool, now: float) -> list[dict[str, Any]]:
    """The house's games now, each with its channels, exactly as `/v1/tv/sport` lists them (same memo)."""
    from .faults import note
    from .routes.tvguide import _sport_channels

    games = await feed(h).games(now)
    try:
        home = await h.smart.weather._location()
    except Exception as exc:  # noqa: BLE001
        note("sport: house location", exc)
        home = None
    return await asyncio.to_thread(_sport_channels, h, games, home, kids, now)


# -- the start push --------------------------------------------------------------------------------------------------

def title_of(game: dict[str, Any]) -> str:
    if game.get("home") and game.get("away"):
        away, home = game["away"], game["home"]
        return f"{away.get('short') or away.get('name')} at {home.get('short') or home.get('name')}"
    note = str(game.get("note") or "")
    return f"{game.get('league')} {note}".strip() if note else str(game.get("title") or game.get("league") or "A game")


def _clock(h: Any, when: float) -> str:
    try:
        zone = ZoneInfo(h.config.hub.timezone)
    except Exception:  # noqa: BLE001
        zone = ZoneInfo("America/New_York")
    return datetime.fromtimestamp(when, zone).strftime("%-I:%M %p")


def line_of(h: Any, game: dict[str, Any], now: float) -> str:
    start = float(game.get("start") or 0)
    when = "On now" if game.get("state") == "live" or start <= now else f"Starts at {_clock(h, start)}"
    channels = game.get("channels") or []
    if channels:
        ch = channels[0]
        number = f" ({ch['number']})" if ch.get("number") else ""
        return f"{when} on {ch.get('name')}{number}."
    streams = [b for b in game.get("broadcasts") or [] if b]
    if streams:
        return f"{when}. Not on a house channel; it's on {streams[0]}."
    return f"{when}. No house channel shows it."


def _due(game: dict[str, Any], now: float) -> bool:
    start = float(game.get("start") or 0)
    if game.get("state") == "final" or not start:
        return False
    return now - LATE_S <= start <= now + LEAD_S


async def check(h: Any, now: float | None = None) -> int:
    """One pass: push each follower once for each of their games that starts about now. Returns pushes sent."""
    now = time.time() if now is None else now
    wanting: list[tuple[dict[str, Any], set[str]]] = []
    for person in h.db.people():
        if person.get("role") not in ROLES:
            continue
        ids, _hide, push = choices(h, person["id"])
        if ids and push and h.notify.wants(person, "sport"):
            wanting.append((person, set(ids)))
    if not wanting:
        return 0
    games = await feed(h).games(now)
    if not any(_due(g, now) for g in games):
        return 0
    pushed = h.db.kv_get(PUSHED_KEY)
    pushed = {k: v for k, v in (pushed if isinstance(pushed, dict) else {}).items() if now - float(v) < PUSHED_KEEP_S}
    lists: dict[bool, list[dict[str, Any]]] = {}
    sent = 0
    for person, wanted in wanting:
        kids = person.get("role") == "child"
        if kids not in lists:
            lists[kids] = await matched(h, kids, now)
        for game in lists[kids]:
            mark = f"{person['id']}|{game['id']}"
            if mark in pushed or not _due(game, now) or not followed(game, wanted):
                continue
            pushed[mark] = now
            watch = game.get("watch")
            await h.notify.send(
                title=title_of(game), body=line_of(h, game, now), cat="sport", level="fyi", person_ids=[person["id"]],
                actions=[{"id": "watch", "title": "Watch on TV"}] if watch else [],
                ref=REF + quote(str(game["id"]), safe=""), group_key=f"sport:{game['id']}",
                push_category="SPORT_GAME" if watch else None, interruption="active",
                extra={"game_id": game["id"]}, sort=False,
            )
            sent += 1
    h.db.kv_set(PUSHED_KEY, pushed)
    return sent


async def loop(h: Any) -> None:
    while True:
        await asyncio.sleep(LOOP_S)
        try:
            await check(h)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001  a bad minute never stops the hub
            log.info("sport follow: check failed (%s)", type(exc).__name__)


# -- Watch on TV -----------------------------------------------------------------------------------------------------

class WatchError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def game_id_from_ref(ref: str) -> str | None:
    return unquote(ref[len(REF):]) if ref.startswith(REF) and len(ref) > len(REF) else None


async def watch(h: Any, s: "Subject", game_id: str, tv_id: str | None = None,
                now: float | None = None) -> dict[str, Any]:
    """Play a game's best house channel on a TV: the one named, else the TV this person uses most (online first)."""
    from . import tvhandoff
    from .actions import ActionError

    now = time.time() if now is None else now
    games = await matched(h, s.is_child_like, now)
    game = next((g for g in games if g.get("id") == game_id), None)
    if game is None:
        raise WatchError(404, "not_found", "That game isn't on today's list any more.")
    key = game.get("watch")
    if not key:
        raise WatchError(409, "no_channel", "No house channel shows this game.")
    if not tv_id:
        tvs = tvhandoff.devices(h, s, now)
        pick = next((t for t in tvs if t.get("online")), None) or (tvs[0] if tvs else None)
        if pick is None:
            raise WatchError(409, "no_tv", "There's no TV here you can play on.")
        tv_id = str(pick["id"])
    params = {"kind": "live", "channel_key": key, "title": title_of(game)}
    try:
        plan = h.actions.plan(s, "tv.play", tv_id, params)
    except ActionError as exc:
        raise WatchError(exc.status, exc.error, exc.message) from None
    if not plan.decision.allowed:
        raise WatchError(403, "forbidden", "That TV isn't yours to use.")
    try:
        await h.actions.run(s, plan, source="sport")
    except ActionError as exc:
        raise WatchError(exc.status, exc.error, exc.message) from None
    from . import tvwho

    if not s.tv:
        tvwho.claim_for_play(h, tv_id if tv_id in h.tv_app.tvs() else plan.custom.get("install_id", tv_id),
                             s.person_id, s.role)
    return {"ok": True, "tv": plan.custom.get("install_id", tv_id), "tv_name": plan.label, "channel_key": key,
            "message": f"Playing on {plan.label}"}
