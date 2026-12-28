"""The provider's lists and streams for the Android TVs, with a login the hub made for each TV (hub/tvxtream.py).

Served at the paths a stock Xtream client asks for, on the hub's plain feed port (the TVs' stock client doesn't
trust the hub's own certificate) and on the main port. Home network only. Nothing here logs an address or a login.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import threading
import time
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response, StreamingResponse

from .. import kidcerts, kidratings, tvxtream
from ..iptvplay import _split_ref, lease, logins, refresh_usage, target
from ..state import Hub
from .deps import Caller, caller, caller_ip, error, hub
from .tvguide import _media, child_ratings

log = logging.getLogger("hub.tvxtream")

router = APIRouter(tags=["tv"])

KID_EPISODES = "tv.xtream.kid_episodes"  # + ":<provider>", see _learned_episodes
KID_SHOWS_MAX = 400
_LEARNING = threading.Lock()


def _who(request: Request, h: Hub, username: str | None, password: str | None) -> tuple[str, str, dict[str, Any]]:
    try:
        return tvxtream.check(h, str(username or ""), str(password or ""), caller_ip(request, h))
    except tvxtream.XtreamError as exc:
        raise error(exc.status, "not_found" if exc.status == 404 else "unauthorized", exc.message) from None


def _port(h: Hub) -> int:
    return int(getattr(h.config.hub, "feed_port", 0) or 0)


def _client(h: Hub, read: float = 120) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(15, read=read), follow_redirects=True,
                             transport=getattr(h.tv_catalog, "_transport", None),
                             headers={"User-Agent": "ThomasCreekHub"})


def _kept(h: Hub) -> tvxtream.Kept:
    kept = h.__dict__.get("_xtream_kept")
    if not isinstance(kept, tvxtream.Kept):
        kept = h.__dict__["_xtream_kept"] = tvxtream.Kept()
    return kept


async def _ask(h: Hub, provider: str, action: str | None, params: dict[str, str]) -> bytes:
    """One player_api answer from the provider, kept a minute or two for the next TV."""
    key = (provider, action, tuple(sorted(params.items())))
    kept = _kept(h)
    hit = kept.get(key)
    if hit is not None:
        return hit
    body = await _fetch(h, provider, action, params)
    kept.put(key, body)
    return body


async def _fetch(h: Hub, provider: str, action: str | None, params: dict[str, str]) -> bytes:
    """One player_api answer, straight from the provider with the house's login."""
    try:
        server, user, password = await asyncio.to_thread(tvxtream.provider_login, h, provider)
    except tvxtream.XtreamError as exc:
        raise error(exc.status, "not_found", exc.message) from None
    query = {"username": user, "password": password, **({"action": action} if action else {}), **params}
    try:
        async with _client(h) as client:
            resp = await client.get(f"{server}/player_api.php", params=query)
    except Exception as exc:  # noqa: BLE001
        log.info("xtream lists: the provider didn't answer (%s)", type(exc).__name__)
        raise error(502, "unavailable", "The provider didn't answer. Try again in a minute.") from None
    if resp.status_code >= 400:
        log.info("xtream lists: the provider answered %s", resp.status_code)
        raise error(502, "unavailable", f"The provider answered {resp.status_code}. Try again in a minute.")
    return resp.content


def _shelf(h: Hub) -> tvxtream.Shelf:
    shelf = h.__dict__.get("_xtream_shelf")
    if not isinstance(shelf, tvxtream.Shelf):
        shelf = h.__dict__["_xtream_shelf"] = tvxtream.Shelf(h.tv_app.dir / "xtream_lists")
    return shelf


def _reading(h: Hub) -> dict[tuple[str, str], asyncio.Task[tvxtream.Shelved | None]]:
    return h.__dict__.setdefault("_xtream_reading", {})


async def _read_whole(h: Hub, provider: str, action: str) -> tvxtream.Shelved | None:
    """Read a whole list from the provider and keep it, packed, when it has no login in it (None otherwise)."""
    body = await _fetch(h, provider, action, {})
    _server, user, real = await asyncio.to_thread(tvxtream.provider_login, h, provider)
    if await asyncio.to_thread(tvxtream.carries_login, body, user, real):
        _kept(h).put((provider, action, ()), body)
        _shelf(h).drop(provider, action)
        return None
    return await asyncio.to_thread(_shelf(h).put, provider, action, body)


