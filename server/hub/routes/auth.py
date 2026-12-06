"""Enrollment, sign-in and "who am I"."""

from __future__ import annotations

import base64
import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from .. import testkeys
from ..crypto import CryptoError, confirm_message, normalize_public_key, verify_signature
from ..db import new_id
from ..home import iso
from ..state import Hub
from .deps import Caller, caller, caller_ip, consume_nonce, error, hub, issue_nonce
from ..faults import note

log = logging.getLogger("hub.auth")
router = APIRouter(prefix="/v1", tags=["auth"])

MAX_PENDING = 10


class EnrollBody(BaseModel):
    device_name: str = Field(max_length=80)
    model: str | None = Field(default=None, max_length=80)
    platform: str | None = Field(default=None, max_length=40)
    app_version: str | None = Field(default=None, max_length=40)
    public_key: str = Field(max_length=200)
    secure_public_key: str | None = Field(default=None, max_length=200)
    apns_token: str | None = Field(default=None, max_length=200)
    apns_env: str | None = Field(default=None, pattern="^(sandbox|production)$")
    # Simulator builds only: a key Dylan made on /admin. See hub/testkeys.py.
    simulator: bool = False
    test_key: str | None = Field(default=None, max_length=100)
    # A code from an admin's phone (POST /v1/devices/join): enroll from anywhere, active for that person.
    join_code: str | None = Field(default=None, max_length=40)


@router.post("/enroll")
async def enroll(body: EnrollBody, request: Request, h: Hub = Depends(hub)) -> dict[str, Any]:
    """First open on home Wi-Fi: register this phone. Nothing to scan or type.

    Being on the home network is the proof of belonging. A new phone is
    `pending` (the child's limits, no room) until Dylan says whose it is.
    """
    ip = caller_ip(request, h)
    if body.join_code:
        return await _enroll_with_code(body, h, ip)
    if not h.is_home(ip):
        raise error(403, "not_home", "Open the app at home on Wi-Fi to set it up")
    try:
        pk = normalize_public_key(body.public_key)
        spk = normalize_public_key(body.secure_public_key) if body.secure_public_key else None
    except CryptoError as exc:
        raise error(400, "bad_key", str(exc)) from None

    tkey = None
    if body.test_key:
        tkey = testkeys.check(h, body.test_key)
        if tkey is None or not body.simulator:
            h.db.log("device.enroll", "denied", detail="bad test key" if tkey is None else "test key from a non-simulator",
                     params={"name": body.device_name, "model": body.model}, source="app")
            raise error(403, "bad_test_key", "That test key isn't valid any more. Make a new one on the hub web page.")

    existing = h.db.one("SELECT * FROM devices WHERE public_key=?", [pk])
    if existing and existing["status"] == "pending" and tkey:
        # A simulator that was waiting for approval before the key existed.
        _activate_test(h, existing["id"], tkey)
        return {"device_id": existing["id"], "status": "active"}
    if existing and existing["status"] != "revoked":
        updates: dict[str, Any] = {"app_version": body.app_version, "last_seen_at": time.time()}
        if spk and not existing.get("secure_public_key"):
            updates["secure_public_key"] = spk
        if body.apns_token:
            updates.update(apns_token=body.apns_token, apns_env=body.apns_env or "production")
        h.db.update("devices", "id", existing["id"], updates)
        return {"device_id": existing["id"], "status": existing["status"]}
    if existing:
        raise error(403, "revoked", "This device was removed. Ask Dylan to let it back in.")

    if tkey:
        if len(testkeys.active_devices(h, tkey["id"])) >= testkeys.MAX_ACTIVE_PER_KEY:
            raise error(429, "too_many_test_devices", "This test key has let in too many simulators. Remove some on the hub web page.")
        did = new_id("dev")
        h.db.insert("devices", {
            "id": did, "name": body.device_name, "model": body.model, "platform": body.platform,
            "app_version": body.app_version, "public_key": pk, "secure_public_key": spk, "status": "pending",
            "apns_token": body.apns_token, "apns_env": body.apns_env or "sandbox", "enrolled_ip": ip,
            "created_at": time.time(), "last_seen_at": time.time(),
        })
        _activate_test(h, did, tkey)
        return {"device_id": did, "status": "active"}

    pending = h.db.one("SELECT COUNT(*) AS n FROM devices WHERE status='pending'")["n"]  # type: ignore[index]
    if pending >= MAX_PENDING:
        raise error(429, "too_many_pending", "Too many devices are waiting to be approved")

    did = new_id("dev")
    h.db.insert("devices", {
        "id": did, "name": body.device_name, "model": body.model, "platform": body.platform,
        "app_version": body.app_version, "public_key": pk, "secure_public_key": spk, "status": "pending",
        "apns_token": body.apns_token, "apns_env": body.apns_env or "production", "enrolled_ip": ip,
        "created_at": time.time(), "last_seen_at": time.time(),
    })
    h.db.log("device.enroll", "ok", device_id=did, target=did, params={"name": body.device_name, "model": body.model}, source="app")
    await h.notify.send(
        roles=("admin",), level="decision", cat="devices",
        title=f"New {body.model or 'device'} joined", body=f"“{body.device_name}” is on home Wi-Fi. Whose is it?",
        actions=[{"id": "assign", "title": "Choose person"}, {"id": "revoke", "title": "Remove", "destructive": True}],
        ref=f"thomascreek://people/devices/{did}", group_key=f"device:{did}", push_category="NEW_DEVICE",
    )
    return {"device_id": did, "status": "pending"}


