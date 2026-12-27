"""Kitchen timers for the wall tablets (Dec 2026): started on one, seen on every shared one, kept by the hub.

A timer is its end time, stored, so a hub restart or a tablet that was off loses nothing and no loop has to fire it. It
rings from its end until somebody stops it, or for RING_S, and is gone after that. The tablet counts by itself from
`left_s`, so its own clock may be wrong. Only the originating tablet rings. Adults can opt into quiet phone notices.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from .db import new_id
from .home import iso
from .playback import binding
from .policy import Subject

KV = "wall.timers"
DELIVERED = "wall.timer_notices"
PLAYER_NOTICE_S = 12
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
        self._changed = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def may(self, s: Subject) -> bool:
        """Grown-ups and the shared tablets. A child's own tablet neither shows nor stops the dinner's timer."""
        return not s.tv and s.role in ("admin", "adult", "tablet")

    def _rows(self) -> list[dict[str, Any]]:
        now = time.time()
        return [t for t in self.hub.db.kv_get(KV) or [] if t.get("paused") is not None or t["ends"] + RING_S > now]

    def _save(self, rows: list[dict[str, Any]]) -> None:
        self.hub.db.kv_set(KV, rows)
        self._changed.set()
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
            player = self._player(s)
            paired = binding(self.hub.tv_app.tvs()[player]) if player else None
            rows.append({"id": new_id("wtm"), "title": name, "total": total,
                         "ends": now + total, "paused": None, "device": s.device_id,
                         "person": s.person_id, "player": player, "player_binding": paired})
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

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run(self) -> None:
        while True:
            self._changed.clear()
            try:
                # Calculate before awaiting pushes so another timer that finishes meanwhile still wakes us.
                now = time.time()
                deadlines = [t["ends"] + (RING_S if t["ends"] <= now else 0)
                             for t in self._rows() if t.get("paused") is None]
                await self.reconcile()
                timeout = max(0, min(deadlines) - time.time()) if deadlines else None
                await asyncio.wait_for(self._changed.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                pass
            except Exception:
                logging.getLogger(__name__).exception("Timer notification failed, retrying")
                await asyncio.sleep(2)

    def _player(self, s: Subject) -> str | None:
        """Normalize Watch to an installation at timer start. Recheck the same pairing on every delivery."""
        from . import tvs
        from .walltiles import TileError

        if not s.wall or not self.may(s):
            return None
        try:
            params = self.hub.wall_media.params(s, s.device_id, None)
            sc = self.hub.wall_media.screen(s, params)
        except TileError:
            return None
        if sc.why_not or sc.kids or not sc.tv_id:
            return None
        wanted = str(params.get("player") or "").strip()
        if wanted and wanted in (sc.tv_id, sc.tv.get("media_entity")):
            return sc.tv_id
        if (not wanted or sc.tv.get("room")) and sc.tv.get("room") not in [*s.areas, *s.shared_areas]:
            return None
        if wanted:
            # Watch can also match a friendly entity alias. Only normalize a unique TV name,
            # never a stale installation ID, a reused name or an alias for another player.
            records = self.hub.tv_app.tvs()
            matches = [i for i, tv in records.items() if str(tv.get("name") or "").casefold() == wanted.casefold()]
            if (matches != [sc.tv_id] or wanted in records or wanted.startswith("media_player.")
                    or sc.entity != sc.tv.get("media_entity")):
                return None
            if not 0 <= time.time() - tvs._seen(self.hub, sc.tv_id, sc.tv) < tvs.SEND_SEEN_S:
                return None
        return sc.tv_id

    def _ringing(self) -> dict[str, dict[str, Any]]:
        now = time.time()
        return {f"timer:{t['id']}:{int(t['ends'] * 1000)}": t for t in self._rows()
                if t.get("paused") is None and t["ends"] <= now}

    def player_alerts(self, tv_id: str) -> list[dict[str, Any]]:
        """Only live occurrences, also used on SSE reconnect. The wall may have changed hands since start."""
        h, now = self.hub, time.time()
        tv = h.tv_app.tvs().get(tv_id) or {}
        if (not tv_id or "room_alert_v1" not in (tv.get("caps") or []) or tv.get("foreground") is not True
                or not h.home_alerts.shows_on(False) or h.home_alerts.quiet(now)):
            return []
        out = []
        for key, t in self._ringing().items():
            expires = int(t["ends"] + PLAYER_NOTICE_S)
            if t.get("player") != tv_id or expires <= now or h.home_alerts.quiet(t["ends"]):
                continue
            if "player_binding" in t and t["player_binding"] != binding(tv):
                continue
            device = h.db.device(t["device"])
            if not device or device.get("status") != "active" or device.get("person_id") != t.get("person"):
                continue
            if self._player(h.subject_for(device, True)) == tv_id:
                data = {"id": key, "kind": "timer", "title": "Kitchen timer finished", "silent": True,
                        "ttl_s": max(1, int(expires - now)), "expires_at": expires}
                out.append({"type": "home_alert", "data": data})
        return out

    async def reconcile(self) -> None:
        """Durable delivery ledger, distinct from inbox read state. Adding time starts a new occurrence."""
        h = self.hub
        active = self._ringing()
        sent = h.db.kv_get(DELIVERED) or {}
        for key in list(sent):
            if key not in active:
                tv_id = sent[key]["player"]
                if tv_id:
                    h.bus.publish({"type": "home_alert_end", "data": {"id": key, "kind": "timer", "reason": "over"}},
                                  device_id=f"tv:{tv_id}")
                await h.notify.clear_group(key)
                del sent[key]
                h.db.kv_set(DELIVERED, sent)
        for key, t in active.items():
            if key not in self._ringing():
                continue
            if key not in sent:
                tv_id = t.get("player")
                if tv_id:
                    for ev in self.player_alerts(tv_id):
                        if ev["data"]["id"] == key:
                            h.bus.publish(ev, device_id=f"tv:{tv_id}")
                # Freeze the audience at completion. Recheck each role and preference before delivery.
                people = [p["id"] for p in h.db.people_with_role("admin", "adult") if h.notify.wants(p, "wall_timer")]
                sent[key] = {"player": tv_id, "pending": people}
                h.db.kv_set(DELIVERED, sent)
            pending = sent[key]["pending"]
            while pending and key in self._ringing():
                person = h.db.person(pending[0])
                # A restart during push must not recreate an inbox row, including one already read.
                if (person and person["role"] in ("admin", "adult")
                        and not h.db.one("SELECT id FROM inbox WHERE person_id=? AND group_key=?", [pending[0], key])):
                    await h.notify.send(title="Kitchen timer finished", body="Check the shared timers on the wall.",
                                        person_ids=[pending[0]], cat="wall_timer", group_key=key, silent=True,
                                        sort=False, rollup=False, extra={"expires": int(t["ends"] + RING_S)})
                pending.pop(0)
                h.db.kv_set(DELIVERED, sent)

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
