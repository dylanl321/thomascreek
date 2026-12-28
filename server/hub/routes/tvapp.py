"""Thomas Creek TV, the household IPTV app on the Android TV boxes (see hub/tvapp.py). Admins only ("systems").

GET    /v1/tvapp                         latest build, pinned signer, boxes with their installed version
POST   /v1/tvapp/check                   look for a new build on GitHub now
GET    /v1/tvapp/fleet                   every Android TV, whether it has the app, and what to do next
POST   /v1/tvapp/install                 {ips, profile?, room?, home?, pairing_code?} install in the background
POST   /v1/tvapp/update-all              newest build to every TV that is behind
POST   /v1/tvapp/boxes                   {ip, name?, auto?} add a box (the TV then shows "Allow debugging?")
POST   /v1/tvapp/boxes/{ip}/refresh      reconnect and read the installed version
POST   /v1/tvapp/boxes/{ip}/install      {force?} install or update now (force: even while the app is open)
PATCH  /v1/tvapp/boxes/{ip}              {auto} keep this box updated automatically
DELETE /v1/tvapp/boxes/{ip}              forget the box (the app stays installed on it)
PATCH  /v1/tvapp/tvs/{id}                {status?, profile?, name?, room?, media_entity?}
GET    /v1/tvapp/tvs/{id}/launcher       launcher: setting, what the box did, the apps the TV can open
PUT    /v1/tvapp/tvs/{id}/launcher       {on, person_id?, apps:[packages], guard?} (see hub/tvlauncher.py)
DELETE /v1/tvapp/tvs/{id}                forget a TV (it can ask again)
PUT    /v1/tvapp/kids-categories         {categories: [...]} what a kids' TV shows
PUT    /v1/tvapp/lineup                  replace the channel lineup (systems)

Called by the TV app from the home network. Enroll and config are signed with the
device key. The token exchange is too. Everything after that uses the bearer:
POST   /v1/tv/enroll                     {install_id, name, model?, app_version?, public_key, code?}
GET    /v1/tv/apk/{code}                 home network, the signed APK for a short install code
GET    /v1/tv/update                     bearer, version, sha256 and signer pin
POST   /v1/tv/update/health              bearer, how a silent install went
GET    /v1/tv/apk                        bearer, the signed APK for PackageInstaller
GET    /v1/tv/apps                       bearer, {allowed:[packages]} for this profile (the launcher list when on)
POST   /v1/tv/apps/installed             bearer, {apps:[{package, label}]} the apps this TV can open
POST   /v1/tv/config                     {install_id, ts, signature}  ETag / 304
POST   /v1/tv/token                      {install_id, ts, signature, person_id?} -> bearer
GET    /v1/tv/lineup                     bearer, phones and TVs
GET    /v1/tv/basic                      bearer, the basic cable lineup (locals + networks, numbered)
POST   /v1/tv/state                      bearer, now playing and health
GET    /v1/tv/commands                   bearer, long-poll tv.play / tv.stop
POST   /v1/tv/commands/ack               bearer, {ids}
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import time
from typing import Any

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from ..home import iso
from ..state import Hub
from ..tvapp import TvAppError, clean_ip
from .. import tvfleet, tvlauncher, tvupdate, tvwho
from ..iptvplay import touch
from ..tvremote import allowed_packages
from .deps import Caller, caller, caller_ip, error, hub, need
from ..faults import note

router = APIRouter(prefix="/v1/tvapp", tags=["tvapp"])
tv_router = APIRouter(prefix="/v1/tv", tags=["tvapp"])


def _err(exc: TvAppError):
    return error(exc.status, exc.code, exc.message)


def _log(h: Hub, c: Caller, action: str, target: str | None, outcome: str = "ok") -> None:
    h.db.log(action, outcome, person_id=c.subject.person_id, device_id=c.device.get("id"), target=target, source="app")


@router.get("")
async def overview(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    return h.tv_app.overview()


@router.post("/check")
async def check(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    try:
        await h.tv_app.check()
    except TvAppError as exc:
        raise _err(exc) from None
    return h.tv_app.overview()


@router.post("/boxes")
async def add_box(body: dict[str, Any] = Body(...), c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    try:
        box = await h.tv_app.add_box(str(body.get("ip") or ""), str(body.get("name") or "")[:80] or None,
                                     auto=bool(body.get("auto", True)), profile=str(body.get("profile") or "adult"))
    except TvAppError as exc:
        raise _err(exc) from None
    _log(h, c, "tvapp.add_box", box["ip"])
    return box


@router.post("/boxes/{ip}/refresh")
async def refresh(ip: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    try:
        return await h.tv_app.refresh_box(clean_ip(ip))
    except TvAppError as exc:
        raise _err(exc) from None


@router.post("/boxes/{ip}/install")
async def install(ip: str, body: dict[str, Any] = Body(default={}), c: Caller = Depends(caller),
                  h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    try:
        box = await h.tv_app.install(ip, force=bool(body.get("force")))
    except TvAppError as exc:
        _log(h, c, "tvapp.install", ip, "error")
        raise _err(exc) from None
    _log(h, c, "tvapp.install", ip)
    return box


@router.patch("/boxes/{ip}")
async def set_auto(ip: str, body: dict[str, Any] = Body(...), c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    try:
        return h.tv_app.set_auto(ip, bool(body.get("auto")))
    except TvAppError as exc:
        raise _err(exc) from None


@router.delete("/boxes/{ip}")
async def remove(ip: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    try:
        h.tv_app.remove_box(ip)
    except TvAppError as exc:
        raise _err(exc) from None
    _log(h, c, "tvapp.remove_box", ip)
    return {"ok": True}


@router.patch("/tvs/{install_id}")
async def set_tv(install_id: str, body: dict[str, Any] = Body(...), c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    try:
        extra: dict[str, Any] = {}
        if "room" in body:
            extra["room"] = body.get("room")
        if "media_entity" in body:
            extra["media_entity"] = body.get("media_entity")
        tv = h.tv_app.set_tv(install_id, status=body.get("status"), profile=body.get("profile"),
                             name=str(body.get("name") or "")[:80] or None, **extra)
    except TvAppError as exc:
        raise _err(exc) from None
    _log(h, c, "tvapp.set_tv", install_id)
    return tv


@router.get("/tvs/{install_id}/launcher")
async def get_launcher(install_id: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    tv = h.tv_app.tvs().get(install_id)
    if tv is None:
        raise error(404, "not_found", "No such TV")
    return {**tvlauncher.view(tv), "status": tvlauncher.status(tv), "installed": tvlauncher.installed(tv),
            "box": tvlauncher.box_for(h, tv)}


@router.put("/tvs/{install_id}/launcher")
async def put_launcher(install_id: str, body: dict[str, Any] = Body(...), c: Caller = Depends(caller),
                       h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    try:
        out = tvlauncher.set_launcher(h, install_id, body)
    except tvlauncher.LauncherError as exc:
        raise error(exc.status, "bad_request" if exc.status == 400 else "not_found", exc.message) from None
    _log(h, c, "tvapp.launcher", install_id)
    return out


@router.delete("/tvs/{install_id}")
async def remove_tv(install_id: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    try:
        h.tv_app.remove_tv(install_id)
    except TvAppError as exc:
        raise _err(exc) from None
    _log(h, c, "tvapp.remove_tv", install_id)
    return {"ok": True}


@router.put("/kids-categories")
async def kids_categories(body: dict[str, Any] = Body(...), c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    cats = body.get("categories")
    if not isinstance(cats, list):
        raise error(400, "bad_request", "categories must be a list")
    return {"categories": h.tv_app.set_kids_categories(cats)}


class ChannelIn(BaseModel):
    name: str = Field(max_length=80)
    number: int | None = None
    group: str | None = Field(default=None, max_length=40)
    logo: str | None = Field(default=None, max_length=300)
    kids: bool = False
    hidden: bool = False
    key: str | None = Field(default=None, max_length=140)
    source: str | None = Field(default=None, max_length=40)
    stream_id: str | None = Field(default=None, max_length=80)
    tvg_id: str | None = Field(default=None, max_length=80)
    iptv_org: str | None = Field(default=None, max_length=80)


class LineupIn(BaseModel):
    channels: list[ChannelIn] = Field(max_length=5000)


@router.put("/lineup")
async def put_lineup(body: LineupIn, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Replace the channel lineup every TV and phone reads."""
    need(h, c, "systems")
    try:
        lineup = h.tv_app.set_lineup([row.model_dump() for row in body.channels])
    except TvAppError as exc:
        raise _err(exc) from None
    _log(h, c, "tvapp.lineup", None)
    return lineup


