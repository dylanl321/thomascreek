"""One title search across Plex, every IPTV source on the hub, and TMDB (via Jellyseerr).

A result is one card. The same film in Plex and on IPTV, or the same show in the
guide, is one card keyed by TMDB, then IMDb, then TVDB, then the cleaned title
and year. Offers say where it can be watched. Asking for a title uses the
Jellyseerr request the hub already sends to Sonarr and Radarr. A child does not
send that request: it waits for a parent, the same `requests` row and inbox
approval as the rest of the house.

Kids only see ratings on the household allow-list, and only kids' IPTV. A title
with no confirmed rating is left out.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from . import tvnames
from .policy import Subject

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.titles")

MAX_CARDS = 12

# The headings a TV puts the offers under (`offers[].group`), in the order they are shown when nothing speaks against
# it: what the house can play whenever it likes, then what a channel shows, then what nobody has yet.
LIBRARY = ("plex", "movies", "shows")
GROUPS = (*LIBRARY, "live", "later", "request")


class TitleError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra: Any):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra


def norm(text: str) -> str:
    raw = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", raw).strip()


def _year(value: object) -> int | None:
    text = str(value or "")[:4]
    return int(text) if text.isdigit() else None


def _identity(kind: str, *, tmdb: str | None, imdb: str | None, tvdb: str | None,
              title: str, year: int | None) -> str:
    if tmdb:
        return f"tmdb:{kind}:{tmdb}"
    if imdb:
        return f"imdb:{imdb}"
    if tvdb:
        return f"tvdb:{kind}:{tvdb}"
    return f"name:{kind}:{norm(title)}:{year or ''}"


def _plex_label(resolution: object) -> str:
    res = str(resolution or "").lower()
    if res in ("4k", "2160", "uhd"):
        return "In Plex (4K)"
    return "In Plex"


def _begun(start: str | None, now: float) -> bool:
    try:
        return datetime.fromisoformat((start or "").replace("Z", "+00:00")).timestamp() <= now
    except ValueError:
        return False


def _airs(start: str, channel: str, tz: ZoneInfo, *, catchup_until: str | None, now: float) -> str:
    try:
        when = datetime.fromisoformat(start.replace("Z", "+00:00"))
    except ValueError:
        return f"On {channel}"
    local = when.astimezone(tz)
    if catchup_until and when.timestamp() <= now:
        try:
            until = datetime.fromisoformat(catchup_until.replace("Z", "+00:00")).astimezone(tz)
            return f"Catch-up until {until.strftime('%a')}"
        except ValueError:
            return f"Catch-up on {channel}"
    if when.timestamp() <= now:
        return f"On now on {channel}"
    clock = local.strftime("%I%p").lstrip("0").lower()
    return f"Airs {local.strftime('%a')} {clock} on {channel}"


def match(q: str, *names: object) -> int:
    """How well the words fit the best of the names: 4 the whole name, 3 its start, 2 a word's start, 1 inside it."""
    want = norm(q)
    best = 0
    for name in names:
        have = norm(str(name or ""))
        if not want or not have:
            continue
        fit = (4 if have == want else 3 if have.startswith(want) else 2 if f" {want}" in have
               else 1 if want in have else 0)
        best = max(best, fit)
    return best


def fits(q: str, *names: object) -> bool:
    """Whether one of the names has all the words, or starts with nearly the same letters (a small typo). Plex also
    answers for cast and plots: "digger" brought Modern Family and Ultraviolet (Dec 28 2026)."""
    want = norm(q)
    for name in names:
        have = norm(str(name or ""))
        if want and have and (all(word in have for word in want.split())
                              or SequenceMatcher(None, want, have[:len(want) + 1]).ratio() >= 0.75):
            return True
    return False


def _airing(card: _Card) -> bool:
    """Only the guide has it: nothing to play or to ask for."""
    return bool(card.offers) and all(o["source"] == "guide" for o in card.offers)


def _place(card: _Card, q: str) -> tuple[bool, int, int, float]:
    """Sort key: the exact name first, then what the house can play, a title nobody has, and one only the guide has;
    in each the better match first. The page is cut after this order, so titles nobody has must not come before the
    house's own: TMDB's dozen pushed every film of the provider off a grown-up's page (Dec 28 2026)."""
    fit = match(q, *card.names)
    return fit != 4, 2 if _airing(card) else 0 if card.offers else 1, -fit, -card.score


