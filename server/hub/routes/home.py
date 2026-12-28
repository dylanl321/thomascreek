"""Snapshot, live events and actions."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from ..actions import ActionError
from ..events import sse
from ..policy import Subject
from ..state import Hub
from .deps import Caller, caller, error, hub, require_confirm

# What a TV subscription is allowed to receive. Anything else (cameras, printers,
# other people's now-playing) is dropped. Doorbell and house alerts arrive as inbox.
_TV_EVENTS = frozenset({"device", "status", "inbox", "tv_command", "tv_remote", "tv_tune", "tv_manage", "snapshot", "home_alert", "home_alert_end", "bedtime", "explore", "dvr_update", "config_changed", "tv_watching", "house_mode"})
_TV_ALERTS = frozenset({"house", "kitchen", "weather", "doors"})

router = APIRouter(prefix="/v1", tags=["home"])


@router.get("/home")
async def home(response: Response, plan: str | None = None, c: Caller = Depends(caller),
               h: Hub = Depends(hub)) -> dict[str, Any]:
    """`?plan=open` comes from the app's Home screen: only then may the house brain re-plan the layout.
    Widgets, Siri and the assistant get the last plan without starting a model call. `Server-Timing` names
    each part's milliseconds."""
    timing: dict[str, float] = {}
    # Off the event loop: built here it held every other call for 1 to 2 s on the live hub (Dec 6 2026).
    snap = await asyncio.to_thread(h.home.snapshot, c.subject, open_home=plan == "open", timing=timing)
    response.headers["Server-Timing"] = ", ".join(f"{name};dur={ms}" for name, ms in timing.items())
    return snap


def _bedtime_data(ev: dict[str, Any]) -> dict[str, Any]:
    data = ev.get("data") or {}
    out: dict[str, Any] = {"state": data.get("state"), "profile": data.get("profile")}
    if data.get("minutes_left") is not None:
        out["minutes_left"] = data["minutes_left"]
    for key in ("phase", "name", "wake_label"):  # kidbedtime (Dec 2026): optional, older apps ignore them
        if data.get(key):
            out[key] = data[key]
    return out


def shape_event(h: Hub, s: Subject, ev: dict[str, Any]) -> dict[str, Any] | None:
    """What this caller may see of one bus event. None drops it."""
    if s.tv:
        return _shape_for_tv(h, s, ev)
    if ev.get("type") in ("tv_command", "tv_remote", "tv_tune", "tv_manage", "config_changed", "tv_watching"):
        return None
    if ev.get("type") in ("home_alert", "home_alert_end"):
        if (ev.get("data") or {}).get("kind") == "timer":
            return None  # Phones receive timer notices only through their opted-in inbox.
        # Door camera alerts are grown-up media; a child's phone gets one only when kids are switched on.
        if s.role in ("pending", "guest"):
            return None
        if s.is_child_like and not h.home_alerts.shows_on(True):
            return None
        return ev
    if ev.get("type") == "camera_event":
        # What a camera saw, and the links to its pictures, only for who may see that camera.
        return ev if (ev.get("data") or {}).get("camera") in h.camera_sense.allowed_cameras(s) else None
    if ev.get("type") == "explore":
        if s.role in ("pending", "guest"):
            return None
        if s.is_child_like and (ev.get("data") or {}).get("profile") not in (None, "kids"):
            return None
        return ev
    if ev.get("type") == "house_mode" and s.role in ("pending", "guest"):
        return None  # "Everyone's out" is not a guest's to know (hub/housemode.py)
    if ev.get("type") in ("tv_pair", "pipeline"):
        if s.role != "admin":
            return None
        return ev
    if ev.get("type") == "bedtime" and (ev.get("data") or {}).get("state"):
        if (ev.get("data") or {}).get("install_id"):
            return None  # one kids' TV's own state; phones follow the house's kids' profile
        if s.role in ("pending", "guest"):
            return None
        return {"type": "bedtime", "data": _bedtime_data(ev)}
    if ev.get("type") == "dvr_update":
        return _dvr_event(s, ev)
    if ev.get("type") == "tv":
        return _shape_tv_watching(h, s, ev)
    if ev.get("type") == "device":
        device = h.home.device(ev["entity_id"], s)
        return {"type": "device", "data": device} if device else None
    if ev.get("type") == "status":
        return {"type": "status", "data": h.home.status(s, [])}
    if ev.get("type") == "wall_page" and not h.wall_pages.may_open(s, str((ev.get("data") or {}).get("ref"))):
        return None  # a ref names a thing in the house
    return ev


