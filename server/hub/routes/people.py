"""Push registration, inbox, people and devices, activity log, systems, VPN."""

from __future__ import annotations

import asyncio
import json
import logging

import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from .. import sportfollow, walledit, walltiles
from .. import sportfollow, wallkids, walltiles
from ..home import iso
from ..notify import Notifier, categories_for
from ..policy import ROLES
from ..state import Hub
from ..vpn import VpnError, valid_wg_key
from ..wallscreens import WallError
from ..vpn_pia import PiaError
from .deps import Caller, caller, error, hub, need, require_confirm
from ..faults import note

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["people"])


# -- push and preferences -------------------------------------------------
class PushBody(BaseModel):
    apns_token: str = Field(max_length=200, pattern="^[0-9a-fA-F]+$")
    env: str = Field(default="production", pattern="^(sandbox|production)$")
    prefs: dict[str, bool] | None = None


@router.post("/devices/push")
async def register_push(body: PushBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    # Older apps send their whole stored prefs with every registration; categories live on the person
    # now, so only the token is kept here (POST /v1/devices/prefs or /v1/alerts change categories).
    h.db.update("devices", "id", c.device["id"], {"apns_token": body.apns_token, "apns_env": body.env})
    return _my_categories(h, c)


def _my_categories(h: Hub, c: Caller) -> dict[str, Any]:
    pid = c.subject.person_id
    prefs = h.notify.prefs(pid) if pid else {}
    return {"prefs": prefs, "categories": categories_for(c.subject.role, prefs)}


class PrefsBody(BaseModel):
    prefs: dict[str, bool]


@router.post("/devices/prefs")
async def set_prefs(body: PrefsBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Change the caller's own categories. They follow the person to every device."""
    if c.subject.person_id:
        h.notify.set_prefs(c.subject.person_id, body.prefs, by_admin=False)
        h.db.log("notify.prefs", "ok", person_id=c.subject.person_id, device_id=c.device["id"], source="app")
    return _my_categories(h, c)


class ActivityBody(BaseModel):
    start_token: str | None = Field(default=None, max_length=300)
    activity_id: str | None = Field(default=None, max_length=100)
    token: str | None = Field(default=None, max_length=300)


@router.post("/devices/activity")
async def live_activity(body: ActivityBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Live Activity tokens for the holiday lights. Stored per device; the show
    player integration reads them when it pushes `live_state()` updates."""
    act = dict(c.device.get("activity") or {})
    if body.start_token:
        act["start_token"] = body.start_token
    if body.activity_id and body.token:
        act.setdefault("tokens", {})[body.activity_id] = body.token
    if body.activity_id and body.token is None:
        act.get("tokens", {}).pop(body.activity_id, None)
    h.db.update("devices", "id", c.device["id"], {"activity": act})
    return {"ok": True}


# -- inbox ---------------------------------------------------------------
@router.get("/inbox")
async def inbox(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    if not c.subject.person_id:
        return {"items": []}
    rows = h.db.all("SELECT * FROM inbox WHERE person_id=? AND acked_at IS NULL ORDER BY ts DESC LIMIT 500",
                    [c.subject.person_id])
    rows = current_inbox(rows, time.time())
    order = {"act_now": 0, "decision": 1, "maintenance": 2, "fyi": 3}
    rows.sort(key=lambda r: (order.get(r["level"], 9), -r["ts"]))
    return {"items": [Notifier.item(r) for r in rows[:200]]}


# How long an unread notice stays in the Inbox. A doorbell from Tuesday or "TV has been quiet" from last week
# isn't news any more; History keeps every one of them. Upkeep notes that clear themselves when fixed
# (health:, needs_you:) last longest, so a real problem never drops off while it lasts.
INBOX_KEEP_S = {"act_now": 12 * 3600, "decision": 3 * 86400, "maintenance": 7 * 86400, "fyi": 24 * 3600}
INBOX_KEEP_DEFAULT_S = 3 * 86400


def current_inbox(rows: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """The notices worth showing, newest first: within their level's age, and only the newest of each alert
    group (a problem told again the next day, or the same doorbell twice, is one row)."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for r in sorted(rows, key=lambda r: -float(r["ts"])):
        group = r.get("group_key")
        if group:
            if group in seen:
                continue
            seen.add(group)
        if now - float(r["ts"]) > INBOX_KEEP_S.get(r.get("level") or "", INBOX_KEEP_DEFAULT_S):
            if not (r.get("level") == "decision" and r.get("actions")):  # an unanswered approval stays
                continue
        out.append(r)
    return out


def _inbox_row(h: Hub, c: Caller, item_id: str) -> dict[str, Any]:
    row = h.db.one("SELECT * FROM inbox WHERE id=? AND person_id=?", [item_id, c.subject.person_id])
    if row is None:
        raise error(404, "not_found", "That notice is gone")
    return row


@router.post("/inbox/{item_id}/ack")
async def inbox_ack(item_id: str, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _inbox_row(h, c, item_id)
    h.db.update("inbox", "id", row["id"], {"acked_at": time.time()})
    if row.get("group_key") and row.get("cat") in ("cameras", "doors", "house"):
        # Read on one phone: the same alert leaves this person's other phones' Lock Screens too.
        await h.notify.clear_group(row["group_key"], [str(c.subject.person_id)], reason="seen",
                                   except_device=c.subject.device_id)
    return {"ok": True}


class InboxAct(BaseModel):
    action: str
    params: dict[str, Any] = Field(default_factory=dict)


@router.post("/inbox/{item_id}/act")
async def inbox_act(item_id: str, body: InboxAct, request: Request, c: Caller = Depends(caller),
                    h: Hub = Depends(hub)) -> dict[str, Any]:
    """Buttons on a notice. The notice's ref says what it is about."""
    row = _inbox_row(h, c, item_id)
    if c.viewer is None and getattr(h, "uselog", None) is not None and row.get("cat"):
        h.uselog.record(f"person:{c.subject.person_id}"[:80], f"notify:{row['cat']}", "press", screen="inbox")
    ids = [a["id"] for a in row.get("actions") or []]
    if body.action not in ids:
        raise error(400, "bad_action", "That button isn't on this notice")
    ref = row.get("ref") or ""
    group = str(row.get("group_key") or "")
    if body.action == "open":
        # "Why?" opens the notice's link in the app; an older app sends it here instead.
        return {"ok": True, "message": "Tap the notice to see why."}
    if group.startswith(walltiles.STEAM_ASK):
        try:
            out = await h.wall_tiles.steam_answer(c.subject, group[len(walltiles.STEAM_ASK):], body.action == "approve")
        except walltiles.TileError as exc:
            raise error(exc.status, exc.code, exc.message) from None
        await h.notify.clear_group(group, reason="answered")
        return {"ok": True, "message": out.get("message")}
    if group.startswith(walledit.ASK):
        try:
            message = h.wall_edit.answer(c.subject, group[len(walledit.ASK):], body.action == "approve")
        except WallError as exc:
            raise error(exc.status, exc.code, exc.message) from None
        await h.notify.clear_group(group, reason="answered")
        return {"ok": True, "message": message}
    if group.startswith(f"{wallkids.CALL}:"):
        said = h.wall_kids.answer(c.subject, group.split(":", 1)[1], body.action)
        await h.notify.clear_group(group, reason="answered")
        return {"ok": bool(said), "message": said or "That was a while ago. Go and look."}
    if body.action == "recheck" and group.startswith("health:service:"):
        from .. import whybroken

        ok, message = await whybroken.apply(h, group.split(":", 1)[1], "recheck")
        if ok:  # it answers again: the note leaves every admin's inbox
            await h.notify.clear_group(group, reason="fixed")
        return {"ok": ok, "message": message}
    from . import media as media_routes

    if ref.startswith("thomascreek://people/devices/"):
        device_id = ref.rsplit("/", 1)[-1]
        if body.action == "assign":
            pid = body.params.get("person_id")
            if not pid:
                raise error(400, "bad_params", "Pick a person")
            await assign_device(device_id, AssignBody(person_id=pid), request, c, h)
        elif body.action == "revoke":
            await revoke_device(device_id, request, c, h)
    elif ref.startswith("thomascreek://kitchen/"):
        from . import kitchen as kitchen_routes

        await kitchen_routes.inbox_action(request, c, h, ref.rsplit("/", 1)[-1], body.action)
    elif ref.startswith("thomascreek://requests/"):
        req_id = ref.rsplit("/", 1)[-1]
        await media_routes.decide_request(req_id, body.action, request, c, h)
    elif ref.startswith(sportfollow.REF) and body.action == "watch":
        game_id = sportfollow.game_id_from_ref(ref) or ""
        tv_id = body.params.get("tv_id")
        try:
            out = await sportfollow.watch(h, c.subject, game_id, tv_id if isinstance(tv_id, str) and tv_id else None)
        except sportfollow.WatchError as exc:
            raise error(exc.status, exc.code, exc.message) from None
        h.db.update("inbox", "id", row["id"], {"acked_at": time.time()})
        return out
    elif ref.startswith("thomascreek://family/approvals/"):
        from . import family as family_routes

        kind, approval_id = ref.split("/")[-2:]
        await family_routes.family_approval_answer(
            kind, approval_id, family_routes.ApprovalAnswer(approve=body.action == "approve"), c, h)
    _resolve_group(h, row)
    return {"ok": True}


def _resolve_group(h: Hub, row: dict[str, Any]) -> None:
    """Answering a decision clears it from every adult's inbox."""
    if row.get("group_key"):
        h.db.execute("UPDATE inbox SET acked_at=? WHERE group_key=? AND acked_at IS NULL", [time.time(), row["group_key"]])
    else:
        h.db.update("inbox", "id", row["id"], {"acked_at": time.time()})


# -- people and devices ---------------------------------------------------
def _person_admin(p: dict[str, Any], h: Hub) -> dict[str, Any]:
    return {
        "id": p["id"], "name": p["name"], "role": p["role"], "avatar": p.get("avatar"),
        "ui_style": p.get("ui_style"), "areas": p.get("areas"), "shared_areas": p.get("shared_areas"),
        "grants": p.get("grants"), "denies": p.get("denies"), "tv_device": p.get("tv_device"),
        "family_board_id": p.get("family_board_id"), "presence_entity": p.get("presence_entity"),
        "access_until": iso(p.get("expires_at")),
        "devices": [_device_out(d) for d in h.db.devices(p["id"])],
    }


def _device_out(d: dict[str, Any]) -> dict[str, Any]:
    return {"id": d["id"], "name": d["name"], "model": d.get("model"), "status": d["status"],
            "person_id": d.get("person_id"), "app_version": d.get("app_version"),
            "vpn": bool(d.get("wg_public_key")), "push": bool(d.get("apns_token")),
            "test": d.get("kind") == "test", "created_at": iso(d["created_at"]), "last_seen_at": iso(d.get("last_seen_at"))}


@router.get("/people")
async def people(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    if h.policy.has(c.subject, "people"):
        return {
            "people": [_person_admin(p, h) for p in h.db.people()],
            "unassigned": [_device_out(d) for d in h.db.all("SELECT * FROM devices WHERE status='pending'")],
            "areas": [{"id": a["id"], "name": a["name"]} for a in h.home.areas.values()],
        }
    # Everyone else sees only their own profile and devices.
    p = h.db.person(c.subject.person_id)
    return {"people": [_person_admin(p, h)] if p else [], "unassigned": []}


class PersonBody(BaseModel):
    name: str | None = Field(default=None, max_length=60)
    role: str | None = None
    avatar: str | None = Field(default=None, max_length=200)
    ui_style: str | None = Field(default=None, pattern="^(standard|kid|little)$")
    areas: list[str] | None = None
    shared_areas: list[str] | None = None
    grants: list[dict[str, Any]] | None = None
    denies: list[dict[str, Any]] | None = None
    tv_device: str | None = None
    family_board_id: str | None = None
    presence_entity: str | None = None
    access_until: float | None = None  # unix seconds, guests


def _person_values(body: PersonBody) -> dict[str, Any]:
    if body.role is not None and body.role not in ROLES:
        raise error(400, "bad_role", f"role must be one of {', '.join(ROLES)}")
    vals = body.model_dump(exclude_unset=True)
    if "access_until" in vals:
        vals["expires_at"] = vals.pop("access_until")
    return vals


@router.post("/people")
async def create_person(body: PersonBody, request: Request, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "people")
    await require_confirm(request, h, c, "admin")
    vals = _person_values(body)
    if not vals.get("name") or not vals.get("role"):
        raise error(400, "bad_params", "name and role are required")
    p = h.db.add_person(vals.pop("name"), vals.pop("role"), **vals)
    h.db.log("people.create", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=p["id"])
    return _person_admin(p, h)


@router.patch("/people/{person_id}")
async def update_person(person_id: str, body: PersonBody, request: Request, c: Caller = Depends(caller),
                        h: Hub = Depends(hub)) -> dict[str, Any]:
    is_self = person_id == c.subject.person_id
    vals = _person_values(body)
    if not h.policy.has(c.subject, "people"):
        # Anyone may change their own avatar and name; nothing else.
        if not is_self or set(vals) - {"avatar", "name"}:
            raise error(403, "forbidden", "Only Dylan can change that", ask_parent=c.subject.is_child_like)
    else:
        await require_confirm(request, h, c, "admin")
        if is_self and vals.get("role") not in (None, "admin"):
            raise error(400, "last_admin", "You can't remove your own admin role here")
    if h.db.person(person_id) is None:
        raise error(404, "not_found", "No such person")
    h.db.update("people", "id", person_id, vals)
    h.db.log("people.edit", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=person_id,
             params={"fields": sorted(vals)})
    return _person_admin(h.db.person(person_id), h)  # type: ignore[arg-type]


class AssignBody(BaseModel):
    person_id: str


@router.post("/devices/{device_id}/assign")
async def assign_device(device_id: str, body: AssignBody, request: Request, c: Caller = Depends(caller),
                        h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "people")
    await require_confirm(request, h, c, "admin")
    d = h.db.device(device_id)
    p = h.db.person(body.person_id)
    if d is None or p is None:
        raise error(404, "not_found", "Device or person not found")
    if d["status"] == "revoked":
        raise error(409, "revoked", "That device was removed; it must enroll again")
    h.db.update("devices", "id", device_id, {"person_id": p["id"], "status": "active"})
    h.db.execute("UPDATE inbox SET acked_at=? WHERE group_key=? AND acked_at IS NULL", [time.time(), f"device:{device_id}"])
    h.db.log("device.assign", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=device_id,
             params={"person_id": p["id"]})
    # Tell that phone to sign in again so its new role takes effect now.
    h.bus.publish({"type": "snapshot", "data": {"reason": "role_changed"}})
    return _device_out(h.db.device(device_id))  # type: ignore[arg-type]


class JoinBody(BaseModel):
    person_id: str
    label: str | None = Field(default=None, max_length=80)


@router.post("/devices/join")
async def make_join_code(body: JoinBody, request: Request, c: Caller = Depends(caller),
                         h: Hub = Depends(hub)) -> dict[str, Any]:
    """A one-time code (and QR text) that adds a device for this person from anywhere: hub/joincodes.py."""
    from .. import joincodes

    need(h, c, "people")
    await require_confirm(request, h, c, "admin")
    p = h.db.person(body.person_id)
    if p is None or p["role"] == "pending":
        raise error(404, "not_found", "No such person")
    remote = (h.config.hub.remote_url or "").rstrip("/")
    if not remote:
        raise error(409, "no_remote", "The hub has no outside address yet, so a device away from home can't reach it")
    made = joincodes.make(h.db, p["id"], c.subject.person_id, body.label)
    h.db.log("device.join_code", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=p["id"],
             params={"label": body.label})
    qr = f"thomascreek://join?hub={quote(remote, safe='')}&code={made['code']}"
    # Scanned with the phone's camera, this page downloads the Android app (no GitHub sign-in) and then joins.
    page = f"{remote}/phone?code={made['code']}"
    return {"code": made["code"], "expires_at": iso(made["expires_at"]), "hub": remote, "qr": qr,
            "download_url": page, "person": {"id": p["id"], "name": p["name"]}}


@router.post("/devices/{device_id}/revoke")
async def revoke_device(device_id: str, request: Request, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    d = h.db.device(device_id)
    if d is None:
        raise error(404, "not_found", "No such device")
    own = d.get("person_id") and d["person_id"] == c.subject.person_id
    if not own:
        need(h, c, "people")
    await require_confirm(request, h, c, "admin" if not own else "secure")
    h.revoke_device(d, reason=f"by {c.subject.name or c.subject.person_id}")
    h.db.execute("UPDATE inbox SET acked_at=? WHERE group_key=? AND acked_at IS NULL", [time.time(), f"device:{device_id}"])
    return {"ok": True}


# -- activity and systems -------------------------------------------------
ACTIVITY_CATEGORIES = {
    "doors": ("garage.", "lock."), "lights": ("light.", "fan.", "switch.", "scene.", "mode.", "lights."),
    "climate": ("climate.",), "media": ("media.", "speaker.", "request."), "network": ("network.", "timer.network"),
    "people": ("people.", "device.", "auth.", "vpn."), "cameras": ("camera.",), "chores": ("chores.",),
}


DOOR_CLASSES = {"door", "garage_door", "window", "opening"}


_TV_WORDS = {
    "tvapp.state": "{tv} checked in", "tvapp.token": "{tv} signed in", "tvapp.remove_tv": "Removed {tv}",
    "tvapp.launcher": "Changed the home screen on {tv}", "agent.tv_remove": "A test removed {tv}",
    "agent.tv_approve": "A test let in {tv}",
}


def _tv_words(item: dict[str, Any], tvs: dict[str, str]) -> str | None:
    """A TV row in words, with the TV's name instead of its id (Nov 24 2026: the log said "State Tv <id>")."""
    words = _TV_WORDS.get(item.get("action") or "")
    if not words:
        return None
    params = item.get("params")
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            params = None
    kept = params.get("name") if isinstance(params, dict) else None
    name = tvs.get(str(item.get("target") or "")) or (kept if isinstance(kept, str) else None)
    return words.format(tv=name or "A TV")


def _readable(item: dict[str, Any], names: dict[str, str], tvs: dict[str, str] | None = None) -> dict[str, Any]:
    """A hub action row in words people read, with what it opens in the app (`ref`)."""
    action, target = item.get("action") or "", item.get("target")
    if not item.get("detail"):
        tv = _tv_words(item, tvs or {})
        if tv:
            item["detail"] = tv
    if not item.get("detail"):
        who = names.get(target or "", "")
        words = {
            "vpn.config": "Connected the VPN" + (" through Private" if target == "private" else ""),
            "vpn.pool_add": f"Added {target or 'a config'} to the VPN pool",
            "device.enroll": "Joined with a new device", "device.assign": "Assigned a device",
            "device.revoke": "Removed a device", "auth.token": "Signed in",
            "people.create": f"Added {who or 'a person'}", "people.edit": f"Changed {who or 'a person'}'s settings",
            "people.bootstrap_admin": "Set up as the admin",
        }.get(action)
        if words:
            item["detail"] = words
    if action == "people.view_as":
        who = names.get(target or "", "someone")
        item["detail"] = f"Viewed the app as {who}" if item.get("detail") != "stop" else "Stopped viewing as someone else"
    if action.startswith("people.") and target in names:
        item["ref"] = f"thomascreek://person/{target}"
    elif action.startswith(("device.", "auth.")):
        item["ref"] = "thomascreek://people"
    elif action.startswith("vpn."):
        item["ref"] = "thomascreek://vpnpool"
    if "ref" not in item and item.get("person_id") in names:
        item["ref"] = f"thomascreek://person/{item['person_id']}"
    return item


def _activity_ref(eid: str, cat: str | None, person_id: str | None) -> str | None:
    """What a logbook row opens in the app: the lock or garage itself, Doors for a door sensor, the person."""
    domain = eid.split(".", 1)[0]
    if domain in ("lock", "cover", "valve"):
        return f"thomascreek://device/{eid}"
    if cat == "doors":
        return "thomascreek://doors"
    if person_id:
        return f"thomascreek://person/{person_id}"
    return None


def _home_category(h: Hub, e: dict[str, Any]) -> str | None:
    """Which activity category a Home Assistant logbook line belongs to, if any."""
    eid = e.get("entity_id") or ""
    domain = eid.split(".", 1)[0]
    if domain in ("lock", "cover", "alarm_control_panel", "valve"):
        return "doors"
    if domain == "binary_sensor":
        dc = ((h.home.states.get(eid) or {}).get("attributes") or {}).get("device_class")
        return "doors" if dc in DOOR_CLASSES else None
    if domain == "person":
        return "people"
    if domain in ("automation", "script"):
        return "automation"
    return None


def _sensor_name(h: Hub, eid: str, dev: str | None) -> str | None:
    """The door a sensor is on ("Interior Cat Door"), not the sensor's own entity name."""
    d = h.home.ha_devices.get(dev or "") or {}
    if d.get("name"):
        return str(d["name"])
    friendly = ((h.home.states.get(eid) or {}).get("attributes") or {}).get("friendly_name")
    if not friendly:
        return None
    # No device registry: trim the sensor words HA adds to the door's name.
    import re
    trimmed = re.sub(r"\s*(window/door is open|open(ing)?( sensor)?|contact( sensor)?|sensor)$", "",
                     str(friendly), flags=re.I).strip()
    return trimmed or str(friendly)


async def _logbook_newest_first(h: Hub, entities: list[str], since: float, until: float,
                                limit: int) -> list[dict[str, Any]]:
    """Home Assistant's logbook from `until` back to `since`, one day per request, newest day first.

    HA answers one day unless given an end, and a multi-day ask over every door sensor can take longer
    than a phone will wait. Asking day by day, newest first, shows today straight away and stops once
    there are enough rows or the time budget is spent (keeping what it has)."""
    import datetime as dt

    def iso(t: float) -> str:
        return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat()

    rows: list[dict[str, Any]] = []
    deadline = time.monotonic() + 6
    end = until
    while end > since and len(rows) < limit:
        start = max(since, end - 86400)
        left = deadline - time.monotonic()
        if left <= 0.5:
            break
        try:
            rows += await asyncio.wait_for(h.ha.logbook(iso(start), iso(end), entities=entities), min(4, left))
        except Exception as exc:  # noqa: BLE001  the history shows what came before the failure
            note(f"logbook {iso(start)}..{iso(end)}", exc, log)
            break
        end = start
    # A line exactly on a day boundary can come back from both days.
    seen: set[tuple[Any, Any, Any]] = set()
    unique = []
    for r in rows:
        k = (r.get("when"), r.get("entity_id"), r.get("message") or r.get("state"))
        if k not in seen:
            seen.add(k)
            unique.append(r)
    return unique


async def _home_events(h: Hub, category: str | None, since: float, limit: int,
                       until: float | None = None) -> list[dict[str, Any]]:
    """Recent door, lock, garage, presence and automation lines from Home Assistant's logbook."""
    import datetime as dt

    if not h.ha.enabled:
        return []
    entities = sorted(eid for eid in h.home.states if _home_category(h, {"entity_id": eid}) is not None
                      and (not category or _home_category(h, {"entity_id": eid}) == category))
    if not entities:
        return []
    # One fetch per minute per window serves every phone; HA's logbook is the slow part.
    key = (int(since // 60), int((until or 0) // 60), category)
    cache = h.__dict__.setdefault("_logbook_cache", {})
    hit = cache.get(key)
    if hit and time.time() - hit[0] < 60:
        rows = hit[1]
    else:
        rows = await _logbook_newest_first(h, entities, since, until or time.time(), limit)
        if len(cache) > 50:
            cache.clear()
        cache[key] = (time.time(), rows)
    # HA person entities → hub people, so a "Dylan left" row opens Dylan.
    people: dict[str, str] = {}
    for p in h.db.people():
        eid = p.get("presence_entity") or f"person.{str(p['name']).split(' ')[0].lower()}"
        people.setdefault(eid, p["id"])
    out = []
    kept: dict[tuple[str, str], list[float]] = {}
    for e in rows:
        cat = _home_category(h, e)
        if cat is None or (category and cat != category):
            continue
        try:
            ts = dt.datetime.fromisoformat(str(e.get("when")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        by_automation = str(e.get("context_entity_id") or "").startswith(("automation.", "script."))
        name = e.get("name") or e.get("entity_id")
        eid = str(e.get("entity_id") or "")
        what = e.get("message") or e.get("state") or ""
        if eid.startswith("binary_sensor.") and cat == "doors":
            # One physical sensor often shows up as several entities ("Open Sensor", "Window/door is open").
            # Name the row after the device, say opened/closed, and keep one row per change.
            dev = h.home.entity_device.get(eid)
            name = _sensor_name(h, eid, dev) or name
            state = e.get("state")
            what = {"on": "opened", "off": "closed"}.get(state, what)
            key = (dev or str(name), state or what)
            if any(abs(ts - t) < 10 for t in kept.setdefault(key, [])):
                continue
            kept[key].append(ts)
        pid = people.get(eid) if cat == "people" else None
        out.append({
            "id": f"ha:{int(ts * 1000)}:{e.get('entity_id')}", "t": ts, "at": iso(ts), "who": None, "person_id": pid,
            "ref": _activity_ref(eid, cat, pid),
            "device_id": None, "action": e.get("entity_id", "").split(".", 1)[0] + ".changed", "target": e.get("entity_id"),
            "params": {}, "outcome": "ok", "detail": f"{name} {what}".strip(),
            "source": "automation" if by_automation or cat == "automation" else "home",
        })
    out.sort(key=lambda r: r["t"], reverse=True)
    return out[:limit]


@router.get("/activity")
async def activity(before: str | None = None, person: str | None = None, limit: int = 100,
                   category: str | None = None, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Hub actions (who did what in the app) merged with Home Assistant's logbook
    for doors, locks, garage, presence and automations. Newest first.

    `before` is the `next_before` of the previous page (an opaque string)."""
    need(h, c, "activity")
    limit = min(max(limit, 1), 500)
    if category and category not in ACTIVITY_CATEGORIES and category != "automation":
        raise error(400, "bad_category", f"category is one of {', '.join([*ACTIVITY_CATEGORIES, 'automation'])}")
    prefixes = ACTIVITY_CATEGORIES.get(category or "")
    # Cursor: "<epoch seconds>" — everything strictly older than that.
    try:
        before_ts = float(before) if before else None
    except ValueError:
        raise error(400, "bad_cursor", "before must be the next_before of a previous page") from None
    rows = [] if category == "automation" else h.db.activity(limit=limit, person_id=person, prefixes=prefixes,
                                                              before_ts=before_ts)
    names = {p["id"]: p["name"] for p in h.db.people()}
    tvs = {tid: str(tv.get("name") or "") for tid, tv in h.tv_app.tvs().items() if tv.get("name")}
    items = [_readable({
        "id": str(r["id"]), "t": r["ts"], "at": iso(r["ts"]), "who": names.get(r["person_id"] or "", None),
        "person_id": r["person_id"], "device_id": r["device_id"], "action": r["action"], "target": r["target"],
        "params": r["params"], "outcome": r["outcome"], "detail": r["detail"], "source": r["source"],
    }, names, tvs) for r in rows]
    if not person:
        now = time.time()
        newest = before_ts or now
        oldest = items[-1]["t"] if len(items) == limit else newest - 3 * 86400
        home = await _home_events(h, category, oldest, limit, until=newest)
        items += [e for e in home if oldest <= e["t"] < newest]
    items.sort(key=lambda r: r["t"], reverse=True)
    items = items[:limit]
    next_before = str(items[-1]["t"]) if len(items) == limit else None
    return {"items": items, "next_before": next_before}


@router.get("/systems")
async def systems(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    need(h, c, "systems")
    s = h.home.systems or {}
    apps = s.get("apps", {})
    return {
        "storage": s.get("storage", []),
        "pools": s.get("storage", []),
        "apps": [{"name": a["name"], "state": a["state"], "update": a["update"]} for a in apps.get("items", [])],
        "apps_summary": {k: v for k, v in apps.items() if k != "items"},
        "alerts": s.get("alerts", []),
        "services": h.health(),
        "hub": {"uptime_s": int(time.time() - h.started_at), "dry_run": h.config.hub.dry_run,
                "live_actions": h.config.hub.live_actions, "push": h.apns.enabled, "vpn": h.vpn.enabled,
                "listeners": h.bus.count},
    }


# -- VPN -----------------------------------------------------------------
class VpnBody(BaseModel):
    # Required for the hub's own WireGuard and for Private; ignored with a pooled (Firewalla) config.
    wg_public_key: str | None = Field(default=None, max_length=64)
    # "home" (the Firewalla, the default for older app builds) or "private" (PIA).
    exit: str = Field(default="home", pattern="^(home|private)$")
    region: str | None = Field(default=None, max_length=64, pattern="^[A-Za-z0-9_.-]+$")


class PoolBody(BaseModel):
    config: str = Field(max_length=4000)


@router.get("/vpn/pool")
async def vpn_pool(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Dylan's view of the Firewalla clients the hub hands out."""
    need(h, c, "people")
    return {"provider": h.config.vpn.provider, "clients": h.vpn.pool_status()}


@router.post("/vpn/pool")
async def vpn_pool_add(body: PoolBody, request: Request, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Add a WireGuard client made on the Firewalla (the .conf text, shared into the app)."""
    need(h, c, "people")
    await require_confirm(request, h, c, "admin")
    try:
        name = h.vpn.add_to_pool(body.config)
    except VpnError as exc:
        raise error(400, "bad_config", str(exc)) from None
    h.db.log("vpn.pool_add", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=name)
    return {"name": name, "clients": h.vpn.pool_status()}


@router.get("/vpn/exits")
async def vpn_exits(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """The VPN buttons this person gets, and for Private the regions the app times to find the nearest.

    When Private is off, `problem` says why in words the app shows under the button.
    """
    private: dict[str, Any] = {"id": "private", "available": False, "provider": "pia"}
    out: dict[str, Any] = {"exits": [{"id": "home", "available": h.vpn.enabled}, private]}
    if not h.pia.cfg.enabled:
        private["problem"] = "Private VPN is turned off on the hub"
    elif not h.pia.configured:
        private["problem"] = "Private needs the PIA login on the hub web page (Private VPN row)"
    elif not h.pia.allowed(c.subject.role):
        private["problem"] = "Private VPN is for adults"
    else:
        try:
            out["regions"] = await h.pia.public_regions()
            out["choices"] = await h.pia.featured()
            private["available"] = True
            if h.pia.last_error and h.pia.last_error == h.pia.exits_error:
                h.pia.last_error = None
            h.pia.exits_error = None
        except PiaError as exc:
            private["problem"] = str(exc)
        except Exception as exc:  # network trouble reaching PIA's server list
            private["problem"] = f"The hub couldn't reach PIA's server list ({type(exc).__name__})"
        if not private["available"]:
            h.pia.last_error = h.pia.exits_error = private["problem"]
            h.db.log("vpn.exits", "error", person_id=c.subject.person_id, device_id=c.device["id"],
                     target="private", detail=private["problem"])
    return out


@router.post("/vpn/config")
async def vpn_config(body: VpnBody, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    if c.device["status"] != "active":
        raise error(403, "pending", "Waiting for Dylan to say whose device this is")
    if c.device.get("kind") == "test":
        raise error(403, "test_device", "Test simulators don't get a VPN client")
    if body.exit == "private":
        if not h.pia.allowed(c.subject.role):
            raise error(403 if h.pia.configured else 503, "vpn_unavailable",
                        "Private VPN isn't set up for you" if h.pia.configured else "Private VPN isn't set up yet")
        if not body.wg_public_key or not valid_wg_key(body.wg_public_key):
            raise error(400, "bad_key", "wg_public_key must be a base64 Curve25519 public key")
        try:
            cfg = await h.pia.config_for(body.wg_public_key, body.region)
        except PiaError as exc:
            h.db.log("vpn.config", "error", person_id=c.subject.person_id, device_id=c.device["id"], target="private")
            raise error(502, "vpn_provider", str(exc)) from None
        cfg["home_ssids"] = h.config.vpn.home_ssids
        h.db.log("vpn.config", "ok", person_id=c.subject.person_id, device_id=c.device["id"],
                 target=f"private:{cfg['region']['id']}")
        return cfg
    try:
        cfg = h.vpn.config_for(c.device, body.wg_public_key, c.subject.role)
    except VpnError as exc:
        raise error(503 if not h.vpn.enabled else 400, "vpn_unavailable", str(exc)) from None
    full = cfg["peer"]["allowed_ips"] == ["0.0.0.0/0", "::/0"]
    h.db.log("vpn.config", "ok", person_id=c.subject.person_id, device_id=c.device["id"],
             target="home:all" if full else "home:split")
    return {**cfg, "exit": "home", "all_traffic": full}


@router.post("/push/test")
async def push_test(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Send a test notification to the calling device only."""
    if not h.apns.enabled:
        raise error(503, "push_unavailable", "Push isn't set up on the hub yet")
    token = c.device.get("apns_token")
    if not token:
        raise error(409, "no_token", "This device hasn't registered for notifications")
    from ..push import alert_payload

    res = await h.apns.send(token, alert_payload("Test from the house", "Notifications are working.", cat="house"),
                            env=c.device.get("apns_env") or "production")
    if res.token_dead:
        h.db.update("devices", "id", c.device["id"], {"apns_token": None})
    return {"ok": res.ok, "status": res.status, "reason": res.reason}