def group_order(q: str, cards: list[_Card]) -> list[str]:
    """The headings this answer uses, in order. Films and shows the house has come before anything on a channel (13
    airings of Seinfeld stood above the show itself, Dec 26 2026); only a channel whose name fits the words better
    than every one of those titles ("espn") goes first."""
    used = {o["group"] for c in cards for o in c.offers if o.get("group")}
    used |= {"request" for c in cards if not c.offers and c.kind != "channel"}
    # The heading with the best name leads, so "digger" shows the film Digger before a Plex episode called that.
    best = {g: max((match(q, *c.names) for c in cards if any(o.get("group") == g for o in c.offers)), default=0)
            for g in LIBRARY}
    order = sorted((g for g in LIBRARY if g in used), key=lambda g: -best[g])
    order += [g for g in GROUPS if g in used and g not in LIBRARY]
    titles = [match(q, *c.names) for c in cards if any(o.get("group") in LIBRARY for o in c.offers)]
    channels = [match(q, *c.names) for c in cards if c.kind == "channel"]
    if channels and max(channels) > max(titles, default=0):
        order.sort(key=lambda g: g != "live")
    return order


class _Card:
    def __init__(self, ident: str, title: str, kind: str, year: int | None):
        self.id = ident
        self.title = title
        self.kind = kind  # movie | show | channel
        self.year = year
        self.poster: str | None = None
        self.summary: str | None = None
        self.tmdb: str | None = None
        self.imdb: str | None = None
        self.tvdb: str | None = None
        self.rating: str | None = None
        self.offers: list[dict[str, Any]] = []
        self.names: set[str] = {norm(title)}
        self.score = 0.0

    def offer(self, source: str, label: str, **extra: Any) -> None:
        for existing in self.offers:
            if existing["source"] == source and existing["label"] == label:
                existing.update({k: v for k, v in extra.items() if v is not None})
                return
        self.offers.append({"source": source, "label": label, **extra})

    def out(self, request: dict[str, Any] | None) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "year": self.year,
            "kind": self.kind,
            "poster_url": self.poster,
            "summary": self.summary,
            "rating": self.rating,
            "ids": {"tmdb": self.tmdb, "imdb": self.imdb, "tvdb": self.tvdb},
            "offers": self.offers,
            "request": request,
        }


def _find(cards: list[_Card], *, tmdb: str | None, imdb: str | None, tvdb: str | None,
          kind: str, title: str, year: int | None) -> _Card | None:
    ident = _identity(kind, tmdb=tmdb, imdb=imdb, tvdb=tvdb, title=title, year=year)
    for card in cards:
        if card.id == ident or (tmdb and card.tmdb == tmdb and card.kind == kind):
            return card
        if imdb and card.imdb == imdb:
            return card
        if tvdb and card.tvdb == tvdb and card.kind == kind:
            return card
        if norm(title) in card.names and (year is None or card.year in (None, year)) and card.kind == kind:
            return card
    return None