class SetupIn(BaseModel):
    ip: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, max_length=80)
    room: str | None = Field(default=None, max_length=40)
    profile: str = "adult"
    pairing_port: int | None = None
    pairing_code: str | None = Field(default=None, max_length=8)
    home: bool = False
    mode: str = "adb"


class ApproveIn(BaseModel):
    code: str = Field(max_length=8)
    room: str | None = Field(default=None, max_length=40)
    profile: str | None = None


def _with_install_url(request: Request, body: dict[str, Any]) -> dict[str, Any]:
    install = body.get("install")
    if isinstance(install, dict) and install.get("path"):
        install["url"] = str(request.base_url).rstrip("/") + str(install["path"])
    return body


@router.get("/discover")
async def discover(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Android TVs advertising wireless debugging. Empty when none answer; type an address instead."""
    need(h, c, "systems")
    from ..tvsetup import Setup

    return await Setup(h.tv_app).discover()


@router.post("/setup")
async def setup(request: Request, body: SetupIn, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Install Thomas Creek TV. mode adb uses debugging. mode non-adb returns a short download link instead."""
    need(h, c, "systems")
    from ..tvsetup import Setup

    try:
        worker = Setup(h.tv_app)
        if body.mode == "non-adb":
            out = worker.manual(name=body.name, room=body.room, profile=body.profile)
        else:
            if not body.ip:
                raise TvAppError(400, "bad_ip", "Type the TV's address, or set mode to non-adb")
            out = await worker.run(body.ip, name=body.name, room=body.room, profile=body.profile,
                                   pairing_port=body.pairing_port, pairing_code=body.pairing_code, home=body.home,
                                   mode="adb")
    except TvAppError as exc:
        raise _err(exc) from None
    _log(h, c, "tvapp.setup", body.ip or (out.get("install") or {}).get("code"))
    return _with_install_url(request, out)


@router.get("/setup/code/{code}")
async def setup_by_code(code: str, request: Request, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Status for a TV that is installing without debugging."""
    need(h, c, "systems")
    from ..tvsetup import status_of

    box = h.tv_app.boxes().get(f"code:{code.strip().upper()}")
    if box is None:
        raise error(404, "not_found", "That install link has expired")
    return _with_install_url(request, status_of(dict(box, ip=f"code:{code.strip().upper()}")))


@router.post("/approve")
async def approve(body: ApproveIn, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Approve the TV that is showing this code. Nothing is typed on the TV."""
    need(h, c, "systems")
    try:
        tv = h.tv_app.approve_code(body.code, room=body.room, profile=body.profile)
    except TvAppError as exc:
        raise _err(exc) from None
    _log(h, c, "tvapp.approve", tv.get("id") or body.code)
    return tv


@router.get("/setup/{ip}")
async def setup_status(ip: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Where setup is, and the one thing the person may still need to do on the TV."""
    need(h, c, "systems")
    from ..tvsetup import status_of

    try:
        box = h.tv_app.boxes().get(clean_ip(ip))
    except TvAppError as exc:
        raise _err(exc) from None
    if box is None:
        raise error(404, "not_found", "That box isn't on the list")
    return status_of(dict(box, ip=clean_ip(ip)))


@router.post("/setup/{ip}/rollback-home")
async def rollback_home(ip: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Put the previous launcher back. Thomas Creek TV stays installed."""
    need(h, c, "systems")
    from ..tvsetup import Setup

    try:
        return await Setup(h.tv_app).rollback_home(ip)
    except TvAppError as exc:
        raise _err(exc) from None


class InstallIn(BaseModel):
    ips: list[str] = Field(default_factory=list, max_length=50)
    name: str | None = Field(default=None, max_length=80)
    room: str | None = Field(default=None, max_length=40)
    profile: str = "adult"
    home: bool = False
    pairing_code: str | None = Field(default=None, max_length=8)
    pairing_port: int | None = None


@router.get("/fleet")
async def fleet(fresh: bool = False, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Every Android TV in the house, whether it has the app, and the one thing to do next for each."""
    need(h, c, "systems")
    from ..tvinstall import inventory

    return await inventory(h, fresh=fresh, installer=h.tv_installer)


@router.post("/install")
async def install_on(body: InstallIn, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Install on one or more TVs in the background. Poll GET /v1/tvapp/fleet or /v1/tvapp/setup/{ip}."""
    need(h, c, "systems")
    from ..tvinstall import inventory

    if not body.ips:
        raise error(400, "bad_request", "Pick at least one TV")
    if len(body.ips) > 1 and body.pairing_code:
        raise error(400, "bad_request", "A pairing code is for one TV")
    names = {}
    if not body.name:
        names = {row["ip"]: row["name"] for row in (await inventory(h, installer=h.tv_installer))["tvs"]}
    started, problems = [], []
    for ip in body.ips:
        try:
            started.append(await h.tv_installer.start(
                ip, name=body.name or names.get(ip), room=body.room, profile=body.profile, home=body.home,
                pairing_code=body.pairing_code, pairing_port=body.pairing_port))
        except TvAppError as exc:
            problems.append({"ip": ip, "code": exc.code, "message": exc.message})
    if not started and problems:
        raise error(409 if problems[0]["code"] in ("no_adb", "no_build") else 400, problems[0]["code"], problems[0]["message"])
    _log(h, c, "tvapp.install", ",".join(body.ips)[:200])
    return {"started": started, "problems": problems}


@router.post("/update-all")
async def update_all_now(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Send the newest build to every TV that is behind. A TV with the app on screen finishes overnight."""
    need(h, c, "systems")
    from ..tvinstall import inventory
    from .. import tvs as tvs_mod

    page = await inventory(h, installer=h.tv_installer)
    results = []
    for row in page["tvs"]:
        if row["state"] != "update":
            continue
        try:
            if row.get("tv_id"):
                out = await tvs_mod.act(h, row["tv_id"], {"action": "update"}, c.subject.person_id)
                results.append({"ip": row["ip"], "name": row["name"], "ok": bool(out.get("ok")), "message": out.get("message")})
            else:
                await h.tv_installer.start(row["ip"], name=row["name"], profile=row.get("profile") or "adult")
                results.append({"ip": row["ip"], "name": row["name"], "ok": True, "message": "Updating."})
        except (TvAppError, tvs_mod.TvsError) as exc:
            results.append({"ip": row["ip"], "name": row["name"], "ok": False, "message": exc.message})
    _log(h, c, "tvapp.update_all", str(len(results)))
    return {"results": results}


@router.post("/catalog/refresh")
async def refresh_catalog(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Download the provider's channels, guide, series and movies again."""
    need(h, c, "systems")
    try:
        await h.tv_catalog.refresh()
    except TvAppError as exc:
        raise _err(exc) from None
    _log(h, c, "tvapp.catalog", None)
    return h.tv_catalog.summary()


def _home_only(request: Request, h: Hub) -> str:
    ip = caller_ip(request, h)
    if not h.is_home(ip) or ip is None:
        raise error(403, "not_home", "The TV app talks to the hub only on the home network")
    return ip


@tv_router.post("/enroll")
async def tv_enroll(request: Request, body: dict[str, Any] = Body(...), h: Hub = Depends(hub)) -> dict[str, Any]:
    ip = _home_only(request, h)
    try:
        return await h.tv_app.enroll(ip, str(body.get("install_id") or ""), str(body.get("name") or ""),
                                     body.get("model"), body.get("app_version"), str(body.get("public_key") or ""),
                                     str(body.get("code") or "") or None)
    except TvAppError as exc:
        raise _err(exc) from None


@tv_router.get("/apk/{code}")
async def apk_by_code(code: str, request: Request, h: Hub = Depends(hub)) -> FileResponse:
    """The signed APK, for Downloader or a browser on the home network. The code expires."""
    _home_only(request, h)
    if h.tv_app.install_link(code) is None:
        raise error(404, "not_found", "That install link has expired")
    try:
        path = h.tv_app.apk_file()
    except TvAppError as exc:
        raise _err(exc) from None
    return FileResponse(path, media_type="application/vnd.android.package-archive", filename=path.name)


@tv_router.get("/apk")
async def apk_for_tv(request: Request, version_code: int | None = None, c: Caller = Depends(caller),
                     h: Hub = Depends(hub)) -> FileResponse:
    """The signed APK for a TV that already has a token, so it can hand the file to PackageInstaller.

    `version_code` asks for one stored build (a rollout pins one); without it, the latest.
    """
    _home_only(request, h)
    if not c.subject.tv:
        raise error(403, "forbidden", "The TV app downloads its own update")
    if version_code is not None:
        pinned = h.tv_app.apk_path(version_code)
        if not pinned.is_file():
            raise error(404, "not_found", "The hub doesn't have that TV app build")
        return FileResponse(pinned, media_type="application/vnd.android.package-archive", filename=pinned.name)
    try:
        path = h.tv_app.apk_file()
    except TvAppError as exc:
        raise _err(exc) from None
    return FileResponse(path, media_type="application/vnd.android.package-archive", filename=path.name)


@tv_router.get("/apps")
async def tv_apps(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Packages this TV may put on its home screen. Kids get the kid apps; adults get the household catalog."""
    _own_tv(c)
    tv = h.tv_app.tvs().get(c.subject.tv_id or "") or {}
    pinned = tvlauncher.allowed(tv)
    if pinned is not None:
        return {"allowed": pinned}
    kids = tv.get("profile") == "kids" or c.subject.is_child_like
    usual = allowed_packages(kids=kids)
    # An app put on this TV through the hub shows on its home screen too; on a kids' TV the launcher picker decides.
    added = [] if kids else h.tv_apps.packages_on(c.subject.tv_id or "")
    return {"allowed": usual + [p for p in added if p not in usual]}


@tv_router.post("/apps/installed")
async def tv_apps_installed(body: dict[str, Any] = Body(...), c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """The apps this TV can open, with their names, for the launcher picker on the admin page."""
    install_id = _own_tv(c)
    try:
        return tvlauncher.save_installed(h, install_id, body.get("apps"))
    except tvlauncher.LauncherError as exc:
        raise error(exc.status, "bad_request" if exc.status == 400 else "not_found", exc.message) from None


@tv_router.get("/update")
async def tv_update(request: Request, current: str | None = None, c: Caller = Depends(caller),
                    h: Hub = Depends(hub)) -> dict[str, Any]:
    """Version, sha256 and signer pin for the APK at GET /v1/tv/apk. The TV checks both before installing."""
    _home_only(request, h)
    if not c.subject.tv:
        raise error(403, "forbidden", "The TV app reads its own update")
    try:
        pinned = tvfleet.offered_version(h, c.subject.tv_id or "")
        body = tvupdate.manifest(h.tv_app, current) if pinned is None else tvfleet.manifest_for(h, pinned, current)
        if body.get("silent") and (h.tv_app.tvs().get(c.subject.tv_id or "") or {}).get("updates_off"):
            body["silent"] = False  # the TV offers it instead of installing it by itself
        return body
    except TvAppError as exc:
        raise _err(exc) from None
    except tvfleet.FleetError as exc:
        raise error(exc.status, "not_found", exc.message) from None


@tv_router.post("/update/health")
async def tv_update_health(request: Request, body: dict[str, Any] = Body(...), c: Caller = Depends(caller),
                           h: Hub = Depends(hub)) -> dict[str, Any]:
    """How the silent install went. Stored for the admin view. No one is notified."""
    _home_only(request, h)
    if not c.subject.tv or not c.subject.tv_id:
        raise error(403, "forbidden", "The TV app reports its own update")
    try:
        tvupdate.record(h.tv_app, c.subject.tv_id, body)
        tvfleet.note_health(h, c.subject.tv_id, body)
    except TvAppError as exc:
        raise _err(exc) from None
    return {"ok": True}


@tv_router.post("/config")
async def tv_config(request: Request, body: dict[str, Any] = Body(...), h: Hub = Depends(hub)) -> Response:
    """Signed config. Send If-None-Match to get 304 when nothing the TV caches has changed."""
    ip = _home_only(request, h)
    try:
        ts = int(body.get("ts") or 0)
    except (TypeError, ValueError):
        raise error(400, "bad_request", "ts must be unix seconds") from None
    try:
        caps = [str(cap)[:32] for cap in (body.get("caps") or [])[:16]] if isinstance(body.get("caps"), list) else []
        payload = h.tv_app.config_for(str(body.get("install_id") or ""), ts, str(body.get("signature") or ""), ip,
                                      caps=caps)
    except TvAppError as exc:
        raise _err(exc) from None
    return _cached(request, payload)


class TokenIn(BaseModel):
    install_id: str = Field(max_length=64)
    ts: int
    signature: str = Field(max_length=200)
    person_id: str | None = Field(default=None, max_length=40)


@tv_router.post("/token")
async def tv_token(request: Request, body: TokenIn, h: Hub = Depends(hub)) -> dict[str, Any]:
    """Exchange the TV's device-key signature for a short-lived bearer.

    The signature covers `tvtoken:<install_id>:<ts>` or, when narrowing to a
    person, `tvtoken:<install_id>:<ts>:<person_id>`. The same timestamp cannot
    be reused. The bearer lasts as long as a phone token and never carries a
    biometric key, so locks, the garage and cameras stay refused.
    """
    ip = _home_only(request, h)
    try:
        subject, device, fingerprint = h.tv_app.begin_token(
            body.install_id, body.ts, body.signature, body.person_id, ip)
    except TvAppError as exc:
        raise _err(exc) from None
    access, exp = h.tokens.issue(device["id"], subject.person_id, subject.role, extra={
        "kind": "tv", "tv": body.install_id, "key": fingerprint,
    })
    person = h.db.person(subject.person_id)
    return {
        "access_token": access,
        "token_type": "bearer",
        "expires_at": iso(exp),
        "expires_in": max(0, int(exp - time.time())),
        "role": subject.role,
        "profile": h.tv_app.tvs().get(body.install_id, {}).get("profile"),
        "room": (subject.areas or subject.shared_areas or [None])[0],
        "person": _person(person),
        "capabilities": h.policy.capabilities_for(subject),
        "tv": {"id": body.install_id, "name": device["name"]},
    }


class PlayingIn(BaseModel):
    channel_key: str | None = Field(default=None, max_length=140)
    title: str | None = Field(default=None, max_length=120)
    name: str | None = Field(default=None, max_length=80)
    number: int | None = None
    # Where the show is, so another room can start at the same second. The ids are optional:
    # a channel needs channel_key, a film needs movie_id, an episode needs episode_id.
    position_s: float | None = None
    kind: str | None = Field(default=None, max_length=20)
    movie_id: str | None = Field(default=None, max_length=80)
    series_id: str | None = Field(default=None, max_length=80)
    episode_id: str | None = Field(default=None, max_length=80)
    start: str | int | float | None = None
    # Length of a film or episode, from the player, so Continue watching can show how far it got.
    duration_s: float | None = None
    paused: bool | None = None
    # What the player can switch to: [{id, name, detail?, on}] (tvapp_common._play_tracks), for a remote elsewhere.
    tracks: list[dict[str, Any]] | None = Field(default=None, max_length=200)


class HealthIn(BaseModel):
    app_version: str | None = Field(default=None, max_length=40)
    profile: str | None = Field(default=None, max_length=20)
    epg_age_s: int | None = None
    last_error: str | None = Field(default=None, max_length=300)
    home_crashes: int | None = None
    # A launcher TV: whether its Home-button guard is on (hub/tvlauncher.guard_off)
    launcher_guard: bool | None = None
    # Home presses that ended on the TV's own home screen since the app started (hub/tvlauncher.setup)
    launcher_home_missed: int | None = None
    # What the TV has set up for the launcher itself: {home, guard, usage, overlay, repair, restricted, fire_tv, sdk}
    launcher_setup: dict[str, Any] | None = None
    # Android's exit history for the app: [{at, reason, description?, pss_mb?, foreground?}] (hub/tvweek.py)
    exits: list[dict[str, Any]] | None = None


class StateIn(BaseModel):
    playing: PlayingIn | None = None
    foreground: bool = True
    health: HealthIn | None = None
    command_id: str | None = Field(default=None, max_length=48)
    command_ok: bool | None = None
    command_observed: bool = False  # only after playback, never on delivery
    command_error: str | None = Field(default=None, max_length=300)
    # Who is watching, when someone picked themselves on the TV. History and Continue watching follow them.
    person_id: str | None = Field(default=None, max_length=40)


@tv_router.post("/state")
async def tv_state(body: StateIn, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Now playing and a health heartbeat. Phones see a `tv` event."""
    install_id = _own_tv(c)
    try:
        tvwho.refresh(h, install_id, body.person_id)
        version_before = (h.tv_app.tvs().get(install_id) or {}).get("app_version")
        data = h.tv_app.record_state(install_id, body.model_dump(exclude_unset=True))
        from .. import tvhandoff

        await tvhandoff.finish(h, install_id)
        from .. import tvlauncher

        if not tvlauncher.after_install(h, install_id, version_before) and body.health is not None:
            tvlauncher.guard_off(h, install_id, body.health.launcher_guard)
        from .. import tvscreensaver

        tvscreensaver.after_install(h, install_id, version_before)
        data["watching"] = tvwho.current(h, install_id)
        if body.playing is not None:
            # Only a TV that is playing keeps its login; one that stopped frees it after iptvplay.IDLE_S.
            touch(h, install_id)
    except TvAppError as exc:
        raise _err(exc) from None
    h.bus.publish({"type": "tv", "data": data})
    from .. import nowplaying_live

    nowplaying_live.kick(h)  # the Now playing Live Activity on the phones (#204)
    crashes = body.health.home_crashes if body.health else None
    if crashes is not None and crashes >= 2:
        from ..tvsetup import Setup

        ip = (h.tv_app.tvs().get(install_id) or {}).get("ip")
        try:
            await Setup(h.tv_app).note_crashes(ip, crashes)
        except TvAppError:
            pass
    return {"ok": True}


@tv_router.get("/lineup")
async def tv_lineup(request: Request, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    """Channels with stable keys. A child, a guest and a kids' TV only get kids' channels."""
    if not (h.policy.has(c.subject, "media.all") or h.policy.has(c.subject, "media.own_tv")):
        raise error(403, "forbidden", "Not available", ask_parent=c.subject.is_child_like)
    started = time.monotonic()
    kids = c.subject.is_child_like
    # Off the event loop: a changed catalog, edit or canonical map rebuilds 17k rows (seconds), which held every
    # other call on the hub (4.7 s stall on the live hub after a start, Nov 19 2026).
    encoded = await asyncio.to_thread(_lineup_reply, h, kids)
    if encoded is not None:
        return _send(request, encoded, started)
    lineup = h.tv_app.public_lineup(kids_only=kids)
    h.source_health.annotate(lineup.get("channels") or [])
    return _cached(request, lineup)


def _lineup_reply(h: Hub, kids: bool) -> _Encoded | None:
    """The encoded lineup, kept per lineup and health change: building, hashing and packing 17k rows took
    seconds a call. A changed lineup or a new play report makes a new one. None before the catalog exists."""
    stamp = h.tv_catalog.lineup_stamp(kids)
    if stamp is None:
        return None
    from ..channelhealth import KV as HEALTH_KV
    from .. import tvlive
    key = ("lineup", stamp, h.db.kv_stamp(HEALTH_KV), h.db.kv_stamp(tvlive.GENRE_KV))
    replies: dict[bool, tuple[Any, _Encoded]] = h.tv_catalog.replies
    reply = replies.get(kids)
    if reply is None or reply[0] != key:
        lineup = h.tv_catalog.lineup(kids_only=kids) or {"version": 0, "channels": []}
        h.source_health.annotate(lineup.get("channels") or [])
        # Each channel's genre (optional): the TVs' Live TV genres come from here, not their own regexes.
        tvlive.annotate(lineup.get("channels") or [], tvlive.learned(h.db))
        reply = replies[kids] = (key, _encoded(lineup))
    return reply[1]


@tv_router.get("/basic")
async def tv_basic(request: Request, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    """The basic cable lineup: the home market's locals and one copy of each standard network, numbered."""
    if not (h.policy.has(c.subject, "media.all") or h.policy.has(c.subject, "media.own_tv")):
        raise error(403, "forbidden", "Not available", ask_parent=c.subject.is_child_like)
    from .. import tvbasic

    lat, lon, market = (request.query_params.get(k) for k in ("lat", "lon", "market"))
    home: tuple[float, float] | None = None
    if market:
        # A place picked by name (the phone's Locals search): the market's own centre.
        found = next((m for m in tvbasic.MARKETS if m[0].casefold() == market.strip().casefold()), None)
        if found is None:
            raise error(404, "not_found", "That market isn't in the list. Search for a nearby city.")
        home = (found[1], found[2])
    elif lat and lon:
        # A phone away from home: where it is now (or a point picked on a map), rounded to about 1 km.
        try:
            home = (round(float(lat), 2), round(float(lon), 2))
        except ValueError:
            raise error(400, "bad_params", "lat and lon are numbers") from None
        if not (-90 <= home[0] <= 90 and -180 <= home[1] <= 180):
            raise error(400, "bad_params", "lat and lon are out of range")
    else:
        try:
            home = await h.smart.weather._location()
        except Exception as exc:  # noqa: BLE001  the lineup falls back to no home market
            note("basic lineup: house location", exc)
            home = None
    body = await asyncio.to_thread(h.tv_catalog.basic, home) or {"version": 0, "market": None, "channels": []}
    return _cached(request, body)


@tv_router.get("/markets")
async def tv_markets(q: str | None = None, lat: float | None = None, lon: float | None = None,
                     c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Places with local stations, for the phone's Locals search and map: [{name, lat, lon, km?, locals}].

    `q` filters by name; `lat`/`lon` sorts by distance. `locals` is how many local stations the provider has
    there, so places the provider doesn't carry can be greyed out."""
    from .. import tvbasic

    if not (h.policy.has(c.subject, "media.all") or h.policy.has(c.subject, "media.own_tv")):
        raise error(403, "forbidden", "Not available", ask_parent=c.subject.is_child_like)
    counts = await asyncio.to_thread(h.tv_catalog.market_counts)  # a first call per snapshot reads every channel
    out = []
    word = (q or "").strip().casefold()
    for name, mlat, mlon, _pattern in tvbasic.MARKETS:
        if word and word not in name.casefold():
            continue
        row: dict[str, Any] = {"name": name, "lat": mlat, "lon": mlon, "locals": counts.get(name, 0)}
        if lat is not None and lon is not None:
            row["km"] = round(tvbasic.distance_km((lat, lon), (mlat, mlon)))
        out.append(row)
    out.sort(key=lambda r: (r.get("km", 0), -r["locals"], r["name"]))
    return {"markets": out}


@tv_router.get("/groups")
async def tv_groups(request: Request, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    """Live TV categories by country, then kind (sports, news, kids...), with clean labels and counts.
    The home country (United States) comes first. Kids get only their own channels' groups."""
    if not (h.policy.has(c.subject, "media.all") or h.policy.has(c.subject, "media.own_tv")):
        raise error(403, "forbidden", "Not available", ask_parent=c.subject.is_child_like)
    started = time.monotonic()
    body = await asyncio.to_thread(h.tv_catalog.groups, kids_only=c.subject.is_child_like)  # may build the lineup
    return _cached(request, body, started)


@tv_router.get("/commands")
async def tv_commands(c: Caller = Depends(caller), h: Hub = Depends(hub), timeout: float = 20) -> dict[str, Any]:
    """Long-poll for tv.play and tv.stop. The same commands also arrive as SSE `tv_command`."""
    install_id = _own_tv(c)
    wait = min(25.0, max(0.0, timeout))
    return {"commands": await h.tv_app.wait_commands(install_id, wait)}


class AckIn(BaseModel):
    ids: list[str] = Field(default_factory=list, max_length=20)


@tv_router.post("/commands/ack")
async def tv_commands_ack(body: AckIn, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Drop commands the TV has applied. Unacked commands stay until they expire (2 minutes)."""
    install_id = _own_tv(c)
    acked = h.tv_app.ack_commands(install_id, body.ids)
    from .. import tvhandoff

    await tvhandoff.finish(h, install_id)  # a move that needs the first TV's login frees it before this TV asks for one
    return {"ok": True, "acked": acked}


def _own_tv(c: Caller) -> str:
    if not c.subject.tv or not c.subject.tv_id:
        raise error(403, "not_a_tv", "This call is for a TV")
    return c.subject.tv_id


def _person(person: dict[str, Any] | None) -> dict[str, Any] | None:
    if person is None:
        return None
    return {"id": person["id"], "name": person["name"], "role": person["role"],
            "ui_style": person.get("ui_style") or ("kid" if person["role"] == "child" else "standard")}


def _etag(body: dict[str, Any]) -> str:
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return '"' + hashlib.sha256(raw).hexdigest()[:20] + '"'


_GZIP_FROM = 32 * 1024


class _Encoded:
    """A reply body packed once: its ETag, JSON bytes and (for a large one) gzip bytes."""

    def __init__(self, tag: str, raw: bytes, packed: bytes | None):
        self.tag, self.raw, self.packed = tag, raw, packed


def _encoded(body: dict[str, Any]) -> _Encoded:
    raw = json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    packed = gzip.compress(raw, compresslevel=5) if len(raw) >= _GZIP_FROM else None
    return _Encoded(_etag(body), raw, packed)


def _send(request: Request, body: _Encoded, started: float | None = None) -> Response:
    headers = {"ETag": body.tag, "Cache-Control": "private, no-cache", "Vary": "Accept-Encoding"}
    if started is not None:
        # How long the hub spent on the reply, so a slow screen can be told from a slow network.
        headers["Server-Timing"] = f"app;dur={(time.monotonic() - started) * 1000:.0f}"
    if request.headers.get("if-none-match") == body.tag:
        return Response(status_code=304, headers=headers)
    if body.packed is not None and "gzip" in request.headers.get("accept-encoding", "").lower():
        return Response(body.packed, media_type="application/json", headers={**headers, "Content-Encoding": "gzip"})
    return Response(body.raw, media_type="application/json", headers=headers)


def _cached(request: Request, body: dict[str, Any], started: float | None = None) -> Response:
    """A body the TVs keep: an ETag (304 while unchanged) and gzip for a large one (the full lineup is ~4 MB)."""
    tag = _etag(body)
    headers = {"ETag": tag, "Cache-Control": "private, no-cache", "Vary": "Accept-Encoding"}
    if started is not None:
        headers["Server-Timing"] = f"app;dur={(time.monotonic() - started) * 1000:.0f}"
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers=headers)
    raw = json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(raw) >= _GZIP_FROM and "gzip" in request.headers.get("accept-encoding", "").lower():
        return Response(gzip.compress(raw, compresslevel=5), media_type="application/json",
                        headers={**headers, "Content-Encoding": "gzip"})
    return Response(raw, media_type="application/json", headers=headers)
