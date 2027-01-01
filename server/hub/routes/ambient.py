"""Idle screen for a TV: a seasonal scene, and the widgets around it."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Body, Depends
from fastapi.responses import FileResponse, Response

from ..adapters.base import AdapterError
from ..ambient_schedule import ScheduleError
from ..ambient_scenes import SceneError
from ..state import Hub
from .deps import Caller, caller, error, hub

router = APIRouter(prefix="/v1/ambient", tags=["tv"])


def _see(h: Hub, c: Caller) -> None:
    if c.subject.role in ("pending", "guest"):
        raise error(403, "forbidden", "Not available")
    if not (h.policy.has(c.subject, "media.all") or h.policy.has(c.subject, "media.own_tv") or c.subject.tv):
        raise error(403, "forbidden", "Not available")


@router.get("")
async def ambient(device: str | None = None, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """The scene for today, plus weather, the day, a few cameras and whatever art is already cached."""
    _see(h, c)
    # The art walks the whole guide for what is on now: in a worker thread, so other calls are not held up.
    return await asyncio.to_thread(h.ambient.view, device)


@router.get("/library")
async def library(device: str | None = None, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """The eight scenes, so the phone can pin one or point it at a channel."""
    _see(h, c)
    return h.ambient.library(device)


@router.put("")
async def update(body: dict[str, Any], c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    if c.subject.role != "admin":
        raise error(403, "forbidden", "Only Dylan can change this")
    return h.ambient.update(body)


PARENTS = ("admin", "adult")


def _parent(c: Caller) -> None:
    if c.subject.tv or c.subject.role not in PARENTS:
        raise error(403, "forbidden", "Ask a grown-up to change the scenes", ask_parent=True)


def _scene_error(exc: SceneError | ScheduleError) -> Exception:
    return error(exc.status, exc.code, exc.message)


def _kids_tv(h: Hub, c: Caller) -> bool:
    return bool(c.subject.tv and (h.tv_app.tvs().get(c.subject.tv_id or "") or {}).get("profile") == "kids")


def _whose(h: Hub, c: Caller, person: str | None) -> tuple[str | None, bool]:
    """Whose favorites these are, and whether the answer is kids-only.

    A TV names who is watching (`person`); with nobody named the favorites are the TV's own. A kids' TV only
    ever names a child. A phone's favorites are its person's; a grown-up's phone may name one of the children
    (only ever narrowing), as everywhere else."""
    from ..tvapp import _household as household

    s = c.subject
    child = s.is_child_like or s.role == "child" or _kids_tv(h, c)
    if s.tv:
        found = next((p for p in household(h.db) if p["id"] == person), None) if person else None
        if found is None:
            return (f"tv:{s.tv_id}" if s.tv_id else None), child
        if _kids_tv(h, c) and found.get("role") != "child":
            return f"tv:{s.tv_id}", True
        return f"person:{found['id']}", child or found.get("role") == "child"
    if person and person != s.person_id:
        from .tvguide import watcher

        pid, kids = watcher(h, c, person)
        return (f"person:{pid}" if pid else None), kids
    return (f"person:{s.person_id}" if s.person_id else None), child


@router.get("/scenes")
async def scenes(device: str | None = None, person: str | None = None, c: Caller = Depends(caller),
                 h: Hub = Depends(hub)) -> dict[str, Any]:
    """The Ambiance section: favorites (`person`'s, or the TV's own), the hub's shelves for the moment (AI),
    then every category with the season's first, and this TV's idle settings.

    Each scene has `stream_url` when the hub saved a clip the TV can loop, and always `youtube_url`, which a TV
    opens in the YouTube app otherwise. A press on an unsaved scene should also POST `/scenes/{id}/save`.
    """
    _see(h, c)
    owner, child = _whose(h, c, person)
    out = h.ambient.scenes.page(device, child, c.subject.role in PARENTS and not c.subject.tv, h.ambient._now(None),
                                owner=owner)
    out["can_search"] = out["can_search"] and not child
    out["can_schedule"] = c.subject.role in PARENTS and not c.subject.tv
    return out


@router.get("/categories")
async def categories(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _see(h, c)
    return {"categories": [{"id": row["id"], "title": row["title"]} for row in h.ambient.scenes.offered()]}


@router.get("/search")
async def search(q: str, person: str | None = None, long: bool = False, c: Caller = Depends(caller),
                 h: Hub = Depends(hub)) -> dict[str, Any]:
    """Find a scene. A grown-up (phone or TV) searches YouTube; a pasted link finds that one video; `long`
    keeps only videos of 15 minutes and more. A child or a kids' TV searches only the hub's own lists."""
    _see(h, c)
    owner, child = _whose(h, c, person)
    if not h.youtube.enabled and not child:
        raise error(404, "not_found", "YouTube is turned off on the hub")
    items = await h.ambient.scenes.search(q, child=child, long_only=long)
    stars = h.ambient.scenes.favorite_ids(owner)
    for item in items:
        if item["id"] in stars:
            item["favorite"] = True
    return {"q": q[:100], "items": items, "catalog_only": child}


@router.get("/favorites")
async def favorites(person: str | None = None, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """This person's (or this TV's) favorite scenes, newest first."""
    _see(h, c)
    owner, _ = _whose(h, c, person)
    return {"items": h.ambient.scenes.favorites(owner)}


@router.put("/favorites/{video_id}")
async def add_favorite(video_id: str, person: str | None = None, c: Caller = Depends(caller),
                       h: Hub = Depends(hub)) -> dict[str, Any]:
    """Star a scene: it goes first on this person's Ambiance, its clip is saved, and the hub's AI plans
    the next shelves with it in mind."""
    _see(h, c)
    owner, child = _whose(h, c, person)
    if owner is None:
        raise error(400, "no_person", "Pick who is watching first")
    try:
        item = await h.ambient.scenes.set_favorite(owner, video_id, True, child=child)
    except SceneError as exc:
        raise _scene_error(exc) from None
    h.db.log("ambient.favorite", "ok", person_id=c.subject.person_id, target=video_id,
             source="tv" if c.subject.tv else "app")
    return item


@router.delete("/favorites/{video_id}")
async def remove_favorite(video_id: str, person: str | None = None, c: Caller = Depends(caller),
                          h: Hub = Depends(hub)) -> dict[str, Any]:
    _see(h, c)
    owner, child = _whose(h, c, person)
    if owner is None:
        raise error(400, "no_person", "Pick who is watching first")
    try:
        return await h.ambient.scenes.set_favorite(owner, video_id, False, child=child)
    except SceneError as exc:
        raise _scene_error(exc) from None


@router.post("/refresh")
async def refresh(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Plan the shelves again now (a grown-up's phone or the web page)."""
    _see(h, c)
    _parent(c)
    filled = await h.ambient.scenes.refresh_ai(force=True)
    return {"filled": filled, "planned_by": (h.ambient.scenes._saved().get("ai") or {}).get("by")}


