"""The provider's lists and streams for the Android TVs, with a login the hub made for each TV (hub/tvxtream.py).

Served at the paths a stock Xtream client asks for, on the hub's plain feed port (the TVs' stock client doesn't
trust the hub's own certificate) and on the main port. Home network only. Nothing here logs an address or a login.
"""

from __future__ import annotations

import asyncio
import gzip
import logging
import time
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response, StreamingResponse

from .. import tvxtream
from ..iptvplay import _split_ref, lease, refresh_usage, target
from ..state import Hub
from .deps import caller_ip, error, hub

log = logging.getLogger("hub.tvxtream")

router = APIRouter(tags=["tv"])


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
    from ..iptvplay import logins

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


def _packed(request: Request, body: bytes, packed: bytes | None = None) -> Response:
    """A JSON answer, packed when it is large and the TV takes gzip (OkHttp always does)."""
    headers = {"Cache-Control": "no-store"}
    takes = "gzip" in request.headers.get("accept-encoding", "").lower()
    if takes and (packed is not None or len(body) >= tvxtream.GZIP_FROM):
        if packed is None:
            packed = gzip.compress(body, compresslevel=5)
        return Response(packed, media_type="application/json", headers={**headers, "Content-Encoding": "gzip"})
    return Response(body, media_type="application/json", headers=headers)


@router.get("/player_api.php")
async def player_api(request: Request, username: str | None = None, password: str | None = None,
                     action: str | None = None, h: Hub = Depends(hub)) -> Response:
    install_id, provider, tv = _who(request, h, username, password)
    if action not in tvxtream.ACTIONS:
        raise error(400, "bad_request", "The hub doesn't pass that on")
    params = {name: str(request.query_params[name])[:40] for name in tvxtream.ACTIONS[action]
              if request.query_params.get(name)}
    kids = tv.get("profile") == "kids" and action is not None and (
        action in tvxtream.KIDS_LISTS or action.endswith("_categories"))
    if action in tvxtream.SHELF_ACTIONS and not params:
        shelved = await _whole(h, provider, action)
        if shelved is not None:
            # No login in it, so it is the same for every TV: handed out as kept, packed once.
            if not kids:
                if "gzip" in request.headers.get("accept-encoding", "").lower():
                    return _packed(request, b"", shelved.packed)
                return _packed(request, await asyncio.to_thread(shelved.body))
            body = await asyncio.to_thread(shelved.body)
            return await _reply(request, await _kids(h, provider, action, body))
    body = await _ask(h, provider, action, params)
    own_user, own_password = str(username), str(password)
    if action is None:
        out = tvxtream.account(body, own_user, own_password, _port(h))
    else:
        _server, user, real = await asyncio.to_thread(tvxtream.provider_login, h, provider)
        out = await asyncio.to_thread(tvxtream.scrub, body, user, real, own_user, own_password)
        if kids:
            out = await _kids(h, provider, action, out)
    return await _reply(request, out)


async def _reply(request: Request, body: bytes) -> Response:
    if len(body) >= tvxtream.GZIP_FROM and "gzip" in request.headers.get("accept-encoding", "").lower():
        return _packed(request, body, await asyncio.to_thread(gzip.compress, body, 5))
    return _packed(request, body)


async def _kids(h: Hub, provider: str, action: str, body: bytes) -> bytes:
    """A kids' TV sees the kids' categories only (the admin page's list), never a grown-up title."""
    import json

    categories = action if action.endswith("_categories") else tvxtream.KIDS_LISTS[action]
    shelved = None if categories == action else await _whole(h, provider, categories)
    if categories == action:
        listed = body
    else:
        listed = shelved.body() if shelved is not None else await _ask(h, provider, categories, {})
    try:
        rows = json.loads(listed)
    except ValueError:
        rows = []
    catalog = h.tv_catalog
    kid_ids = {str(row.get("category_id")) for row in rows if isinstance(row, dict)
               and catalog._is_kids(str(row.get("category_name") or ""))}
    return await asyncio.to_thread(tvxtream.kids_only, body, kid_ids, categories=categories == action)


@router.get("/xmltv.php")
async def xmltv(request: Request, username: str | None = None, password: str | None = None,
                h: Hub = Depends(hub)) -> Response:
    _install, provider, _tv = _who(request, h, username, password)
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
    install_id, provider, _tv = _who(request, h, username, password)
    stream, dot, ext = name.rpartition(".")
    if not dot or not stream or "/" in stream or ".." in stream or ext.lower() not in tvxtream.EXTENSIONS:
        raise error(404, "not_found", "That stream isn't here")
    ref = tvxtream.stream_ref(folder, provider, stream)
    held = await asyncio.to_thread(lease, h, ref, install_id)
    if held is None:
        await refresh_usage(h, ref)  # an old provider count may call a free login busy
        held = await asyncio.to_thread(lease, h, ref, install_id)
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
