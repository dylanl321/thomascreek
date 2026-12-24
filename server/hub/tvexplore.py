"""A Netflix-style shelf of titles this house can actually play or ask for.

The feed is built ahead of time and served from that copy. A request never
walks the channel lineup. With no TMDB key, the shelf is just the library.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

from . import adultcontent
from .db import new_id

log = logging.getLogger("hub.explore")

KV = "tv.explore"
TMDB = "https://api.themoviedb.org/3"
REFRESH_S = 6 * 3600
ROW_LIMIT = 12
_WORD = re.compile(r"[^a-z0-9]+")
_YEAR = re.compile(r"(?:19|20)\d{2}")
_SKIP = frozenset({"the", "a", "an"})
_BADGES = ("New", "Popular", "Top 10", "Requested")
_REASONS = {
    "new": "New release",
    "popular": "Popular this week",
    "acclaimed": "Acclaimed",
    "library": "In your library",
    "rewatch": "Made for shuffling",
}
_ROW_TITLES = {"top10": "Top 10 today", "new": "New releases", "popular": "Popular", "acclaimed": "Must watch",
               "library": "Recently added", "rewatch": "Shuffle a favorite"}
_ROW_LIMITS = {"rewatch": 30}
TOP10_MIN = 3


class ExploreError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


async def refresh(h: Any) -> None:
    """Rebuild both feeds. A TMDB miss keeps the previous copy."""
    secret = h.config.artwork.tmdb_key_secret
    key = h.vault.get(secret) if h.vault.has(secret) else None
    await remember_plex(h)
    await remember_plex_index(h)
    try:
        from .rewatch import refresh_titles
        await refresh_titles(h)
    except Exception as exc:  # noqa: BLE001
        log.info("rewatch: %s", type(exc).__name__)
    if not key:
        await _publish_off_loop(h, None)
        return
    try:
        lists = await _tmdb(str(key))
    except Exception as exc:  # noqa: BLE001
        log.info("tmdb: %s", _safe(exc))
        if not isinstance(_cache(h).get("adult"), dict):
            await _publish_off_loop(h, None)
        return
    await _publish_off_loop(h, lists)


async def _tmdb(key: str) -> dict[str, list[dict[str, Any]]]:
    async with httpx.AsyncClient(timeout=20) as client:
        week, today, playing, acclaimed = await _gather(_get(client, key, "/trending/all/week"),
                                                        _get(client, key, "/trending/all/day"),
                                                        _get(client, key, "/movie/now_playing"),
                                                        _get(client, key, "/movie/top_rated"))
    return tmdb_lists(week, today, playing, acclaimed, today=time.strftime("%Y-%m-%d", time.gmtime()))


NEW_RELEASE_DAYS = 120


def tmdb_lists(week: list[dict[str, Any]], today_rows: list[dict[str, Any]], playing: list[dict[str, Any]],
               acclaimed: list[dict[str, Any]], *, today: str) -> dict[str, list[dict[str, Any]]]:
    """TMDB's answers as the feed's lists, each meaning what its row says (Dec 22 2026, "we need to not lie"):

    - new: released in the last NEW_RELEASE_DAYS days (now in theaters, or trending and recent), by TMDB's date.
    - popular: TMDB's trending this week, in its order; each keeps its place (`trend_rank`).
    - today: TMDB's trending today, for Top 10 today.
    - acclaimed: TMDB's top rated films.
    A trending title from years ago is popular, never new."""
    week_cards = _ranked([_tmdb_card(row) for row in week if _is_title(row)])
    playing_cards = [_tmdb_card(row) for row in playing if _is_title(row)]
    seen: set[tuple[str, Any]] = set()
    new = []
    for card in playing_cards + week_cards:
        if (card["kind"], card["tmdb_id"]) in seen or not _recent_release(card.get("released"), today):
            continue
        seen.add((card["kind"], card["tmdb_id"]))
        new.append(card)
    return {
        "new": new[:20],
        "popular": week_cards[:20],
        "today": _ranked([_tmdb_card(row) for row in today_rows if _is_title(row)])[:20],
        "acclaimed": [_tmdb_card(row) for row in acclaimed if _is_title(row)][:20],
    }


def _is_title(row: dict[str, Any]) -> bool:
    """A film or a show; trending lists also carry people."""
    return row.get("media_type") in (None, "movie", "tv") and bool(row.get("title") or row.get("name"))


def _ranked(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for place, card in enumerate(cards, start=1):
        card["trend_rank"] = place
    return cards


def _recent_release(released: object, today: str) -> bool:
    from datetime import date

    try:
        when, now = date.fromisoformat(str(released)), date.fromisoformat(today)
    except ValueError:
        return False
    return 0 <= (now - when).days <= NEW_RELEASE_DAYS


def _safe(exc: Exception) -> str:
    """An error for the log without its address: an httpx status error names the URL, and TMDB's carries the key."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    text = str(exc)
    return type(exc).__name__ if "api_key=" in text else text


async def _gather(*calls: Any) -> list[list[dict[str, Any]]]:
    return list(await asyncio.gather(*calls))


async def _get(client: httpx.AsyncClient, key: str, path: str) -> list[dict[str, Any]]:
    response = await client.get(TMDB + path, params={"api_key": key})
    response.raise_for_status()
    return [row for row in response.json().get("results") or [] if isinstance(row, dict)]


def _tmdb_card(row: dict[str, Any]) -> dict[str, Any]:
    kind = "series" if row.get("media_type") == "tv" or row.get("name") else "movie"
    if row.get("title") and not row.get("name"):
        kind = "movie"
    title = row.get("title") or row.get("name")
    return {
        "tmdb_id": row.get("id"), "kind": kind, "title": title,
        "year": (row.get("release_date") or row.get("first_air_date") or "")[:4],
        "released": _date(row.get("release_date") or row.get("first_air_date")),
        "overview": row.get("overview"), "rating": None,
        "genres": _tmdb_genres(row.get("genre_ids")), "poster_path": row.get("poster_path"), "backdrop_path": row.get("backdrop_path"),
    }


def _date(value: object) -> str | None:
    """TMDB's YYYY-MM-DD, or nothing."""
    text = str(value or "")
    return text if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) else None


def _tmdb_genres(ids: object) -> list[str]:
    from .tvpicks import TMDB_GENRES
    names = [TMDB_GENRES[i] for i in ids if isinstance(i, int) and i in TMDB_GENRES] if isinstance(ids, list) else []
    return list(dict.fromkeys(names))