# -- schedules ------------------------------------------------------------------------------------------------------

@router.get("/schedules")
async def schedules(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Times the hub turns TVs on and starts a scene. Grown-ups only."""
    _see(h, c)
    _parent(c)
    tvs = [{"id": i, "name": t.get("name") or i, "profile": t.get("profile")}
           for i, t in h.tv_app.tvs().items() if t.get("status") == "approved"]
    return {"items": h.ambient.schedules.rows(), "tvs": tvs, "scenes": ["season", "favorites", "shuffle"]}


@router.post("/schedules")
async def add_schedule(body: dict[str, Any] = Body(...), c: Caller = Depends(caller),
                       h: Hub = Depends(hub)) -> dict[str, Any]:
    """{"name","tvs":[ids],"days":[0-6, Monday 0],"at":"HH:MM","until"?,"scene","power_on","power_off","enabled"}"""
    _see(h, c)
    _parent(c)
    try:
        row = h.ambient.schedules.save(body if isinstance(body, dict) else {}, who=c.subject.person_id)
    except ScheduleError as exc:
        raise _scene_error(exc) from None
    h.db.log("ambient.schedule_add", "ok", person_id=c.subject.person_id, target=row["id"], source="app")
    return row


@router.put("/schedules/{sid}")
async def edit_schedule(sid: str, body: dict[str, Any] = Body(...), c: Caller = Depends(caller),
                        h: Hub = Depends(hub)) -> dict[str, Any]:
    _see(h, c)
    _parent(c)
    try:
        return h.ambient.schedules.save(body if isinstance(body, dict) else {}, sid, who=c.subject.person_id)
    except ScheduleError as exc:
        raise _scene_error(exc) from None


@router.delete("/schedules/{sid}")
async def delete_schedule(sid: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    _see(h, c)
    _parent(c)
    try:
        h.ambient.schedules.delete(sid)
    except ScheduleError as exc:
        raise _scene_error(exc) from None
    h.db.log("ambient.schedule_remove", "ok", person_id=c.subject.person_id, target=sid, source="app")
    return {"ok": True}


@router.post("/schedules/{sid}/run")
async def run_schedule(sid: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Start it now, to try it: power, app and scene on each TV, with what happened per TV."""
    _see(h, c)
    _parent(c)
    try:
        row = h.ambient.schedules.get(sid)
    except ScheduleError as exc:
        raise _scene_error(exc) from None
    return await h.ambient.schedules.run(row, who="app")


@router.post("/scenes")
async def add_scene(body: dict[str, Any] = Body(...), c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Put a YouTube video in a category: {"video": link or id, "category": id, "title"?}. Its clip is saved."""
    _see(h, c)
    _parent(c)
    try:
        item = await h.ambient.scenes.add(str(body.get("video") or ""), str(body.get("category") or ""),
                                          c.subject.person_id, body.get("title") if isinstance(body.get("title"), str) else None)
    except SceneError as exc:
        raise _scene_error(exc) from None
    h.db.log("ambient.add", "ok", person_id=c.subject.person_id, target=item.get("id"), source="app")
    return item


@router.delete("/scenes/{video_id}")
async def remove_scene(video_id: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Take a scene out of the list, for good (a suggestion doesn't come back)."""
    _see(h, c)
    _parent(c)
    try:
        h.ambient.scenes.remove(video_id)
    except SceneError as exc:
        raise _scene_error(exc) from None
    h.db.log("ambient.remove", "ok", person_id=c.subject.person_id, target=video_id, source="app")
    return {"ok": True}


@router.post("/scenes/{video_id}/save")
async def save_scene(video_id: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Someone pressed a scene that isn't saved yet: save its clip so it loops here next time."""
    _see(h, c)
    item = h.ambient.scenes.item(video_id)
    if item is None:
        raise error(404, "gone", "That scene isn't in the list any more.")
    state = h.ambient.scenes.want(video_id)
    messages = {
        "ready": "It's ready on the hub.",
        "queued": "The hub is saving it; it will play here in a few minutes.",
        "saving": "The hub is saving it now.",
        "failed": "YouTube didn't give it to the hub, so it opens in the YouTube app.",
        "online": "It opens in the YouTube app.",
    }
    return {"state": state, "message": messages.get(state, "")}


@router.put("/idle")
async def set_idle(body: dict[str, Any] = Body(...), c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Idle screen: {"enabled"?, "after_min"?, "sound"?, "choice"?: "season"|"shuffle"|video id, "screensaver"?,
    "device"?, "reset"?}. `screensaver`: an Android TV also uses ambiance as its own screen saver (tvscreensaver)."""
    _see(h, c)
    _parent(c)
    body = body if isinstance(body, dict) else {}
    try:
        settings = h.ambient.scenes.set_idle(body)
    except SceneError as exc:
        raise _scene_error(exc) from None
    from .. import tvscreensaver

    device = body.get("device")
    if isinstance(device, str) and device.strip() in h.tv_app.tvs():
        tvscreensaver.start(h, device.strip())
    elif not device:
        tvscreensaver.start_all(h)
    return settings


@router.get("/videos/{name}")
async def clip(name: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> FileResponse:
    """A saved scene clip. Range requests work, so both TVs can seek and loop."""
    _see(h, c)
    vid = name.removesuffix(".mp4")
    path = h.ambient.scenes.file(vid)
    if path is None:
        raise error(404, "gone", "That scene isn't saved on the hub yet; open it in YouTube.")
    h.ambient.scenes.played(vid)
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "private, max-age=86400"})


@router.get("/pictures/{name}")
async def picture(name: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> FileResponse:
    _see(h, c)
    path = h.ambient.scenes.picture(name.removesuffix(".jpg"))
    if path is None:
        raise error(404, "gone", "No picture")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=604800"})


@router.get("/cameras/{name}.jpg")
async def camera(name: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> Response:
    """A camera still for the idle screen. The TV uses its own sign-in."""
    _see(h, c)
    if not name.replace("_", "").isalnum():
        raise error(404, "gone", "That camera isn't on the screen")
    try:
        if h.frigate.enabled:
            data = await h.frigate.latest_jpg(name)
        else:
            data = await h.ha.camera_proxy(f"camera.{name}")
    except AdapterError:
        raise error(404, "gone", "That camera didn't answer") from None
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=30"})
