"""The house's app metrics: what every Thomas Creek app did, how long it took and what went wrong, kept on the hub.

Every app (the Android TVs, the Apple TVs, both phone media apps, the house iPhone app) keeps small events in
memory and sends them in batches to `POST /v1/metrics`. The hub adds its own: its warnings, how long its routes
took each hour, and each tune that failed. A TV keeps about a day of its own logs and three days of crash reports
(Dec 11 2026, office Hisense), so the hub is where they last.

One event is one line: app, version, device, kind, name, a time in ms, ok or not, a short code and message, a
stack for a crash, and a few numbers or short words. Kinds:

- `start`   the app opened (ms = until the first screen was drawn)
- `screen`  a screen was shown (usage)
- `action`  a button or feature was used
- `play`    a play started or failed (ms = until the first picture; ok false with a code when it failed)
- `timing`  how long something took (a hub call, a list load)
- `error`   something failed that the app survived
- `crash`   the app crashed (sent on the next start, with its stack)
- `anr`     the app froze (Android's "not responding", read on the next start)
- `exit`    why Android ended the app last time (low memory, killed in the background)

Storage is a SQLite file of its own (`metrics.db`, beside `hub.db`) so a burst of events never waits on the
house's database writer. Raw events are kept RAW_DAYS (crashes and freezes CRASH_DAYS), and a daily roll-up per
app, version, kind and name is kept ROLLUP_DAYS for long trends.

Privacy: everything stays on the hub. A message, stack or value that looks like an address, a login or a token is
cut before it is kept (a provider address carries its login, AGENTS.md rule 10). A child's events carry the child
flag and are kept like anyone's, on the hub only. The AI summary is written from counts per app and version and the
scrubbed error texts; it never gets a person, a device name or a child's events one by one.
"""

from __future__ import annotations

import asyncio
import collections
import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.metrics")

APPS = {
    "tv-android": "Android TV", "tv-apple": "Apple TV", "phone-android": "Android phone",
    "phone-ios": "iPhone media app", "house-ios": "House iPhone app", "hub": "Hub",
}
KINDS = ("start", "screen", "action", "play", "timing", "error", "crash", "anr", "exit")
PROBLEMS = ("error", "crash", "anr")
RAW_DAYS = 30
CRASH_DAYS = 90
ROLLUP_DAYS = 400
MAX_BATCH = 500
DEVICE_DAY_CAP = 20000      # a stuck loop on one TV can't fill the disk
MAX_STACK = 8000
MAX_MSG = 300
MAX_ATTRS = 20
ROLLUP_EVERY_S = 3600.0
DIGEST_EVERY_S = 24 * 3600.0
DIGEST_RETRY_S = 3 * 3600.0
DIGEST_KV = "metrics.digest"

_NAME = re.compile(r"^[A-Za-z0-9_.:/ {}()-]{1,80}$")
_KEY = re.compile(r"^[a-z0-9_.]{1,40}$")
_VERSION = re.compile(r"^[A-Za-z0-9_.+ ()-]{1,40}$")

# What must never be kept: an address (provider addresses carry their login), a login in a path or query, a token.
_URL = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://\S+")
_XTREAM = re.compile(r"/(live|movie|series|timeshift)/[^/\s]+/[^/\s]+/", re.I)
_QUERY = re.compile(r"(?i)([?&](?:username|password|pass|user|token|key|auth|code|sig)=)[^&\s]+")
_BEARER = re.compile(r"(?i)\b(bearer|authorization:?)\s+[A-Za-z0-9._~+/=-]{8,}")
_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
# A host with a port, but not a stack frame's file and line (`Player.kt:31`, `HomeView.swift:88`).
_HOST_PORT = re.compile(
    r"(?i)\b[a-z0-9][a-z0-9.-]*\.(?!(?:kt|kts|java|swift|py|m|mm|c|cc|cpp|h|js|ts)\b)[a-z]{2,}:\d+\b")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_LONG_TOKEN = re.compile(r"\b[A-Za-z0-9_-]{32,}\b")


