"""Backup addresses for an IPTV provider: the same logins on several domains, so one blocked address isn't an outage.

A provider is saved with one main address (`server`, as before). An admin can add backup addresses on the admin
page; the provider accepts the same usernames and passwords on each. The hub keeps a short health note per
address and every caller that builds a provider address (`iptvplay.logins`, the catalog reads, the phone relay)
uses the first address that is not marked down, in the saved order:

- a catalog read that can't reach an address marks it down and tries the next one;
- a TV's `/v1/tv/tune/fail` checks the address that stream used; when it doesn't answer, it is marked down and the
  same login plays again on the next address (before the hub moves on to another login);
- a watcher checks every address of a provider that has backups every few minutes, so the hub switches before a
  TV notices, and switches back when the main address answers again.

An address is "down" for DOWN_S after a failed check, then tried again. Nothing here logs an address: an Xtream
address is a hostname, and the full stream address carries the login.
"""

from __future__ import annotations

import asyncio
import logging
import re
import ssl
import time
from typing import Any

import httpx

log = logging.getLogger("hub.iptvaddr")

KV_BACKUPS = "iptv.addresses"
KV_HEALTH = "iptv.address_health"
DOWN_S = 15 * 60
CHECK_TIMEOUT_S = 8.0
WATCH_S = 5 * 60
MAX_BACKUPS = 8
ADDRESS_RE = re.compile(r"https?://[^\s/]+(:\d+)?(/\S*)?")


def clean(url: object) -> str:
    return str(url or "").strip().rstrip("/")


def parse_list(text: object) -> tuple[list[str], list[str]]:
    """Addresses typed one per line (or separated by commas or spaces). Returns (good, refused)."""
    good: list[str] = []
    bad: list[str] = []
    for part in re.split(r"[\s,]+", str(text or "")):
        url = clean(part)
        if not url:
            continue
        if ADDRESS_RE.fullmatch(url):
            if url not in good:
                good.append(url)
        else:
            bad.append(url)
    return good, bad


def backups(db: Any, pid: str) -> list[str]:
    raw = db.kv_get(KV_BACKUPS) or {}
    rows = raw.get(pid) if isinstance(raw, dict) else None
    return [clean(u) for u in rows if clean(u)] if isinstance(rows, list) else []


def set_backups(db: Any, pid: str, urls: list[str], primary: str = "") -> list[str]:
    """Save a provider's backup addresses (in order). The main address and repeats are dropped."""
    keep: list[str] = []
    for url in urls:
        url = clean(url)
        if url and url != clean(primary) and ADDRESS_RE.fullmatch(url) and url not in keep:
            keep.append(url)
    keep = keep[:MAX_BACKUPS]
    raw = db.kv_get(KV_BACKUPS) or {}
    raw = dict(raw) if isinstance(raw, dict) else {}
    if keep:
        raw[pid] = keep
    else:
        raw.pop(pid, None)
    db.kv_set(KV_BACKUPS, raw)
    health = _health(db)
    if pid in health:
        wanted = {clean(primary), *keep}
        health[pid] = {u: v for u, v in health[pid].items() if u in wanted}
        db.kv_set(KV_HEALTH, health)
    return keep


def forget(db: Any, pid: str) -> None:
    """A removed provider takes its backups and health notes with it."""
    for kv in (KV_BACKUPS, KV_HEALTH):
        raw = db.kv_get(kv) or {}
        if isinstance(raw, dict) and pid in raw:
            raw = dict(raw)
            raw.pop(pid, None)
            db.kv_set(kv, raw)


def addresses(db: Any, pid: str, primary: str) -> list[str]:
    """The main address, then the backups, as saved."""
    out = [clean(primary)] if clean(primary) else []
    out += [u for u in backups(db, pid) if u not in out]
    return out


def ordered(db: Any, pid: str, primary: str, now: float | None = None) -> list[str]:
    """Addresses to try, best first: those not marked down in saved order, then the down ones (soonest back first)."""
    now = time.time() if now is None else now
    every = addresses(db, pid, primary)
    if len(every) < 2:
        return every
    notes = _health(db).get(pid) or {}
    up = [u for u in every if float((notes.get(u) or {}).get("down_until") or 0) <= now]
    down = sorted((u for u in every if u not in up), key=lambda u: float((notes.get(u) or {}).get("down_until") or 0))
    return up + down