def merge(h: "Hub", s: Subject, q: str, *, plex: list[dict[str, Any]], seerr: list[dict[str, Any]],
          iptv: dict[str, Any], waiting: dict[str, str], now: float | None = None) -> dict[str, Any]:
    """Fold the three sources into cards. `waiting` maps `movie:123` to a local request id."""
    now = time.time() if now is None else now
    tz = ZoneInfo(h.config.hub.timezone)
    kids = s.is_child_like
    cards: list[_Card] = []

    def take(kind: str, title: str, year: int | None, **ids: Any) -> _Card:
        card = _find(cards, tmdb=ids.get("tmdb"), imdb=ids.get("imdb"), tvdb=ids.get("tvdb"),
                     kind=kind, title=title, year=year)
        if card is None:
            card = _Card(_identity(kind, tmdb=ids.get("tmdb"), imdb=ids.get("imdb"), tvdb=ids.get("tvdb"),
                                   title=title, year=year), title, kind, year)
            cards.append(card)
        card.names.add(norm(title))
        for key in ("tmdb", "imdb", "tvdb"):
            if ids.get(key) and not getattr(card, key):
                setattr(card, key, str(ids[key]))
        if ids.get("tmdb") and card.id.startswith("name:"):
            card.id = f"tmdb:{kind}:{ids['tmdb']}"
        return card

    def provided(kind: str, row: dict[str, Any]) -> _Card:
        """The card of a provider's film or series, under the name people read: "EN - Digger (2026)" is TMDB's and
        Plex's "Digger" of 2026, not a card of its own."""
        raw = str(row.get("name") or "")
        name, year = tvnames.polish(raw)
        year = _year(row.get("year")) or year
        card = take(kind, name or raw, year)
        card.names.add(norm(raw))
        card.year = card.year or year  # so another year's film of that name gets its own card
        card.score += 2
        card.poster = card.poster or row.get("cover")
        return card

    for row in seerr:
        kind = "movie" if row.get("mediaType") == "movie" else "show"
        title = row.get("title") or row.get("name") or ""
        if not title:
            continue
        card = take(kind, title, _year(row.get("releaseDate") or row.get("firstAirDate")), tmdb=str(row.get("id")))
        card.score += 2
        if row.get("posterPath") and not card.poster:
            from .tvexplore import poster_path
            card.poster = poster_path(h, s, "movie" if kind == "movie" else "tv", row.get("id"), row["posterPath"])
        card.summary = card.summary or row.get("overview")
        _status_from_seerr(card, row.get("mediaInfo") or {})

    for row in sorted(plex, key=lambda r: r.get("kind") == "episode"):  # shows first: an episode joins its show
        if not fits(q, row.get("title"), row.get("show"), row.get("episode_title"), row.get("original_title")):
            continue
        episode = row.get("kind") == "episode"
        kind = "show" if episode or row.get("kind") == "show" else "movie"
        title = row.get("show") or row["title"] if episode else row["title"]
        if episode:  # its year and ids are the episode's: with them "Friends" came twice, once per year (Dec 28 2026)
            card = take(kind, title, None)
        else:
            card = take(kind, title, _year(row.get("year")), tmdb=row.get("tmdb"), imdb=row.get("imdb"),
                        tvdb=row.get("tvdb"))
        card.score += 3
        card.poster = card.poster or row.get("poster_url")
        card.summary = card.summary or row.get("summary")
        card.rating = card.rating or row.get("rating")
        if episode and any(o["source"] == "plex" for o in card.offers):
            continue  # the show itself is there already; its episode must not take the show's place
        # `plex_show_id` opens the show's page; `plex_id` stays what Plex matched (an episode plays on a phone).
        show_id = (row.get("show_id") if episode else row["id"]) if kind == "show" else None
        offer: dict[str, Any] = {"plex_id": str(row["id"]), "group": "plex"}
        if show_id:
            offer["plex_show_id"] = str(show_id)
        if not s.tv:
            offer["play_on_phone"] = True
        offer["play_on_tv"] = True
        label = _plex_label(row.get("resolution"))
        if episode and row.get("subtitle") and not match(q, title):
            label = f"{label}: {row['subtitle']}"  # why a show whose name has none of the words is here
        card.offer("plex", label, **offer)
        card.request_state = "available"  # type: ignore[attr-defined]

    for film in iptv.get("movies") or []:
        card = provided("movie", film)
        if film.get("id"):
            card.offer("iptv", "IPTV VOD", params={"movie_id": film["id"], "title": film.get("name")}, play_on_tv=True,
                       group="movies")

    for show in iptv.get("series") or []:
        card = provided("show", show)
        if show.get("id"):
            card.offer("iptv", "IPTV series", series_id=show["id"], group="shows")

    for programme in iptv.get("programmes") or []:
        title = programme.get("title") or ""
        if not title:
            continue
        card = _find(cards, tmdb=None, imdb=None, tvdb=None, kind="movie", title=title, year=None) \
            or _find(cards, tmdb=None, imdb=None, tvdb=None, kind="show", title=title, year=None)
        channel = programme.get("channel_name") or "TV"
        label = _airs(programme.get("start") or "", channel, tz, catchup_until=programme.get("catchup_until"), now=now)
        params: dict[str, Any] = {"channel_key": programme.get("channel_key"), "title": title}
        if programme.get("catchup"):
            params["kind"] = "catchup"
            params["start"] = programme.get("start")
        if card is None:
            card = take("show", title, None)
            card.score += 1
        card.offer("guide", label, params=params, play_on_tv=bool(params.get("channel_key")),
                   group="live" if _begun(programme.get("start"), now) else "later")

    for channel in iptv.get("channels") or []:
        card = _Card(f"iptv:{channel['key']}", channel.get("name") or "Channel", "channel", None)
        card.poster = channel.get("logo")
        card.score += 2
        card.names.add(norm(channel.get("display_name") or ""))
        card.offer("iptv", f"Live on {channel.get('name')}", params={"channel_key": channel["key"], "title": channel.get("name")},
                   play_on_tv=True, group="live")
        cards.append(card)

    if s.tv:  # a TV can't ask for a title, so one nobody has is nothing to show there
        cards = [card for card in cards if card.offers]
    for card in cards:
        card.request = _request_block(card, s, waiting, kids)  # type: ignore[attr-defined]

    cards.sort(key=lambda c: _place(c, q))
    cards = cards[:MAX_CARDS]
    return {"query": q, "groups": group_order(q, cards),
            "titles": [c.out(c.request) for c in cards]}  # type: ignore[attr-defined]


