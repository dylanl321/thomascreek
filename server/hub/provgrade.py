"""A grade for each IPTV provider from real plays, for the Playlists lab (Dec 6 2026).

Every stream test (hub/streamtest.py) adds one line per copy it played to that provider's history. A grade reads
the last WINDOW_S of it, together with whether the provider's addresses answer:

- played: copies that started and kept playing (half the grade);
- start: the median time to the first picture (a fifth: 1.5 s or less is full marks, 5 s or more none);
- picture: plays at 1080 lines or more (a tenth);
- honest labels: names whose 4K, FHD or HD matched the picture (a tenth);
- steady: live plays without a stall (a tenth).

Fewer than MIN_PLAYS plays gives no letter. A provider with no address answering is graded F whatever its past.
A sample check (`sample_check`) tests a few titles that several providers carry, so the grades compare like with
like; the hub runs one each night in the quiet hours, and the admin page can start one. Counts only.
"""

from __future__ import annotations

import asyncio
import logging
import statistics
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from . import iptvaddr, iptvcanon, iptvplay, streamtest

log = logging.getLogger("hub.provgrade")

WINDOW_S = 7 * 86400
MIN_PLAYS = 3
SAMPLE_LIVE = 4
SAMPLE_FILMS = 2
NIGHT_HOUR = 4  # house time: one sample check between 04:00 and 05:00
LOOP_S = 900
KV_LAST_NIGHT = "iptv.grade_night"

_state: dict[str, Any] = {"sampling": False}


def _letter(score: float) -> str:
    return "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 55 else "D" if score >= 40 else "F"


def grade(rows: list[dict[str, Any]], *, reachable: bool = True, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    rows = [r for r in rows if now - float(r.get("at") or 0) <= WINDOW_S]
    played = [r for r in rows if r.get("ok")]
    starts = [int(r["first_ms"]) for r in played if r.get("first_ms") is not None]
    heights = [int(r["height"]) for r in played if r.get("height")]
    live = [r for r in played if r.get("kind") == "live" and r.get("stalls") is not None]
    hd = round(sum(1 for x in heights if x >= 1000) / len(heights), 2) if heights else None
    steady = round(sum(1 for r in live if not r["stalls"]) / len(live), 2) if live else None
    out: dict[str, Any] = {"plays": len(rows), "played": len(played),
                           "median_start_ms": round(statistics.median(starts)) if starts else None,
                           "hd_share": hd, "mislabelled": sum(1 for r in played if r.get("label")),
                           "steady_share": steady, "reachable": reachable}
    if not reachable:
        out.update({"grade": "F", "score": 0, "why": "no address answering"})
        return out
    if len(rows) < MIN_PLAYS:
        out.update({"grade": None, "score": None, "why": f"{len(rows)} of {MIN_PLAYS} plays needed"})
        return out
    score = 50 * len(played) / len(rows)
    if starts:
        median = statistics.median(starts) / 1000
        score += 20 * max(0.0, min(1.0, (5 - median) / 3.5))
    score += 10 * (out["hd_share"] if out["hd_share"] is not None else 0.5)
    score += 10 * (1 - out["mislabelled"] / len(played) if played else 0)
    score += 10 * (out["steady_share"] if out["steady_share"] is not None else 1)
    out.update({"grade": _letter(score), "score": round(score)})
    return out


def grades(h: Any, now: float | None = None) -> list[dict[str, Any]]:
    """Every provider with its grade, the main one first."""
    hist = h.db.kv_get(streamtest.KV_HISTORY) or {}
    hist = hist if isinstance(hist, dict) else {}
    out = []
    for p in iptvplay.providers(h):
        rows = p.get("addresses") or []
        reachable = not rows or any(a.get("state") != "down" for a in rows)
        g = grade(list(hist.get(p["id"]) or []), reachable=reachable, now=now)
        last = max((float(r.get("at") or 0) for r in hist.get(p["id"]) or []), default=0) or None
        out.append({"id": p["id"], "name": p["name"], "main": p["main"], "last_at": last,
                    "address_why": next((a.get("why") for a in rows if a.get("state") == "down"), None), **g})
    return out


def sample(h: Any) -> list[str]:
    """A few folded titles several providers carry: the channels and films carried most widely, by name."""
    found = iptvcanon.recent(h.db)
    providers = {p["id"] for p in iptvplay.providers(h)}

    def spread(item: dict[str, Any]) -> int:
        return len({s.get("provider") for s in item.get("sources") or []} & providers)

    picked: list[str] = []
    for kind, n in (("live", SAMPLE_LIVE), ("movie", SAMPLE_FILMS)):
        items = [i for i in found.items if i.get("kind") == kind and i.get("season") is None and spread(i) >= 2]
        items.sort(key=lambda i: (-spread(i), str(i.get("title") or "")))
        picked += [str(i["id"]) for i in items[:n]]
    return picked


def sampling() -> bool:
    return bool(_state["sampling"])


async def sample_check(h: Any) -> int:
    """Stream-test each sampled title in turn. How many titles were tested."""
    if _state["sampling"] or streamtest.running():
        return 0
    _state["sampling"] = True
    done = 0
    try:
        for item_id in await asyncio.to_thread(sample, h):
            result = await streamtest.run(h, item_id)
            if result.get("ok"):
                done += 1
    finally:
        _state["sampling"] = False
    log.info("provider sample check: %d titles tested", done)
    return done


def _quiet(h: Any) -> bool:
    """Nobody but the hub's own jobs holds a login."""
    return all(str(r.get("tv") or "").startswith("hub:") for r in iptvplay._sessions(h))


async def loop(h: Any) -> None:
    """Once a night, in the quiet hour, a sample check (only when nobody is playing)."""
    while True:
        await asyncio.sleep(LOOP_S)
        try:
            moment = datetime.now(ZoneInfo(h.config.hub.timezone))
            day = moment.strftime("%Y-%m-%d")
            if moment.hour != NIGHT_HOUR or h.db.kv_get(KV_LAST_NIGHT) == day:
                continue
            if not await asyncio.to_thread(_quiet, h):
                continue
            h.db.kv_set(KV_LAST_NIGHT, day)
            await sample_check(h)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a bad night never stops the hub
            log.info("provider sample check failed (%s)", type(exc).__name__)


def address_down(h: Any, pid: str) -> bool:
    lg = next((x for x in iptvplay.logins(h) if x["provider"] == pid), None)
    if lg is None:
        return False
    return iptvaddr.all_down(h.db, pid, lg.get("primary") or lg["server"])