def _start_read(h: Hub, provider: str, action: str) -> asyncio.Task[tvxtream.Shelved | None]:
    """One read per list at a time: every TV that asks while it runs waits for the same answer."""
    reading = _reading(h)
    key = (provider, action)
    task = reading.get(key)
    if task is None or task.done():
        task = asyncio.get_running_loop().create_task(_read_whole(h, provider, action))
        reading[key] = task
        task.add_done_callback(lambda t: reading.pop(key, None) if reading.get(key) is t else None)
    return task


async def _whole(h: Hub, provider: str, action: str) -> tvxtream.Shelved | None:
    """A whole list, from the hub's kept copy when there is one (read again behind it once it is old)."""
    shelved = await asyncio.to_thread(_shelf(h).get, provider, action)
    if shelved is not None:
        if time.time() - shelved.at > tvxtream.SHELF_FRESH_S:
            task = _start_read(h, provider, action)
            task.add_done_callback(_quiet)
        return shelved
    return await asyncio.shield(_start_read(h, provider, action))


def _quiet(task: asyncio.Task[Any]) -> None:
    if not task.cancelled() and task.exception() is not None:
        log.info("xtream lists: reading a kept list again failed (%s)", type(task.exception()).__name__)


async def warm(h: Hub) -> None:
    """Read the main provider's whole lists before a TV asks (after each catalog read), so a new TV gets them at
    once."""
    if not any(tvxtream.CAP in (tv.get("caps") or []) for tv in h.tv_app.tvs().values()):
        return
    providers = [row["provider"] for row in logins(h) if row.get("password_secret") == "iptv.xtream_password"]
    for provider in dict.fromkeys(providers):
        for action in sorted(tvxtream.SHELF_ACTIONS):
            shelved = await asyncio.to_thread(_shelf(h).get, provider, action)
            if shelved is not None and time.time() - shelved.at < tvxtream.SHELF_FRESH_S:
                continue
            try:
                await _start_read(h, provider, action)
            except Exception as exc:  # noqa: BLE001
                log.info("xtream lists: warming %s failed (%s)", action, type(exc).__name__)
    # Each child's titles too: the first ask after a start took 4.3 s, and a family TV hides the lists from a child
    # until it has them (Dec 28 2026).
    levels = {_level(h, tv) for tv in h.tv_app.tvs().values() if tv.get("profile") == "kids"}
    levels |= {tuple(sorted(kidratings.for_person(h, child["id"]))) for child in kidratings.children(h)}
    for provider in await _kid_providers(h):
        for allowed in sorted(levels):
            try:
                await _kid_sets(h, provider, allowed)
            except Exception as exc:  # noqa: BLE001
                log.info("xtream lists: warming the kids' titles failed (%s)", type(exc).__name__)


def _packed(request: Request, body: bytes, packed: bytes | None = None) -> Response:
    """A JSON answer, packed when it is large and the TV takes gzip (OkHttp always does)."""
    headers = {"Cache-Control": "no-store"}
    takes = "gzip" in request.headers.get("accept-encoding", "").lower()
    if takes and (packed is not None or len(body) >= tvxtream.GZIP_FROM):
        if packed is None:
            packed = gzip.compress(body, compresslevel=5)
        return Response(packed, media_type="application/json", headers={**headers, "Content-Encoding": "gzip"})
    return Response(body, media_type="application/json", headers=headers)


KidKey = tuple[str, tuple[str, ...], tuple[str, ...]]  # provider, the kids' categories, the ratings allowed


def _level(h: Hub, tv: dict[str, Any] | None = None) -> tuple[str, ...]:
    return tuple(sorted(kidratings.for_kids_tv(h, tv or {})))


def _kid_sets_cache(h: Hub) -> dict[KidKey, tuple[float, dict[str, set[str]]]]:
    return h.__dict__.setdefault("_xtream_kid_sets", {})


async def _whole_or_ask(h: Hub, provider: str, action: str) -> bytes:
    if action in tvxtream.SHELF_ACTIONS:
        shelved = await _whole(h, provider, action)
        if shelved is not None:
            return await asyncio.to_thread(shelved.body)
    return await _ask(h, provider, action, {})


def _kid_episode(h: Hub, provider: str, episode: str, series_ids: set[str]) -> bool:
    """Whether this episode belongs to one of the kids' shows. Looked up on each press, so an episode the hub has just
    read plays at once: first in the hub's saved pages, then in the pages a kids' TV asked for."""
    try:
        row = h.tv_catalog.episode(f"ep:{provider}:{episode}")
    except Exception:  # noqa: BLE001 - fail closed if the saved pages cannot be read
        row = None
    if row and str(row.get("series_id") or "").removeprefix(f"series:{provider}:") in series_ids:
        return True
    learned = _learned_episodes(h, provider)
    return any(episode in learned[sid] for sid in learned.keys() & series_ids)


