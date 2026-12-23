"""Suggested routines: the house notices what the family does at the same time most days and offers to do it.

"You turn off the kitchen and living room lights at about 10:30 most nights. Want that automatic?"

Where the habits come from (plain Python, no model):
- taps in the app (the activity log, already grouped per person by `Smart.learn_habits`), grown-ups only;
- light, switch and fan changes Home Assistant reports that no automation made (a wall switch, a voice
  assistant, the HA app), kept for five weeks in `habit_log`. The hub's own taps are already in the activity
  log, so a change the hub made a moment earlier isn't counted twice.

What it may offer: lights, plain switches and fans, on or off, at one time of day on weekdays, weekend days
or every day. Never locks, garage doors, gates, ovens and other appliances, water, alarms, cameras or the
network: `safe_target` refuses them by domain, by kind and by name, and the runner checks again before every
run, so a device renamed later can't slip through.

A suggestion never switches itself on. It is a Right-now card (and a row under Profile, Routines) for
grown-ups only; one of them taps "Make it automatic". Every routine is listed with who accepted it and when,
can be paused or removed by any grown-up, and runs with the accepter's own permissions. A run leaves alone a
device someone changed in the last ten minutes and one that is already where the routine would put it.
"No thanks" means that device and time are never offered again.

The model (through the brain's router, costed in ai_runs) only words a new suggestion; without it the
template says the same thing.
"""

from __future__ import annotations

import asyncio
import logging
import re
import statistics
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from .brain.word import register
from .db import new_id

if TYPE_CHECKING:
    from .policy import Subject
    from .state import Hub

log = logging.getLogger("hub.routines")

JOB = register("routines", "Suggested routines",
               "Words the offer to automate something the family does by hand at the same time most days.")
GROWNUPS = ("admin", "adult")
DOMAINS = ("light", "switch", "fan")
ACTION_FOR = {"light": "light.set", "switch": "switch.set", "fan": "fan.set"}
ALLOWED_ACTIONS = frozenset(ACTION_FOR.values())
# Names that mean "not a plain light or plug", whatever domain Home Assistant gives them.
UNSAFE_NAME = re.compile(
    r"lock|garage|gate|door|oven|stove|range|cooktop|burner|heater|boiler|furnace|kettle|iron|fryer|grill|"
    r"valve|water|pump|sprinkler|irrigation|pool|spa|hot.?tub|alarm|siren|camera|frigate|freezer|fridge|"
    r"refrigerat|server|nas\b|router|modem|firewalla|network|wifi|printer|bambu|charger|ev\b|car\b|"
    r"medical|oxygen|aquarium|tank|security", re.I)
LOG_KEEP_S = 35 * 86400
WINDOW_DAYS = 28
NEAR_MIN = 25            # a day counts if it was within this of the usual time
MIN_DAYS = 8             # seen on at least this many weekdays of the last four weeks
MIN_WEEKEND_DAYS = 5     # or weekend days (there are only eight)
MIN_SHARE = 0.5          # and on at least half the eligible days
GROUP_MIN = 15           # suggestions at about the same time with the same on/off become one routine
MAX_STEPS = 8
MAX_OPEN = 3             # suggestions waiting at once
LEARN_EVERY_S = 6 * 3600
RUN_WINDOW_MIN = 10      # a routine missed by more than this (hub restart) waits for tomorrow
HUMAN_WINDOW_S = 10 * 60
HUB_ECHO_S = 6
DAYS = ("weekdays", "weekends", "daily")

KV_LIST = "routines.list"
KV_SUGGESTED = "routines.suggested"
KV_NEVER = "routines.never"

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "detail": {"type": "string"}, "unsure": {"type": "boolean"}},
    "required": ["title", "detail", "unsure"], "additionalProperties": False,
}
SYSTEM = ("You write for the family's home app, Thomas Creek. Short, warm, plain words, no exclamation marks, no "
          "emoji. You are offering to automate something the family already does by hand. Title: a question of at "
          "most 9 words naming the devices and the time (e.g. 'Turn off the kitchen lights at 10:30 pm?'). Detail: "
          "one sentence of at most 22 words saying how often it happened and that nothing changes until they say "
          "yes. Use only the facts given. Set unsure=true only if the input is contradictory.")


