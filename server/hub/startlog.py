"""How long each step of the hub's start takes, logged as it happens and shown on /v1/ping/timings as `start`.

On Dec 26 2026 a restart took five minutes, nearly all of it before the first log line, so nobody could say where.
Each step has its wall time and the processor time the hub used in it: a step that is long with little processor time
was waiting for the disk or the network.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any

from . import startbundle

log = logging.getLogger("hub.start")

_STEPS: list[dict[str, Any]] = []
_LAST: dict[str, float] = {}


def _process_age() -> float:
    """Seconds since this process started, Python's own start-up included. 0 where /proc doesn't say."""
    try:
        with open("/proc/self/stat") as fh:
            ticks = int(fh.read().rsplit(")", 1)[1].split()[19])  # field 22, counted after the name
        with open("/proc/uptime") as fh:
            up = float(fh.read().split()[0])
        return max(0.0, up - ticks / os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, IndexError):
        return 0.0


def begin() -> None:
    """Start counting from when the process started."""
    _STEPS.clear()
    _LAST.update(wall=time.monotonic() - _process_age(), cpu=0.0)


def step(name: str) -> None:
    """`name` just finished; it took the time since the step before it. Nothing before `begin` (tests)."""
    if not _LAST:
        return
    wall, cpu = time.monotonic(), time.process_time()
    row = {"step": name, "s": round(wall - _LAST["wall"], 2), "cpu_s": round(cpu - _LAST["cpu"], 2)}
    _LAST.update(wall=wall, cpu=cpu)
    _STEPS.append(row)
    log.info("start: %s took %.1f s (%.1f s of processor)", name, row["s"], row["cpu_s"])


def done() -> None:
    if _LAST:
        log.info("start: %.1f s in all; %d of %d bundled modules used", total(), startbundle.STATE["served"],
                 startbundle.STATE["modules"])
        _LAST.clear()  # later calls (another app in the same process) add nothing


def total() -> float:
    return round(sum(r["s"] for r in _STEPS), 1)


def summary() -> dict[str, Any]:
    return {"total_s": total(), "steps": list(_STEPS), "bundled": dict(startbundle.STATE)}