def all_down(db: Any, pid: str, primary: str, now: float | None = None) -> bool:
    """Every address of this provider was found not answering in the last DOWN_S (a name that doesn't resolve,
    a block page). Its logins can't play anything, so the pool doesn't hand them out (Dec 6 2026: a provider whose
    name stopped resolving still counted as free, and a TV's play failed on it and was then called "busy")."""
    now = time.time() if now is None else now
    every = addresses(db, pid, primary)
    notes = _health(db).get(pid) or {}
    return bool(every) and all(float((notes.get(u) or {}).get("down_until") or 0) > now for u in every)


def best(db: Any, pid: str, primary: str, now: float | None = None) -> str:
    found = ordered(db, pid, primary, now)
    return found[0] if found else clean(primary)


def note(db: Any, pid: str, url: str, ok: bool, why: str = "", now: float | None = None) -> None:
    """Remember what one address just did. A failure keeps it out of the way for DOWN_S."""
    now = time.time() if now is None else now
    url = clean(url)
    if not pid or not url:
        return
    health = _health(db)
    rows = dict(health.get(pid) or {})
    before = rows.get(url) or {}
    if ok:
        row = {"state": "ok", "at": now, "ok_at": now}
    else:
        row = {"state": "down", "at": now, "why": why[:120], "down_until": now + DOWN_S,
               "since": before.get("since") if before.get("state") == "down" else now}
        if before.get("ok_at"):
            row["ok_at"] = before["ok_at"]
    if before.get("state") != row["state"]:
        log.info("iptv provider %s: an address is now %s%s", pid, row["state"], f" ({why})" if why else "")
    rows[url] = row
    health[pid] = rows
    db.kv_set(KV_HEALTH, health)


DNS_WHY = "the name doesn't resolve (DNS)"
_DNS_WORDS = ("name or service not known", "nodename nor servname", "temporary failure in name resolution",
              "no address associated", "getaddrinfo failed", "name resolution", "no such host")


def is_dns(exc: BaseException) -> bool:
    """True when a connection failed because the provider's host name has no address (a domain blocked by DNS or
    gone), not because the server didn't answer. The words come from the resolver; they never hold the address."""
    seen: BaseException | None = exc
    for _ in range(4):
        if seen is None:
            break
        text = str(seen).casefold()
        if any(w in text for w in _DNS_WORDS):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def reason(exc: BaseException) -> str:
    """Why an address couldn't be reached, in a few words for the admin page."""
    return DNS_WHY if is_dns(exc) else "couldn't be reached"


def why_down(db: Any, pid: str, servers: list[str], now: float | None = None) -> str | None:
    """The noted reason, when every one of these addresses is down for the same reason; else None."""
    now = time.time() if now is None else now
    notes = _health(db).get(pid) or {}
    whys = {str((notes.get(clean(u)) or notes.get(u) or {}).get("why") or "") for u in servers}
    downs = [float((notes.get(clean(u)) or notes.get(u) or {}).get("down_until") or 0) > now for u in servers]
    return next(iter(whys)) if servers and all(downs) and len(whys) == 1 else None


def status(db: Any, pid: str, primary: str, now: float | None = None) -> list[dict[str, Any]]:
    """Each address with its last check, for the admin page. `in_use` marks the one the hub uses now."""
    now = time.time() if now is None else now
    notes = _health(db).get(pid) or {}
    using = best(db, pid, primary, now)
    out = []
    for i, url in enumerate(addresses(db, pid, primary)):
        row = notes.get(url) or {}
        down = float(row.get("down_until") or 0) > now
        out.append({"address": url, "main": i == 0, "in_use": url == using,
                    "state": "down" if down else ("ok" if row.get("state") == "ok" else "unknown"),
                    "why": row.get("why") if down else None, "at": row.get("at"),
                    "since": row.get("since") if down else None})
    return out


_TLS: list[ssl.SSLContext] = []


