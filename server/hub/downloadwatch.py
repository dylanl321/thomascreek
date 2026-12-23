"""Downloads that quietly stopped: Radarr and Sonarr queue rows stuck on an error, and their own health warnings.

Both apps answer their status ping while dozens of downloads sit stopped behind them (Dec 22 2026: the seedbox
filled up and 127 torrents stopped with "Quota exceeded", and the services page still said OK). Every CHECK_S the
hub reads both queues and both health lists, groups the stuck rows by reason, and puts one line on the admin's
"Needs you" list once enough are stuck (`attention`). The "Why is this broken?" answer reads `latest`.

Only counts, reasons and a few titles are kept. Reasons and health messages pass through `clean`, which drops
addresses (an indexer or client address can carry a login).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.downloadwatch")

CHECK_S = 600.0
STUCK_MIN = 5            # fewer stuck rows than this is ordinary churn
BAD_AT = 20              # this many stuck, or a download client the app can't reach, is "broken"
PAGE = 500

_URL = re.compile(r"[a-z][a-z0-9+.-]*://\S+", re.I)
_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
_HOST = re.compile(r"\b[a-z0-9][a-z0-9.-]*\.[a-z]{2,}(?::\d+)?\b", re.I)
_NUM = re.compile(r"\d+")


def clean(text: Any, limit: int = 200, hosts: bool = True) -> str:
    """A message with addresses (and host names, unless it is a release name) taken out."""
    t = str(text or "").replace("\n", " ").strip()
    t = _IP.sub("[address]", _URL.sub("[url]", t))
    if hosts:
        t = _HOST.sub("[host]", t)
    return t[:limit]


def reason_of(rec: dict[str, Any]) -> str | None:
    """Why a queue row is stuck, or None when it isn't."""
    status = str(rec.get("trackedDownloadStatus") or "").lower()
    state = str(rec.get("status") or "").lower()
    msgs: list[str] = []
    for m in rec.get("statusMessages") or []:
        msgs.extend(str(x) for x in (m.get("messages") or []) if x)
        if not m.get("messages") and m.get("title"):
            msgs.append(str(m["title"]))
    err = rec.get("errorMessage")
    if err:
        msgs.insert(0, str(err))
    if status not in ("warning", "error") and state not in ("warning", "failed", "failedpending") and not err:
        return None
    return clean(msgs[0] if msgs else state or status or "stalled", 120) or "stalled"


def group_key(reason: str) -> str:
    """Rows stuck for the same reason group together even when the reason carries a size or a count."""
    return _NUM.sub("#", reason.lower()).strip()


def summarize(queues: dict[str, list[dict[str, Any]]], health: dict[str, list[dict[str, Any]]],
              now: float) -> dict[str, Any]:
    reasons: dict[str, dict[str, Any]] = {}
    total = stuck = 0
    for app, rows in queues.items():
        for rec in rows:
            total += 1
            why = reason_of(rec)
            if not why:
                continue
            stuck += 1
            g = reasons.setdefault(group_key(why), {"reason": why, "count": 0, "apps": [], "titles": []})
            g["count"] += 1
            if app not in g["apps"]:
                g["apps"].append(app)
            if len(g["titles"]) < 3 and rec.get("title"):
                g["titles"].append(clean(rec["title"], 80, hosts=False))
    problems = []
    for app, items in health.items():
        for i in items:
            kind = str(i.get("type") or "").lower()
            if kind not in ("error", "warning"):
                continue
            problems.append({"app": app, "level": kind, "source": str(i.get("source") or ""),
                             "message": clean(i.get("message"), 200)})
    top = sorted(reasons.values(), key=lambda g: -g["count"])
    client_down = any(p["level"] == "error" and "downloadclient" in p["source"].lower() for p in problems)
    return {"at": now, "total": total, "stuck": stuck, "reasons": top[:6], "health": problems[:10],
            "client_down": client_down}


class DownloadWatch:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self.latest: dict[str, Any] | None = None
        self.error: str | None = None
        self._task: asyncio.Task[None] | None = None

    def apps(self) -> list[Any]:
        return [a for a in (getattr(self.hub, "radarr", None), getattr(self.hub, "sonarr", None))
                if a is not None and a.enabled]

    def start(self) -> None:
        if self._task is None and self.apps():
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(90)
        while True:
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - next pass tries again
                log.info("download watch: %s", type(exc).__name__)
            await asyncio.sleep(CHECK_S)

    async def check(self, now: float | None = None) -> dict[str, Any] | None:
        now = time.time() if now is None else now
        queues: dict[str, list[dict[str, Any]]] = {}
        health: dict[str, list[dict[str, Any]]] = {}
        errors = []
        for a in self.apps():
            try:
                q = await a.get_json("/api/v3/queue", params={"pageSize": PAGE})
                queues[a.name] = list((q or {}).get("records") or []) if isinstance(q, dict) else []
                hl = await a.get_json("/api/v3/health")
                health[a.name] = hl if isinstance(hl, list) else []
            except Exception as exc:  # noqa: BLE001 - the services page already says when the app is down
                errors.append(f"{a.name}: {type(exc).__name__}")
        if not queues and errors:
            self.error = "; ".join(errors)
            return self.latest
        self.error = "; ".join(errors) or None
        self.latest = summarize(queues, health, now)
        return self.latest

    def attention(self) -> dict[str, str] | None:
        """One "Needs you" line when downloads are stuck, or None."""
        s = self.latest
        if not s:
            return None
        if s["stuck"] < STUCK_MIN and not s["client_down"]:
            return None
        top = s["reasons"][0] if s["reasons"] else None
        level = "bad" if s["stuck"] >= BAD_AT or s["client_down"] else "warn"
        if s["stuck"]:
            what = f"{s['stuck']} download{'s' if s['stuck'] != 1 else ''} stuck"
            why = top["reason"] if top else "stalled"
        else:
            what = "Downloads can't reach their download client"
            why = next((p["message"] for p in s["health"] if "downloadclient" in p["source"].lower()), "")
        slug = re.sub(r"[^a-z]+", "-", group_key(top["reason"])).strip("-")[:40] if top else "client"
        return {"kind": "downloads", "key": f"downloads:{slug}", "level": level, "text": f"{what}: {why}",
                "link": "/admin/why?key=" + f"downloads:{slug}", "name": "Downloads",
                "short": f"{s['stuck']} stuck" if s["stuck"] else "Client unreachable"}