def _status_from_seerr(card: _Card, info: dict[str, Any]) -> None:
    status = info.get("status")
    if status == 5 or info.get("ratingKey"):
        card.request_state = "available"  # type: ignore[attr-defined]
    elif info.get("downloadStatus"):
        card.request_state = "downloading"  # type: ignore[attr-defined]
    elif status in (2, 3, 4):
        card.request_state = "downloading" if status == 4 else "requested"  # type: ignore[attr-defined]


def _request_block(card: _Card, s: Subject, waiting: dict[str, str], kids: bool) -> dict[str, Any] | None:
    if card.kind == "channel" or not card.tmdb:
        return None
    media_kind = "movie" if card.kind == "movie" else "tv"
    media_id = f"{media_kind}:{card.tmdb}"
    state = getattr(card, "request_state", None)
    if media_id in waiting and state not in ("available", "downloading"):
        state = "waiting"
    can = state not in ("available", "downloading", "requested", "waiting") and _may_ask(s)
    return {
        "media_id": media_id,
        "status": state,
        "can_request": bool(can),
        "ask_parent": bool(can and kids),
        "request_id": waiting.get(media_id),
    }


def _may_ask(s: Subject) -> bool:
    from .policy import ROLE_CAPABILITIES

    caps = set(ROLE_CAPABILITIES.get(s.role, ()))
    for grant in s.grants:
        if "capability" in grant:
            caps.add(grant["capability"])
    for deny in s.denies:
        if "capability" in deny:
            caps.discard(deny["capability"])
    return "media.request" in caps and not s.tv


def _waiting(h: "Hub", s: Subject) -> dict[str, str]:
    rows = h.db.all(
        "SELECT id, payload, status, requester_id FROM requests WHERE kind='media' AND status IN ('waiting','approved','downloading')"
    )
    out = {}
    for row in rows:
        if s.is_child_like and row["requester_id"] != s.person_id:
            continue
        payload = row.get("payload") or {}
        media_id = payload.get("media_id") if isinstance(payload, dict) else None
        if media_id and row["status"] == "waiting":
            out[str(media_id)] = row["id"]
    return out


async def _plex(h: "Hub", s: Subject, q: str) -> list[dict[str, Any]]:
    if not h.plex.enabled:
        return []
    try:
        rows = await h.plex.search_with_ids(q)
    except Exception as exc:  # noqa: BLE001
        log.info("plex search: %s", exc)
        return []
    if s.is_child_like:
        from .kidratings import for_subject

        allowed = for_subject(h, s)
        rows = [row for row in rows if row.get("rating") in allowed]
    return rows


async def _seerr(h: "Hub", s: Subject, q: str) -> list[dict[str, Any]]:
    if not h.jellyseerr.enabled:
        return []
    try:
        rows = await h.jellyseerr.search_raw(q)
    except Exception as exc:  # noqa: BLE001
        log.info("jellyseerr search: %s", exc)
        return []
    rows = rows[:12]
    if not s.is_child_like:
        return rows
    return await _kids_only(h, rows, s)


async def _kids_only(h: "Hub", rows: list[dict[str, Any]], s: Subject | None = None) -> list[dict[str, Any]]:
    from .kidratings import for_subject

    allowed = for_subject(h, s) if s is not None else set(h.config.child_policy.ratings)
    sem = asyncio.Semaphore(4)

    async def one(row: dict[str, Any]) -> dict[str, Any] | None:
        kind = row.get("mediaType")
        if kind not in ("movie", "tv") or row.get("id") is None:
            return None
        async with sem:
            try:
                detail = await h.jellyseerr.details(kind, int(row["id"]))
            except Exception:  # noqa: BLE001
                return None
        rating = h.jellyseerr.content_rating(kind, detail)
        if rating not in allowed:
            return None
        return row

    return [row for row in await asyncio.gather(*(one(r) for r in rows)) if row]