def _learned_episodes(h: Hub, provider: str) -> dict[str, list[str]]:
    """{show: its episodes}, from the show pages kids' TVs asked for. Saved, so a hub restart doesn't refuse them."""
    kept = h.db.kv_get(f"{KID_EPISODES}:{provider}")
    return kept if isinstance(kept, dict) else {}


async def _kid_sets(h: Hub, provider: str, allowed: tuple[str, ...] | None = None,
                    fresh_s: float = tvxtream.KEPT_S) -> dict[str, set[str]]:
    """Allowed raw provider IDs for a kids' TV. Kept sets answer at once, up to the age of the lists they are made
    from (tvxtream.SHELF_KEEP_S); after `fresh_s` they are made again behind the answer. Only the first ask,
    or one after the kids' categories changed, waits."""
    names = tuple(sorted(await asyncio.to_thread(h.tv_catalog._kid_names)))
    key = (provider, names, allowed or _level(h))
    hit = _kid_sets_cache(h).get(key)
    age = time.time() - hit[0] if hit is not None else 0.0
    if hit is not None and age < fresh_s:
        return hit[1]
    building = h.__dict__.setdefault("_xtream_kid_building", {})
    task = building.get(key)
    if task is None or task.done():
        task = asyncio.get_running_loop().create_task(_build_kid_sets(h, provider, key))
        building[key] = task
        task.add_done_callback(lambda t: building.pop(key, None) if building.get(key) is t else None)
    if hit is not None and age < tvxtream.SHELF_KEEP_S:
        task.add_done_callback(_quiet)
        return hit[1]
    return await asyncio.shield(task)


async def _build_kid_sets(h: Hub, provider: str, key: KidKey) -> dict[str, set[str]]:
    """Read the provider's lists and keep the kids' ids. Sets made while a list couldn't be read aren't kept."""
    catalog = h.tv_catalog
    now = time.time()
    from fastapi.exceptions import HTTPException

    ok = True
    sets: dict[str, set[str]] = {
        "live_ids": set(),
        "epg_ids": set(),
        "vod_ids": set(),
        "series_ids": set(),
    }

    async def allowed_rows(cat_action: str, list_action: str) -> list[dict[str, Any]]:
        nonlocal ok
        try:
            cat_body = await _whole_or_ask(h, provider, cat_action)
            list_body = await _whole_or_ask(h, provider, list_action)
        except HTTPException:
            ok = False
            return []
        certs = kidcerts.store(h)

        def judged() -> list[dict[str, Any]]:
            rows = _filter_kid_rows(catalog, cat_body, list_body)
            return json.loads(tvxtream.kids_rated(json.dumps(rows).encode(), provider, list_action, set(key[2]), certs))

        kept = await asyncio.to_thread(judged)
        _look_up(certs)
        return kept

    live_rows = await allowed_rows("get_live_categories", "get_live_streams")
    for row in live_rows:
        sid = row.get("stream_id")
        if sid is not None and str(sid):
            sets["live_ids"].add(str(sid))
        epg = str(row.get("epg_channel_id") or "").strip()
        if epg:
            sets["epg_ids"].add(epg)

    vod_rows = await allowed_rows("get_vod_categories", "get_vod_streams")
    for row in vod_rows:
        sid = row.get("stream_id")
        if sid is not None and str(sid):
            sets["vod_ids"].add(str(sid))

    series_rows = await allowed_rows("get_series_categories", "get_series")
    for row in series_rows:
        sid = row.get("series_id")
        if sid is not None and str(sid):
            sets["series_ids"].add(str(sid))

    if ok:
        cache = _kid_sets_cache(h)
        for old in [k for k in cache if k[0] == provider and k[1] != key[1]]:
            del cache[old]  # made for the kids' categories as they were
        cache[key] = (now, sets)
    return sets


