"""Kitchen timers for the wall tablets (Dec 2026): started on one, seen on every shared one, kept by the hub.

A timer is its end time, stored, so a hub restart or a tablet that was off loses nothing and no loop has to fire it. It
rings from its end until somebody stops it, or for RING_S, and is gone after that. The tablet counts by itself from
`left_s`, so its own clock may be wrong. No phone is told: whoever cooks stands at the wall.
"""

from __future__ import annotations

import time
from typing import Any

from .db import new_id
from .home import iso
from .policy import Subject

KV = "wall.timers"
MAX_TIMERS = 8
MIN_S, MAX_S = 10, 12 * 3600
RING_S = 5 * 60
QUICK_MIN = (5, 10, 20, 30)
TWICE_S = 1.5  # the same timer asked for again this soon is one press
ACTIONS = ("timer.start", "timer.more", "timer.pause", "timer.stop")


class TimerError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def words(seconds: int) -> str:
    """"20 min", "1 h 10 min", "45 sec"."""
    if seconds < 60:
        return f"{seconds} sec"
    h, m = divmod(round(seconds / 60), 60)
    return " ".join(x for x in (f"{h} h" if h else "", f"{m} min" if m else "") if x)


def _number(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class WallTimers:
    def __init__(self, hub: Any):
        self.hub = hub

    def may(self, s: Subject) -> bool:
        """Grown-ups and the shared tablets. A child's own tablet neither shows nor stops the dinner's timer."""
        return not s.tv and s.role in ("admin", "adult", "tablet")

    def _rows(self) -> list[dict[str, Any]]:
        now = time.time()
        return [t for t in self.hub.db.kv_get(KV) or [] if t.get("paused") is not None or t["ends"] + RING_S > now]

    def _save(self, rows: list[dict[str, Any]]) -> None:
        self.hub.db.kv_set(KV, rows)
        for kind, data in (("wall_now", {}), ("wall_data", {}), ("wall_page", {"ref": "timers:"})):
            self.hub.bus.publish({"type": kind, "data": data})

    def view(self, s: Subject) -> list[dict[str, Any]]:
        """Every timer, the one that rings or ends first at the top. `here` is the tablet it was started on: the one
        that makes the sound."""
        if not self.may(s):
            return []
        now, out = time.time(), []
        for t in self._rows():
            paused = t.get("paused")
            left = float(paused) if paused is not None else t["ends"] - now
            state = "paused" if paused is not None else "running" if left > 0 else "ringing"
            out.append({"id": t["id"], "title": t["title"], "state": state, "left_s": max(0, round(left)),
                        "total_s": t["total"], "at": iso(t["ends"]) if state == "running" else None,
                        "here": bool(s.device_id) and t.get("device") == s.device_id})
        order = {"ringing": 0, "running": 1, "paused": 2}
        return sorted(out, key=lambda t: (order[t["state"]], t["left_s"]))

    def check(self, s: Subject, action: str, target: str | None, params: dict[str, Any]) -> None:
        """What `run` would refuse, before anything is promised."""
        if not self.may(s):
            raise TimerError(403, "forbidden", "Timers are for the shared tablets")
        allowed = {"timer.start": {"seconds", "minutes", "title"}, "timer.more": {"minutes"},
                   "timer.pause": {"on"}, "timer.stop": set()}[action]
        if set(params) - allowed:
            raise TimerError(400, "bad_params", "Unknown parameter")
        if action in ("timer.start", "timer.more"):
            self._seconds(params)
        if action != "timer.start" and target is None:
            raise TimerError(400, "bad_target", "Say which timer")

    @staticmethod
    def _seconds(params: dict[str, Any]) -> int:
        minutes, seconds = _number(params.get("minutes")), _number(params.get("seconds"))
        total = (minutes or 0) * 60 + (seconds or 0)
        if not MIN_S <= total <= MAX_S:
            raise TimerError(400, "bad_params", "A timer is 10 seconds to 12 hours")
        return round(total)

    def run(self, s: Subject, action: str, target: str | None, params: dict[str, Any]) -> str:
        self.check(s, action, target, params)
        rows, now = self._rows(), time.time()
        if action == "timer.start":
            if len(rows) >= MAX_TIMERS:
                raise TimerError(409, "full", f"{MAX_TIMERS} timers are running. Stop one first.")
            total = self._seconds(params)
            raw = params.get("title")
            title = " ".join(raw.split())[:40] if isinstance(raw, str) else ""
            said = f"{title or 'Timer'}: {words(total)}"
            # A finger that lands twice means one timer.
            name = title or f"{words(total)} timer"
            if any((t["device"], t["total"], t["title"], t["paused"]) == (s.device_id, total, name, None)
                   and abs(t["ends"] - total - now) < TWICE_S for t in rows):
                return said
            rows.append({"id": new_id("wtm"), "title": name, "total": total,
                         "ends": now + total, "paused": None, "device": s.device_id})
            self._save(rows)
            return said
        t = next((x for x in rows if x["id"] == target), None)
        if t is None:
            if action == "timer.stop":
                return "Stopped"  # somebody at another tablet was quicker
            raise TimerError(404, "not_found", "That timer is over")
        if action == "timer.stop":
            self._save([x for x in rows if x is not t])
            return f"{t['title']} stopped"
        if action == "timer.more":
            more = self._seconds(params)
            if t["paused"] is not None:
                t["paused"] += more
            else:
                t["ends"] = max(t["ends"], now) + more  # one that rings starts again from now
            t["total"] = max(t["total"], round(t["paused"] if t["paused"] is not None else t["ends"] - now))
            self._save(rows)
            return f"{t['title']}: {words(more)} more"
        if params.get("on") is False:
            if t["paused"] is not None:
                t["ends"], t["paused"] = now + t["paused"], None
        elif t["paused"] is None and t["ends"] > now:
            t["paused"] = t["ends"] - now
        self._save(rows)
        return f"{t['title']} {'is waiting' if t['paused'] is not None else 'goes on'}"

    # ------------------------------------------------------------ as a card

    def card(self, s: Subject, quick: bool = True) -> dict[str, Any]:
        def button(title: str, action: str, target: str | None = None, **params: Any) -> dict[str, Any]:
            return {"title": title, "action": action, "target": target, "params": params}

        if not self.may(s):
            return {"line": "Timers are on the shared tablets", "card": {}}
        rows = []
        for t in self.view(s):
            row = {"icon": "⏰" if t["state"] == "ringing" else "⏲️", "name": t["title"],
                   "tone": "alert" if t["state"] == "ringing" else None, "at": t["at"],
                   "value": {"ringing": "Done", "paused": f"{words(max(1, t['left_s']))} left"}.get(t["state"]),
                   "progress": round(1 - min(1.0, t["left_s"] / t["total_s"]), 3)}
            if t["state"] == "running":
                row["buttons"] = [button("Pause", "timer.pause", t["id"], on=True),
                                  button("Stop", "timer.stop", t["id"])]
            elif t["state"] == "paused":
                row["buttons"] = [button("Go on", "timer.pause", t["id"], on=False),
                                  button("Stop", "timer.stop", t["id"])]
            else:
                row["buttons"] = [button("1 min more", "timer.more", t["id"], minutes=1),
                                  button("Stop", "timer.stop", t["id"])]
            rows.append(row)
        starts = [button(words(m * 60), "timer.start", minutes=m) for m in QUICK_MIN] if quick else []
        if rows:
            return {"card": {"rows": rows, "buttons": starts}}
        return {"card": {"icon": "⏲️", "big": "No timer", "sub": "Tap a time to start one", "buttons": starts}}
