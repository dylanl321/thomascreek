"""How long a house alert takes to reach each screen, and taking it away again once it's over.

Timings: every camera, doorbell and house alert carries a small trace from the moment the thing happened
(Frigate's start time, Home Assistant's last_changed) through each stage the hub controls: heard by the hub,
on the TVs, in the inbox, accepted by Apple for each phone. The last 300 traces are kept in memory and
summed up per kind and stage at GET /v1/alerts/timings (admins), so a slow stage shows up as a number
rather than a feeling. Nothing here is written to disk and no title or body is kept, only the kind and the camera.

Clearing: an alert that is over (the door was answered, the garage closed, the person walked away) leaves the
inbox, the Home card, the TVs and the Lock Screen. Phones can only remove a delivered notification themselves,
so the hub sends a silent push naming the alert's group and the app removes the ones that carry it
(ios/Shared/NotificationTidy.swift). Urgent alerts (doorbell before it's answered, leaks, smoke, gas, CO,
anything an automation called urgent) are never cleared by time or by a guess; a leak that dries is updated,
not removed.
"""

from __future__ import annotations

import statistics
import time
from collections import deque
from typing import Any

KEEP = 300
STAGES = ("heard", "tv", "inbox", "push_first", "push_last", "picture")


class Trace:
    """One alert's stages, in seconds after the event itself happened."""

    __slots__ = ("kind", "camera", "event_at", "heard_at", "marks", "pushes", "_row")

    def __init__(self, kind: str, event_at: float | None, camera: str | None = None, heard_at: float | None = None):
        self.kind = kind
        self.camera = camera
        self.heard_at = heard_at or time.time()
        # A source time in the future (clock skew) or missing counts from when the hub heard it.
        self.event_at = event_at if event_at and event_at <= self.heard_at + 1 else self.heard_at
        self.marks: dict[str, float] = {"heard": self.heard_at - self.event_at}
        self.pushes = 0
        self._row: dict[str, Any] | None = None

    def mark(self, stage: str, at: float | None = None) -> None:
        t = (at or time.time()) - self.event_at
        if stage not in self.marks or stage == "push_last":
            self.marks[stage] = t
            if self._row is not None:  # already summed up: a late stage (the picture) updates its row
                self._row[stage] = round(t, 3)

    def pushed(self, at: float | None = None) -> None:
        self.pushes += 1
        self.mark("push_first", at)
        self.mark("push_last", at)

    def row(self) -> dict[str, Any]:
        return {"kind": self.kind, "camera": self.camera, "at": round(self.heard_at, 3), "pushes": self.pushes,
                **{k: round(v, 3) for k, v in self.marks.items()}}


class AlertTimings:
    def __init__(self) -> None:
        self.rows: deque[dict[str, Any]] = deque(maxlen=KEEP)
        self._open: dict[str, Trace] = {}  # event id -> trace, for the picture that follows a camera alert

    def start(self, kind: str, event_at: float | None, *, camera: str | None = None, key: str | None = None,
              heard_at: float | None = None) -> Trace:
        tr = Trace(kind, event_at, camera, heard_at)
        if key:
            self._open[key] = tr
            while len(self._open) > 200:
                self._open.pop(next(iter(self._open)))
        return tr

    def get(self, key: str | None) -> Trace | None:
        return self._open.get(key or "")

    def done(self, tr: Trace | None) -> None:
        if tr is not None and tr._row is None:
            tr._row = tr.row()
            self.rows.append(tr._row)

    def summary(self, since: float | None = None) -> dict[str, Any]:
        rows = [r for r in self.rows if not since or r["at"] >= since]
        kinds: dict[str, dict[str, Any]] = {}
        for kind in sorted({r["kind"] for r in rows}):
            mine = [r for r in rows if r["kind"] == kind]
            stages = {}
            for st in STAGES:
                vals = sorted(r[st] for r in mine if st in r)
                if vals:
                    stages[st] = {"n": len(vals), "p50": round(statistics.median(vals), 2),
                                  "p90": round(vals[min(len(vals) - 1, int(len(vals) * 0.9))], 2),
                                  "max": round(vals[-1], 2)}
            kinds[kind] = {"n": len(mine), "stages": stages}
        return {"kinds": kinds, "recent": list(rows)[-30:][::-1],
                "note": "Seconds after the event itself (Frigate start, Home Assistant change). push_* = Apple "
                        "accepted the push; the phone shows it a moment later."}