@router.get("/v1/tv/kids/titles")
async def kids_titles(request: Request, person: str | None = None, c: Caller = Depends(caller),
                      h: Hub = Depends(hub)) -> Response:
    """What a child may see of the provider lists a family TV keeps whole, so the TV shows them by the child's own
    level and not by the kids' categories alone (a provider files teen series there too, Dec 27 2026).

    `person` is the child, asked ahead so the answer is on the TV before they are picked. A child's or kids' caller
    without one gets its own level; a grown-up naming nobody has nothing to ask. Per provider, the raw ids allowed:
    `{"version", "level", "providers": {"<provider>": {"live": [], "movies": [], "series": []}}, "waiting": [...]}`.
    A provider in `waiting` has no answer yet (its lists aren't read, or couldn't be): the TV keeps what it knew for
    the same `level`, and hides the provider's titles when it knew nothing.
    304 when the TV already holds this `version` (sent back as If-None-Match).
    """
    _media(h, c)
    level = child_ratings(h, c, person)
    if level is None:
        raise error(400, "bad_request", "Name a child")
    allowed = tuple(sorted(level))
    providers: dict[str, dict[str, list[str]]] = {}
    ready = await _kid_providers(h)
    waiting = sorted({str(row["provider"]) for row in logins(h)} - set(ready))
    for provider in ready:
        try:
            sets = await _kid_sets(h, provider, allowed, fresh_s=tvxtream.SHELF_FRESH_S)
        except Exception as exc:  # noqa: BLE001 - one provider's trouble doesn't take the other's answer away
            log.info("kids' titles: a provider's lists couldn't be read (%s)", type(exc).__name__)
            sets = {}
        # Sets made while one of the lists couldn't be read aren't kept: they would hide every show, say.
        whole = any(kept[1] is sets for kept in _kid_sets_cache(h).values())
        if not whole or not any(sets.values()):
            waiting.append(provider)
            continue
        providers[provider] = {"live": sorted(sets["live_ids"]), "movies": sorted(sets["vod_ids"]),
                               "series": sorted(sets["series_ids"])}
    body = json.dumps({"level": ",".join(allowed), "providers": providers, "waiting": sorted(waiting)},
                      separators=(",", ":"))
    version = hashlib.sha256(body.encode()).hexdigest()[:20]
    headers = {"ETag": f'"{version}"', "Cache-Control": "no-store"}
    if request.headers.get("if-none-match") == headers["ETag"]:
        return Response(status_code=304, headers=headers)
    return Response(f'{{"version":"{version}",{body[1:]}', media_type="application/json", headers=headers)


async def _kid_providers(h: Hub) -> list[str]:
    """The providers whose kids' titles are worth making: the main one, and any whose lists a TV has asked for. The
    others aren't worth tens of megabytes from the provider."""
    rows = logins(h)
    main = {str(row["provider"]) for row in rows if row.get("password_secret") == "iptv.xtream_password"}
    return [p for p in sorted({str(row["provider"]) for row in rows}) if p in main or await _on_the_shelf(h, p)]


async def _on_the_shelf(h: Hub, provider: str) -> bool:
    return all([await asyncio.to_thread(_shelf(h).get, provider, action) is not None for action in tvxtream.KIDS_LISTS])


def _look_up(certs: kidcerts.Certs) -> None:
    """Titles met for the first time are looked up behind the answer. A list judged in a thread can't start that."""
    if certs.pending:
        certs.kick()


def _filter_kid_rows(catalog: Any, cat_body: bytes, list_body: bytes) -> list[dict[str, Any]]:
    try:
        cats = json.loads(cat_body)
    except ValueError:
        return []
    if not isinstance(cats, list):
        return []
    kid_ids = {str(row.get("category_id")) for row in cats if isinstance(row, dict)
               and catalog._is_kids(str(row.get("category_name") or ""))}
    if not kid_ids:
        return []
    filtered = tvxtream.kids_only(list_body, kid_ids, categories=False)
    try:
        rows = json.loads(filtered)
    except ValueError:
        return []
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _record_kid_episodes(h: Hub, provider: str, series_id: str, body: bytes) -> None:
    eids = sorted(tvxtream.episode_ids_from_info(body))
    if not eids:
        return
    with _LEARNING:
        learned = dict(_learned_episodes(h, provider))
        if learned.get(series_id) == eids:
            return
        learned.pop(series_id, None)
        learned[series_id] = eids  # the newest last, so the oldest shows go first when there are too many
        for old in list(learned)[:-KID_SHOWS_MAX]:
            del learned[old]
        h.db.kv_set(f"{KID_EPISODES}:{provider}", learned)