def poster_path(h: Any, subject: Any, media: str, tmdb_id: object, tmdb_path: object) -> str | None:
    """A TMDB poster as the hub's cached copy (/v1/tv/explore/art), so every phone and TV gets it from the hub and
    the hub fetches it once. Falls back to TMDB's own address when the hub has no TMDB key or the caller may not use
    the TV art route."""
    direct = f"https://image.tmdb.org/t/p/w342{tmdb_path}" if isinstance(tmdb_path, str) and tmdb_path.startswith("/") else None
    tid = str(tmdb_id or "")
    if media not in ("movie", "tv") or not tid.isdigit():
        return direct
    allowed = h.policy.has(subject, "media.all") or h.policy.has(subject, "media.own_tv")
    secret = h.config.artwork.tmdb_key_secret
    if not allowed or not h.vault.has(secret):
        return direct
    return f"/v1/tv/explore/art/poster/{media}/{tid}"


async def cached_art(h: Any, kind: str, media: str, tmdb_id: str) -> tuple[bytes, str] | None:
    """A poster, backdrop or logo kept on the hub. The first ask downloads it."""
    if kind not in ("poster", "backdrop", "logo", "title") or media not in ("movie", "tv") or not tmdb_id.isdigit():
        return None
    folder = h.tv_app.dir / "explore-art"
    folder.mkdir(parents=True, exist_ok=True)
    types = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}
    for ext, mime in types.items():
        path = folder / f"{kind}-{media}-{tmdb_id}.{ext}"
        if path.is_file():
            return path.read_bytes(), mime
    secret = h.config.artwork.tmdb_key_secret
    key = h.vault.get(secret) if h.vault.has(secret) else None
    if not key:
        return None
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            if kind in ("logo", "title"):
                info = await client.get(f"{TMDB}/{media}/{tmdb_id}/images", params={"api_key": key})
                info.raise_for_status()
                body = info.json()
                file_path = english_logo(body.get("logos") or []) if kind == "logo" else english_title_card(body.get("backdrops") or [])
                size = "w500" if kind == "logo" else "w1280"
            else:
                info = await client.get(f"{TMDB}/{media}/{tmdb_id}", params={"api_key": key})
                info.raise_for_status()
                file_path = info.json().get("poster_path" if kind == "poster" else "backdrop_path")
                size = "w780" if kind == "poster" else "w1280"
            if not isinstance(file_path, str) or not file_path.startswith("/"):
                return None
            image = await client.get(f"https://image.tmdb.org/t/p/{size}{file_path}")
            image.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        log.info("explore art: %s", _safe(exc))
        return None
    ext = "png" if "png" in image.headers.get("content-type", "") else "webp" if "webp" in image.headers.get("content-type", "") else "jpg"
    (folder / f"{kind}-{media}-{tmdb_id}.{ext}").write_bytes(image.content)
    return image.content, types[ext]


def feed(h: Any, profile: str) -> dict[str, Any]:
    """The last built feed. A missing copy is the library, with no network call."""
    cached = _cache(h).get(profile)
    if isinstance(cached, dict) and "rows" in cached:
        rows = cached.get("rows") or []
        if profile == "kids":
            rows = _kids_rewatch(rows)
        out = {"hero": cached.get("hero"), "rows": rows}
        if isinstance(cached.get("heroes"), list):
            out["heroes"] = cached["heroes"]
        return out
    built = library_feed(h, profile)
    _store_profile(h, profile, built)
    return built


