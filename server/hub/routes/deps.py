"""Request authentication and the secure-tier check."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from ..crypto import CryptoError, confirm_message, new_nonce, verify_signature
from ..policy import WALL_PLATFORM, Subject
from ..state import Hub
from ..tvapp import TvAppError

log = logging.getLogger("hub.deps")

NONCE_TTL_S = 120


def hub(request: Request) -> Hub:
    return request.app.state.hub


class HubHTTPError(HTTPException):
    def __init__(self, status: int, body: dict[str, Any]):
        super().__init__(status_code=status, detail=body)


def error(status: int, error: str, message: str | None = None, **extra: Any) -> HubHTTPError:
    body: dict[str, Any] = {"error": error}
    if message:
        body["message"] = message
    body.update(extra)
    return HubHTTPError(status, body)


def http_error_handler(_request: Request, exc: HTTPException) -> JSONResponse:
    body = exc.detail if isinstance(exc.detail, dict) else {"error": "error", "message": str(exc.detail)}
    return JSONResponse(body, status_code=exc.status_code, headers=getattr(exc, "headers", None))


def caller_ip(request: Request, h: Hub) -> str | None:
    peer = request.client.host if request.client else None
    return h.client_ip(peer, request.headers.get("x-forwarded-for"))


@dataclass
class Caller:
    subject: Subject
    device: dict[str, Any]
    ip: str | None
    # Set while an admin previews the app as someone else ("View as"): the admin's own subject.
    viewer: Subject | None = None


VIEW_AS_HEADER = "x-tc-view-as"
# The only changes allowed while previewing: that person's favorites and Home layout.
PREVIEW_WRITES = ("/v1/me/settings", "/v1/me/favorites")


PAGE_COOKIE = "tc_page"


def _token_from(request: Request, allow_cookie: bool) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    # The page cookie only works for the holiday-lights pages, never the rest of the API.
    return request.cookies.get(PAGE_COOKIE) if allow_cookie else None


# A phone's "last seen" is written at most this often. Writing it on every call (a phone polls /v1/tv/phone/tvs
# every few seconds) made each call wait its turn for the database's writer, and dropped every small read the hub
# keeps between writes (Nov 21 2026: phone calls up to 3.8 s with no stall on the hub's loop).
SEEN_EVERY_S = 30.0


def caller(request: Request, h: Hub = Depends(hub), *, allow_cookie: bool = False) -> Caller:
    token = _token_from(request, allow_cookie)
    if not token:
        raise error(401, "unauthorized", "Sign in from the app")
    try:
        claims = h.tokens.verify(token)
    except CryptoError:
        raise error(401, "unauthorized", "Token expired") from None
    if claims.get("kind") == "tv":
        return _tv_caller(request, h, claims)
    device = h.db.device(claims["sub"])
    if device is None or device["status"] == "revoked":
        raise error(401, "revoked", "This device was removed from the house")
    ip = caller_ip(request, h)
    at_home = h.is_home(ip)
    now = time.time()
    if now - float(device.get("last_seen_at") or 0) >= SEEN_EVERY_S:
        h.db.update("devices", "id", device["id"], {"last_seen_at": now})
    subject = h.subject_for(device, at_home)
    if at_home and device.get("kind", "phone") == "phone" and device.get("platform") != WALL_PLATFORM:
        # Who's home by Wi-Fi: learn which Firewalla device this phone is (an in-memory lookup).
        # A wall tablet never leaves the house, so it says nothing about anyone, the child whose room it is in
        # included. A test simulator (kind "test") runs on a Mac that is always home, so it never teaches one.
        try:
            h.household.wifi.saw_at_home(subject.person_id, subject.role, device["id"], ip)
        except Exception as exc:  # noqa: BLE001  never fails the call
            log.info("wifi presence learn failed: %s", type(exc).__name__)
    view_as = request.headers.get(VIEW_AS_HEADER)
    if not view_as:
        return Caller(subject, device, ip)
    # "View as": only an admin's own phone can ask, and the hub then answers exactly as it would
    # for that person. Nothing that changes the house is allowed while previewing.
    if subject.role != "admin":
        raise error(403, "forbidden", "Only an admin can view the app as someone else")
    person = h.db.person(view_as)
    if person is None or person["id"] == subject.person_id or person["role"] == "pending":
        raise error(404, "not_found", "No such person to view as")
    viewed = h.subject_for_person(person, at_home, device["id"])
    if request.method not in ("GET", "HEAD", "OPTIONS") and not request.url.path.startswith(PREVIEW_WRITES):
        raise error(403, "preview_only", f"Viewing as {person['name']}: nothing in the house changes", preview=True)
    return Caller(viewed, device, ip, viewer=subject)


def _tv_caller(request: Request, h: Hub, claims: dict[str, Any]) -> Caller:
    """A TV bearer. The role is rebuilt from the TV record, and the call has to be at home."""
    if request.headers.get(VIEW_AS_HEADER):
        raise error(403, "forbidden", "A TV can't view as someone else")
    ip = caller_ip(request, h)
    if not h.is_home(ip):
        raise error(403, "not_home", "The TV app talks to the hub only on the home network")
    if not claims.get("key") or not claims.get("tv"):
        raise error(401, "unauthorized", "Sign in from the TV again")
    try:
        subject, device = h.tv_app.session(str(claims["tv"]), claims.get("per") or None, str(claims["key"]))
    except TvAppError as exc:
        raise error(exc.status, exc.code, exc.message) from None
    return Caller(subject, device, ip)


def issue_nonce(h: Hub, device_id: str) -> str:
    nonce = new_nonce()
    now = time.time()
    h.db.execute("DELETE FROM nonces WHERE expires_at < ?", [now])
    h.db.insert("nonces", {"nonce": nonce, "device_id": device_id, "expires_at": now + NONCE_TTL_S, "used": 0})
    return nonce


def consume_nonce(h: Hub, device_id: str, nonce: str) -> bool:
    cur = h.db.execute(
        "UPDATE nonces SET used=1 WHERE nonce=? AND device_id=? AND used=0 AND expires_at>=?",
        [nonce, device_id, time.time()],
    )
    return cur.rowcount == 1


async def require_confirm(request: Request, h: Hub, c: Caller, tier: str) -> None:
    """Secure and admin tiers need a signature from the biometric-bound key.

    The header is `X-TC-Confirm: <nonce>.<base64 ES256 signature>` where the
    signature covers `<nonce>.<hex sha256 of the raw request body>`. Without it
    the hub answers 428 with a fresh nonce.
    """
    if tier not in ("secure", "admin"):
        return
    if tier == "secure" and c.subject.wall and request.headers.get("x-tc-via") == "ask":
        # Asked for in words, which can be misheard: a door or the garage waits for a tap on the tablet. The tap sends
        # the same request without this header, so it runs like the tile's own button.
        raise error(428, "confirm_required", "Tap to confirm", nonce=issue_nonce(h, c.device["id"]))
    if tier == "secure" and c.subject.wall:
        # Our wall tablet app at home has no Face ID. Dylan chose full control on the wall tablets (Dec 23 2026):
        # unlocking a door or opening the garage there needs no confirmation. Admin-tier steps still refuse it.
        h.db.log("wall.secure", "allowed", person_id=c.subject.person_id, device_id=c.device["id"],
                 detail=request.url.path, source="hub")
        return
    secure_key = c.device.get("secure_public_key")
    if not secure_key:
        raise error(403, "forbidden", "This device can't confirm with Face ID", ask_parent=False)
    header = request.headers.get("x-tc-confirm")
    if not header or "." not in header:
        raise error(428, "confirm_required", "Confirm with Face ID", nonce=issue_nonce(h, c.device["id"]))
    nonce, sig = header.split(".", 1)
    body = await request.body()
    if not consume_nonce(h, c.device["id"], nonce) or not verify_signature(secure_key, confirm_message(nonce, body), sig):
        raise error(428, "confirm_required", "Face ID check failed, try again", nonce=issue_nonce(h, c.device["id"]))


def need(h: Hub, c: Caller, cap: str) -> None:
    if not h.policy.has(c.subject, cap):
        raise error(403, "forbidden", "Not available for this person", ask_parent=c.subject.is_child_like)


def kids_view(subject: Subject, profile: str | None) -> Subject:
    """The caller as a child when it asks for the kids' view (`profile=kids`): an Apple TV with its Kids switch on and
    nobody picked (Dec 23 2026: its library and search read the grown-up lists). Asking only ever narrows: any other
    value, or a caller that is already child-like, is returned as it is."""
    if profile != "kids" or subject.is_child_like:
        return subject
    return replace(subject, role="child")