def clock(minute: int) -> str:
    h, m = divmod(int(minute) % 1440, 60)
    return f"{(h % 12) or 12}:{m:02d} {'am' if h < 12 else 'pm'}".replace(":00 ", " ")


def days_label(days: str) -> str:
    return {"weekdays": "weekdays", "weekends": "weekend days", "daily": "days"}.get(days, days)


def runs_today(days: str, when: datetime) -> bool:
    weekend = when.weekday() >= 5
    return days == "daily" or (days == "weekends") == weekend


def safe_target(hub: "Hub", eid: str) -> bool:
    """A plain light, plug or fan, and nothing that only looks like one."""
    from .home import kind_for

    domain = eid.split(".", 1)[0]
    if domain not in DOMAINS:
        return False
    st = hub.home.states.get(eid)
    if not st:
        return False
    if kind_for(st) not in ("light", "switch", "fan"):
        return False  # irrigation zones and other special switches have their own kinds
    attrs = st.get("attributes") or {}
    name = f"{eid} {attrs.get('friendly_name') or ''} {attrs.get('device_class') or ''}"
    if UNSAFE_NAME.search(name):
        return False
    try:
        from .kitchen import is_oven

        if is_oven(st):
            return False
    except Exception:  # noqa: BLE001
        pass
    return True