def _kids_rewatch(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A kids' feed saved before the kids-only Shuffle list (Nov 19 2026) kept grown-up sitcoms in that row until
    the next build; serving it checks the row against `rewatch.KIDS_CLASSICS` every time."""
    from .rewatch import KIDS_CLASSICS, norm

    allowed = {norm(name) for name in KIDS_CLASSICS}
    out = []
    for row in rows:
        if isinstance(row, dict) and row.get("id") == "rewatch":
            items = [card for card in row.get("items") or [] if norm(str(card.get("title") or "")) in allowed]
            if not items:
                continue
            row = {**row, "items": items}
        out.append(row)
    return out


def pool(h: Any, profile: str) -> list[dict[str, Any]]:
    """The titles personal rows draw from (tvpicks), kept with the feed. Built from the library once if missing."""
    raw = _cache(h)
    pools = raw.get("pool") if isinstance(raw.get("pool"), dict) else {}
    cached = pools.get(profile)
    if isinstance(cached, list):
        return cached
    built = _build_pool(h, _library(h, profile == "kids"))
    raw = _cache(h)
    raw["pool"] = {**(raw.get("pool") if isinstance(raw.get("pool"), dict) else {}), profile: built}
    h.db.kv_set(KV, raw)
    return built


def _build_pool(h: Any, library: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from .tvpicks import build_pool
    try:
        return build_pool(library, today=h.policy.now().date())
    except Exception as exc:  # noqa: BLE001 - personal rows are extra; the feed must still publish
        log.warning("explore pool: %s", type(exc).__name__)
        return []


def shelves(h: Any, profile: str) -> list[dict[str, Any]]:
    """The library rows of a TV's Home (tvhome), kept with the feed. Built from the library once if missing."""
    raw = _cache(h)
    found = raw.get("shelves")
    kept: dict[str, Any] = found if isinstance(found, dict) else {}
    cached = kept.get(profile)
    if isinstance(cached, list):
        return cached
    built = _build_shelves(_library(h, profile == "kids"))
    raw = _cache(h)
    found = raw.get("shelves")
    raw["shelves"] = {**(found if isinstance(found, dict) else {}), profile: built}
    h.db.kv_set(KV, raw)
    return built


def _build_shelves(library: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from .tvhome import build_shelves
    try:
        return build_shelves(library)
    except Exception as exc:  # noqa: BLE001 - extra rows; the feed must still publish
        log.warning("home shelves: %s", type(exc).__name__)
        return []


def _rewatch_names(h: Any) -> list[str]:
    from .rewatch import titles
    return titles(h.db)


def library_feed(h: Any, profile: str) -> dict[str, Any]:
    built, _links = build_feed(_library(h, profile == "kids"), None, can_request=False, kids=profile == "kids",
                               allowed=_allowed(h), rewatch=_rewatch_names(h), now=_house_now(h))
    return built


def build_feed(library: list[dict[str, Any]], lists: dict[str, list[dict[str, Any]]] | None, *,
               can_request: bool, kids: bool, allowed: set[str],
               rewatch: list[str] | None = None, now: datetime | None = None) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Turn a library and optional TMDB lists into the public feed. Nothing here touches the network."""
    from . import tvhero
    from .tvpicks import key_of

    now = now or datetime.now().astimezone()
    shuffle_row = _rewatch_cards(library, rewatch, kids=kids)
    if not lists:
        items = [_library_card(row, now) for row in _recent(library)]
        packed = _pack("library", items)
        if shuffle_row:
            packed["rows"].append({"id": "rewatch", "title": _ROW_TITLES["rewatch"], "items": shuffle_row})
            packed["hero"] = packed["hero"] or _hero(shuffle_row)
        _lead_with(packed, tvhero.build({}, {}, library, now=now))
        return packed, {}
    index = _index(library)
    rows = []
    links: dict[str, dict[str, Any]] = {}
    facts: dict[str, dict[str, Any]] = {}
    resolved: dict[str, list[dict[str, Any]]] = {}
    for row_id in ("new", "popular", "acclaimed", "today"):
        cards = []
        for place, raw in enumerate(lists.get(row_id) or []):
            card, link = _resolve(raw, index, can_request=can_request, kids=kids, allowed=allowed,
                                  row_id="popular" if row_id == "today" else row_id, place=place)
            if card is None:
                continue
            cards.append(card)
            if row_id != "today":
                fact = facts.setdefault(key_of(card), {})
                for name in ("released", "trend_rank"):
                    if raw.get(name) is not None:
                        fact.setdefault(name, raw[name])
            if link:
                links[link[0]] = link[1]
        resolved[row_id] = cards
        if row_id != "today":
            rows.append((row_id, cards))
    # Top 10 today: TMDB's trending today; a list kept from before Dec 22 2026 has none, so its popular row.
    top = _top10({"popular": resolved.get("today") or resolved.get("popular") or [],
                  "acclaimed": resolved.get("acclaimed") or []})
    if top:
        rows.insert(0, ("top10", top))
    if shuffle_row:
        rows.append(("rewatch", shuffle_row))
    packed = _dedupe(rows)
    _lead_with(packed, tvhero.build(resolved, facts, library, now=now))
    return packed, links


def _lead_with(packed: dict[str, Any], heroes: list[dict[str, Any]]) -> None:
    """The hero list (hub/tvhero.py) on the feed; its first title is the hero."""
    if heroes:
        packed["heroes"] = heroes
        packed["hero"] = heroes[0]


def _rewatch_cards(library: list[dict[str, Any]], names: list[str] | None, *,
                   kids: bool = False, limit: int | None = None) -> list[dict[str, Any]]:
    """Comfort shows the house can play, as cards whose press starts a shuffle of the whole show.

    A child's row takes only the kids' list (`rewatch.KIDS_CLASSICS`). `limit` is the row's 30 unless "Show all"
    (rowmore) asks for the whole list, in the same daily order."""
    from .rewatch import CLASSICS, ROW_LIMIT, row
    cards = []
    for item in row(library, list(names) if names else list(CLASSICS), kids=kids, limit=limit or ROW_LIMIT):
        card = _view(item, reason="rewatch", badges=[])
        card["play"] = "shuffle"
        cards.append(card)
    return cards


def _top10(rows: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """The ten most popular titles the house can play now, in TMDB order; acclaimed ones fill a short list.

    It leads the feed, so the rows after it skip these titles. Fewer than three is no row."""
    seen: set[str] = set()
    out = []
    for card in (rows.get("popular") or []) + (rows.get("acclaimed") or []):
        if card.get("availability") != "play":
            continue
        key = str(card.get("tmdb_id") or card.get("movie_id") or card.get("series_id") or card.get("title"))
        if key in seen:
            continue
        seen.add(key)
        out.append(card)
        if len(out) == 10:
            break
    return out if len(out) >= TOP10_MIN else []


async def _publish_off_loop(h: Any, lists: dict[str, list[dict[str, Any]]] | None) -> None:
    """Build the feeds in a worker thread (seconds of pure Python over the whole library), then keep them on the
    loop, so TVs and phones are answered while it builds (hub rebuild, Nov 19 2026: it stalled every route)."""
    built = await asyncio.to_thread(_build, h, lists, bool(h.jellyseerr.enabled))
    _keep(h, built)


def publish(h: Any, lists: dict[str, list[dict[str, Any]]] | None, *, can_request: bool) -> dict[str, dict[str, Any]]:
    """Build both profiles and keep them. `lists` is None when there is no TMDB key."""
    built = _build(h, lists, can_request)
    _keep(h, built)
    return {"adult": built["adult"], "kids": built["kids"]}


def _house_now(h: Any) -> datetime:
    policy = getattr(h, "policy", None)
    return policy.now() if policy is not None else datetime.now().astimezone()


def _keep(h: Any, built: dict[str, Any]) -> None:
    raw = _cache(h)
    raw.update(built)
    h.db.kv_set(KV, raw)


def _build(h: Any, lists: dict[str, list[dict[str, Any]]] | None, can_request: bool) -> dict[str, Any]:
    allowed = _allowed(h)
    names = _rewatch_names(h)
    adult_library, kids_library = _library(h, False), _library(h, True)
    now = _house_now(h)
    adult, links_a = build_feed(adult_library, lists, can_request=can_request, kids=False, allowed=allowed,
                                rewatch=names, now=now)
    kids, links_k = build_feed(kids_library, lists, can_request=can_request, kids=True, allowed=allowed,
                               rewatch=names, now=now)
    return {"adult": adult, "kids": kids, "links": {**links_k, **links_a},
            "pool": {"adult": _build_pool(h, adult_library), "kids": _build_pool(h, kids_library)},
            "shelves": {"adult": _build_shelves(adult_library), "kids": _build_shelves(kids_library)}}


def ask(h: Any, subject: Any, body: dict[str, Any]) -> dict[str, Any]:
    """One tap. The answer is a sentence the TV can show."""
    kind, tmdb = _asked(body)
    profile = _profile(h, subject)
    card = _card(h, profile, kind, tmdb)
    if card is None:
        other = _card(h, "adult" if profile == "kids" else "kids", kind, tmdb)
        if profile == "kids" and other is not None and other.get("rating") not in _allowed(h):
            return {"ok": False, "status": "unavailable", "message": "That one needs a grown-up."}
        return {"ok": False, "status": "unavailable", "message": "That isn't something we can ask for yet."}
    if card.get("availability") == "play":
        out = {"ok": True, "status": "play", "message": "It's already in the library."}
        for key in ("movie_id", "series_id", "plex_id", "recording_id"):
            if card.get(key):
                out[key] = card[key]
        return out
    if not h.jellyseerr.enabled:
        return {"ok": False, "status": "unavailable", "message": "That isn't something we can ask for yet."}
    media_id = card.get("media_id") or f"{'tv' if kind == 'series' else 'movie'}:{tmdb}"
    if getattr(subject, "is_child_like", False):
        rid = new_id("req")
        h.db.insert("requests", {
            "id": rid, "created_at": _now(), "kind": "media", "requester_id": subject.person_id,
            "title": card.get("title"), "payload": {"media_id": media_id}, "status": "waiting",
        })
        _track(h, card, "waiting", rid, profile)
        return {"ok": True, "status": "waiting", "request_id": rid, "tmdb_id": tmdb, "kind": kind,
                "media_id": media_id, "message": "Asked a parent."}
    if not h.actions.is_live("media.approve"):
        return {"ok": False, "status": "unavailable", "message": "Requests are paused right now."}
    return {"ok": True, "pending_submit": True, "tmdb_id": tmdb, "kind": kind, "media_id": media_id,
            "title": card.get("title"), "profile": profile, "card": card}


async def submit(h: Any, prepared: dict[str, Any]) -> dict[str, Any]:
    """The network half of an adult request. Kept separate so the decision stays easy to test."""
    kind = "tv" if prepared["kind"] == "series" else "movie"
    try:
        res = await h.jellyseerr.submit(kind, int(prepared["tmdb_id"]), None)
    except Exception:  # noqa: BLE001
        return {"ok": False, "status": "unavailable", "message": "That isn't something we can ask for yet."}
    rid = str((res or {}).get("id") or "")
    _track(h, prepared["card"], "requested", rid or None, prepared["profile"])
    _tell(h, prepared["card"], "requested", prepared["profile"], request_id=rid or None)
    out = {"ok": True, "status": "requested", "tmdb_id": prepared["tmdb_id"], "kind": prepared["kind"],
           "media_id": prepared["media_id"], "message": f"Asked for {prepared['title']}."}
    if rid:
        out["request_id"] = rid
    return out


def advance(h: Any, tmdb_id: int, kind: str, status: str, *, movie_id: str | None = None,
            series_id: str | None = None) -> None:
    """Record request progress and tell the open apps. The same status twice does not tell them again."""
    if status not in ("requested", "downloading", "ready", "waiting"):
        return
    raw = _cache(h)
    rows = list(raw.get("requests") or [])
    changed = False
    for found in rows:
        if found.get("tmdb_id") != tmdb_id or found.get("kind") != kind:
            continue
        if found.get("status") == status and found.get("movie_id") == movie_id and found.get("series_id") == series_id:
            continue
        found["status"] = status
        if movie_id:
            found["movie_id"] = movie_id
        if series_id:
            found["series_id"] = series_id
        changed = True
        if status in ("requested", "downloading", "ready"):
            _tell(h, found, status, found.get("profile") or "adult", movie_id=movie_id, series_id=series_id)
    if not changed:
        return
    raw["requests"] = rows
    h.db.kv_set(KV, raw)


def ready_items(h: Any, profile: str) -> list[dict[str, Any]]:
    """Titles that were asked for and can now be played. Up Next adds them to Ready to watch."""
    items = []
    for row in _cache(h).get("requests") or []:
        if row.get("status") != "ready" or row.get("profile") not in (None, profile):
            continue
        if not row.get("movie_id") and not row.get("series_id"):
            continue
        item: dict[str, Any] = {
            "kind": "movie" if row.get("movie_id") else "series",
            "title": row.get("title") or "Ready",
            "reason": "ready to watch",
        }
        if row.get("movie_id"):
            item["movie_id"] = row["movie_id"]
        if row.get("series_id"):
            item["series_id"] = row["series_id"]
        if row.get("poster_url"):
            item["poster_url"] = row["poster_url"]
        items.append(item)
    return items


def _library(h: Any, kids: bool, *, doc: dict[str, Any] | None = None, canonical: bool = True) -> list[dict[str, Any]]:
    """`doc` stands in for the parsed snapshot (Ask reads catalog.db's rows before the first parse after a start);
    `canonical` off leaves out the folded catalog's clean names, which wait for its first index after a start."""
    allowed = _allowed(h)
    items = []
    catalog = getattr(h, "tv_catalog", None)
    if doc is None:
        doc = catalog.load() if catalog is not None else {}
    for kind, bucket in (("movie", "movies"), ("series", "series")):
        for row in doc.get(bucket) or []:
            if not isinstance(row, dict) or not row.get("id") or not row.get("name"):
                continue
            if adultcontent.row(row):
                continue  # porn never fills a row, for anyone (Dec 6 2026)
            kid = bool(catalog._is_kids(row.get("category"))) if catalog is not None else False
            rating = _text(row.get("rating"))
            if kids and not kid and rating not in allowed:
                continue
            items.append(_from_library(h, row, kind, kid))
    for row in _recordings(h):
        if kids and row.get("rating") not in allowed and not row.get("kids"):
            continue
        items.append(row)
    for row in _plex_shelf(h):
        if adultcontent.row(row):
            continue
        if kids and row.get("rating") not in allowed and not row.get("kids"):
            continue
        items.append(row)
    if not kids and canonical:
        seen = {item.get("movie_id") or item.get("series_id") for item in items}
        for row in _canonical_rows(h):
            if (row.get("movie_id") or row.get("series_id")) in seen:
                row["match_only"] = True  # the clean name of a provider title already listed
            items.append(row)
    for row in _plex_index(h):
        if adultcontent.row(row):
            continue
        if kids and row.get("rating") not in allowed:
            continue
        items.append(row)
    return items


def _from_library(h: Any, row: dict[str, Any], kind: str, kids: bool) -> dict[str, Any]:
    title = str(row.get("name"))
    ident = str(row["id"])
    art = getattr(h, "artwork", None)
    poster = art.public_url("poster", ident) if art is not None else None
    backdrop = art.public_url("backdrop", ident) if art is not None else None
    genre = _text(row.get("genre"))
    item = {
        "kind": kind, "title": title, "year": _year(row.get("year")), "overview": _text(row.get("plot")),
        "tagline": None, "poster_url": poster, "backdrop_url": backdrop, "logo_url": None,
        "rating": _text(row.get("rating")), "genres": [genre] if genre else [], "availability": "play",
        "kids": kids, "tmdb_id": row.get("tmdb_id") if isinstance(row.get("tmdb_id"), int) else None,
        # Not sent: whether a picture is known for this title, and the provider's category (for the language).
        "art_known": bool(row.get("cover") or row.get("backdrop") or row.get("tmdb") or row.get("tmdb_id")),
        "category": row.get("category"),
        # Not sent either: when the provider added it, for the "New movies" and "New series" rows (tvhome).
        "added": row.get("added") if isinstance(row.get("added"), (int, float)) else None,
    }
    if kind == "movie":
        item["movie_id"] = ident
    else:
        item["series_id"] = ident
    return item


PLEX_RECENT = "tv.plex.recent"
PLEX_RECENT_LIMIT = 40


async def remember_plex(h: Any) -> None:
    """Keep a small Plex shelf so Explore can show its pictures without calling Plex on every open.

    Each title keeps when Plex added it. Episodes and seasons count for their show, once, at its newest episode, so
    the hero can say "New episode on Plex" and open the show (hub/tvhero.py)."""
    plex = getattr(h, "plex", None)
    if plex is None or not getattr(plex, "enabled", False):
        return
    try:
        rows = await plex.recently_added(PLEX_RECENT_LIMIT)
    except Exception as exc:  # noqa: BLE001
        log.info("plex shelf: %s", exc)
        return
    art = getattr(h, "artwork", None)
    allowed = _allowed(h)
    stored = []
    shows: set[str] = set()
    for row in rows or []:
        if not isinstance(row, dict) or not row.get("id") or not row.get("title"):
            continue
        episode = row.get("kind") in ("episode", "season")
        ident = str(row.get("show_id") if episode else row["id"])
        title = str(row.get("show") if episode else row["title"] or "").strip()
        if not title or not ident.isalnum() or len(ident) > 80 or (episode and ident in shows):
            continue
        if episode:
            shows.add(ident)
        kind = "series" if episode or row.get("kind") in ("show", "series") else "movie"
        key = f"{'series' if kind == 'series' else 'vod'}:plex:{ident}"
        thumb = _plex_library_path(row.get("thumb_path")) or _plex_query_path(row.get("poster_url"))
        scene = _plex_library_path(row.get("art_path")) or thumb
        if art is not None and (thumb or scene):
            art.remember(key, title=title, year=None if episode else row.get("year"),
                         kind="tv" if kind == "series" else "movie", plex_thumb=thumb, plex_art=scene)
        item = {
            "kind": kind, "title": title, "year": None if episode else _year(row.get("year")),
            "overview": None if episode else _text(row.get("summary")), "rating": _text(row.get("rating")),
            "poster_url": art.public_url("poster", key) if art is not None else None,
            "backdrop_url": art.public_url("backdrop", key) if art is not None else None,
            "kids": str(row.get("rating") or "") in allowed,
            "added": row.get("added_at") if isinstance(row.get("added_at"), int) else None,
        }
        if episode:
            item["new_episode"] = True
            if row.get("kind") == "episode" and row.get("subtitle"):
                item["episode_line"] = str(row["subtitle"])[:80]
        if kind == "movie":
            item["movie_id"] = key
        else:
            item["series_id"] = key
        item["plex_id"] = ident
        stored.append(item)
    h.db.kv_set(PLEX_RECENT, stored)


def _plex_shelf(h: Any) -> list[dict[str, Any]]:
    raw = h.db.kv_get(PLEX_RECENT) or []
    if not isinstance(raw, list):
        return []
    out = []
    for row in raw:
        if not isinstance(row, dict) or not row.get("title"):
            continue
        out.append({
            "kind": "series" if row.get("kind") == "series" else "movie",
            "title": str(row["title"]), "year": _year(row.get("year")), "overview": _text(row.get("overview")),
            "tagline": None, "poster_url": row.get("poster_url") if _hub_path(row.get("poster_url")) else None,
            "backdrop_url": row.get("backdrop_url") if _hub_path(row.get("backdrop_url")) else None,
            "logo_url": None, "rating": _text(row.get("rating")), "genres": [], "availability": "play",
            "kids": bool(row.get("kids")), "tmdb_id": None,
            # Not sent: when Plex added it and whether that was a new episode (hub/tvhero.py says so in words).
            "added": row.get("added") if isinstance(row.get("added"), (int, float)) else None,
            "plex_added": True,
            **({"new_episode": True} if row.get("new_episode") else {}),
            **({"episode_line": str(row["episode_line"])} if row.get("episode_line") else {}),
            **({"movie_id": row["movie_id"]} if row.get("movie_id") else {}),
            **({"series_id": row["series_id"]} if row.get("series_id") else {}),
            **({"plex_id": row["plex_id"]} if row.get("plex_id") else {}),
        })
    return out


def _recording_art(h: Any, row: dict[str, Any]) -> tuple[str | None, str | None]:
    poster = row.get("poster_url") if _hub_path(row.get("poster_url")) else None
    backdrop = row.get("backdrop_url") if _hub_path(row.get("backdrop_url")) else None
    thumb = row.get("thumb") or row.get("thumbnail")
    if poster and backdrop:
        return poster, backdrop
    key = _rec_key(str(row.get("id") or ""))
    art = getattr(h, "artwork", None)
    if art is None or key is None:
        return poster, backdrop
    http_thumb = thumb if isinstance(thumb, str) and thumb.startswith(("http://", "https://")) else None
    plex_thumb = thumb if isinstance(thumb, str) and thumb.startswith("/library/") else None
    if http_thumb or plex_thumb:
        art.remember(key, title=row.get("title"), kind="movie", poster=http_thumb, plex_thumb=plex_thumb, plex_art=plex_thumb)
        poster = poster or art.public_url("poster", key)
        backdrop = backdrop or art.public_url("backdrop", key)
    return poster, backdrop


def _rec_key(ident: str) -> str | None:
    part = "".join(ch for ch in ident if ch.isalnum() or ch in "._+-")[:80]
    if not part or not part[0].isalnum():
        return None
    return f"vod:rec:{part}"


def _hub_path(value: object) -> bool:
    return isinstance(value, str) and value.startswith("/v1/")


def _plex_library_path(value: object) -> str | None:
    return value if isinstance(value, str) and value.startswith("/library/") else None


def _plex_query_path(value: object) -> str | None:
    if not isinstance(value, str) or "path=" not in value:
        return None
    raw = parse_qs(urlsplit(value).query).get("path", [None])[0]
    text = unquote(raw) if isinstance(raw, str) else ""
    return text if text.startswith("/library/") else None


PLEX_INDEX = "tv.plex.index"
PLEX_INDEX_LIMIT = 20000


async def remember_plex_index(h: Any) -> None:
    """Every Plex movie and show by name and TMDB id, so Explore can tell what the house already has."""
    plex = getattr(h, "plex", None)
    library = getattr(h, "plex_library", None)
    if plex is None or library is None or not getattr(plex, "enabled", False):
        return
    try:
        doc = await library.load()
    except Exception as exc:  # noqa: BLE001
        log.info("plex index: %s", exc)
        return
    rows = []
    for bucket, kind in (("movies", "movie"), ("shows", "series")):
        for row in doc.get(bucket) or []:
            if not isinstance(row, dict) or not row.get("id") or not row.get("title"):
                continue
            tmdb = str(row.get("tmdb") or "")
            rows.append({"kind": kind, "id": str(row["id"]), "title": str(row["title"]), "year": _year(row.get("year")),
                         "tmdb": int(tmdb) if tmdb.isdigit() else None, "rating": _text(row.get("rating"))})
    h.db.kv_set(PLEX_INDEX, rows[:PLEX_INDEX_LIMIT])


def _plex_index(h: Any) -> list[dict[str, Any]]:
    raw = h.db.kv_get(PLEX_INDEX) or []
    if not isinstance(raw, list):
        return []
    out = []
    for row in raw:
        if not isinstance(row, dict) or not row.get("id") or not row.get("title"):
            continue
        kind = "series" if row.get("kind") == "series" else "movie"
        ident = str(row["id"])
        key = f"{'series' if kind == 'series' else 'vod'}:plex:{ident}"
        out.append({
            "kind": kind, "title": str(row["title"]), "year": _year(row.get("year")), "overview": None,
            "tagline": None, "poster_url": None, "backdrop_url": None, "logo_url": None,
            "rating": _text(row.get("rating")), "genres": [], "availability": "play", "kids": False,
            "tmdb_id": row.get("tmdb") if isinstance(row.get("tmdb"), int) else None,
            ("movie_id" if kind == "movie" else "series_id"): key, "plex_id": ident, "match_only": True,
        })
    return out


_CANON_ROWS: dict[int, tuple[Any, list[dict[str, Any]]]] = {}
_CANON_LOCK = threading.Lock()  # one build: after a start Explore and the Ask cards each made their own (Dec 24 2026)


def _canonical_rows(h: Any) -> list[dict[str, Any]]:
    """Cleaned titles from the folded catalog, so Explore can see past a messy provider name. Built once per index
    (Nov 19 2026: building them on every Explore build, from a fresh index after each write of the folded state,
    starved the hub's loop for 4 to 8 s after a start); callers get their own copies."""
    from .iptvcanon import index, settled

    # After a start the first index is built in the background; wait for it here (a worker thread) rather than
    # build a second copy beside it, which doubled the start-up parse (Nov 19 2026).
    found = settled(h.db) or index(h.db)
    cached = _CANON_ROWS.get(id(h.db))
    if cached is None or cached[0] is not found:
        with _CANON_LOCK:
            cached = _CANON_ROWS.get(id(h.db))
            if cached is None or cached[0] is not found:
                cached = (found, _build_canonical_rows(h))
                _CANON_ROWS[id(h.db)] = cached
    return [dict(row) for row in cached[1]]


def _build_canonical_rows(h: Any) -> list[dict[str, Any]]:
    from .iptvcanon import search

    rows = []
    from .tvcatalog import SOURCE

    adult = adult_refs(getattr(h, "tv_catalog", None))
    for item in search(h.db, last_built=True)["items"]:
        if item.get("kind") not in ("movie", "series"):
            continue
        if adultcontent.title(item.get("title")) or any(
                str(source.get("ref")) in adult or adultcontent.title(source.get("name"))
                for source in item.get("sources") or []):
            continue  # a folded title any provider files as porn
        # Every provider's copy has a page now (#207). The main provider's copy opens first; a title only
        # another provider carries opens that provider's page.
        sources = [s for s in item.get("sources") or [] if s.get("ref")]
        if not sources:
            continue
        sources.sort(key=lambda source: (source.get("provider") != SOURCE,
                                         {"2160p": 0, "1080p": 1, "720p": 2, "sd": 3}.get(str(source.get("quality") or ""), 4)))
        chosen = sources[0]
        kind = item["kind"]
        row = {
            "kind": kind, "title": item.get("title"), "year": item.get("year"), "overview": None,
            "tagline": None, "poster_url": None, "backdrop_url": None, "logo_url": None,
            "rating": None, "genres": [], "availability": "play", "kids": False, "tmdb_id": None,
        }
        if kind == "movie":
            row["movie_id"] = chosen.get("ref")
        else:
            row["series_id"] = chosen.get("ref")
        rows.append(row)
    return rows


def adult_refs(catalog: Any) -> set[str]:
    """The ids of every film and series a provider files as explicit adult content (hub/adultcontent.py): the main
    list's and each other provider's. The folded catalog's sources carry no category, so it is looked up here."""
    if catalog is None:
        return set()
    docs = [catalog.load() if hasattr(catalog, "load") else {}]
    if hasattr(catalog, "extra") and hasattr(catalog, "_extra_logins"):
        try:
            docs += [catalog.extra(pid) for pid in catalog._extra_logins()]
        except Exception as exc:  # noqa: BLE001
            log.info("explore: other providers' lists not read for the adult filter: %s", exc)
    out: set[str] = set()
    for doc in docs:
        for bucket in ("movies", "series"):
            for row in (doc or {}).get(bucket) or []:
                if isinstance(row, dict) and row.get("id") and adultcontent.row(row):
                    out.add(str(row["id"]))
    return out


def _recordings(h: Any) -> list[dict[str, Any]]:
    raw = h.db.kv_get("dvr.recordings") or []
    if not isinstance(raw, list):
        return []
    out = []
    for row in raw:
        if not isinstance(row, dict) or row.get("status") != "done" or not row.get("title") or not row.get("id"):
            continue
        poster, backdrop = _recording_art(h, row)
        out.append({
            "kind": "movie", "title": str(row["title"]), "year": _year(row.get("year")), "overview": None,
            "tagline": None, "poster_url": poster, "backdrop_url": backdrop, "logo_url": None, "rating": None,
            "genres": [], "availability": "play", "recording_id": str(row["id"]), "kids": False, "tmdb_id": None,
        })
    return out


def _recent(library: list[dict[str, Any]], limit: int = ROW_LIMIT) -> list[dict[str, Any]]:
    library = [row for row in library if not row.get("match_only")]
    return sorted(library, key=lambda row: (*_lead_rank(row), -(row.get("added") or 0), -(row.get("year") or 0),
                                            str(row.get("title") or "").casefold()))[:limit]


HOUSE_LANGUAGES = {"en"}
# A leading provider tag ("AR - ", "[FR] ", "TR| "). Tags that aren't a language (a service, a quality, a
# country that speaks English) don't count.
_LANG_TAG = re.compile(r"^\s*[\[(]?([A-Za-z]{2,3})[\])]?\s*[-|:]\s*\S")
_HOUSE_TAGS = {"en", "eng", "us", "usa", "uk", "gb", "ca", "au", "nz", "ie", "4k", "hd", "fhd", "uhd", "sd", "nf",
               "amz", "dsn", "hbo", "atv", "max", "vod", "new", "top", "kid", "kids", "ppv", "tv", "24", "3d", "multi",
               "sub", "all", "mix", "ott", "pro", "vip", "plus", "dc", "mcu"}
_LANG_WORD = re.compile(
    r"\b(arabic|arab|french|francais|german|deutsch|spanish|espanol|latino|turkish|turk|persian|farsi|hindi|"
    r"bollywood|urdu|punjabi|tamil|telugu|malayalam|kurdish|russian|polish|italian|portuguese|brasil|brazil|"
    r"dutch|greek|albanian|romanian|bulgarian|serbian|croatian|bosnian|ex-yu|chinese|korean|japanese|thai|"
    r"vietnamese|filipino|indonesian|swedish|norwegian|danish|finnish|hungarian|czech|africa|somali|amharic)\b",
    re.I)


def _foreign(row: dict[str, Any]) -> bool:
    """A title in another language: tagged so in its name or category ("AR - ", "FR | Films"), or written
    mostly in another script. Untagged titles count as the house's language."""
    title = str(row.get("title") or "")
    for text in (title, str(row.get("category") or "")):
        tag = _LANG_TAG.match(text)
        if tag and tag.group(1).lower() not in _HOUSE_TAGS:
            return True
        if _LANG_WORD.search(text):
            return True
    letters = [ch for ch in title if ch.isalpha()]
    return bool(letters) and sum(1 for ch in letters if ord(ch) > 0x24F) > len(letters) / 2


def _has_art(row: dict[str, Any]) -> bool:
    return bool(row["art_known"]) if "art_known" in row else bool(row.get("poster_url"))


def _lead_rank(row: dict[str, Any]) -> tuple[bool, bool]:
    """Sorts titles in the house's language with a picture first, so a row never opens on a foreign title
    with a blank card when the house has better ones."""
    return _foreign(row), not _has_art(row)


def _library_card(row: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """A "Recently added" card. "New" only on a title added in the last two weeks (Plex's or the provider's time);
    an old title is not new because it sorts near the front."""
    added = row.get("added")
    fresh = isinstance(added, (int, float)) and now is not None and 0 <= now.timestamp() - added <= 14 * 86400
    return _view(row, reason="library", badges=["New"] if fresh else [])


def _index(library: list[dict[str, Any]]) -> dict[tuple, dict[str, Any]]:
    """Library rows by TMDB id and by name. A row the feed shows wins over one that is only for matching."""
    found: dict[tuple, dict[str, Any]] = {}
    ordered = sorted(library, key=lambda row: (bool(row.get("match_only")), *_lead_rank(row)))
    for row in ordered:
        raw = str(row.get("title") or "")
        tail = _YEAR_TAIL.search(raw)
        year = row.get("year") or (int(tail.group(1)) if tail else None)
        if row.get("tmdb_id"):
            found.setdefault(("tmdb", row["kind"], int(row["tmdb_id"])), row)
        for name in dict.fromkeys((_norm(raw), _norm(_clean_name(raw)))):
            if name:
                found.setdefault(("name", name, year), row)
                found.setdefault(("name", name, None), row)
    return found


_YEAR_TAIL = re.compile(r"[\s(\[]*((?:19|20)\d{2})[)\]]?\s*$")


def _clean_name(title: str) -> str:
    """A provider name like "EN - The Shawshank Redemption (1994)" as the plain title."""
    from .tvnames import title as clean_title
    return clean_title(title)["name"] or title


def _resolve(raw: dict[str, Any], index: dict[tuple, dict[str, Any]], *, can_request: bool, kids: bool,
             allowed: set[str], row_id: str, place: int) -> tuple[dict[str, Any] | None, tuple[str, dict[str, Any]] | None]:
    title = _text(raw.get("title"))
    if not title:
        return None, None
    kind = "series" if raw.get("kind") == "series" else "movie"
    tmdb = raw.get("tmdb_id") if isinstance(raw.get("tmdb_id"), int) and not isinstance(raw.get("tmdb_id"), bool) else None
    year = _year(raw.get("year"))
    rating = _text(raw.get("rating"))
    hit = None
    if tmdb is not None:
        hit = index.get(("tmdb", kind, tmdb))
    if hit is None and title:
        hit = index.get(("name", _norm(title), year)) or index.get(("name", _norm(title), None))
        if hit is not None and not _same_year(year, hit.get("year") or _tail_year(hit.get("title"))):
            # The same name from another year is another film: a 2026 remake's picture on the 1997 copy played
            # the old one under the new one's name (Dec 22 2026). The house may have only the old one.
            hit = None
    badges = _badges(row_id, place, requested=False)
    if hit is not None:
        if kids and not hit.get("kids") and (rating or hit.get("rating")) not in allowed:
            return None, None
        shown = dict(hit)
        shown.pop("tmdb_id", None)
        card = _view({**shown, "title": title, "year": year or hit.get("year"),
                      "overview": _text(raw.get("overview")) or hit.get("overview"),
                      "tagline": _text(raw.get("tagline")),
                      "rating": rating or hit.get("rating"),
                      "genres": raw.get("genres") or hit.get("genres") or [],
                      "poster_url": _tmdb_art("poster", kind, tmdb, raw.get("poster_path")) or hit.get("poster_url"),
                      "backdrop_url": _tmdb_art("backdrop", kind, tmdb, raw.get("backdrop_path")) or hit.get("backdrop_url"),
                      "logo_url": _tmdb_art("logo", kind, tmdb, raw.get("logo_path")) or hit.get("logo_url"),
                      "title_card_url": _tmdb_art("title", kind, tmdb, None)},
                     reason=row_id, badges=badges)
        link = None
        if tmdb is not None:
            link = (f"{kind}:{tmdb}", {key: card[key] for key in ("movie_id", "series_id", "recording_id", "plex_id") if card.get(key)})
        return card, link
    if not can_request or tmdb is None:
        return None, None
    if kids and rating not in allowed:
        return None, None
    card = _view({
        "kind": kind, "title": title, "year": year, "overview": _text(raw.get("overview")),
        "tagline": _text(raw.get("tagline")), "rating": rating, "genres": raw.get("genres") or [],
        "poster_url": _tmdb_art("poster", kind, tmdb, raw.get("poster_path")),
        "backdrop_url": _tmdb_art("backdrop", kind, tmdb, raw.get("backdrop_path")),
        "logo_url": _tmdb_art("logo", kind, tmdb, raw.get("logo_path")),
        "title_card_url": _tmdb_art("title", kind, tmdb, None),
        "availability": "request", "tmdb_id": tmdb,
        "media_id": f"{'tv' if kind == 'series' else 'movie'}:{tmdb}",
    }, reason=row_id, badges=badges)
    return card, None


def _tail_year(title: object) -> int | None:
    tail = _YEAR_TAIL.search(str(title or ""))
    return int(tail.group(1)) if tail else None


def _same_year(wanted: int | None, found: object) -> bool:
    """Years a year apart still match (a film dated by its festival or its release); unknown years match."""
    have = _year(found)
    return wanted is None or have is None or abs(wanted - have) <= 1


def _view(row: dict[str, Any], *, reason: str, badges: list[str]) -> dict[str, Any]:
    card: dict[str, Any] = {
        "kind": "series" if row.get("kind") == "series" else "movie",
        "title": row.get("title"),
        "year": row.get("year"),
        "overview": row.get("overview"),
        "tagline": row.get("tagline"),
        "poster_url": row.get("poster_url"),
        "backdrop_url": row.get("backdrop_url"),
        "logo_url": row.get("logo_url"),
        "title_card_url": row.get("title_card_url"),
        "rating": row.get("rating"),
        "genres": list(row.get("genres") or []),
        "reason": _REASONS[reason],
        "badges": [name for name in _BADGES if name in badges],
        "availability": row.get("availability") or "play",
    }
    for key in ("movie_id", "series_id", "plex_id", "recording_id", "tmdb_id", "media_id", "request_id"):
        if row.get(key) not in (None, ""):
            card[key] = row[key]
    return card


def _badges(row_id: str, place: int, *, requested: bool) -> list[str]:
    names = []
    if row_id in ("new", "library"):
        names.append("New")
    if row_id == "popular":
        names.append("Popular")
    if row_id in ("popular", "acclaimed") and place < 10:
        names.append("Top 10")
    if requested:
        names.append("Requested")
    return names


def _pack(row_id: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    items = items[:ROW_LIMIT]
    hero = _hero(items)
    if not items:
        return {"hero": None, "rows": []}
    return {"hero": hero, "rows": [{"id": row_id, "title": _ROW_TITLES[row_id], "items": items}]}


def _dedupe(rows: list[tuple[str, list[dict[str, Any]]]]) -> dict[str, Any]:
    seen: set[str] = set()
    kept = []
    hero_pool: list[dict[str, Any]] = []
    for row_id, cards in rows:
        fresh = []
        for card in cards:
            key = str(card.get("tmdb_id") or card.get("movie_id") or card.get("series_id") or card.get("title"))
            if key in seen:
                continue
            seen.add(key)
            fresh.append(card)
            if len(fresh) >= _ROW_LIMITS.get(row_id, ROW_LIMIT):
                break
        if fresh:
            kept.append({"id": row_id, "title": _ROW_TITLES[row_id], "items": fresh})
            if row_id == "new":
                hero_pool = fresh
    if not hero_pool and kept:
        hero_pool = kept[0]["items"]
    return {"hero": _hero(hero_pool), "rows": kept}


def _hero(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    for item in items:
        if item.get("backdrop_url"):
            return dict(item)
    return dict(items[0]) if items else None


def english_logo(logos: list) -> str | None:
    """An English title treatment, or a logo with no language. Other languages are not used."""
    return _ranked_path(logos, lambda lang: lang == "en") or _ranked_path(logos, lambda lang: lang in (None, ""))


def english_title_card(backdrops: list) -> str | None:
    """A backdrop whose language is English. Those are the ones with the title painted on."""
    return _ranked_path(backdrops, lambda lang: lang == "en")


def _ranked_path(rows: list, want) -> str | None:
    ranked = sorted(
        (row for row in rows if isinstance(row, dict)),
        key=lambda row: (-float(row.get("vote_average") or 0), -int(row.get("vote_count") or 0)),
    )
    for row in ranked:
        path = row.get("file_path")
        if isinstance(path, str) and path.startswith("/") and want(row.get("iso_639_1")):
            return path
    return None


def _tmdb_art(kind: str, media_kind: str, tmdb: int | None, path: object) -> str | None:
    if tmdb is None:
        return None
    media = "tv" if media_kind == "series" else "movie"
    if kind == "logo":
        return f"/v1/tv/explore/art/logo/{media}/{tmdb}"
    if kind == "title":
        return f"/v1/tv/explore/art/title/{media}/{tmdb}"
    if not isinstance(path, str) or not path.startswith("/"):
        return None
    return f"/v1/tv/explore/art/{kind}/{media}/{tmdb}"


def _cache(h: Any) -> dict[str, Any]:
    raw = h.db.kv_get(KV) or {}
    return raw if isinstance(raw, dict) else {}


def _store_profile(h: Any, profile: str, built: dict[str, Any]) -> None:
    raw = _cache(h)
    raw[profile] = built
    h.db.kv_set(KV, raw)


def _card(h: Any, profile: str, kind: str, tmdb: int) -> dict[str, Any] | None:
    cached = _cache(h).get(profile) or {}
    want = f"{kind}:{tmdb}"
    links = (_cache(h).get("links") or {}).get(want)
    for item in _walk(cached):
        if _same(item, kind, tmdb) or _ids_match(item, links):
            return item
    return None


def _walk(cached: dict[str, Any]) -> list[dict[str, Any]]:
    items = []
    if isinstance(cached.get("hero"), dict):
        items.append(cached["hero"])
    for row in cached.get("rows") or []:
        items.extend(item for item in (row.get("items") or []) if isinstance(item, dict))
    return items


def _same(item: dict[str, Any], kind: str, tmdb: int) -> bool:
    return item.get("kind") == kind and item.get("tmdb_id") == tmdb


def _ids_match(item: dict[str, Any], links: object) -> bool:
    if not isinstance(links, dict):
        return False
    for key in ("movie_id", "series_id", "recording_id", "plex_id"):
        if links.get(key) and item.get(key) == links[key]:
            return True
    return False


def remember_links(h: Any, links: dict[str, dict[str, Any]]) -> None:
    raw = _cache(h)
    raw["links"] = links
    h.db.kv_set(KV, raw)


def _track(h: Any, card: dict[str, Any], status: str, request_id: str | None, profile: str) -> None:
    raw = _cache(h)
    rows = [row for row in (raw.get("requests") or [])
            if not (row.get("tmdb_id") == card.get("tmdb_id") and row.get("kind") == card.get("kind") and row.get("profile") == profile)]
    rows.append({
        "tmdb_id": card.get("tmdb_id"), "kind": card.get("kind"), "title": card.get("title"),
        "status": status, "request_id": request_id, "profile": profile,
        "poster_url": card.get("poster_url"), "media_id": card.get("media_id"),
    })
    raw["requests"] = rows[-40:]
    h.db.kv_set(KV, raw)


def _tell(h: Any, card: dict[str, Any], status: str, profile: str, *, request_id: str | None = None,
          movie_id: str | None = None, series_id: str | None = None) -> None:
    data: dict[str, Any] = {
        "tmdb_id": card.get("tmdb_id"), "kind": card.get("kind"), "title": card.get("title"),
        "status": status, "profile": profile,
    }
    if request_id:
        data["request_id"] = request_id
    if movie_id or card.get("movie_id"):
        data["movie_id"] = movie_id or card.get("movie_id")
    if series_id or card.get("series_id"):
        data["series_id"] = series_id or card.get("series_id")
    h.bus.publish({"type": "explore", "data": data})


def _asked(body: dict[str, Any]) -> tuple[str, int]:
    if not isinstance(body, dict):
        raise ExploreError(400, "Say which title.")
    kind = body.get("kind")
    tmdb = body.get("tmdb_id")
    if kind not in ("movie", "series") or isinstance(tmdb, bool) or not isinstance(tmdb, int) or tmdb < 1:
        raise ExploreError(400, "Say which title.")
    return kind, tmdb


def _profile(h: Any, subject: Any) -> str:
    if getattr(subject, "is_child_like", False):
        return "kids"
    if getattr(subject, "tv", False):
        tv = h.tv_app.tvs().get(subject.tv_id or "") or {}
        if tv.get("profile") == "kids":
            return "kids"
    return "adult"


def _allowed(h: Any) -> set[str]:
    from .kidratings import house_allowed

    return house_allowed(h)  # the loosest child level: each child's view is narrowed when served


def _norm(title: str) -> str:
    words = [word for word in _WORD.sub(" ", title.casefold()).split() if word not in _SKIP]
    return " ".join(words)


def _year(value: object) -> int | None:
    match = _YEAR.search(str(value or ""))
    return int(match.group(0)) if match else None


def _text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text[:400] or None


def _now() -> float:
    return time.time()
