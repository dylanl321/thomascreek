"""A TV on the home network asks to join. A parent taps once.

The install id is the stable identity. A TV that was already approved gets back in at
once only when it proves it still holds its key: it signs "tvpair:<install id>:<unix
seconds>" with the key the hub has. Without that proof (a wiped TV with a new key, an
older app that does not sign, or anyone else on the network using its id) a parent taps
once, the TV keeps its room, profile and name, and the stored TV is left as it is until
then. A new id waits fifteen minutes. The same address cannot ask more than eight times
in ten minutes.
"""

from __future__ import annotations

import re
import time
from typing import Any

from .crypto import CryptoError, normalize_public_key, verify_signature
from .db import new_id
from .home import iso
from .tvapp import TvAppError
from .tvboxnames import generic, keeps
from .tvonnow import seen

KV = "tv.pair"
TTL_S = 15 * 60
RATE_N = 8
RATE_WINDOW_S = 600
PROOF_SKEW_S = 300
_INSTALL = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


class TvPair:
    def __init__(self, hub: Any):
        self.hub = hub
        self._hits: dict[str, list[float]] = {}

    def request(self, ip: str | None, body: dict[str, Any], now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        self._limit(ip or "", now)
        install_id = str(body.get("install_id") or "")
        if not _INSTALL.fullmatch(install_id):
            raise TvAppError(400, "bad_install_id", "install_id must be 16-64 letters, digits, - or _")
        try:
            public_key = normalize_public_key(str(body.get("public_key") or ""))
        except CryptoError as exc:
            raise TvAppError(400, "bad_key", "The TV key wasn't readable") from exc
        name = str(body.get("name") or "TV").strip()[:80] or "TV"
        model = str(body.get("model") or "").strip()[:80] or None
        version = str(body.get("app_version") or "").strip()[:40] or None
        room, room_name = _room(self.hub, body.get("suggested_room"))
        # What the app can do (e.g. load its lists through the hub, hub/tvxtream.py); kept with the TV.
        caps = [str(cap)[:32] for cap in body["caps"][:16]] if isinstance(body.get("caps"), list) else None
        tvs = self.hub.tv_app.tvs()
        existing = tvs.get(install_id)
        if existing and existing.get("status") == "approved":
            why = _why_not_proven(existing, install_id, body, now)
            if why is None:
                if caps is not None:
                    existing["caps"] = caps
                existing.update(public_key=public_key, name=keeps(existing, name), model=model or existing.get("model"),
                                app_version=version or existing.get("app_version"), ip=ip)
                seen(existing, now)
                tvs[install_id] = existing
                self.hub.tv_app._save_tvs(tvs)
                return self._approved(install_id)
            # Not proven: ask a parent once. The approved TV keeps working with its own key meanwhile.
            # Say which check failed, so "asks every time" is found from the log (Dec 22 2026: the basement Apple
            # TV asked on every launch and the log could not tell an unsigned old build from a wrong clock).
            self.hub.db.log("tv.pair", "held", target=install_id,
                            detail=f"approved TV asked again without its key ({why})", source="tv")
            return self._ask(install_id, keeps(existing, name), model, room, room_name, now,
                             rekey={"public_key": public_key, "app_version": version, "ip": ip,
                                    "profile": existing.get("profile") or "adult"})
        if existing is None and self.hub.tv_app.full(now):
            raise TvAppError(429, "too_many", "Too many TVs are waiting for approval. Approve or turn some away on the hub.")
        tvs = self.hub.tv_app.tvs()
        box = self._box_for(ip) if not (existing and existing.get("status") == "revoked") else None
        if box is not None:
            # An adult added this box on the hub (TVs and boxes, or the admin page): the TV on that address
            # is approved with the box's profile, with no second tap on the iPhone.
            record = dict(existing or {"created_at": now})
            record.update(public_key=public_key, name=box.get("name") or name, model=model, app_version=version,
                          last_seen_at=now, ip=ip, status="pending", profile=box.get("profile") or "adult")
            if caps is not None:
                record["caps"] = caps
            if box.get("room") or (room and not record.get("room")):
                record["room"] = box.get("room") or room
            tvs[install_id] = record
            self.hub.tv_app._save_tvs(tvs)
            self.hub.tv_app.set_tv(install_id, status="approved")
            self.hub.bus.publish({"type": "tv_pair", "data": {"install_id": install_id, "name": record["name"],
                                                              "status": "approved"}})
            return self._approved(install_id)
        record = dict(existing or {"status": "pending", "profile": "adult", "created_at": now})
        name = keeps(record, name)
        record.update(public_key=public_key, name=name, model=model, app_version=version, last_seen_at=now, ip=ip,
                      status="pending")
        if caps is not None:
            record["caps"] = caps
        if room and not record.get("room"):
            record["room"] = room
        tvs[install_id] = record
        self.hub.tv_app._save_tvs(tvs)
        return self._ask(install_id, name, model, room, room_name, now)

    def _ask(self, install_id: str, name: str, model: str | None, room: str | None, room_name: str | None,
             now: float, rekey: dict[str, Any] | None = None) -> dict[str, Any]:
        """Open (or refresh) the one pending row for this TV and tell the parents once."""
        pending = self._live(now)
        current = next((row for row in pending if row.get("install_id") == install_id
                        and row.get("status") not in ("approved", "denied")), None)
        fresh = current is None
        if current is None:
            current = {"pair_id": new_id("pair"), "install_id": install_id, "notified": False}
        current.update(name=name, model=model, suggested_room=room, suggested_room_name=room_name,
                       expires_at=now + TTL_S)
        if rekey is not None:
            current["rekey"] = rekey
        else:
            current.pop("rekey", None)
        pending = [row for row in pending if row.get("install_id") != install_id]
        pending.append(current)
        self._save(pending)
        if fresh or not current.get("notified"):
            current["notified"] = True
            self._save(pending)
            self._tell(current)
        return _pending_body(current)

    def _box_for(self, ip: str | None) -> dict[str, Any] | None:
        """A box an adult set up on the hub, at this exact address."""
        if not ip:
            return None
        box = (self.hub.tv_app.boxes() or {}).get(ip)
        return box if isinstance(box, dict) and box.get("setup") else None

    def rename_pending(self, install_id: str, name: str) -> None:
        """The hub found this TV's real name: the waiting row on the iPhone shows it too."""
        pending = self._live(time.time())
        hit = False
        for row in pending:
            if row.get("install_id") == install_id and row.get("status") not in ("approved", "denied"):
                row["name"] = name
                hit = True
        if hit:
            self._save(pending)

    def poll(self, pair_id: str, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        row = self._one(pair_id, now)
        if row is None:
            return {"status": "expired"}
        if row.get("status") == "denied":
            return {"status": "denied"}
        if row.get("status") == "approved":
            return self._approved(str(row["install_id"]))
        return _pending_body(row)

    def pending(self, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        rows = []
        for row in self._live(now):
            if row.get("status") in ("approved", "denied"):
                continue
            rows.append({
                "pair_id": row["pair_id"], "install_id": row["install_id"], "name": row.get("name"),
                "model": row.get("model"), "suggested_room": row.get("suggested_room"),
                "suggested_room_name": row.get("suggested_room_name"), "expires_at": iso(row.get("expires_at")),
            })
        return {"pending": rows}

    def approve(self, pair_id: str, body: dict[str, Any], now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        row = self._one(pair_id, now)
        if row is None or row.get("status") in ("denied",):
            return {"ok": False, "status": "expired"}
        if row.get("status") == "approved":
            return {"ok": True, "status": "approved"}
        rekey = row.get("rekey") if isinstance(row.get("rekey"), dict) else None
        profile = body.get("profile") or (rekey or {}).get("profile") or "adult"
        if profile not in ("adult", "kids"):
            raise TvAppError(400, "bad_profile", "Profile is adult or kids")
        room_id, _room_name = _room(self.hub, str(body.get("room") or row.get("suggested_room") or ""))
        typed = str(body.get("name") or "").strip()[:80]
        tv_now = self.hub.tv_app.tvs().get(str(row["install_id"])) or {}
        # The hub may have found the TV's real name since the row was made; a typed name wins over both.
        name = typed or keeps(tv_now, row.get("name")) or "TV"
        if rekey is not None:
            # A known TV asked again with a new key: the parent's tap moves the TV to that key
            tvs = self.hub.tv_app.tvs()
            tv = tvs.get(str(row["install_id"]))
            if tv is None:
                return {"ok": False, "status": "expired"}
            tv.update(public_key=rekey.get("public_key") or tv.get("public_key"),
                      app_version=rekey.get("app_version") or tv.get("app_version"), ip=rekey.get("ip") or tv.get("ip"))
            seen(tv, now)
            tvs[str(row["install_id"])] = tv
            self.hub.tv_app._save_tvs(tvs)
        try:
            named = bool(typed) and not generic(typed, tv_now.get("model"))
            self.hub.tv_app.set_tv(str(row["install_id"]), status="approved", profile=profile, name=name, named=named,
                                   **({"room": room_id} if room_id else {}))
        except TvAppError:
            return {"ok": False, "status": "expired"}
        row["status"] = "approved"
        self._replace(row, now)
        self.hub.bus.publish({"type": "tv_pair", "data": {**_public(row), "status": "approved"}})
        return {"ok": True, "status": "approved"}

    def deny(self, pair_id: str, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        row = self._one(pair_id, now)
        if row is None:
            return {"ok": False, "status": "expired"}
        row["status"] = "denied"
        self._replace(row, now)
        install_id = str(row["install_id"])
        tv = self.hub.tv_app.tvs().get(install_id)
        if tv and tv.get("status") == "pending":
            self.hub.tv_app.remove_tv(install_id)
        self.hub.bus.publish({"type": "tv_pair", "data": {**_public(row), "status": "denied"}})
        return {"ok": True, "status": "denied"}

    def _approved(self, install_id: str) -> dict[str, Any]:
        tv = self.hub.tv_app.tvs().get(install_id) or {}
        subject = self.hub.tv_app.subject_for(tv, install_id, None)
        device = self.hub.tv_app._device(tv, install_id)
        fingerprint = self.hub.tv_app.key_fingerprint(tv)
        access, exp = self.hub.tokens.issue(device["id"], subject.person_id, subject.role, extra={
            "kind": "tv", "tv": install_id, "key": fingerprint,
        })
        return {
            "status": "approved",
            "access_token": access,
            "token_type": "bearer",
            "expires_at": iso(exp),
            "expires_in": max(0, int(exp - time.time())),
            "role": subject.role,
            "profile": tv.get("profile") or "adult",
            "room": tv.get("room"),
            "capabilities": self.hub.policy.capabilities_for(subject),
            "tv": {"id": install_id, "name": tv.get("name") or "TV"},
            "config": self.hub.tv_app.approved_config(install_id),
        }

    def _tell(self, row: dict[str, Any]) -> None:
        data = _public(row)
        data["status"] = "pending"
        self.hub.bus.publish({"type": "tv_pair", "data": data})
        notify = getattr(self.hub, "notify", None)
        if notify is None:
            return
        try:
            import asyncio
            loop = asyncio.get_running_loop()
            loop.create_task(notify.send(
                title=f"{row.get('name') or 'A TV'} wants to join",
                body="Open Thomas Creek to allow it.",
                cat="systems", level="decision", roles=("admin",),
                ref="thomascreek://tv", group_key=f"tv-pair:{row['pair_id']}",
            ))
        except RuntimeError:
            pass

    def _limit(self, ip: str, now: float) -> None:
        hits = [stamp for stamp in self._hits.get(ip, []) if now - stamp < RATE_WINDOW_S]
        if len(hits) >= RATE_N:
            raise TvAppError(429, "rate_limited", "Wait a moment and try again.")
        hits.append(now)
        self._hits[ip] = hits

    def _live(self, now: float) -> list[dict[str, Any]]:
        raw = self.hub.db.kv_get(KV) or []
        if not isinstance(raw, list):
            return []
        kept = []
        for row in raw:
            if not isinstance(row, dict):
                continue
            if float(row.get("expires_at") or 0) <= now and row.get("status") not in ("approved", "denied"):
                continue
            kept.append(row)
        return kept

    def _save(self, rows: list[dict[str, Any]]) -> None:
        self.hub.db.kv_set(KV, rows[-40:])

    def _one(self, pair_id: str, now: float) -> dict[str, Any] | None:
        for row in self._live(now):
            if row.get("pair_id") == pair_id:
                return row
        return None

    def _replace(self, row: dict[str, Any], now: float) -> None:
        rows = [item for item in self._live(now) if item.get("pair_id") != row.get("pair_id")]
        rows.append(row)
        self._save(rows)


def _why_not_proven(tv: dict[str, Any], install_id: str, body: dict[str, Any], now: float) -> str | None:
    """None when the request is signed with the key the hub holds for this TV, within five minutes; otherwise
    which check failed, in a few words for the activity log (never the signature or the key)."""
    try:
        ts = int(body.get("ts") or 0)
    except (TypeError, ValueError):
        ts = 0
    signature = str(body.get("signature") or "")
    if not ts or not signature:
        return "not signed: an app build that does not sign its rejoin"
    if abs(now - ts) > PROOF_SKEW_S:
        return f"TV clock off by {int(ts - now):+d} s"
    if not tv.get("public_key"):
        return "the hub holds no key for this TV"
    try:
        good = verify_signature(str(tv["public_key"]), f"tvpair:{install_id}:{ts}".encode(), signature)
    except Exception:  # noqa: BLE001 - an unreadable stored key is no proof
        good = False
    return None if good else "signed with a different key"


def _proves(tv: dict[str, Any], install_id: str, body: dict[str, Any], now: float) -> bool:
    """The request is signed with the key the hub holds for this TV, within five minutes."""
    return _why_not_proven(tv, install_id, body, now) is None


def _pending_body(row: dict[str, Any]) -> dict[str, Any]:
    return {"status": "pending", "pair_id": row["pair_id"], "expires_at": iso(row.get("expires_at")), "poll_after_s": 2}


def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "pair_id": row.get("pair_id"), "install_id": row.get("install_id"), "name": row.get("name"),
        "model": row.get("model"), "suggested_room": row.get("suggested_room"),
    }


def _room(hub: Any, value: object) -> tuple[str | None, str | None]:
    if not isinstance(value, str) or not value.strip():
        return None, None
    text = value.strip()
    areas = hub.home.areas or {}
    if text in areas:
        return text, areas[text].get("name")
    folded = text.casefold()
    for area_id, area in areas.items():
        name = str(area.get("name") or "")
        if area_id.casefold() == folded or name.casefold() == folded or area_id.replace("_", " ") == folded:
            return area_id, name or None
    if re.fullmatch(r"[a-z0-9_]{1,40}", text):
        return text, None
    return None, None