def scrub(text: Any, limit: int = MAX_MSG) -> str:
    """Short text with every address, login, token and e-mail cut out."""
    if text is None:
        return ""
    s = str(text)[: limit * 4]
    s = _URL.sub("[url]", s)
    s = _XTREAM.sub(r"/\1/[login]/", s)
    s = _QUERY.sub(r"\1[cut]", s)
    s = _BEARER.sub(r"\1 [cut]", s)
    s = _EMAIL.sub("[email]", s)
    s = _HOST_PORT.sub("[host]", s)
    s = _IP.sub("[address]", s)
    s = _LONG_TOKEN.sub("[token]", s)
    return s[:limit]


def clean_attrs(attrs: Any) -> dict[str, Any]:
    """Numbers, booleans and short words only; a value that could be an address is dropped."""
    out: dict[str, Any] = {}
    if not isinstance(attrs, dict):
        return out
    for key, value in attrs.items():
        if len(out) >= MAX_ATTRS or not isinstance(key, str) or not _KEY.match(key):
            continue
        if isinstance(value, bool) or (isinstance(value, int) and abs(value) < 10**15):
            out[key] = value
        elif isinstance(value, float):
            out[key] = round(value, 3)
        elif isinstance(value, str) and len(value) <= 80 and not any(m in value for m in ("://", "@", "?", "&")):
            out[key] = scrub(value, 80)
    return out


_DIGITS = re.compile(r"\d+")
_HEX = re.compile(r"0x[0-9a-f]+", re.I)


def signature(app: str, kind: str, name: str, code: str, msg: str, stack: str) -> str:
    """A short id that groups the same problem across devices: the app, the kind, where, the code, the message
    with numbers taken out, and the first frame of ours in the stack (or its first line)."""
    frame = ""
    lines = [ln.strip() for ln in (stack or "").splitlines() if ln.strip()]
    for ln in lines:
        if any(k in ln for k in ("thomascreek", "ipvio", "ThomasCreek", "TCShared", "HubBodies")):
            frame = ln
            break
    if not frame and lines:
        frame = lines[1] if len(lines) > 1 else lines[0]
    norm = _DIGITS.sub("#", _HEX.sub("0x", f"{msg[:120]}|{frame[:200]}"))
    raw = f"{app}|{kind}|{name}|{code}|{norm}"
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    i = min(len(values) - 1, max(0, round(p * (len(values) - 1))))
    return round(values[i], 1)


