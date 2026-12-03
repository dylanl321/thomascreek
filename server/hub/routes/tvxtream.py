"""The provider's lists and streams for the Android TVs, with a login the hub made for each TV (hub/tvxtream.py).

Served at the paths a stock Xtream client asks for, on the hub's plain feed port (the TVs' stock client doesn't
trust the hub's own certificate) and on the main port. Home network only. Nothing here logs an address or a login.
"""

from __future__ import annotations

import asyncio
import logging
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
    body = resp.content
    kept.put(key, body)
    return body


@router.get("/player_api.php")
async def player_api(request: Request, username: str | None = None, password: str | None = None,
                     action: str | None = None, h: Hub = Depends(hub)) -> Response:
    install_id, provider, tv = _who(request, h, username, password)
    if action not in tvxtream.ACTIONS:
        raise error(400, "bad_request", "The hub doesn't pass that on")
    params = {name: str(request.query_params[name])[:40] for name in tvxtream.ACTIONS[action]
              if request.query_params.get(name)}
    body = await _ask(h, provider, action, params)
    own_user, own_password = str(username), str(password)
    if action is None:
        out = tvxtream.account(body, own_user, own_password, _port(h))
    else:
        _server, user, real = await asyncio.to_thread(tvxtream.provider_login, h, provider)
        out = await asyncio.to_thread(tvxtream.scrub, body, user, real, own_user, own_password)
        if tv.get("profile") == "kids" and (action in tvxtream.KIDS_LISTS or action.endswith("_categories")):
            out = await _kids(h, provider, action, out)
    return Response(out, media_type="application/json", headers={"Cache-Control": "no-store"})


async def _kids(h: Hub, provider: str, action: str, body: bytes) -> bytes:
    """A kids' TV sees the kids' categories only (the admin page's list), never a grown-up title."""
    import json

    categories = action if action.endswith("_categories") else tvxtream.KIDS_LISTS[action]
    listed = body if categories == action else await _ask(h, provider, categories, {})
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