def _tls() -> ssl.SSLContext:
    """One TLS context for every check: a new client built one each time, reading the system's certificates on the
    loop (1.3 s under start-up load, Dec 23 2026 stalls)."""
    if not _TLS:
        make = getattr(httpx, "create_ssl_context", None)  # httpx's own (its CA bundle), as a plain client uses
        _TLS.append(make() if make is not None else ssl.create_default_context())
    return _TLS[0]


async def check(url: str, username: str, password: str, transport: Any = None,
                on_info: Any = None) -> tuple[bool, str]:
    """Does the provider answer on this address? (ok, short reason). Login refusals still count as answering:
    the address works, the login is a separate problem."""
    try:
        async with httpx.AsyncClient(timeout=CHECK_TIMEOUT_S, follow_redirects=False, transport=transport,
                                     verify=_tls()) as c:
            r = await c.get(f"{clean(url)}/player_api.php", params={"username": username, "password": password})
    except httpx.TimeoutException:
        return False, "didn't answer in time"
    except httpx.HTTPError as exc:
        return False, reason(exc)
    if r.status_code in (301, 302, 303, 307, 308):
        return False, "sent the hub somewhere else (often a block page)"
    if r.status_code in (401, 403):
        return True, "answered (the login was refused)"
    if r.status_code >= 400:
        return False, f"answered {r.status_code}"
    try:
        body = r.json()
    except ValueError:
        return False, "answered with a web page, not the provider (often a block page)"
    if not isinstance(body, (dict, list)):
        return False, "answered with something that isn't the provider"
    info = body.get("user_info") if isinstance(body, dict) else None
    if on_info is not None and isinstance(info, dict):
        try:
            on_info(info)  # expiry and connections, for the status the phone and admin page show
        except Exception as exc:  # noqa: BLE001 - a bad user_info must not fail the address check
            log.info("iptv provider check: user_info not kept (%s)", type(exc).__name__)
    return True, "answered"


async def check_provider(db: Any, pid: str, primary: str, username: str, password: str,
                         transport: Any = None, now: float | None = None, on_info: Any = None) -> list[dict[str, Any]]:
    """Check every address of one provider (in parallel) and note the answers."""
    every = addresses(db, pid, primary)
    answers = await asyncio.gather(*(check(u, username, password, transport, on_info) for u in every))
    for url, (ok, why) in zip(every, answers, strict=True):
        note(db, pid, url, ok, "" if ok else why, now)
    return status(db, pid, primary, now)


async def check_all(h: Any, *, only_with_backups: bool = True) -> dict[str, list[dict[str, Any]]]:
    """Check each provider's addresses with its first login. Providers without backups are skipped by default:
    there is nothing to switch to."""
    from . import iptvplay

    out: dict[str, list[dict[str, Any]]] = {}
    seen: set[str] = set()
    transport = getattr(getattr(h, "tv_catalog", None), "_transport", None)
    for lg in iptvplay.logins(h):
        pid = lg["provider"]
        if pid in seen:
            continue
        primary = lg.get("primary") or lg["server"]
        if only_with_backups and not backups(h.db, pid):
            continue
        secret = lg.get("password_secret") or ""
        password = str(h.vault.get(secret) or "") if secret and h.vault.has(secret) else ""
        if not password:
            continue
        seen.add(pid)
        try:
            out[pid] = await check_provider(
                h.db, pid, primary, lg["username"], password, transport,
                on_info=lambda info, pid=pid, login=lg["login"]: iptvplay.note_usage(h, pid, login, info))
        except Exception as exc:  # noqa: BLE001 - one provider's check must not stop the rest
            log.info("iptv provider %s: address check failed (%s)", pid, type(exc).__name__)
    return out


class AddressWatch:
    """Checks every provider's addresses every WATCH_S, so playback moves to a backup address, or off a provider
    that doesn't answer at all, before anyone sees a failure."""

    def __init__(self, h: Any) -> None:
        self.h = h
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(60)
        while True:
            try:
                await check_all(self.h, only_with_backups=False)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.info("iptv address watch: %s", type(exc).__name__)
            await asyncio.sleep(WATCH_S)


def _health(db: Any) -> dict[str, dict[str, Any]]:
    raw = db.kv_get(KV_HEALTH) or {}
    return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}