@router.get("/player_api.php")
async def player_api(request: Request, username: str | None = None, password: str | None = None,
                     action: str | None = None, h: Hub = Depends(hub)) -> Response:
    install_id, provider, tv = _who(request, h, username, password)
    if action not in tvxtream.ACTIONS:
        raise error(400, "bad_request", "The hub doesn't pass that on")
    params = {name: str(request.query_params[name])[:40] for name in tvxtream.ACTIONS[action]
              if request.query_params.get(name)}
    is_kids_tv = tv.get("profile") == "kids"
    kids = is_kids_tv and action is not None and (
        action in tvxtream.KIDS_LISTS or action.endswith("_categories"))
    kid_sets: dict[str, set[str]] | None = None
    if is_kids_tv and action in ("get_vod_info", "get_series_info", "get_short_epg", "get_simple_data_table"):
        kid_sets = await _kid_sets(h, provider, _level(h, tv))
        if action == "get_vod_info" and str(params.get("vod_id") or "") not in kid_sets["vod_ids"]:
            raise error(404, "not_found", "That title isn't on a kids' TV")
        if action == "get_series_info" and str(params.get("series_id") or "") not in kid_sets["series_ids"]:
            raise error(404, "not_found", "That show isn't on a kids' TV")
        if action in ("get_short_epg", "get_simple_data_table") and (
            str(params.get("stream_id") or "") not in kid_sets["live_ids"]
        ):
            return _packed(request, b'{"epg_listings":[]}')
    if action in tvxtream.SHELF_ACTIONS and not params:
        shelved = await _whole(h, provider, action)
        if shelved is not None:
            # No login in it, so it is the same for every TV: handed out as kept, packed once.
            if not kids:
                if "gzip" in request.headers.get("accept-encoding", "").lower():
                    return _packed(request, b"", shelved.packed)
                return _packed(request, await asyncio.to_thread(shelved.body))
            body = await asyncio.to_thread(shelved.body)
            return await _reply(request, await _kids(h, provider, action, body, tv))
    body = await _ask(h, provider, action, params)
    own_user, own_password = str(username), str(password)
    if action is None:
        out = tvxtream.account(body, own_user, own_password, _port(h))
    else:
        _server, user, real = await asyncio.to_thread(tvxtream.provider_login, h, provider)
        out = await asyncio.to_thread(tvxtream.scrub, body, user, real, own_user, own_password)
        if kids:
            out = await _kids(h, provider, action, out, tv)
        elif is_kids_tv and action == "get_series_info":
            sid = str(params.get("series_id") or "")
            await asyncio.to_thread(_record_kid_episodes, h, provider, sid, out)
    return await _reply(request, out)


async def _reply(request: Request, body: bytes) -> Response:
    if len(body) >= tvxtream.GZIP_FROM and "gzip" in request.headers.get("accept-encoding", "").lower():
        return _packed(request, body, await asyncio.to_thread(gzip.compress, body, 5))
    return _packed(request, body)


async def _kids(h: Hub, provider: str, action: str, body: bytes, tv: dict[str, Any]) -> bytes:
    """A kids' TV sees the kids' categories only (the admin page's list), and of those no title rated too old."""
    categories = action if action.endswith("_categories") else tvxtream.KIDS_LISTS[action]
    shelved = None if categories == action else await _whole(h, provider, categories)
    if categories == action:
        listed = body
    else:
        listed = (
            await asyncio.to_thread(shelved.body)
            if shelved is not None
            else await _ask(h, provider, categories, {})
        )
    try:
        rows = json.loads(listed)
    except ValueError:
        rows = []
    catalog = h.tv_catalog
    kid_ids = {str(row.get("category_id")) for row in rows if isinstance(row, dict)
               and catalog._is_kids(str(row.get("category_name") or ""))}
    kept = await asyncio.to_thread(tvxtream.kids_only, body, kid_ids, categories=categories == action)
    if categories == action:
        return kept
    certs = kidcerts.store(h)
    kept = await asyncio.to_thread(tvxtream.kids_rated, kept, provider, action, set(_level(h, tv)), certs)
    _look_up(certs)
    return kept