async def _enroll_with_code(body: EnrollBody, h: Hub, ip: str | None) -> dict[str, Any]:
    """A device away from home with a one-time code an admin made: it starts active for the named person."""
    from .. import joincodes

    try:
        pk = normalize_public_key(body.public_key)
        spk = normalize_public_key(body.secure_public_key) if body.secure_public_key else None
    except CryptoError as exc:
        raise error(400, "bad_key", str(exc)) from None
    row = joincodes.take(h.db, body.join_code or "")
    if row is None:
        h.db.log("device.enroll", "denied", detail="bad join code",
                 params={"name": body.device_name, "model": body.model}, source="app")
        raise error(403, "bad_join_code", "That code has expired or was already used. Make a new one on your iPhone.")
    person = h.db.person(row["person_id"])
    if person is None:
        raise error(403, "bad_join_code", "That code's person was removed. Make a new one on your iPhone.")
    existing = h.db.one("SELECT * FROM devices WHERE public_key=?", [pk])
    if existing and existing["status"] == "revoked":
        raise error(403, "revoked", "This device was removed. Ask Dylan to let it back in.")
    now = time.time()
    if existing:
        did = existing["id"]
        h.db.update("devices", "id", did, {"person_id": person["id"], "status": "active", "last_seen_at": now,
                                           "app_version": body.app_version})
    else:
        did = new_id("dev")
        h.db.insert("devices", {
            "id": did, "name": body.device_name, "model": body.model, "platform": body.platform,
            "app_version": body.app_version, "public_key": pk, "secure_public_key": spk, "status": "pending",
            "apns_token": body.apns_token, "apns_env": body.apns_env or "production", "enrolled_ip": ip,
            "created_at": now, "last_seen_at": now,
        })
        h.db.update("devices", "id", did, {"person_id": person["id"], "status": "active"})
    h.db.log("device.enroll", "ok", device_id=did, target=did, person_id=person["id"],
             detail="join code", params={"name": body.device_name, "model": body.model, "code": row["id"]},
             source="app")
    await h.notify.send(
        roles=("admin",), level="fyi", cat="devices",
        title=f"{body.model or 'A device'} joined with your code",
        body=f"“{body.device_name}” is now {person['name']}'s.",
        ref=f"thomascreek://people/devices/{did}", group_key=f"device:{did}",
    )
    return {"device_id": did, "status": "active"}


def _activate_test(h: Hub, device_id: str, tkey: dict[str, Any]) -> None:
    h.db.update("devices", "id", device_id, {"person_id": tkey["person_id"], "status": "active", "kind": "test",
                                             "test_key_id": tkey["id"]})
    h.db.update("test_keys", "id", tkey["id"], {"last_used_at": time.time()})
    h.db.execute("UPDATE inbox SET acked_at=? WHERE group_key=? AND acked_at IS NULL", [time.time(), f"device:{device_id}"])
    h.db.log("device.enroll", "ok", device_id=device_id, target=device_id, person_id=tkey["person_id"],
             detail=f"test simulator, key {tkey['label']}", source="app")


class ChallengeBody(BaseModel):
    device_id: str


@router.post("/auth/challenge")
async def challenge(body: ChallengeBody, h: Hub = Depends(hub)) -> dict[str, Any]:
    device = h.db.device(body.device_id)
    if device is None or device["status"] == "revoked":
        # Same answer shape either way, so ids can't be probed.
        raise error(401, "unknown_device", "Set the app up again at home")
    return {"nonce": issue_nonce(h, device["id"]), "expires_in": 120}


class TokenBody(BaseModel):
    device_id: str
    nonce: str
    signature: str


@router.post("/auth/token")
async def token(body: TokenBody, h: Hub = Depends(hub)) -> dict[str, Any]:
    device = h.db.device(body.device_id)
    if device is None or device["status"] == "revoked":
        raise error(401, "unknown_device", "Set the app up again at home")
    if not consume_nonce(h, device["id"], body.nonce):
        raise error(401, "bad_nonce", "Challenge expired, ask for a new one")
    if not verify_signature(device["public_key"], body.nonce.encode(), body.signature):
        h.db.log("auth.token", "denied", device_id=device["id"], detail="bad signature", source="app")
        raise error(401, "bad_signature", "Signature didn't match this device")
    s = h.subject_for(device, at_home=False)
    access, exp = h.tokens.issue(device["id"], s.person_id, s.role)
    h.db.update("devices", "id", device["id"], {"last_seen_at": time.time()})
    person = h.db.person(s.person_id)
    return {
        "access_token": access,
        "token_type": "bearer",
        "expires_at": iso(exp),
        "person": _person_out(person),
        "role": s.role,
    }