class Routines:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self._task: asyncio.Task | None = None
        self._learned_at = 0.0
        self._running = False

    # -- switches ------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return bool(getattr(self.hub.config.brain, "routines_enabled", True))

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(90)  # states and habits fill in first
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("routines tick failed: %s", exc)
            await asyncio.sleep(30)

    async def tick(self, now: float | None = None) -> None:
        now = now or time.time()
        await self.run_due(now)
        if self.enabled and now - self._learned_at >= LEARN_EVERY_S:
            self._learned_at = now
            await self.learn(now)

    # -- habit log (from the Home Assistant stream) ----------------------------
    def on_state(self, eid: str, old: dict[str, Any] | None, new: dict[str, Any] | None) -> None:
        """Cheap: one row for a light, switch or fan that flipped on or off by hand."""
        if not self.enabled or not isinstance(new, dict) or not isinstance(old, dict):
            return
        if eid.split(".", 1)[0] not in DOMAINS:
            return
        a, b = old.get("state"), new.get("state")
        if a == b or b not in ("on", "off") or a not in ("on", "off"):
            return
        ctx = new.get("context") or {}
        if ctx.get("parent_id"):
            return  # an automation or script did it
        now = time.time()
        db = self.hub.db
        if db.one("SELECT id FROM activity WHERE target=? AND ts>? LIMIT 1", [eid, now - HUB_ECHO_S]):
            return  # the hub did it (a tap, a card, a routine): already in the activity log
        db.execute("INSERT INTO habit_log (ts, entity_id, state, ha_user) VALUES (?,?,?,?)",
                   [now, eid, b, ctx.get("user_id")])

    def prune(self, now: float | None = None) -> None:
        self.hub.db.execute("DELETE FROM habit_log WHERE ts < ?", [(now or time.time()) - LOG_KEEP_S])

    # -- finding habits ---------------------------------------------------------
    def _wall_habits(self, now: float) -> list[dict[str, Any]]:
        tz = self.hub.policy.tz
        rows = self.hub.db.all("SELECT ts, entity_id, state FROM habit_log WHERE ts > ? ORDER BY ts",
                               [now - WINDOW_DAYS * 86400])
        # One time per device, state and day: the first "on" and the last "off" of the day (a light flicked
        # twice at bedtime is still one bedtime).
        per: dict[tuple[str, str, bool], dict[Any, int]] = {}
        for r in rows:
            dt = datetime.fromtimestamp(r["ts"], tz)
            # Before 4 am still belongs to the evening before.
            day_dt = dt - timedelta(hours=4) if dt.hour < 4 else dt
            minute = dt.hour * 60 + dt.minute + (1440 if dt.hour < 4 else 0)
            key = (r["entity_id"], r["state"], day_dt.weekday() >= 5)
            days = per.setdefault(key, {})
            d = day_dt.date()
            if r["state"] == "on":
                days.setdefault(d, minute)
            else:
                days[d] = minute
        out = []
        today = datetime.fromtimestamp(now, tz).date()
        for (eid, state, weekend), days in per.items():
            h = _habit(days, weekend, today)
            if h:
                out.append({**h, "entity_id": eid, "on": state == "on", "who": None})
        return out

    def _tap_habits(self) -> list[dict[str, Any]]:
        out = []
        grownups = {p["id"] for p in self.hub.db.people_with_role(*GROWNUPS)}
        for pid, habits in (self.hub.smart.habits or {}).items():
            if pid not in grownups:
                continue  # the kids' own taps never become house routines
            for hb in habits:
                if hb.get("action") not in ALLOWED_ACTIONS or not hb.get("target"):
                    continue
                p = hb.get("params") or {}
                if set(p) - {"on"}:
                    continue  # brightness and colours stay a tap; on and off can be a routine
                need = MIN_WEEKEND_DAYS if hb.get("weekend") else MIN_DAYS
                if hb["days"] < need or hb["days"] < MIN_SHARE * max(1, hb.get("eligible") or 1):
                    continue
                out.append({"entity_id": hb["target"], "on": p.get("on", True) is not False,
                            "minute": int(hb["minute"]), "days_seen": int(hb["days"]),
                            "eligible": int(hb.get("eligible") or 0),
                            "days": "weekends" if hb.get("weekend") else "weekdays", "who": pid})
        return out

    def candidates(self, now: float | None = None) -> list[dict[str, Any]]:
        """Grouped, safe, not already a routine and not turned down."""
        now = now or time.time()
        raw = [h for h in self._wall_habits(now) + self._tap_habits() if safe_target(self.hub, h["entity_id"])]
        # The same device and state on weekdays and on weekends at about the same time: every day.
        merged: dict[tuple[str, bool], list[dict[str, Any]]] = {}
        for h in raw:
            merged.setdefault((h["entity_id"], h["on"]), []).append(h)
        flat: list[dict[str, Any]] = []
        for hs in merged.values():
            wd = next((h for h in hs if h["days"] == "weekdays"), None)
            we = next((h for h in hs if h["days"] == "weekends"), None)
            if wd and we and abs(wd["minute"] - we["minute"]) <= GROUP_MIN:
                flat.append({**wd, "days": "daily", "minute": (wd["minute"] + we["minute"]) // 2,
                             "days_seen": wd["days_seen"] + we["days_seen"],
                             "eligible": wd["eligible"] + we["eligible"]})
            else:
                # Taps and the wall switch can both find the same habit: keep the better-seen one.
                for d in ("weekdays", "weekends"):
                    best = max((h for h in hs if h["days"] == d), key=lambda h: h["days_seen"], default=None)
                    if best:
                        flat.append(best)
        never = set(self.hub.db.kv_get(KV_NEVER) or [])
        have = self.routines()
        flat = [h for h in flat if _cover_key(h["entity_id"], h["on"], h["days"]) not in never
                and not _covered(have, h)]
        # Same on/off, same days, about the same time: one routine with several devices.
        flat.sort(key=lambda h: (h["on"], h["days"], h["minute"]))
        groups: list[list[dict[str, Any]]] = []
        for h in flat:
            g = groups[-1] if groups else None
            if g and g[0]["on"] == h["on"] and g[0]["days"] == h["days"] and \
                    abs(h["minute"] - g[0]["minute"]) <= GROUP_MIN and len(g) < MAX_STEPS:
                g.append(h)
            else:
                groups.append([h])
        out = []
        for g in groups:
            eids = sorted({h["entity_id"] for h in g})
            minute = int(statistics.median(h["minute"] for h in g)) % 1440
            minute -= minute % 5
            out.append({
                "key": f"{'on' if g[0]['on'] else 'off'}:{g[0]['days']}:{minute}:" + ",".join(eids),
                "on": g[0]["on"], "days": g[0]["days"], "minute": minute, "entity_ids": eids,
                "names": [self._name(e) for e in eids],
                "days_seen": max(h["days_seen"] for h in g), "eligible": max(h["eligible"] for h in g),
                "from": sorted({"taps" if h["who"] else "switch" for h in g}),
            })
        out.sort(key=lambda c: -c["days_seen"])
        return out

    async def learn(self, now: float | None = None) -> list[dict[str, Any]]:
        """Refresh the open suggestions: keep the ones still true, word new ones (at most MAX_OPEN open)."""
        now = now or time.time()
        await asyncio.to_thread(self.prune, now)
        cands = await asyncio.to_thread(self.candidates, now)
        cur = dict(self.hub.db.kv_get(KV_SUGGESTED) or {})
        keep = {c["key"] for c in cands}
        cur = {k: v for k, v in cur.items() if k in keep}
        for c in cands:
            if len(cur) >= MAX_OPEN:
                break
            if c["key"] in cur:
                continue
            title, detail = self._template(c)
            words = await self._word(c)
            if words:
                title = str(words.get("title") or title)[:90]
                detail = str(words.get("detail") or detail)[:180]
            cur[c["key"]] = {**c, "id": new_id("rsg"), "title": title, "detail": detail, "t": now}
        self.hub.db.kv_set(KV_SUGGESTED, cur)
        self.hub.bus.publish({"type": "smart", "data": {}})
        return list(cur.values())

    async def _word(self, c: dict[str, Any]) -> dict[str, Any] | None:
        from .brain.word import word

        brain = getattr(self.hub, "brain", None)
        if brain is None:
            return None
        payload = {"devices": c["names"], "turn": "on" if c["on"] else "off", "time": clock(c["minute"]),
                   "days": days_label(c["days"]), "seen_on_days": c["days_seen"],
                   "out_of_days": c["eligible"] or None, "house": self.hub.config.assistant.house_name}
        return await word(brain, job=JOB, trigger=f"suggest:{c['key'][:60]}", system=SYSTEM, payload=payload,
                          schema=SCHEMA, max_tokens=300)

    def _template(self, c: dict[str, Any]) -> tuple[str, str]:
        verb = "Turn on" if c["on"] else "Turn off"
        title = f"{verb} {_list(c['names'])} at {clock(c['minute'])}?"
        often = f"{c['days_seen']} of the last {c['eligible']} {days_label(c['days'])}" if c["eligible"] \
            else f"{c['days_seen']} {days_label(c['days'])} lately"
        return title, f"That happened on {often}. Nothing changes unless you make it automatic."

    def _name(self, eid: str) -> str:
        st = self.hub.home.states.get(eid) or {}
        return str((st.get("attributes") or {}).get("friendly_name") or eid)

    # -- what people see ---------------------------------------------------------
    def routines(self) -> list[dict[str, Any]]:
        return list(self.hub.db.kv_get(KV_LIST) or [])

    def suggestions(self) -> list[dict[str, Any]]:
        return sorted((self.hub.db.kv_get(KV_SUGGESTED) or {}).values(), key=lambda s: s.get("t") or 0)

    def view(self) -> dict[str, Any]:
        def shape(r: dict[str, Any]) -> dict[str, Any]:
            return {"id": r["id"], "title": r["title"], "detail": r.get("detail"), "on": r["on"],
                    "days": r["days"], "time": f"{r['minute'] // 60:02d}:{r['minute'] % 60:02d}",
                    "when": f"{clock(r['minute'])}, {_days_words(r['days'])}",
                    "devices": [{"entity_id": e, "name": self._name(e)} for e in r["entity_ids"]],
                    **({k: r[k] for k in ("enabled", "accepted_by", "accepted_by_name", "accepted_at",
                                          "last_run", "last_result", "paused_reason") if k in r})}
        return {"routines": [shape(r) for r in self.routines()],
                "suggestions": [shape(s) | {"seen": s.get("days_seen"), "of": s.get("eligible")}
                                for s in self.suggestions()],
                "never_includes": "Locks, garage doors, gates, ovens and other appliances, water, alarms, "
                                  "cameras and the network are never suggested.",
                "enabled": self.enabled}

    def cards_for(self, sm: Any, c: Any) -> list[dict[str, Any]]:
        """Right-now cards for open suggestions: grown-ups only, one at a time, in the evening or at the weekend."""
        if not self.enabled or c.s.role not in GROWNUPS or not c.s.person_id or c.s.tv:
            return []
        out = []
        for s in self.suggestions()[:1]:
            out.append({
                "id": f"routine:{s['id']}", "priority": 42, "tint": "accent", "symbol": "wand.and.stars",
                "eyebrow": "Make it automatic?", "title": s["title"], "detail": s.get("detail"),
                "why": "Learned from what the family does by hand", "ref": "thomascreek://routines",
                "buttons": [sm.call("Make it automatic", "POST", f"/v1/routines/suggestions/{s['id']}/accept",
                                    primary=True, done="Routine on. Change it in Profile › Routines."),
                            sm.call("No thanks", "POST", f"/v1/routines/suggestions/{s['id']}/dismiss",
                                    done="Won't suggest that again")],
            })
        return out

    # -- a grown-up decides ----------------------------------------------------------
    def _find_suggestion(self, sid: str) -> tuple[str, dict[str, Any]] | None:
        for k, v in (self.hub.db.kv_get(KV_SUGGESTED) or {}).items():
            if v.get("id") == sid or k == sid:
                return k, v
        return None

    def accept(self, s: "Subject", sid: str) -> dict[str, Any] | None:
        found = self._find_suggestion(sid)
        if found is None:
            return None
        key, sug = found
        eids = [e for e in sug["entity_ids"] if safe_target(self.hub, e)]
        if not eids:
            self._drop_suggestion(key)
            return None
        person = self.hub.db.person(s.person_id) if s.person_id else None
        r = {"id": new_id("rtn"), "title": _routine_title(sug["on"], [self._name(e) for e in eids]),
             "detail": sug.get("detail"), "on": sug["on"], "days": sug["days"], "minute": sug["minute"],
             "entity_ids": eids, "enabled": True, "accepted_by": s.person_id,
             "accepted_by_name": (person or {}).get("name"), "accepted_at": time.time(), "from": sug.get("from")}
        self.hub.db.kv_set(KV_LIST, self.routines() + [r])
        self._drop_suggestion(key)
        self.hub.db.log("routine.accept", "ok", person_id=s.person_id, device_id=s.device_id, target=r["id"],
                        params={"title": r["title"], "time": clock(r["minute"]), "days": r["days"],
                                "entities": eids}, source="app")
        self._mark_feedback(sug, "used")
        self.hub.bus.publish({"type": "smart", "data": {}})
        return r

    def dismiss(self, s: "Subject", sid: str) -> bool:
        found = self._find_suggestion(sid)
        if found is None:
            return False
        key, sug = found
        never = set(self.hub.db.kv_get(KV_NEVER) or [])
        never |= {_cover_key(e, sug["on"], sug["days"]) for e in sug["entity_ids"]}
        self.hub.db.kv_set(KV_NEVER, sorted(never))
        self._drop_suggestion(key)
        self.hub.db.log("routine.decline", "ok", person_id=s.person_id, device_id=s.device_id,
                        params={"title": sug.get("title")}, source="app")
        self._mark_feedback(sug, "not_now")
        self.hub.bus.publish({"type": "smart", "data": {}})
        return True

    def _drop_suggestion(self, key: str) -> None:
        cur = dict(self.hub.db.kv_get(KV_SUGGESTED) or {})
        cur.pop(key, None)
        self.hub.db.kv_set(KV_SUGGESTED, cur)

    def _mark_feedback(self, sug: dict[str, Any], what: str) -> None:
        try:
            row = self.hub.db.one("SELECT id FROM ai_runs WHERE job=? AND trigger=? ORDER BY ts DESC LIMIT 1",
                                  [JOB, f"suggest:{sug['key'][:60]}"])
            if row:
                self.hub.db.execute("UPDATE ai_runs SET feedback=?, feedback_at=? WHERE id=?",
                                    [what, time.time(), row["id"]])
        except Exception:  # noqa: BLE001
            pass

    def set_enabled(self, s: "Subject", rid: str, enabled: bool) -> dict[str, Any] | None:
        lst = self.routines()
        for r in lst:
            if r["id"] == rid:
                r["enabled"] = bool(enabled)
                r.pop("paused_reason", None)
                self.hub.db.kv_set(KV_LIST, lst)
                self.hub.db.log("routine.resume" if enabled else "routine.pause", "ok", person_id=s.person_id,
                                device_id=s.device_id, target=rid, params={"title": r["title"]}, source="app")
                return r
        return None

    def remove(self, s: "Subject", rid: str) -> bool:
        lst = self.routines()
        gone = [r for r in lst if r["id"] == rid]
        if not gone:
            return False
        self.hub.db.kv_set(KV_LIST, [r for r in lst if r["id"] != rid])
        self.hub.db.log("routine.remove", "ok", person_id=s.person_id, device_id=s.device_id, target=rid,
                        params={"title": gone[0]["title"]}, source="app")
        return True

    # -- running -----------------------------------------------------------------------
    async def run_due(self, now: float | None = None) -> list[str]:
        if self._running:
            return []
        self._running = True
        try:
            return await self._run_due(now or time.time())
        finally:
            self._running = False

    async def _run_due(self, now: float) -> list[str]:
        local = datetime.fromtimestamp(now, self.hub.policy.tz)
        m = local.hour * 60 + local.minute
        today = local.date().isoformat()
        lst = self.routines()
        ran: list[str] = []
        changed = False
        for r in lst:
            if not r.get("enabled") or not runs_today(r["days"], local):
                continue
            if not (r["minute"] <= m < r["minute"] + RUN_WINDOW_MIN):
                continue
            if (r.get("last_run") or "")[:10] == today:
                continue
            r["last_run"] = local.isoformat(timespec="seconds")
            r["last_result"] = await self._run_one(r, now)
            changed = True
            ran.append(r["id"])
        if changed:
            self.hub.db.kv_set(KV_LIST, lst)
        return ran

    async def _run_one(self, r: dict[str, Any], now: float) -> str:
        from .actions import ActionError

        person = self.hub.db.person(r.get("accepted_by")) if r.get("accepted_by") else None
        if not person or person.get("role") not in GROWNUPS:
            r["enabled"] = False
            r["paused_reason"] = "The grown-up who turned it on is no longer one here. Turn it on again to own it."
            return "paused"
        s = self.hub.subject_for_person(person)
        brain = getattr(self.hub, "brain", None)
        done, skipped, failed = 0, 0, 0
        for eid in r["entity_ids"]:
            if not safe_target(self.hub, eid):
                skipped += 1
                continue
            st = (self.hub.home.states.get(eid) or {}).get("state")
            if st == ("on" if r["on"] else "off") or st in ("unavailable", "unknown", None):
                skipped += 1
                continue
            if brain is not None and brain.human_touched(eid, HUMAN_WINDOW_S, now):
                skipped += 1
                continue
            action = ACTION_FOR[eid.split(".", 1)[0]]
            try:
                plan = self.hub.actions.plan(s, action, eid, {"on": r["on"]})
                if not plan.decision.allowed or plan.decision.tier in ("secure", "admin"):
                    skipped += 1
                    continue
                await self.hub.actions.run(s, plan, source="routine")
                done += 1
            except ActionError as exc:
                failed += 1
                log.info("routine %s step %s: %s", r["id"], eid, exc.error)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                log.warning("routine %s step %s failed: %s", r["id"], eid, type(exc).__name__)
        return f"{done} changed, {skipped} left alone" + (f", {failed} failed" if failed else "")