def _shape_for_tv(h: Hub, s: Subject, ev: dict[str, Any]) -> dict[str, Any] | None:
    kind = ev.get("type")
    if kind not in _TV_EVENTS:
        return None
    if kind == "device":
        device = h.home.device(ev["entity_id"], s)
        return {"type": "device", "data": device} if device else None
    if kind == "status":
        return {"type": "status", "data": h.home.status(s, [])}
    if kind == "snapshot":
        return {"type": "snapshot", "data": ev.get("data") or {}}
    if kind == "dvr_update":
        return _dvr_event(s, ev)
    if kind in ("tv_command", "tv_remote", "tv_tune", "tv_manage", "config_changed", "tv_watching"):
        data = ev.get("data") or {}
        if data.get("install_id") not in (None, s.tv_id):
            return None
        return {"type": kind, "data": data}
    if kind == "explore":
        data = ev.get("data") or {}
        if s.is_child_like and data.get("profile") not in (None, "kids"):
            return None
        return {"type": "explore", "data": data}
    if kind == "home_alert" and (ev.get("data") or {}).get("kind") == "timer":
        if s.is_child_like or not s.tv_id:
            return None
        return next((a for a in h.wall_timers.player_alerts(s.tv_id) if a["data"]["id"] == ev["data"]["id"]), None)
    if kind == "home_alert":
        if not h.home_alerts.shows_on(s.is_child_like):
            return None
        # A TV whose app last said it is in the background (another app, or the screen asleep) gets no camera: the
        # office Hisense opened door camera streams with its screen off, over and over (Dec 11 2026).
        # The app says it is back in front in the heartbeat it sends when it opens.
        if (h.tv_app.tvs().get(s.tv_id or "") or {}).get("foreground") is False:
            return None
        return ev
    if kind == "home_alert_end":
        # Closing a pop-up carries no picture; any TV that could have shown it may close it.
        return ev if h.home_alerts.shows_on(s.is_child_like) else None
    if kind == "bedtime":
        data = ev.get("data") or {}
        if data.get("state") not in ("warning", "locked", "unlocked"):
            return None
        profile = "kids" if s.is_child_like else "adult"
        if data.get("profile") not in (None, profile):
            return None
        if data.get("install_id") not in (None, s.tv_id):
            return None
        if profile == "kids":
            # A kids' TV follows the child picked on it (kidbedtime), so it is told its own state, not the house's.
            mine = h.tv_bedtime.status("kids", tv_id=s.tv_id)
            return {"type": "bedtime", "data": _bedtime_data({"data": mine})}
        return {"type": "bedtime", "data": _bedtime_data(ev)}
    if kind == "inbox":
        data = {k: v for k, v in (ev.get("data") or {}).items()
                if k not in ("actions", "image", "snapshot_url", "clip_url", "thumb_url")}
        text = f"{data.get('title') or ''} {data.get('body') or ''}".lower()
        if data.get("cat") == "doorbell" or (data.get("cat") == "cameras" and "doorbell" in text):
            data["cat"] = "doorbell"
            return {"type": "inbox", "data": data}
        cat, level = data.get("cat"), data.get("level")
        if level == "act_now" and cat in _TV_ALERTS:
            return {"type": "inbox", "data": data}
        if not s.is_child_like and level == "decision" and cat == "requests":
            return {"type": "inbox", "data": data}
        return None
    if kind == "house_mode":
        return {"type": "house_mode", "data": ev.get("data") or {}}
    return None


def _dvr_event(s: Subject, ev: dict[str, Any]) -> dict[str, Any] | None:
    data = dict(ev.get("data") or {})
    kids = bool(data.pop("kids", False))
    if s.is_child_like and not kids:
        return None
    return {"type": "dvr_update", "data": data}


