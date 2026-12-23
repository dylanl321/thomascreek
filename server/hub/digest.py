"""Each person's daily digest, and the low-priority notices rolled into one push.

Daily digest ("Your day"): once each evening (brain.digest_time, 19:30 by default) the hub gathers, per
person, only what that person is already allowed to see, and the cheap model words it as a short card:
the alerts they got today (their own alert history, so camera alerts keep the camera thread's own words and
a child only has what already reached them), what they asked for that is ready, the notices it held back,
what changed around the house (grown-ups), the kids' chores (grown-ups see all, a child sees their own),
tonight's weather, trash night, routines that ran, and tomorrow on the family calendar. A child's digest is
built from a child's facts only: no doors, cameras, locks, network or house changes are sent to the model.
Admins also get the open house-system issues. Guests, tablets and TVs get none.

It lands as a Right-now card (until 11 am the next day), at GET /v1/digest, and as a push when the person
turned that on. Without the model the same rows come from a template.

Roll-up: an "fyi" or "maintenance" notice in a quiet category (servers, new devices, app updates, family
feedback, holiday lights, chores) still goes to the inbox at once, but its push waits. At the
roll-up times (12:00 and 17:30 by default) and with the evening digest, everything waiting goes out as one
push ("4 updates: ..."). Doorbell, doors, cameras, house alerts (freezer, leaks), weather, kitchen, kids'
asks, movies that are ready and anything urgent are never held. Each grown-up can switch the roll-up off
(Profile › Digest and routines).

Every model call goes through the brain's router (brain/word.py), costed in ai_runs.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from .brain.word import register

if TYPE_CHECKING:
    from .policy import Subject
    from .state import Hub

log = logging.getLogger("hub.digest")

DIGEST_JOB = register("digest", "Daily digest", "Writes each person's short evening summary of their day, "
                      "from only what they're allowed to see.")
ROLLUP_JOB = register("rollup", "Notice roll-up", "Folds low-priority notices into one push a few times a day.")

DIGEST_ROLES = ("admin", "adult", "child")
# Not "house": a Home Assistant automation's alert (freezer, leak) is sent as an FYI too, and must not wait.
ROLLUP_CATS = frozenset({"systems", "devices", "updates", "feedback", "holiday", "chores"})
ROLLUP_LEVELS = frozenset({"fyi", "maintenance"})
NEVER_HELD_GROUPS = ("doorbell",)
KID_HIDDEN_ALERTS = ("camera", "cameras", "door", "doors", "doorbell", "lock", "garage", "package", "network",
                     "motion", "person", "car", "vehicle", "frigate")
HELD_KV = "rollup.held."
DIGEST_KV = "digest.last."
SETTINGS_KV = "digest.settings."
MAX_HELD = 40

NOTE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"}, "detail": {"type": "string"},
        "items": {"type": "array", "items": {
            "type": "object", "properties": {"title": {"type": "string"}, "value": {"type": "string"}},
            "required": ["title", "value"], "additionalProperties": False}},
        "unsure": {"type": "boolean"},
    },
    "required": ["title", "detail", "items", "unsure"], "additionalProperties": False,
}
LINE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "body": {"type": "string"}, "unsure": {"type": "boolean"}},
    "required": ["title", "body", "unsure"], "additionalProperties": False,
}
VOICE = ("You write for the family's home app, Thomas Creek. Short, warm, plain words, like a thoughtful housemate: "
         "no exclamation marks, no emoji, no 'I noticed'. Use the names given. Never invent facts that aren't in the "
         "input, and never add a detail the input leaves out (keep alert wording as given). Set unsure=true only if "
         "the input is contradictory.")
DIGEST_SYSTEM = VOICE + (" Write this person's end-of-day digest, addressed to them by name. Title: at most 8 words, "
                         "the one thing most worth knowing, or a calm 'Quiet day at home' line. Detail: one sentence "
                         "or empty. Items: 2-5 rows, title = topic (e.g. 'Alerts', 'Tomorrow', 'Chores', 'Ready to "
                         "watch'), value = at most 9 words. Leave out noise.")
KID_SYSTEM = VOICE + (" Write a child's end-of-day note, addressed to them by name, for a reader aged 5 to 12: very "
                      "simple words, friendly, no worries. Title: at most 6 words. Detail: one short sentence or "
                      "empty. "
                      "Items: 1-4 rows, title = topic (e.g. 'Chores', 'Tomorrow', 'Your shows'), value = at most 7 "
                      "words.")
ROLLUP_SYSTEM = VOICE + (" Fold these low-priority notices into one phone notification. Title: at most 6 words, like "
                         "'3 house updates'. Body: at most 25 words naming the most useful ones first.")


def _clock(ts: float, tz: Any) -> str:
    return datetime.fromtimestamp(ts, tz).strftime("%-I:%M %p").lower().replace(":00 ", " ")


def _hhmm(v: str | None, default: str) -> tuple[int, int]:
    try:
        h, m = (int(x) for x in (v or default).split(":"))
        return h, m
    except (ValueError, AttributeError):
        h, m = (int(x) for x in default.split(":"))
        return h, m


class Digests:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self._task: asyncio.Task | None = None
        self._done: dict[str, str] = {}   # "digest" / "rollup HH:MM" -> local day it last ran

    @property
    def cfg(self) -> Any:
        return self.hub.config.brain

    @property
    def tz(self) -> Any:
        return self.hub.policy.tz

    def now(self) -> datetime:
        return self.hub.policy.now()

    # -- lifecycle ---------------------------------------------------------------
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
        await asyncio.sleep(75)
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("digest tick failed: %s", exc)
            await asyncio.sleep(30)

    async def tick(self, local: datetime | None = None) -> list[str]:
        local = local or self.now()
        day = local.date().isoformat()
        m = local.hour * 60 + local.minute
        did = []
        if getattr(self.cfg, "digest_enabled", True):
            h, mm = _hhmm(getattr(self.cfg, "digest_time", None), "19:30")
            due = h * 60 + mm
            # A restart well after the time doesn't send a late digest.
            if due <= m <= due + 90 and self._done.get("digest") != day and \
                    self.hub.db.kv_get("digest.day") != day:
                self._done["digest"] = day
                self.hub.db.kv_set("digest.day", day)
                await self.run_all(local)
                did.append("digest")
        for at in getattr(self.cfg, "rollup_times", None) or []:
            h, mm = _hhmm(at, "12:00")
            due = h * 60 + mm
            key = f"rollup {at}"
            if due <= m <= due + 60 and self._done.get(key) != day:
                self._done[key] = day
                await self.flush_all()
                did.append(key)
        return did

    # -- per-person settings --------------------------------------------------------
    def settings(self, person: dict[str, Any] | str) -> dict[str, bool]:
        p = self.hub.db.person(person) if isinstance(person, str) else person
        if not p:
            return {"digest": False, "digest_push": False, "rollup": False}
        grown = p.get("role") in ("admin", "adult")
        out = {"digest": p.get("role") in DIGEST_ROLES, "digest_push": False, "rollup": grown}
        for k, v in (self.hub.db.kv_get(SETTINGS_KV + p["id"]) or {}).items():
            if k in out and isinstance(v, bool):
                out[k] = v
        return out

    def set_settings(self, person_id: str, changes: dict[str, Any]) -> dict[str, bool]:
        cur = dict(self.hub.db.kv_get(SETTINGS_KV + person_id) or {})
        for k in ("digest", "digest_push", "rollup"):
            if isinstance(changes.get(k), bool):
                cur[k] = changes[k]
        self.hub.db.kv_set(SETTINGS_KV + person_id, cur)
        if cur.get("rollup") is False:
            # Switching the roll-up off sends what was waiting rather than keeping it.
            try:
                asyncio.get_running_loop().create_task(self.flush(person_id))
            except RuntimeError:
                pass
        return self.settings(person_id)

    # -- the roll-up ---------------------------------------------------------------
    def should_hold(self, person: dict[str, Any], *, cat: str, level: str, interruption: str | None,
                    group_key: str | None, silent: bool) -> bool:
        if silent or level not in ROLLUP_LEVELS or cat not in ROLLUP_CATS:
            return False
        if interruption in ("time-sensitive", "critical"):
            return False
        if group_key and any(g in group_key for g in NEVER_HELD_GROUPS):
            return False
        if not getattr(self.cfg, "rollup_enabled", True):
            return False
        return self.settings(person)["rollup"]

    def hold(self, person_id: str, *, inbox_id: str, cat: str, title: str, body: str | None,
             ref: str | None) -> None:
        held = list(self.hub.db.kv_get(HELD_KV + person_id) or [])
        held.append({"id": inbox_id, "cat": cat, "title": title[:120], "body": (body or "")[:200], "ref": ref,
                     "ts": time.time()})
        self.hub.db.kv_set(HELD_KV + person_id, held[-MAX_HELD:])

    def held(self, person_id: str) -> list[dict[str, Any]]:
        return list(self.hub.db.kv_get(HELD_KV + person_id) or [])

    async def flush_all(self) -> int:
        n = 0
        for p in self.hub.db.people():
            if self.held(p["id"]):
                n += await self.flush(p["id"])
        return n

    async def flush(self, person_id: str, *, quiet: bool = False) -> int:
        """Send what was waiting as one push (or none, when the digest already says it: quiet)."""
        held = self.held(person_id)
        if not held:
            return 0
        self.hub.db.kv_set(HELD_KV + person_id, [])
        # Only what's still unread is worth a push.
        ids = [h["id"] for h in held]
        q = ",".join("?" * len(ids))
        unread = {r["id"] for r in self.hub.db.all(
            f"SELECT id FROM inbox WHERE id IN ({q}) AND acked_at IS NULL", ids)}
        held = [h for h in held if h["id"] in unread]
        if not held or quiet:
            return len(held)
        if len(held) == 1:
            h = held[0]
            title, body, ref = h["title"], h["body"] or None, h.get("ref")
        else:
            title, body = self._rollup_template(held)
            words = await self._word(ROLLUP_JOB, f"rollup:{person_id}", ROLLUP_SYSTEM,
                                     {"notices": [{"title": h["title"], "detail": h["body"]} for h in held]},
                                     LINE_SCHEMA)
            if words:
                title = str(words.get("title") or title)[:80]
                body = str(words.get("body") or body)[:240]
            ref = "thomascreek://inbox"
        await self.hub.notify.push_update(person_id, title, body, cat="digest", level="fyi", ref=ref,
                                          group_key="rollup")
        return len(held)

    @staticmethod
    def _rollup_template(held: list[dict[str, Any]]) -> tuple[str, str]:
        titles = []
        for h in held:
            if h["title"] not in titles:
                titles.append(h["title"])
        more = len(held) - min(3, len(titles))
        body = "; ".join(titles[:3]) + (f"; and {more} more" if more > 0 else "")
        return f"{len(held)} updates", body

    # -- the daily digest -------------------------------------------------------------
    async def run_all(self, local: datetime | None = None) -> list[str]:
        local = local or self.now()
        tomorrow = await self._tomorrow(local)
        done = []
        for p in self.hub.db.people_with_role(*DIGEST_ROLES):
            if not self.settings(p)["digest"]:
                continue
            try:
                if await self.build(p, local, tomorrow=tomorrow):
                    done.append(p["id"])
            except Exception as exc:  # noqa: BLE001
                log.warning("digest for one person failed: %s", type(exc).__name__)
        return done

    async def _tomorrow(self, local: datetime) -> list[dict[str, Any]]:
        h = self.hub
        if not getattr(h, "family_board", None) or not h.family_board.enabled:
            return []
        try:
            events = (await h.family_board.calendar(2, h.config.hub.timezone)).get("events") or []
        except Exception as exc:  # noqa: BLE001
            log.info("digest calendar: %s", exc)
            return []
        want = (local + timedelta(days=1)).date().isoformat()
        out = []
        for e in events:
            start = str(e.get("start") or "")
            if start[:10] == want:
                out.append({"title": e.get("title"), "start": start, "all_day": bool(e.get("all_day"))})
        return out[:6]

    def facts(self, p: dict[str, Any], local: datetime, tomorrow: list[dict[str, Any]] | None = None
              ) -> list[dict[str, Any]]:
        """What goes into one person's digest: only things this person may see."""
        h = self.hub
        pid, role = p["id"], p.get("role")
        kid = role == "child"
        since = local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        s = h.subject_for_person(p)
        items: list[dict[str, Any]] = []

        # Alerts that reached this person today, in the words they were sent with.
        alerts = [r for r in h.alerts.history(pid, limit=100) if r["ts"] >= since]
        if kid:
            alerts = [r for r in alerts if not any(k in str(r.get("kind") or "").lower() for k in KID_HIDDEN_ALERTS)]
        by_kind: dict[str, list[dict[str, Any]]] = {}
        for r in alerts:
            by_kind.setdefault(str(r["kind"]), []).append(r)
        if by_kind:
            rows = []
            for kind, rs in sorted(by_kind.items(), key=lambda kv: -len(kv[1]))[:5]:
                rows.append({"kind": kind, "count": len(rs), "latest": rs[0]["title"],
                             "latest_detail": (rs[0].get("body") or "")[:120],
                             "at": _clock(rs[0]["ts"], self.tz)})
            items.append({"key": "alerts", "kinds": rows,
                          "say": "; ".join(f"{r['count']} × {r['latest']}" if r["count"] > 1 else r["latest"]
                                           for r in rows[:3])})

        # Notices whose push waited for the roll-up (the digest says them instead).
        held = self.held(pid)
        if held:
            items.append({"key": "notices", "count": len(held), "titles": [x["title"] for x in held[:6]],
                          "say": f"{len(held)} quiet update{'s' if len(held) != 1 else ''}: "
                                 + "; ".join(x["title"] for x in held[:2])})

        # Things they asked for that are ready.
        ready = h.db.all("SELECT title FROM requests WHERE requester_id=? AND status='ready' AND decided_at>? "
                         "LIMIT 5", [pid, since])
        if ready:
            titles = [r["title"] for r in ready if r.get("title")]
            if titles:
                items.append({"key": "ready", "titles": titles,
                              "say": f"Ready to watch: {', '.join(titles[:3])}"})

        # Chores: a child's own; grown-ups see every child's.
        if kid:
            t = h.smart.chores.get(pid) or {}
            all_ = t.get("items") or []
            if all_:
                todo = [i.get("title") for i in all_ if not i.get("done")]
                say = "All chores done" if not todo else f"{len(todo)} chore{'s' if len(todo) != 1 else ''} left"
                items.append({"key": "chores", "done": len(all_) - len(todo), "left": len(todo),
                              "left_titles": [x for x in todo if x][:4], "say": say})
        else:
            kids = []
            for c in h.db.people_with_role("child"):
                t = h.smart.chores.get(c["id"]) or {}
                all_ = t.get("items") or []
                if all_:
                    left = sum(1 for i in all_ if not i.get("done"))
                    kids.append({"name": c["name"], "done": len(all_) - left, "left": left})
            if kids:
                say = ", ".join(f"{k['name']}: " + ("all done" if not k["left"] else f"{k['left']} left")
                                for k in kids)
                items.append({"key": "chores", "kids": kids, "say": say})

        if not kid:
            # What other people changed around the house today (locks, garage, modes, routines).
            acts = h.db.all("SELECT action, person_id, target, source FROM activity WHERE ts>? AND outcome='ok' AND "
                            "(person_id IS NULL OR person_id!=?) AND (action LIKE 'lock.%' OR action LIKE 'garage.%' "
                            "OR action LIKE 'mode.%' OR source='routine') ORDER BY ts DESC LIMIT 30", [since, pid])
            routine_runs = sum(1 for a in acts if a.get("source") == "routine")
            others = [a for a in acts if a.get("source") != "routine"]
            if others:
                names = {q["id"]: q["name"] for q in h.db.people()}
                def what(a: dict[str, Any]) -> str:
                    attrs = (h.home.states.get(a.get("target") or "") or {}).get("attributes") or {}
                    who = names.get(a["person_id"], "The house")
                    return f"{who}: {a['action']} {attrs.get('friendly_name') or ''}".strip()
                changes = [what(a) for a in others[:6]]
                items.append({"key": "house", "changes": changes,
                              "say": f"{len(others)} change{'s' if len(others) != 1 else ''} around the house"})
            if routine_runs:
                items.append({"key": "routines", "count": routine_runs,
                              "say": f"Routines changed {routine_runs} device{'s' if routine_runs != 1 else ''}"})
            if role == "admin":
                brain = getattr(h, "brain", None)
                n = (brain.memory.get("health_open") if brain else None) or 0
                if n:
                    items.append({"key": "systems", "open": n, "say": f"{n} house system issue(s) in the inbox"})

        # Tonight and tomorrow.
        w = h.smart.weather.data or {}
        if w.get("temp") is not None:
            low = w.get("tonight_low") or w.get("low")
            items.append({"key": "weather", "now": round(w["temp"]), "tonight_low": low,
                          "condition": w.get("condition"), "rain_at": w.get("rain_at"),
                          "say": f"{w.get('condition') or 'Now'} {round(w['temp'])}°"
                                 + (f", low {round(low)}°" if low is not None else "")})
        if (h.config.smart.trash_night or "").lower() == local.strftime("%A").lower() and not kid:
            items.append({"key": "trash", "say": "Trash goes out tonight"})
        if tomorrow and h.policy.has(s, "family.view"):
            evs = tomorrow if not kid else [e for e in tomorrow if e.get("all_day")] or tomorrow[:2]
            items.append({"key": "tomorrow", "events": [e["title"] for e in evs if e.get("title")][:4],
                          "say": "Tomorrow: " + ", ".join(str(e["title"]) for e in evs[:2] if e.get("title"))})
        return items

    async def build(self, p: dict[str, Any], local: datetime | None = None,
                    tomorrow: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
        local = local or self.now()
        items = self.facts(p, local, tomorrow)
        kid = p.get("role") == "child"
        rows = self._rows_template(items)
        title = "Quiet day at home" if not items else ("Your day" if kid else "Today at home")
        detail = ""
        model = "template"
        if len(items) >= 2:
            words = await self._word(DIGEST_JOB, f"digest:{p['id']}", KID_SYSTEM if kid else DIGEST_SYSTEM,
                                     {"person": p["name"], "day": local.strftime("%A %B %-d"),
                                      "time": local.strftime("%H:%M"), "items": items}, NOTE_SCHEMA)
            if words:
                got = [{"title": str(i.get("title"))[:30], "value": str(i.get("value"))[:70]}
                       for i in (words.get("items") or []) if isinstance(i, dict) and i.get("title")][:5]
                if got:
                    rows = got
                title = str(words.get("title") or title)[:80]
                detail = str(words.get("detail") or "")[:160]
                model = "ai"
        d = {"day": local.date().isoformat(), "t": time.time(), "title": title, "detail": detail, "items": rows,
             "worded_by": model, "facts": [i["key"] for i in items]}
        self.hub.db.kv_set(DIGEST_KV + p["id"], d)
        # The digest says what the roll-up was holding: no second push for those.
        await self.flush(p["id"], quiet=True)
        self.hub.bus.publish({"type": "smart", "data": {}}, person_id=p["id"])
        if self.settings(p)["digest_push"] and items:
            await self.hub.notify.push_update(p["id"], title, "; ".join(f"{r['title']}: {r['value']}" for r in rows),
                                              cat="digest", level="fyi", ref="thomascreek://digest",
                                              group_key="digest")
        return d

    @staticmethod
    def _rows_template(items: list[dict[str, Any]]) -> list[dict[str, str]]:
        names = {"alerts": "Alerts", "notices": "Updates", "ready": "Ready", "chores": "Chores", "house": "House",
                 "routines": "Routines", "systems": "Systems", "weather": "Tonight", "trash": "Tonight",
                 "tomorrow": "Tomorrow"}
        return [{"title": names.get(i["key"], i["key"].title()), "value": str(i["say"])[:70]} for i in items[:5]]

    def latest(self, person_id: str) -> dict[str, Any] | None:
        return self.hub.db.kv_get(DIGEST_KV + person_id)

    def card_for(self, c: Any) -> dict[str, Any] | None:
        """Tonight's digest on Home, from the digest time until 11 am the next day."""
        s: "Subject" = c.s
        if not s.person_id or s.role not in DIGEST_ROLES or getattr(s, "tv", False):
            return None
        d = self.latest(s.person_id)
        if not d:
            return None
        local = c.now
        today = local.date().isoformat()
        yesterday = (local - timedelta(days=1)).date().isoformat()
        if not (d["day"] == today or (d["day"] == yesterday and local.hour < 11)):
            return None
        card = {"id": f"digest:{d['day']}", "priority": 58, "tint": "accent", "symbol": "text.book.closed.fill",
                "eyebrow": "Your day" if d["day"] == today else "Last night's digest", "title": d["title"],
                "items": d["items"], "why": "Your daily digest, from what you can see in the app"}
        if d.get("detail"):
            card["detail"] = d["detail"]
        return card

    async def _word(self, job: str, trigger: str, system: str, payload: dict[str, Any],
                    schema: dict[str, Any]) -> dict[str, Any] | None:
        from .brain.word import word

        brain = getattr(self.hub, "brain", None)
        if brain is None:
            return None
        return await word(brain, job=job, trigger=trigger, system=system, payload=payload, schema=schema)