def _habit(days: dict[Any, int], weekend: bool, today: Any) -> dict[str, Any] | None:
    need = MIN_WEEKEND_DAYS if weekend else MIN_DAYS
    if len(days) < need:
        return None
    med = int(statistics.median(days.values()))
    near = [d for d, mm in days.items() if abs(mm - med) <= NEAR_MIN]
    eligible = sum(1 for i in range(1, WINDOW_DAYS + 1) if ((today - timedelta(days=i)).weekday() >= 5) == weekend)
    if len(near) < need or len(near) < MIN_SHARE * eligible:
        return None
    return {"minute": med % 1440, "days_seen": len(near), "eligible": eligible,
            "days": "weekends" if weekend else "weekdays"}


def _cover_key(eid: str, on: bool, days: str) -> str:
    return f"{eid}|{'on' if on else 'off'}|{days}"


def _covered(routines: list[dict[str, Any]], h: dict[str, Any]) -> bool:
    for r in routines:
        if h["entity_id"] in r["entity_ids"] and r["on"] == h["on"] and \
                (r["days"] == h["days"] or "daily" in (r["days"], h["days"])) and \
                abs(r["minute"] - h["minute"] % 1440) <= 45:
            return True
    return False


def _list(names: list[str]) -> str:
    if len(names) <= 2:
        return " and ".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _routine_title(on: bool, names: list[str]) -> str:
    return f"{'Turn on' if on else 'Turn off'} {_list(names)}"


def _days_words(days: str) -> str:
    return {"weekdays": "weekdays", "weekends": "weekends", "daily": "every day"}.get(days, days)