SCHEMA = [
    """CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY,
        ts REAL NOT NULL,
        day TEXT NOT NULL,
        app TEXT NOT NULL,
        version TEXT,
        device TEXT,
        person TEXT,
        child INTEGER NOT NULL DEFAULT 0,
        session TEXT,
        kind TEXT NOT NULL,
        name TEXT NOT NULL,
        ms REAL,
        ok INTEGER,
        code TEXT,
        msg TEXT,
        stack TEXT,
        sig TEXT,
        attrs TEXT,
        os TEXT,
        model TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS events_day ON events(day)",
    "CREATE INDEX IF NOT EXISTS events_kind_ts ON events(kind, ts)",
    "CREATE INDEX IF NOT EXISTS events_sig ON events(sig, ts)",
    "CREATE INDEX IF NOT EXISTS events_device ON events(device, ts)",
    """CREATE TABLE IF NOT EXISTS daily (
        day TEXT NOT NULL,
        app TEXT NOT NULL,
        version TEXT NOT NULL,
        kind TEXT NOT NULL,
        name TEXT NOT NULL,
        n INTEGER NOT NULL,
        fails INTEGER NOT NULL,
        devices INTEGER NOT NULL,
        ms_n INTEGER NOT NULL,
        ms_p50 REAL,
        ms_p95 REAL,
        PRIMARY KEY (day, app, version, kind, name)
    )""",
]


class MetricsStore:
    """The SQLite file. One connection, one lock: writes are small batches, reads are a few aggregate queries."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        for stmt in SCHEMA:
            self._db.execute(stmt)

    def insert(self, rows: list[tuple[Any, ...]]) -> None:
        if not rows:
            return
        with self._lock:
            self._db.execute("BEGIN")
            try:
                self._db.executemany(
                    "INSERT INTO events (ts, day, app, version, device, person, child, session, kind, name, ms, ok,"
                    " code, msg, stack, sig, attrs, os, model) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def all(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, list(params)).fetchall()]

    def run(self, sql: str, params: Iterable[Any] = ()) -> int:
        with self._lock:
            return self._db.execute(sql, list(params)).rowcount

    def close(self) -> None:
        with self._lock:
            self._db.close()


class Metrics:
    """Takes events in, keeps them, rolls them up and answers the admin page, the API and the AI summary."""

    def __init__(self, hub: "Hub", path: Path | None = None):
        from .config import data_dir

        self.hub = hub
        self.store = MetricsStore(path or (data_dir() / "metrics.db"))
        self._caps: dict[tuple[str, str], int] = collections.defaultdict(int)
        self._task: asyncio.Task | None = None
        self._hub_buf: list[tuple[Any, ...]] = []
        self._buf_lock = threading.Lock()
        self._in_log = threading.local()

    # -- taking events in -------------------------------------------------------------------------------------------
    def ingest(self, *, app: str, version: str | None, device: str | None, person: str | None, child: bool,
               events: list[dict[str, Any]], session: str | None = None, os_name: str | None = None,
               model: str | None = None, now: float | None = None) -> dict[str, int]:
        """Clean and keep one batch. Returns how many were kept and dropped (bad, capped)."""
        now = time.time() if now is None else now
        app = app if app in APPS else "unknown"
        version = version if version and _VERSION.match(version) else None
        session = scrub(session, 40) or None
        os_name = scrub(os_name, 40) or None
        model = scrub(model, 60) or None
        rows: list[tuple[Any, ...]] = []
        dropped = 0
        cap_key = (_day(now), device or "-")
        for e in events[:MAX_BATCH]:
            row = self._row(e, app=app, version=version, device=device, person=person, child=child,
                            session=session, os_name=os_name, model=model, now=now)
            if row is None:
                dropped += 1
                continue
            if self._caps[cap_key] >= DEVICE_DAY_CAP and row[8] not in ("crash", "anr"):
                dropped += 1
                continue
            self._caps[cap_key] += 1
            rows.append(row)
        dropped += max(0, len(events) - MAX_BATCH)
        if len(self._caps) > 2000:
            today = _day(now)
            self._caps = collections.defaultdict(int, {k: v for k, v in self._caps.items() if k[0] == today})
        self.store.insert(rows)
        return {"kept": len(rows), "dropped": dropped}

    def _row(self, e: Any, *, app: str, version: str | None, device: str | None, person: str | None, child: bool,
             session: str | None, os_name: str | None, model: str | None, now: float) -> tuple[Any, ...] | None:
        if not isinstance(e, dict):
            return None
        kind = str(e.get("kind") or "")
        name = str(e.get("name") or "")
        if kind not in KINDS or not _NAME.match(name):
            return None
        ts = e.get("t")
        if isinstance(ts, (int, float)) and not isinstance(ts, bool):
            ts = ts / 1000.0 if ts > 10**11 else float(ts)
            # A TV's clock can be far off (the office Hisense once read Aug 2027): keep its time only if it's sane.
            if not (now - CRASH_DAYS * 86400 <= ts <= now + 300):
                ts = now
        else:
            ts = now
        ms = e.get("ms")
        if isinstance(ms, (int, float)) and not isinstance(ms, bool) and 0 <= ms < 86400000:
            ms = round(float(ms), 1)
        else:
            ms = None
        ok = e.get("ok")
        ok = None if ok is None else (1 if ok else 0)
        if kind in PROBLEMS and ok is None:
            ok = 0
        code = scrub(e.get("code"), 60) or None
        msg = scrub(e.get("msg")) or None
        stack = scrub(e.get("stack"), MAX_STACK) or None if kind in ("crash", "anr", "error") else None
        sig = signature(app, kind, name, code or "", msg or "", stack or "") if kind in PROBLEMS or ok == 0 else None
        attrs = clean_attrs(e.get("attrs"))
        return (ts, _day(ts), app, version, device, person, 1 if child else 0, session, kind, name, ms, ok, code, msg,
                stack, sig, json.dumps(attrs, separators=(",", ":")) if attrs else None, os_name, model)

    def record_hub(self, kind: str, name: str, *, ms: float | None = None, ok: bool | None = None,
                   code: str | None = None, msg: str | None = None, attrs: dict[str, Any] | None = None) -> None:
        """The hub's own event. Buffered and written with the next flush (never blocks a request)."""
        from . import __version__

        row = self._row({"kind": kind, "name": name, "ms": ms, "ok": ok, "code": code, "msg": msg, "attrs": attrs},
                        app="hub", version=__version__, device="hub", person=None, child=False, session=None,
                        os_name=None, model=None, now=time.time())
        if row is None:
            return
        with self._buf_lock:
            if len(self._hub_buf) < 5000:
                self._hub_buf.append(row)

    def flush(self) -> int:
        with self._buf_lock:
            rows, self._hub_buf = self._hub_buf, []
        if rows:
            self.store.insert(rows)
        return len(rows)

    # -- the hub's own warnings -------------------------------------------------------------------------------------
    def log_handler(self) -> logging.Handler:
        metrics = self

        class _Handler(logging.Handler):
            def __init__(self) -> None:
                super().__init__(level=logging.WARNING)

            def emit(self, record: logging.LogRecord) -> None:
                if getattr(metrics._in_log, "on", False) or record.name.startswith("hub.metrics"):
                    return
                metrics._in_log.on = True
                try:
                    try:
                        text = record.getMessage()
                    except Exception:  # noqa: BLE001
                        text = str(record.msg)
                    metrics.record_hub("error", record.name[:80] or "hub", code=record.levelname, msg=text)
                except Exception:  # noqa: BLE001 - a log line never breaks the hub
                    pass
                finally:
                    metrics._in_log.on = False

        return _Handler()

    def snapshot_timings(self) -> int:
        """Each route's last hour, from the in-memory timing table: one `timing` event per route (ms = p50)."""
        timings = getattr(self.hub, "timings", None)
        if timings is None:
            return 0
        try:
            routes = timings.summary(window_s=ROLLUP_EVERY_S)
        except Exception:  # noqa: BLE001
            return 0
        n = 0
        for r in routes:
            if r.get("long_poll") or not r.get("n"):
                continue
            self.record_hub("timing", f"{r.get('method')} {r.get('route')}"[:80], ms=r.get("p50_ms"),
                            ok=not r.get("errors"),
                            attrs={"p95": r.get("p95_ms"), "max": r.get("max_ms"), "n": r.get("n"),
                                   "over_1s": r.get("over_1s"), "errors": r.get("errors")})
            n += 1
        return n

    # -- roll-ups and pruning ---------------------------------------------------------------------------------------
    def rollup(self, day: str) -> int:
        rows = self.store.all("SELECT app, COALESCE(version,'') AS version, kind, name, ok, ms, device FROM events"
                              " WHERE day=?", [day])
        groups: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for r in rows:
            g = groups.setdefault((r["app"], r["version"], r["kind"], r["name"]),
                                  {"n": 0, "fails": 0, "devices": set(), "ms": []})
            g["n"] += 1
            g["fails"] += 1 if r["ok"] == 0 else 0
            if r["device"]:
                g["devices"].add(r["device"])
            if r["ms"] is not None:
                g["ms"].append(r["ms"])
        self.store.run("DELETE FROM daily WHERE day=?", [day])
        with self.store._lock:
            self.store._db.executemany(
                "INSERT INTO daily (day, app, version, kind, name, n, fails, devices, ms_n, ms_p50, ms_p95)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [(day, *k, g["n"], g["fails"], len(g["devices"]), len(g["ms"]), _pct(g["ms"], .5), _pct(g["ms"], .95))
                 for k, g in groups.items()])
        return len(groups)

    def prune(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        gone = self.store.run("DELETE FROM events WHERE ts < ? AND kind NOT IN ('crash','anr')",
                              [now - RAW_DAYS * 86400])
        gone += self.store.run("DELETE FROM events WHERE ts < ?", [now - CRASH_DAYS * 86400])
        self.store.run("DELETE FROM daily WHERE day < ?", [_day(now - ROLLUP_DAYS * 86400)])
        return gone

    def tick(self, now: float | None = None) -> None:
        """Once an hour: the hub's route times, today's and yesterday's roll-ups, and old events out."""
        now = time.time() if now is None else now
        self.snapshot_timings()
        self.flush()
        self.rollup(_day(now))
        self.rollup(_day(now - 86400))
        self.prune(now)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        last_tick = time.time()
        while True:
            await asyncio.sleep(15)
            try:
                await asyncio.to_thread(self.flush)
                if time.time() - last_tick >= ROLLUP_EVERY_S:
                    last_tick = time.time()
                    await asyncio.to_thread(self.tick)
                await self.maybe_digest()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop keeps going
                log.info("metrics loop: %s", type(exc).__name__)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None
        try:
            self.flush()
        except Exception:  # noqa: BLE001
            pass

    # -- reading -----------------------------------------------------------------------------------------------------
    def _names(self) -> dict[str, str]:
        """Device id -> a name for the admin page (TVs by their room name, phones by theirs)."""
        out: dict[str, str] = {"hub": "Hub"}
        try:
            for tv_id, tv in (self.hub.tv_app.tvs() or {}).items():
                out[tv_id] = str(tv.get("name") or tv_id)
        except Exception:  # noqa: BLE001
            pass
        try:
            for d in self.hub.db.all("SELECT id, name FROM devices"):
                out.setdefault(d["id"], d["name"])
        except Exception:  # noqa: BLE001
            pass
        return out

    def summary(self, days: int = 7, now: float | None = None, *, names: bool = True) -> dict[str, Any]:
        """Everything the admin page and the AI summary read: tiles, apps, a daily trend, top problems, slow steps,
        most-used screens and devices. `names=False` leaves device names and people out (for the AI)."""
        now = time.time() if now is None else now
        days = max(1, min(int(days), RAW_DAYS))
        since = now - days * 86400
        q = self.store.all
        apps = q("SELECT app, COUNT(*) AS events, COUNT(DISTINCT device) AS devices, MAX(ts) AS last,"
                 " SUM(kind='error') AS errors, SUM(kind='crash') AS crashes, SUM(kind='anr') AS anrs,"
                 " SUM(kind='play') AS plays, SUM(kind='play' AND ok=0) AS play_fails,"
                 " SUM(kind='start') AS starts FROM events WHERE ts>=? GROUP BY app ORDER BY events DESC", [since])
        versions = q("SELECT app, version, COUNT(DISTINCT device) AS devices, MAX(ts) AS last FROM events"
                     " WHERE ts>=? AND version IS NOT NULL GROUP BY app, version ORDER BY last DESC", [since])
        for a in apps:
            a["label"] = APPS.get(a["app"], a["app"])
            a["versions"] = [{"version": v["version"], "devices": v["devices"]}
                             for v in versions if v["app"] == a["app"]][:4]
        day0 = now - 86400
        tiles = q("SELECT COUNT(DISTINCT CASE WHEN app<>'hub' THEN device END) AS devices,"
                  " SUM(kind='play') AS plays, SUM(kind='play' AND ok=0) AS play_fails,"
                  " SUM(kind IN ('crash','anr')) AS crashes, SUM(kind='error') AS errors,"
                  " SUM(kind='error' AND app='hub') AS hub_errors FROM events WHERE ts>=?", [day0])[0]
        start = [r["ms"] for r in q("SELECT ms FROM events WHERE kind='start' AND ms IS NOT NULL AND ts>=?", [since])]
        firstpic = [r["ms"] for r in q("SELECT ms FROM events WHERE kind='play' AND ok=1 AND ms IS NOT NULL AND ts>=?",
                                       [since])]
        plays = tiles.get("plays") or 0
        tiles = {k: v or 0 for k, v in tiles.items()}
        tiles.update({
            "play_fail_pct": round(100.0 * (tiles["play_fails"]) / plays, 1) if plays else 0.0,
            "start_p50_ms": _pct(start, .5), "start_p95_ms": _pct(start, .95),
            "first_picture_p50_ms": _pct(firstpic, .5), "first_picture_p95_ms": _pct(firstpic, .95),
        })
        trend = self.trend(30, now)
        problems = q("SELECT sig, app, kind, name, code, MAX(msg) AS msg, COUNT(*) AS n, COUNT(DISTINCT device) AS"
                     " devices, GROUP_CONCAT(DISTINCT version) AS versions, MIN(ts) AS first, MAX(ts) AS last,"
                     " SUM(child) AS child FROM events WHERE ts>=? AND sig IS NOT NULL GROUP BY sig"
                     " ORDER BY (kind IN ('crash','anr')) DESC, n DESC LIMIT 25", [since])
        seen_before = {r["sig"] for r in q("SELECT DISTINCT sig FROM events WHERE ts<? AND sig IS NOT NULL", [since])}
        for p in problems:
            p["label"] = APPS.get(p["app"], p["app"])
            p["new"] = p["sig"] not in seen_before
            p["versions"] = sorted(set((p["versions"] or "").split(",")) - {""})[:5]
            p.pop("child", None)
        slow_rows = q("SELECT app, kind, name, ms FROM events WHERE ts>=? AND ms IS NOT NULL AND kind IN"
                      " ('start','play','timing') AND app<>'hub'", [since])
        groups: dict[tuple[str, str, str], list[float]] = collections.defaultdict(list)
        for r in slow_rows:
            groups[(r["app"], r["kind"], r["name"])].append(r["ms"])
        slow = sorted(({"app": k[0], "label": APPS.get(k[0], k[0]), "kind": k[1], "name": k[2], "n": len(v),
                        "p50": _pct(v, .5), "p95": _pct(v, .95)} for k, v in groups.items() if len(v) >= 3),
                      key=lambda r: -float(r["p95"] or 0))[:20]
        hub_slow = q("SELECT name, MAX(ms) AS p50, MAX(json_extract(attrs,'$.p95')) AS p95,"
                     " SUM(json_extract(attrs,'$.n')) AS n FROM events WHERE app='hub' AND kind='timing' AND ts>=?"
                     " GROUP BY name ORDER BY p95 DESC LIMIT 10", [since])
        screens = q("SELECT app, name, COUNT(*) AS n, COUNT(DISTINCT device) AS devices FROM events WHERE ts>=? AND"
                    " kind IN ('screen','action') GROUP BY app, name ORDER BY n DESC LIMIT 20", [since])
        for s in screens:
            s["label"] = APPS.get(s["app"], s["app"])
        out: dict[str, Any] = {
            "window": {"days": days, "from": since, "to": now},
            "tiles": tiles, "apps": apps, "trend": trend, "problems": problems, "slow": slow,
            "hub_slow": hub_slow, "screens": screens,
        }
        if names:
            label = self._names()
            devs = q("SELECT device, app, MAX(version) AS version, MAX(ts) AS last, COUNT(*) AS events,"
                     " SUM(kind='error') AS errors, SUM(kind IN ('crash','anr')) AS crashes,"
                     " SUM(kind='play' AND ok=0) AS play_fails, MAX(model) AS model FROM events"
                     " WHERE ts>=? AND device IS NOT NULL AND app<>'hub' GROUP BY device, app ORDER BY last DESC"
                     " LIMIT 60", [since])
            for d in devs:
                d["name"] = label.get(d["device"], d["device"])
                d["label"] = APPS.get(d["app"], d["app"])
            out["devices"] = devs
        return out

    def trend(self, days: int, now: float | None = None) -> list[dict[str, Any]]:
        """Per day: plays, failed plays, errors, crashes and freezes, active devices. From the roll-up table (today
        and yesterday are rolled up again each hour) with today read live."""
        now = time.time() if now is None else now
        first = _day(now - (days - 1) * 86400)
        rows = self.store.all(
            "SELECT day, SUM(CASE WHEN kind='play' THEN n END) AS plays, SUM(CASE WHEN kind='play' THEN fails END)"
            " AS play_fails, SUM(CASE WHEN kind='error' THEN n END) AS errors,"
            " SUM(CASE WHEN kind IN ('crash','anr') THEN n END) AS crashes FROM daily WHERE day>=? AND app<>'hub'"
            " GROUP BY day", [first])
        by_day = {r["day"]: r for r in rows}
        dev = self.store.all("SELECT day, COUNT(DISTINCT device) AS devices FROM events WHERE day>=? AND app<>'hub'"
                             " GROUP BY day", [first])
        dev_day = {r["day"]: r["devices"] for r in dev}
        today = _day(now)
        live = self.store.all(
            "SELECT SUM(kind='play') AS plays, SUM(kind='play' AND ok=0) AS play_fails, SUM(kind='error') AS errors,"
            " SUM(kind IN ('crash','anr')) AS crashes FROM events WHERE day=? AND app<>'hub'", [today])[0]
        out = []
        for i in range(days - 1, -1, -1):
            d = _day(now - i * 86400)
            r = live if d == today else by_day.get(d, {})
            out.append({"day": d, "plays": r.get("plays") or 0, "play_fails": r.get("play_fails") or 0,
                        "errors": r.get("errors") or 0, "crashes": r.get("crashes") or 0,
                        "devices": dev_day.get(d, 0)})
        # A day before the raw events were kept, from the roll-up alone, has no device count; that's fine.
        return out

    def events(self, *, kind: str | None = None, app: str | None = None, sig: str | None = None,
               device: str | None = None, q: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        where, params = ["1=1"], []
        for col, val in (("kind", kind), ("app", app), ("sig", sig), ("device", device)):
            if val:
                where.append(f"{col}=?")
                params.append(val)
        if q:
            where.append("(name LIKE ? OR msg LIKE ? OR code LIKE ?)")
            params += [f"%{q}%"] * 3
        rows = self.store.all(f"SELECT * FROM events WHERE {' AND '.join(where)} ORDER BY ts DESC LIMIT ?",
                              [*params, max(1, min(int(limit), 1000))])
        label = self._names()
        for r in rows:
            r["device_name"] = label.get(r.get("device") or "", r.get("device"))
            r["attrs"] = json.loads(r["attrs"]) if r.get("attrs") else {}
            r["child"] = bool(r.get("child"))
            r.pop("person", None)
        return rows

    def problems_today(self, now: float | None = None) -> list[dict[str, Any]]:
        """Crashes and freezes in the last day, grouped, for the "Needs you" list."""
        now = time.time() if now is None else now
        return self.store.all(
            "SELECT sig, app, kind, name, MAX(msg) AS msg, COUNT(*) AS n, COUNT(DISTINCT device) AS devices"
            " FROM events WHERE ts>=? AND kind IN ('crash','anr') AND app<>'hub' GROUP BY sig ORDER BY n DESC LIMIT 5",
            [now - 86400])

    # -- the AI summary -----------------------------------------------------------------------------------------------
    def plain_digest(self, s: dict[str, Any]) -> str:
        """The deterministic summary: always there, and what shows when there's no AI key or it didn't answer."""
        t = s["tiles"]
        lines = []
        lines.append(f"Last 24 hours: {t['devices']} devices sent data, {t['plays']} plays"
                     + (f" ({t['play_fail_pct']}% failed)" if t["plays"] else "")
                     + f", {t['crashes']} crashes or freezes, {t['errors']} errors.")
        trend = s.get("trend") or []
        if len(trend) >= 8:
            week = trend[-8:-1]
            avg_fail = sum(d["play_fails"] for d in week) / max(1, sum(d["plays"] for d in week))
            today = trend[-1]
            if today["plays"] >= 10 and avg_fail > 0 and today["play_fails"] / today["plays"] > 2 * avg_fail:
                lines.append(f"Failed plays are up today: {today['play_fails']} of {today['plays']}, about twice "
                             "the last week's rate.")
        news = [p for p in s.get("problems") or [] if p["new"] and p["kind"] in ("crash", "anr")]
        for p in news[:3]:
            lines.append(f"New {'crash' if p['kind'] == 'crash' else 'freeze'} on {p['label']}: {p['name']}"
                         f"{' (' + p['msg'][:80] + ')' if p.get('msg') else ''}, {p['n']} times on {p['devices']} "
                         f"device{'s' if p['devices'] != 1 else ''}.")
        top = [p for p in s.get("problems") or [] if not (p["new"] and p["kind"] in ("crash", "anr"))][:2]
        for p in top:
            lines.append(f"Most frequent {p['kind']}: {p['label']} {p['name']}"
                         f"{' ' + p['code'] if p.get('code') else ''}, {p['n']} times.")
        slow = [r for r in s.get("slow") or [] if (r["p95"] or 0) > 1000][:2]
        for r in slow:
            lines.append(f"Slow: {r['label']} {r['kind']} {r['name']} takes {r['p50']:.0f} ms typically, "
                         f"{r['p95']:.0f} ms at worst (p95).")
        if len(lines) == 1 and not t["crashes"] and not t["errors"]:
            lines.append("Nothing stands out.")
        return "\n".join(lines)

    def digest(self) -> dict[str, Any]:
        stored = self.hub.db.kv_get(DIGEST_KV) or {}
        return stored if isinstance(stored, dict) else {}

    async def maybe_digest(self, force: bool = False) -> dict[str, Any]:
        stored = self.digest()
        now = time.time()
        wait = DIGEST_EVERY_S if stored.get("ai") else DIGEST_RETRY_S
        if not force and stored and now - float(stored.get("at") or 0) < wait:
            return stored
        s = await asyncio.to_thread(self.summary, 7, None, names=False)
        plain = self.plain_digest(s)
        ai = await self._ask_model(s)
        out = {"at": now, "plain": plain, "ai": ai}
        self.hub.db.kv_set(DIGEST_KV, out)
        return out

    async def _ask_model(self, s: dict[str, Any]) -> str | None:
        h = self.hub
        secret = getattr(getattr(h.config, "brain", None), "key_secret", "anthropic.api_key")
        key = h.vault.get(secret) if h.vault.has(secret) else None
        if not key or not (s["tiles"]["plays"] or s["tiles"]["errors"] or s["tiles"]["crashes"] or s["apps"]):
            return None
        from . import aiusage

        if aiusage.blocked(h, "metrics_digest"):
            return None
        facts = {k: s[k] for k in ("tiles", "apps", "trend", "problems", "slow", "hub_slow", "screens")}
        model = getattr(getattr(h.config, "iptv_match", None), "model", None) or "claude-haiku-5-5"
        try:
            import anthropic

            client = anthropic.AsyncAnthropic(api_key=str(key), max_retries=1, timeout=60)
            response = await client.messages.create(
                model=model, max_tokens=700, system=DIGEST_SYSTEM,
                messages=[{"role": "user", "content": json.dumps(facts, default=str)[:60000]}])
        except Exception as exc:  # noqa: BLE001 - the plain summary stands
            log.info("metrics digest: %s", type(exc).__name__)
            return None
        aiusage.record(h, "metrics_digest", model=getattr(response, "model", None) or model,
                       usage=getattr(response, "usage", None), trigger="weekly")
        text = "".join(getattr(block, "text", "") for block in response.content).strip()
        return scrub(text, 2000) or None


DIGEST_SYSTEM = (
    "You read a week of usage and error metrics from a family's home apps (Android TV and Apple TV apps, phone media "
    "apps, a house iPhone app, and the hub server they talk to). Write 3 to 6 short plain sentences, one per line, no "
    "headings or markdown: what changed, what is broken or getting worse (new crashes, freezes, failed plays, slow "
    "steps over a second), which app and version it is on, and the one thing most worth fixing first. Use the numbers "
    "given; never guess a cause the data doesn't show. If nothing stands out, say so in one line."
)


def attention(h: Any) -> list[dict[str, str]]:
    """Crashes and freezes from the last day for the admin's "Needs you" list (told once per problem)."""
    m = getattr(h, "metrics", None)
    if m is None:
        return []
    try:
        rows = m.problems_today()
    except Exception:  # noqa: BLE001
        return []
    out = []
    for r in rows:
        what = "froze" if r["kind"] == "anr" else "crashed"
        msg = f" ({r['msg'][:60]})" if r.get("msg") else ""
        out.append({"kind": "app_crash", "key": f"app_crash:{r['sig']}", "level": "warn",
                    "text": f"{APPS.get(r['app'], r['app'])} {what} {r['n']} time{'s' if r['n'] != 1 else ''} today "
                            f"in {r['name']}{msg}", "link": "/admin/metrics"})
    return out