async def search(h: "Hub", s: Subject, q: str) -> dict[str, Any]:
    from . import adultcontent, kidcerts, kidratings

    q = q.strip()
    if len(q) < 2:
        raise TitleError(400, "bad_request", "Type at least two letters")
    if len(q) > 100:
        q = q[:100]
    kids = s.is_child_like or (s.tv and s.role == "child")
    subject = s

    async def iptv() -> dict[str, Any]:
        try:
            await h.tv_catalog.ensure()
        except Exception as exc:  # noqa: BLE001
            log.info("tv catalog: %s", exc)
        # The same rules as the library search: the grown-up section only for words that ask for it, left out before
        # the best 20 are picked, and a child gets what its rating level allows.
        hide = None if kids or adultcontent.asked(q) else h.tv_catalog.categories_matching(adultcontent.category)
        found = h.tv_catalog.search(q, kids_only=kids, skip_categories=hide)
        if kids:
            return kidratings.narrow(found, kidratings.for_subject(h, subject), kidcerts.store(h))
        if hide is None:
            return found
        return {key: [r for r in rows if not adultcontent.row(r)] if isinstance(rows, list) else rows
                for key, rows in found.items()}

    plex, seerr, guide = await asyncio.gather(_plex(h, subject, q), _seerr(h, subject, q), iptv())
    return merge(h, subject, q, plex=plex, seerr=seerr, iptv=guide, waiting=_waiting(h, subject))


async def request_title(h: "Hub", s: Subject, media_id: str, device_id: str | None) -> dict[str, Any]:
    """Send a title into Jellyseerr, or ask a parent when the caller is a child."""
    if s.tv or not s.person_id:
        raise TitleError(403, "forbidden", "Ask from a phone")
    if not _may_ask(s):
        raise TitleError(403, "forbidden", "Not available", ask_parent=s.is_child_like)
    try:
        kind, tmdb_s = media_id.split(":", 1)
        tmdb = int(tmdb_s)
        if kind not in ("movie", "tv"):
            raise ValueError
    except ValueError:
        raise TitleError(400, "bad_request", "media_id looks like movie:603 or tv:1399") from None
    if not h.jellyseerr.enabled:
        raise TitleError(503, "unavailable", "Requests aren't set up on the hub")
    try:
        detail = await h.jellyseerr.details(kind, tmdb, fresh=True)
    except Exception as exc:  # noqa: BLE001
        raise TitleError(503, "unavailable", "Couldn't look up that title") from exc
    rating = h.jellyseerr.content_rating(kind, detail)
    if s.is_child_like and rating not in _child_allowed(h, s):
        raise TitleError(403, "forbidden", "That one needs a grown-up", ask_parent=True)
    name = detail.get("title") or detail.get("name") or "A title"
    poster = f"https://image.tmdb.org/t/p/w342{detail['posterPath']}" if detail.get("posterPath") else None
    from .db import new_id

    if s.is_child_like:
        rid = new_id("req")
        h.db.insert("requests", {
            "id": rid, "created_at": time.time(), "kind": "media", "requester_id": s.person_id,
            "title": name, "payload": {"media_id": media_id}, "poster_url": poster, "status": "waiting",
        })
        h.db.log("request.create", "ok", person_id=s.person_id, device_id=device_id, target=rid,
                 params={"kind": "media", "title": name, "via": "titles"})
        who = (h.db.person(s.person_id) or {}).get("name") or "Someone"
        await h.notify.send(
            roles=("admin", "adult"), level="decision", cat="requests", title=f"{who} asked for {name}",
            body=None, actions=[{"id": "approve", "title": "Approve"}, {"id": "deny", "title": "Not now", "destructive": True}],
            ref=f"thomascreek://requests/{rid}", group_key=f"request:{rid}", push_category="REQUEST",
        )
        return {"status": "waiting", "request_id": rid, "media_id": media_id, "title": name, "ask_parent": True}

    if not h.actions.is_live("media.approve"):
        raise TitleError(503, "dry_run", "Requests are switched off while the hub is in test mode")
    try:
        res = await h.jellyseerr.submit(kind, tmdb, None)
    except Exception as exc:  # noqa: BLE001
        raise TitleError(502, "failed", "Jellyseerr didn't take that request") from exc
    ext = str((res or {}).get("id") or "")
    h.db.insert("requests", {
        "id": new_id("req"), "created_at": time.time(), "kind": "media", "requester_id": s.person_id,
        "title": name, "payload": {"media_id": media_id}, "poster_url": poster, "status": "approved",
        "decided_by": s.person_id, "decided_at": time.time(), "external_id": ext or None,
    })
    h.db.log("media.request", "ok", person_id=s.person_id, device_id=device_id, target=media_id,
             params={"title": name, "via": "titles"})
    return {"status": "requested", "request_id": ext or None, "media_id": media_id, "title": name, "ask_parent": False}


def _child_allowed(h: "Hub", s: Subject) -> set[str]:
    from .kidratings import for_subject

    return for_subject(h, s)