@router.get("/xmltv.php")
async def xmltv(request: Request, username: str | None = None, password: str | None = None,
                h: Hub = Depends(hub)) -> Response:
    _install, provider, tv = _who(request, h, username, password)
    try:
        server, user, real = await asyncio.to_thread(tvxtream.provider_login, h, provider)
    except tvxtream.XtreamError as exc:
        raise error(exc.status, "not_found", exc.message) from None
    client = _client(h, read=300)
    try:
        upstream = await client.send(client.build_request("GET", f"{server}/xmltv.php",
                                                          params={"username": user, "password": real}), stream=True)
    except Exception as exc:  # noqa: BLE001
        await client.aclose()
        log.info("xtream guide: the provider didn't answer (%s)", type(exc).__name__)
        raise error(502, "unavailable", "The provider's guide didn't answer. Try again in a minute.") from None
    if upstream.status_code >= 400:
        await upstream.aclose()
        await client.aclose()
        raise error(502, "unavailable", f"The provider's guide answered {upstream.status_code}.")

    if tv.get("profile") == "kids":
        try:
            raw = await upstream.aread()
        finally:
            await upstream.aclose()
            await client.aclose()
        sets = await _kid_sets(h, provider, _level(h, tv))
        filtered = await asyncio.to_thread(tvxtream.kids_xmltv, raw, sets["epg_ids"])
        return Response(filtered, media_type="application/xml", headers={"Cache-Control": "no-store"})

    async def body():
        try:
            async for chunk in upstream.aiter_bytes(1 << 16):
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(body(), media_type=upstream.headers.get("content-type") or "application/xml",
                             headers={"Cache-Control": "no-store"})


async def _redirect(request: Request, h: Hub, folder: str, username: str, password: str, name: str,
                    shift: tuple[str, str] | None = None) -> Response:
    install_id, provider, tv = _who(request, h, username, password)
    stream, dot, ext = name.rpartition(".")
    if not dot or not stream or "/" in stream or ".." in stream or ext.lower() not in tvxtream.EXTENSIONS:
        raise error(404, "not_found", "That stream isn't here")
    if tv.get("profile") == "kids":
        sets = await _kid_sets(h, provider, _level(h, tv))
        if folder == "series":
            allowed = await asyncio.to_thread(_kid_episode, h, provider, stream, sets["series_ids"])
        else:
            allowed = stream in (sets["vod_ids"] if folder == "movie" else sets["live_ids"])
        if not allowed:
            raise error(404, "not_found", "That stream isn't on a kids' TV")
    ref = tvxtream.stream_ref(folder, provider, stream)
    held = await asyncio.to_thread(lease, h, ref, install_id, again=True)
    if held is None:
        await refresh_usage(h, ref)  # an old provider count may call a free login busy
        held = await asyncio.to_thread(lease, h, ref, install_id, again=True)
    if held is None:
        return Response("Every provider login is in use. Stop another stream and try again.\n", status_code=503,
                        media_type="text/plain", headers={"Retry-After": "15"})
    url = await asyncio.to_thread(target, h, held["session"], install_id)
    if not url:
        raise error(404, "not_found", "That stream has ended")
    if folder == "live" and ext.lower() in ("ts", "m3u8"):
        url = url.rsplit(".", 1)[0] + "." + ext.lower()
    if shift is not None:
        # /live/<user>/<password>/<id>.ts -> /timeshift/<user>/<password>/<minutes>/<start>/<id>.ts
        head, _live, rest = url.partition("/live/")
        login, _sep, tail = rest.rpartition("/")
        _kind, _prov, held_stream = _split_ref(str(held.get("ref") or ""))
        url = f"{head}/timeshift/{login}/{shift[0]}/{shift[1]}/{held_stream}.{ext.lower()}" if head and login else url
    return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})


@router.get("/live/{username}/{password}/{name}")
async def live(username: str, password: str, name: str, request: Request, h: Hub = Depends(hub)) -> Response:
    return await _redirect(request, h, "live", username, password, name)


@router.get("/movie/{username}/{password}/{name}")
async def movie(username: str, password: str, name: str, request: Request, h: Hub = Depends(hub)) -> Response:
    return await _redirect(request, h, "movie", username, password, name)


@router.get("/series/{username}/{password}/{name}")
async def series(username: str, password: str, name: str, request: Request, h: Hub = Depends(hub)) -> Response:
    return await _redirect(request, h, "series", username, password, name)


@router.get("/timeshift/{username}/{password}/{minutes}/{start}/{name}")
async def timeshift(username: str, password: str, minutes: str, start: str, name: str, request: Request,
                    h: Hub = Depends(hub)) -> Response:
    if not minutes.isdigit() or not all(ch.isdigit() or ch in ":-_" for ch in start) or len(start) > 20:
        raise error(404, "not_found", "That recording isn't here")
    return await _redirect(request, h, "timeshift", username, password, name, shift=(minutes, start))
