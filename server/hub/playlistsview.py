"""The health of every IPTV provider at a glance, for the Playlists page and its menu badge (Dec 23 2026).

Dylan: "The playlists needs a dedicated page and more thoughtful, useful graphics, tools, and data." The page opened
on six tables of counts; nothing answered "is everything working?", who is using which login, or when a login runs
out. This module gathers that answer from what the hub already keeps: the providers and their addresses
(hub/iptvplay.py, hub/iptvaddr.py), each login's slots and expiry (`iptvplay.accounts`), the last read of each
provider (hub/catalogread.py), the playlists report (hub/playlists.py), the folded catalog (hub/iptvcanon.py) and the
stream-test history behind the grades (hub/provgrade.py).

Nothing here reads a provider or a stored list, so it answers in milliseconds however big the library is. It returns
names, counts, states and host names only: never a username, a password, or an address with a login in it.
"""

from __future__ import annotations

import time
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from . import catalogread, iptvcanon, iptvplay, provgrade, streamtest

EXPIRY_WARN_DAYS = 14
TREND_DAYS = 14
DAY_S = 86400
GUIDE_LOW = 0.5  # a provider whose channels mostly have no guide id gets a line under Needs attention

_cards_memo: dict[int, tuple[Any, dict[str, int]]] = {}