def _person_out(p: dict[str, Any] | None) -> dict[str, Any] | None:
    if p is None:
        return None
    out = {"id": p["id"], "name": p["name"], "role": p["role"], "avatar": p.get("avatar"),
           "ui_style": p.get("ui_style") or ("kid" if p["role"] == "child" else "standard")}
    if p["role"] == "guest":
        out["access_until"] = iso(p.get("expires_at"))
        out["area"] = (p.get("areas") or [None])[0]
    return out


class SecureKeyBody(BaseModel):
    secure_public_key: str = Field(max_length=200)


@router.post("/devices/me/secure-key")
async def renew_secure_key(body: SecureKeyBody, request: Request, c: Caller = Depends(caller),
                           h: Hub = Depends(hub)) -> dict[str, Any]:
    """Replace this phone's Face ID key after iOS destroyed the old one.

    The key is made with `.biometryCurrentSet`, so any change to the enrolled faces (a reset, an added
    appearance) makes iOS refuse it for good (CryptoTokenKit error -3). The phone then makes a new key and
    sends it here, signed by the new key behind a fresh Face ID scan (`X-TC-Confirm`). Accepted only from
    the home network or the home VPN for an approved phone; it is logged and every admin is told
    (Dylan, Dec 6 2026).
    """
    device = h.db.device(str(c.device.get("id") or ""))
    if device is None or device.get("status") != "active" or c.viewer is not None:
        raise error(403, "forbidden", "Only an approved phone can renew its own Face ID key")
    if not h.can_open_web(c.ip):
        raise error(403, "not_home", "Face ID changed on this phone. Renew it at home on Wi-Fi or the home VPN.")
    try:
        spk = normalize_public_key(body.secure_public_key)
    except CryptoError as exc:
        raise error(400, "bad_key", str(exc)) from None
    header = request.headers.get("x-tc-confirm") or ""
    nonce, _, sig = header.partition(".")
    raw = await request.body()
    if not nonce or not sig or not consume_nonce(h, device["id"], nonce) \
            or not verify_signature(spk, confirm_message(nonce, raw), sig):
        raise error(428, "confirm_required", "Confirm the new key with Face ID", nonce=issue_nonce(h, device["id"]))
    if device.get("secure_public_key") == spk:
        return {"ok": True, "changed": False}
    h.db.update("devices", "id", device["id"], {"secure_public_key": spk})
    h.db.log("device.secure_key", "ok", person_id=c.subject.person_id, device_id=device["id"], target=device["id"],
             detail="Face ID key renewed at home", params={"name": device.get("name")}, source="app")
    who = c.subject.name or "Someone"
    await h.notify.send(
        roles=("admin",), level="fyi", cat="devices",
        title=f"{who}'s {device.get('model') or 'phone'} has a new Face ID key",
        body=f"Face ID changed on “{device.get('name')}”, so it renewed its key at home. "
             "If that wasn't them, remove the device on People.",
        ref=f"thomascreek://people/devices/{device['id']}", group_key=f"device-key:{device['id']}",
    )
    return {"ok": True, "changed": True}


@router.get("/me")
async def me(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    s = c.subject
    person = h.db.person(s.person_id)
    out: dict[str, Any] = {
        "person": _person_out(person),
        "role": s.role,
        "capabilities": h.policy.capabilities_for(s),
        "device": {"id": c.device["id"], "name": c.device["name"], "status": c.device["status"]},
        "at_home": s.at_home,
        "dry_run": h.config.hub.dry_run,
        "settings_version": h.settings.version(s.person_id),
    }
    if c.viewer is not None:
        out["preview"] = {"person_id": s.person_id, "by": c.viewer.person_id}
    if h.config.hub.remote_url:
        out["remote_url"] = h.config.hub.remote_url
    if s.role == "guest":
        g = h.config.guest
        pw = h.vault.get(g.wifi_password_secret)
        out["guest"] = {"wifi_ssid": g.wifi_ssid, "wifi_password": str(pw) if pw else None,
                        "guidance": g.guidance, "host_name": g.host_name}
    if s.role == "child" and person:
        internet: dict[str, Any] = {"paused": False}
        if h.firewalla.enabled and h.firewalla.rules_for(person["id"]):
            try:
                st = await h.firewalla.internet_state(person["id"])
                internet["paused"] = st["paused"]
            except Exception as exc:  # noqa: BLE001  the child's screen says "unknown" instead
                note("me: internet state", exc, log)
                internet["unknown"] = True
        restore = next((t for t in h.timers.pending("network.restore") if t["payload"].get("person_id") == person["id"]), None)
        if restore:
            internet["until"] = iso(restore["due_at"])
        out["child"] = {"room_id": (person.get("areas") or [None])[0], "tv_device_id": person.get("tv_device"),
                        "internet": internet}
    return out


def b64(data: bytes) -> str:  # small helper for tests
    return base64.b64encode(data).decode()
