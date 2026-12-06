"""Where each provider read stands, step by step, for the admin page (Dec 6 2026).

Dylan added providers and asked how to run the playlist processing by hand, and what it was doing. Reads run in
a child process (catalogjob.py) or a worker thread, so their progress is written to the database as each step
starts and ends, where the hub's admin page reads it. One key, `tvcatalog.read_progress`:

    {"run": {"what": "all" | "extras" | "<provider>", "why": "manual" | "auto", "started_at", "finished_at",
             "state": "running" | "done" | "failed", "message"},
     "providers": {"<provider>": {"state": "reading" | "done" | "partly" | "failed",
                                  "step": "films", "started_at", "finished_at", "why",
                                  "steps": {"channels": {"state": "ok" | "failed" | "reading", "n": 1234, "why": ""}}}}}

The record of a provider stays after its read ends: it is also the "last read" line. Counts, step names and short
reasons only; never a login, a password or an address.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

log = logging.getLogger("hub.catalogread")

KV = "tvcatalog.read_progress"
STEPS_MAIN = ("channels", "films", "series", "guide", "saving")
STEPS_OTHER = ("channels", "films", "series", "categories", "saving")
STEP_WORDS = {"channels": "Channels", "films": "Films", "series": "Series", "categories": "Categories",
              "guide": "Guide", "saving": "Saving and matching"}
STALE_S = 50 * 60  # a run still "running" after this was cut short (the hub restarted, the child was ended)

_lock = threading.Lock()


def read(db: Any) -> dict[str, Any]:
    try:
        raw = db.kv_get(KV) or {}
    except Exception:  # noqa: BLE001 - the page shows "not read yet"
        return {"run": {}, "providers": {}}
    if not isinstance(raw, dict):
        return {"run": {}, "providers": {}}
    run = raw.get("run") if isinstance(raw.get("run"), dict) else {}
    providers = raw.get("providers") if isinstance(raw.get("providers"), dict) else {}
    return {"run": run, "providers": providers}


def _edit(db: Any, change: Any) -> None:
    """Read, change and write the record. A failed write never stops a read: progress is a view."""
    with _lock:
        try:
            doc = read(db)
            change(doc)
            db.kv_set(KV, doc)
        except Exception as exc:  # noqa: BLE001
            log.info("read progress not written (%s)", type(exc).__name__)


def begin_run(db: Any, what: str, why: str = "auto", now: float | None = None) -> None:
    now = time.time() if now is None else now

    def change(doc: dict[str, Any]) -> None:
        doc["run"] = {"what": what, "why": why, "started_at": round(now), "finished_at": None, "state": "running",
                      "message": None}
    _edit(db, change)


def end_run(db: Any, state: str = "done", message: str | None = None, now: float | None = None) -> None:
    now = time.time() if now is None else now

    def change(doc: dict[str, Any]) -> None:
        run = doc.get("run") or {}
        run.update({"finished_at": round(now), "state": state, "message": message})
        doc["run"] = run
        # A provider left "reading" by a run that ended (a child that was stopped) didn't finish.
        for rec in (doc.get("providers") or {}).values():
            if isinstance(rec, dict) and rec.get("state") == "reading":
                rec.update({"state": "failed", "finished_at": round(now), "why": message or "the read stopped"})
    _edit(db, change)


def begin(db: Any, pid: str, now: float | None = None) -> None:
    now = time.time() if now is None else now

    def change(doc: dict[str, Any]) -> None:
        old = (doc["providers"].get(pid) or {}) if isinstance(doc["providers"].get(pid), dict) else {}
        doc["providers"][pid] = {"state": "reading", "step": None, "started_at": round(now), "finished_at": None,
                                 "why": None, "steps": {},
                                 # the last good read stays shown while this one runs
                                 "last_ok": old.get("last_ok")
                                 or (old.get("finished_at") if old.get("state") == "done" else None),
                                 "last_counts": old.get("last_counts") or {}}
    _edit(db, change)


def step(db: Any, pid: str, name: str, state: str = "reading", n: int | None = None, why: str | None = None) -> None:
    def change(doc: dict[str, Any]) -> None:
        rec = doc["providers"].setdefault(pid, {"state": "reading", "steps": {}})
        rec.setdefault("steps", {})[name] = {"state": state, "n": n, "why": why}
        rec["step"] = name if state == "reading" else rec.get("step")
    _edit(db, change)


def finish(db: Any, pid: str, state: str, why: str | None = None, counts: dict[str, int] | None = None,
           now: float | None = None) -> None:
    """`state`: done, partly (some lists failed, the last copy kept) or failed."""
    now = time.time() if now is None else now

    def change(doc: dict[str, Any]) -> None:
        rec = doc["providers"].setdefault(pid, {"steps": {}})
        rec.update({"state": state, "step": None, "finished_at": round(now), "why": why})
        for s in (rec.get("steps") or {}).values():
            if s.get("state") == "reading":
                s["state"] = "failed"
        if state in ("done", "partly"):
            rec["last_ok"] = round(now)
            if counts:
                rec["last_counts"] = counts
    _edit(db, change)


def forget(db: Any, keep: set[str]) -> None:
    """Drop the records of providers that were removed."""
    def change(doc: dict[str, Any]) -> None:
        doc["providers"] = {pid: rec for pid, rec in doc["providers"].items() if pid in keep}
    _edit(db, change)


def view(db: Any, busy: bool, now: float | None = None) -> dict[str, Any]:
    """The record with `running` settled: a run is running only while the hub says a read is busy and it isn't
    older than STALE_S."""
    now = time.time() if now is None else now
    doc = read(db)
    run = dict(doc["run"])
    running = bool(run.get("state") == "running" and busy and now - float(run.get("started_at") or 0) < STALE_S)
    if run.get("state") == "running" and not running and not busy:
        run["state"] = "stopped"
    run["running"] = running
    providers = {}
    for pid, rec in doc["providers"].items():
        if not isinstance(rec, dict):
            continue
        rec = dict(rec)
        if rec.get("state") == "reading" and not running and not busy:
            rec["state"] = "failed"
            rec["why"] = rec.get("why") or "the read stopped before it finished (the hub restarted)"
        providers[pid] = rec
    return {"run": run, "providers": providers, "running": running or busy}