def _shape_tv_watching(h: Hub, s: Subject, ev: dict[str, Any]) -> dict[str, Any] | None:
    """Phones learn what a TV is playing. A child only sees their own room and their own TV."""
    if s.role == "pending":
        return None
    data = dict(ev.get("data") or {})
    data.pop("health", None)
    shaped = {"type": "tv", "data": data}
    if s.role in ("admin", "adult", "tablet") or h.policy.has(s, "media.all"):
        return shaped
    room = data.get("room")
    if s.tv_device and data.get("media_entity") == s.tv_device:
        return shaped
    if s.is_child_like:
        return shaped if room and room in s.areas else None
    areas = h.home.visible_areas(s)
    if room and (areas is None or room in areas):
        return shaped
    return None


@router.get("/events")
async def events(request: Request, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> StreamingResponse:
    s = c.subject

    def accept(ev: dict[str, Any]) -> dict[str, Any] | None:
        return shape_event(h, s, ev)

    sub = h.bus.subscribe(accept, s.person_id, s.device_id, tv=s.tv)

    async def stream():
        try:
            hello: dict[str, Any] = {"role": s.role}
            if s.tv:
                hello["kind"] = "tv"
                hello["tv"] = s.tv_id
            yield sse({"type": "hello", "data": hello})
            if s.tv and s.tv_id and not s.is_child_like:
                for alert in h.wall_timers.player_alerts(s.tv_id):
                    yield sse(alert)
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(sub.queue.get(), timeout=20)
                    yield sse(ev)
                    if ev.get("type") == "snapshot" and s.tv and s.tv_id and not s.is_child_like:
                        for alert in h.wall_timers.player_alerts(s.tv_id):
                            yield sse(alert)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            h.bus.unsubscribe(sub)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class ActionBody(BaseModel):
    action: str = Field(max_length=60)
    target: str | None = Field(default=None, max_length=200)
    params: dict[str, Any] = Field(default_factory=dict)
    # Sent by widgets, Control Center, CarPlay and the Watch (all on an unlocked phone or a worn Watch).
    # Actions listed in hub.quick_actions then skip the Face ID step.
    quick: bool = False


@router.post("/actions")
async def actions(body: ActionBody, request: Request, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    if body.action.startswith("_") or any(k.startswith("_") for k in body.params):
        raise error(400, "bad_params", "Unknown parameter")
    if body.action == "media.play":
        raise error(400, "use_media_play", "Use POST /v1/media/play")
    return await perform(request, c, h, body.action, body.target, body.params, quick=body.quick)


async def perform(request: Request, c: Caller, h: Hub, action: str, target: str | None,
                  params: dict[str, Any], *, quick: bool = False) -> dict[str, Any]:
    try:
        plan = h.actions.plan(c.subject, action, target, params)
    except ActionError as exc:
        raise error(exc.status, exc.error, exc.message, **exc.extra) from None
    d = plan.decision
    if not d.allowed:
        h.db.log(action, "denied", person_id=c.subject.person_id, device_id=c.device["id"], target=target,
                 params={k: v for k, v in params.items() if not k.startswith("_")}, detail=d.reason)
        raise error(403, "forbidden", "Ask a parent" if d.ask_parent else "Not allowed", ask_parent=d.ask_parent)
    quick_ok = (quick and d.tier == "secure" and action in h.config.hub.quick_actions
                and c.subject.role in ("admin", "adult"))
    if not quick_ok:
        await require_confirm(request, h, c, d.tier)
    try:
        via = _via(request) or ("quick" if quick_ok else "app")
        return await run_once(request, h, c, action, lambda: h.actions.run(c.subject, plan, source=via))
    except ActionError as exc:
        raise error(exc.status, exc.error, exc.message) from None


def _via(request: Request) -> str | None:
    """"ask" (Ask Thomas Creek) or "mcp" (an outside AI app), for the activity log."""
    v = request.headers.get("x-tc-via")
    return v if v in ("ask", "mcp") else None


# Simple device changes that may be answered "accepted" when Home Assistant is slow (the phone opts in).
ACCEPTABLE_ACTIONS = frozenset({"light.set", "switch.set", "fan.set"})


async def run_once(request: Request, h: Hub, c: Caller, action: str, make: Any) -> Any:
    """Run an action once per request id. A light, switch or fan that is slow to answer gets 202 "accepted" after
    `accept_after_s` when the phone asked for it (X-TC-Accept: 202); the call carries on, and the phone hears how
    it ended from the device's own event, or an `action_result` event if it failed."""
    rid = request.headers.get("x-tc-request-id")
    job = h.dedupe.run(c.device["id"], rid, make)
    wait = h.config.hub.accept_after_s
    if not (rid and action in ACCEPTABLE_ACTIONS and wait > 0 and request.headers.get("x-tc-accept") == "202"):
        return await job
    task = asyncio.ensure_future(job)
    done, _ = await asyncio.wait({task}, timeout=wait)
    if done:
        return task.result()
    device_id = c.device["id"]

    def report(t: asyncio.Task) -> None:
        if t.cancelled():
            return
        exc = t.exception()
        msg = exc.message if isinstance(exc, ActionError) else (None if exc is None else "That didn't go through.")
        h.bus.publish({"type": "action_result", "data": {"request_id": rid, "ok": exc is None, "message": msg}},
                      device_id=device_id)
    task.add_done_callback(report)
    return JSONResponse({"ok": True, "accepted": True, "request_id": rid, "message": "On its way"}, status_code=202)


# Actions a phone may send for several devices at once (a dollhouse preset, a lamp made of several bulbs).
BATCH_ACTIONS = frozenset({"light.set", "switch.set", "fan.set"})


class BatchItem(BaseModel):
    target: str = Field(max_length=200)
    params: dict[str, Any] = Field(default_factory=dict)


class BatchBody(BaseModel):
    action: str = Field(max_length=60)
    items: list[BatchItem] = Field(min_length=1, max_length=60)
    quick: bool = False


@router.post("/actions/batch")
async def actions_batch(body: BatchBody, request: Request, c: Caller = Depends(caller),
                        h: Hub = Depends(hub)) -> dict[str, Any]:
    """Several devices, one request, and as few Home Assistant calls as possible: lights given the same
    setting share one call. Each device still passes its own policy check; one that isn't allowed is
    skipped and listed, the rest go ahead. An older hub answers 404 here and the app sends them one by one."""
    if body.action not in BATCH_ACTIONS:
        raise error(400, "bad_action", "That action can't be batched")
    if any(k.startswith("_") for it in body.items for k in it.params):
        raise error(400, "bad_params", "Unknown parameter")
    plans, skipped = [], []
    for it in body.items:
        try:
            plan = h.actions.plan(c.subject, body.action, it.target, it.params)
        except ActionError as exc:
            skipped.append({"target": it.target, "error": exc.error, "message": exc.message})
            continue
        if not plan.decision.allowed:
            h.db.log(body.action, "denied", person_id=c.subject.person_id, device_id=c.device["id"],
                     target=it.target, params=it.params, detail=plan.decision.reason)
            skipped.append({"target": it.target, "error": "forbidden",
                            "message": "Ask a parent" if plan.decision.ask_parent else "Not allowed"})
            continue
        plans.append(plan)
    if not plans:
        first = skipped[0] if skipped else {"error": "not_found", "message": "Nothing to change"}
        raise error(403 if first["error"] == "forbidden" else 404, first["error"], first["message"])
    tiers = [p.decision.tier for p in plans]
    tier = "admin" if "admin" in tiers else "secure" if "secure" in tiers else tiers[0]
    quick_ok = (body.quick and tier == "secure" and body.action in h.config.hub.quick_actions
                and c.subject.role in ("admin", "adult"))
    if not quick_ok:
        await require_confirm(request, h, c, tier)
    combined = h.actions.combine(plans)
    try:
        via = "quick" if quick_ok else "app"
        out = await run_once(request, h, c, body.action, lambda: h.actions.run(c.subject, combined, source=via))
    except ActionError as exc:
        raise error(exc.status, exc.error, exc.message) from None
    extra = {"targets": [p.target.entity_id for p in plans], "skipped": skipped}
    if isinstance(out, JSONResponse):
        return JSONResponse({**json.loads(bytes(out.body)), **extra}, status_code=out.status_code)
    return {**out, **extra}


def dumps(v: Any) -> str:
    return json.dumps(v, separators=(",", ":"))