def host(url: object) -> str:
    """The host (and port) of an address, without a login, a path or a query: providers put logins in all three."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return ""
    name = parts.hostname or ""
    try:
        port = parts.port
    except ValueError:
        port = None
    return f"{name}:{port}" if name and port else name


def _ratio(part: Any, whole: Any) -> float | None:
    try:
        part, whole = int(part or 0), int(whole or 0)
    except (TypeError, ValueError):
        return None
    return round(part / whole, 3) if whole > 0 else None


def _days_left(day: str | None, today: date) -> int | None:
    if not day:
        return None
    try:
        return (date.fromisoformat(day[:10]) - today).days
    except ValueError:
        return None


def _epoch(value: Any) -> float | None:
    """A time as seconds, from the ISO text `iptvplay.accounts` gives or a number."""
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def catalog_cards(db: Any) -> dict[str, int]:
    """How many cards the folded catalog shows per kind (channels, films, series), worked out once per index."""
    found = iptvcanon.recent(db)
    memo = _cards_memo.get(id(db))
    if memo is not None and memo[0] is found:
        return memo[1]
    out = {"live": 0, "movie": 0, "series": 0}
    for item in found.items:
        kind = item.get("kind")
        if kind in out and item.get("season") is None:
            out[kind] += 1
    _cards_memo[id(db)] = (found, out)
    return out


def trend(rows: list[dict[str, Any]], *, now: float, days: int = TREND_DAYS) -> list[int | None]:
    """The provider's score (0-100) at the end of each of the last `days` days, over the grade's own window.
    None for a day with too few plays to grade."""
    out: list[int | None] = []
    for back in range(days - 1, -1, -1):
        end = now - back * DAY_S
        g = provgrade.grade([r for r in rows if float(r.get("at") or 0) <= end], now=end)
        out.append(g.get("score"))
    return out


def _coverage(block: dict[str, Any], field: str) -> float | None:
    return _ratio((block.get("with") or {}).get(field), block.get("rows"))


def health(h: Any, now: float | None = None) -> dict[str, Any]:
    """Everything the Health view draws: totals, what needs someone, one entry per provider, and who plays now."""
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now, timezone.utc).date()
    providers = iptvplay.providers(h)
    try:
        acc = iptvplay.accounts(h, now=now)
    except Exception:  # noqa: BLE001 - the page still draws the providers without usage
        acc = {"logins": [], "sessions": []}
    usage = {(r["provider"], r["login"]): r for r in acc.get("logins") or []}
    catalog = getattr(h, "tv_catalog", None)
    report = catalog.playlist_report() if catalog is not None and hasattr(catalog, "playlist_report") else {}
    by_report = {p.get("id"): p for p in (report or {}).get("providers") or []}
    busy = bool(catalog.busy()) if catalog is not None and hasattr(catalog, "busy") else False
    reads = catalogread.view(h.db, busy, now=now)["providers"]
    hist = h.db.kv_get(streamtest.KV_HISTORY) or {}
    hist = hist if isinstance(hist, dict) else {}
    grades = {g["id"]: g for g in provgrade.grades(h, now=now)}

    attention: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    names: dict[str, str] = {}
    labels: dict[tuple[str, str], str] = {}
    for p in providers:
        pid, name = p["id"], p["name"]
        names[pid] = name
        addresses = [{"host": host(a.get("address")), "main": bool(a.get("main")), "in_use": bool(a.get("in_use")),
                      "state": a.get("state") or "unknown", "why": a.get("why"), "since": a.get("since")}
                     for a in p.get("addresses") or []]
        answering = not addresses or any(a["state"] != "down" for a in addresses)
        if not answering:
            attention.append({"level": "bad", "provider": pid,
                              "text": f"{name} doesn't answer on any address"
                                      + (f" ({addresses[0]['why']})" if addresses and addresses[0].get("why") else "")
                                      + ". Nothing it carries can play."})
        elif any(a["state"] == "down" for a in addresses):
            attention.append({"level": "warn", "provider": pid,
                              "text": f"One of {name}'s addresses is down; the hub moved to the next one."})
        logins = []
        for i, lg in enumerate(p.get("logins") or [], start=1):
            label = f"Login {i}"
            labels[(pid, lg["login"])] = label
            u = usage.get((pid, lg["login"])) or {}
            status = u.get("status") or "unknown"
            left = _days_left(u.get("expires"), today)
            logins.append({"label": label, "status": status, "active": int(u.get("active") or 0),
                           "max": int(u.get("max_connections") or 1), "expires": u.get("expires"), "days_left": left})
            if status in ("expired", "disabled"):
                attention.append({"level": "bad", "provider": pid,
                                  "text": f"{name} {label.lower()} has "
                                          f"{'expired' if status == 'expired' else 'been turned off'}."})
            elif left is not None and 0 <= left <= EXPIRY_WARN_DAYS:
                attention.append({"level": "warn", "provider": pid,
                                  "text": f"{name} {label.lower()} runs out in {left} {'day' if left == 1 else 'days'} "
                                          f"({u.get('expires')})."})
        rep = by_report.get(pid) or {}
        live, films, series = rep.get("live") or {}, rep.get("films") or {}, rep.get("series") or {}
        rec = reads.get(pid) or {}
        counts = rec.get("last_counts") or {}
        count = {"channels": int(live.get("rows") or counts.get("channels") or 0),
                 "films": int(films.get("rows") or counts.get("films") or 0),
                 "series": int(series.get("rows") or counts.get("series") or 0)}
        problem = rec.get("why") if rec.get("state") in ("failed", "partly") else None
        if problem:
            attention.append({"level": "bad" if rec.get("state") == "failed" else "warn", "provider": pid,
                              "text": f"{name}: the last read "
                                      f"{'failed' if rec.get('state') == 'failed' else 'was partial'}"
                                      f" ({problem})."})
        guide = _coverage(live, "guide_id")
        if guide is not None and guide < GUIDE_LOW and count["channels"] >= 50:
            attention.append({"level": "info", "provider": pid,
                              "text": f"Only {round(guide * 100)}% of {name}'s channels have a guide id, "
                                      "so most show no programme."})
        g = grades.get(pid) or {}
        rows.append({
            "id": pid, "name": name, "main": bool(p.get("main")), "answering": answering, "addresses": addresses,
            "logins": logins, "slots_used": sum(lg["active"] for lg in logins),
            "slots": sum(lg["max"] for lg in logins), "count": count,
            "coverage": {"guide": guide, "programmes": _coverage(live, "programmes"),
                         "films_tmdb": _coverage(films, "tmdb"), "series_tmdb": _coverage(series, "tmdb")},
            "read_at": rec.get("last_ok") or rep.get("fetched_at"),
            "read_state": "reading" if rec.get("state") == "reading" else ("problem" if problem else "ok"),
            "read_problem": problem,
            "grade": g.get("grade"), "score": g.get("score"), "grade_why": g.get("why"),
            "median_start_ms": g.get("median_start_ms"), "plays": g.get("plays") or 0,
            "trend": trend(list(hist.get(pid) or []), now=now),
        })

    playing = []
    for s in acc.get("sessions") or []:
        who = str(s.get("tv") or "")
        kind = ("phone" if who.startswith("phone:") else "hub" if who.startswith(("hub:", "threadfin:"))
                else "tv")
        name = s.get("name") or who
        if who.startswith("hub:"):
            name = iptvplay.HUB_HOLDERS.get(who, "The hub")
        elif kind == "phone":
            device = h.db.one("SELECT name FROM devices WHERE id=?", [who[len("phone:"):]])
            name = str((device or {}).get("name") or "A phone")
        pid, lid = str(s.get("provider")), str(s.get("login"))
        # `ref`s follow hub/links.py (the shared "what is this linked to" card): ids only, never a login name.
        playing.append({"who": str(name), "kind": kind, "provider": names.get(pid, pid),
                        "login": labels.get((pid, lid), "a login"), "since": _epoch(s.get("since")),
                        "ref": f"{kind}:{who.split(':', 1)[1] if kind == 'phone' else who}",
                        "login_ref": f"login:{pid}/{lid}"})
    playing.sort(key=lambda r: ({"tv": 0, "phone": 1}.get(str(r["kind"]), 2), str(r["who"])))

    expiring = [(lg["days_left"], r["name"], lg["label"], lg["expires"]) for r in rows for lg in r["logins"]
                if lg["days_left"] is not None and lg["days_left"] >= 0]
    soonest = min(expiring) if expiring else None
    try:
        cards = catalog_cards(h.db)
    except Exception:  # noqa: BLE001 - no folded index yet
        cards = {"live": 0, "movie": 0, "series": 0}
    all_logins = [lg for r in rows for lg in r["logins"]]
    plays = [0] * TREND_DAYS
    for prow in hist.values():
        for r in prow if isinstance(prow, list) else []:
            back = int((now - float(r.get("at") or 0)) // DAY_S)
            if 0 <= back < TREND_DAYS:
                plays[TREND_DAYS - 1 - back] += 1
    order = {"bad": 0, "warn": 1, "info": 2}
    attention.sort(key=lambda a: order.get(a["level"], 3))
    return {
        "at": now,
        "totals": {
            "providers": len(rows), "answering": sum(1 for r in rows if r["answering"]),
            "logins": len(all_logins), "logins_ok": sum(1 for lg in all_logins if lg["status"] in ("ok", "full")),
            "playing": sum(r["slots_used"] for r in rows), "slots": sum(r["slots"] for r in rows),
            "cards": {"channels": cards.get("live", 0), "films": cards.get("movie", 0),
                      "series": cards.get("series", 0)},
            "next_expiry": ({"days": soonest[0], "provider": soonest[1], "login": soonest[2], "day": soonest[3]}
                            if soonest else None),
            "report_at": (report or {}).get("built_at"),
        },
        "attention": attention, "providers": rows, "playing": playing, "reading": busy, "plays_trend": plays,
        "level": ("bad" if any(a["level"] == "bad" for a in attention)
                  else "warn" if any(a["level"] == "warn" for a in attention) else "ok") if rows else None,
    }


def badge(h: Any, now: float | None = None) -> tuple[int, str] | None:
    """The menu badge: how many providers or logins need someone, and how bad. Reads only small stored state (no
    report, no catalog), since the menu draws it on every page."""
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now, timezone.utc).date()
    bad = warn = 0
    for p in iptvplay.providers(h):
        rows = p.get("addresses") or []
        if rows and all(a.get("state") == "down" for a in rows):
            bad += 1
    try:
        for lg in iptvplay.accounts(h, now=now).get("logins") or []:
            left = _days_left(lg.get("expires"), today)
            if lg.get("status") in ("expired", "disabled"):
                bad += 1
            elif left is not None and 0 <= left <= EXPIRY_WARN_DAYS:
                warn += 1
    except Exception:  # noqa: BLE001 - a badge never breaks a page
        pass
    for rec in catalogread.read(h.db)["providers"].values():
        if isinstance(rec, dict) and rec.get("state") == "failed":
            bad += 1
    n = bad + warn
    return (n, "bad" if bad else "warn") if n else None
