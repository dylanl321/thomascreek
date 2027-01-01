"""The attention inbox and push: the single place alerts leave from.

Each notice lands in the recipient's inbox (four levels: act_now, decision,
maintenance, fyi) and, if that device has the category switched on, goes out
as a push.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, Iterable

from .db import new_id
from .push import alert_payload, collapse_identifier

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.notify")

# Who each kind of notice is for. `group` is the audience:
#   household  something happening at the house (doorbell, doors, weather)
#   personal   about one person (their movie is ready, their print finished)
#   technical  keeping the systems running (NAS, apps, builds): admins only
# `roles` get it unless they switch it off. Technical ones stay off for everyone
# else, and only an admin can switch one on for someone (admin page).
CATEGORIES = [
    {"id": "doors", "group": "household", "title": "Doors and garage", "detail": "Opened, closed, or left open",
     "roles": ("admin", "adult")},
    {"id": "cameras", "group": "household", "title": "Cameras", "detail": "Doorbell and the cameras you pick under Alerts",
     "roles": ("admin", "adult")},
    {"id": "house", "group": "household", "title": "House alerts", "detail": "Freezer, leaks, things left on",
     "roles": ("admin", "adult")},
    {"id": "weather", "group": "household", "title": "Weather alerts", "detail": "Warnings from the weather service",
     "roles": ("admin", "adult", "child")},
    {"id": "kitchen", "group": "household", "title": "Kitchen", "detail": "Oven preheated, timers, oven left on",
     "roles": ("admin", "adult")},
    {"id": "wall_timer", "group": "household", "title": "Shared timers",
     "detail": "A quiet notice when a kitchen timer finishes", "roles": ()},
    {"id": "kids", "group": "household", "title": "Kids' asks", "detail": "When a kid asks a grown-up for something",
     "roles": ("admin", "adult")},
    {"id": "family_call", "group": "household", "title": "Family calls",
     "detail": "Dinner's ready and other calls to the table", "roles": ("admin", "adult", "child")},
    {"id": "holiday", "group": "household", "title": "Holiday lights", "detail": "Show start, look changes",
     "roles": ()},
    {"id": "media", "group": "personal", "title": "Movies and shows", "detail": "When something you asked for is ready",
     "roles": ("admin", "adult", "child")},
    {"id": "requests", "group": "personal", "title": "Requests", "detail": "Asks from the kids and their answers",
     "roles": ("admin", "adult", "child")},
    {"id": "printer", "group": "personal", "title": "3D prints", "detail": "Your print finished or needs you",
     "roles": ("admin", "adult", "child")},
    {"id": "sport", "group": "personal", "title": "Your teams", "detail": "When a team you follow starts a game",
     "roles": ("admin", "adult", "child")},
    {"id": "chores", "group": "personal", "title": "Chores and rewards", "detail": "Reminders and approvals",
     "roles": ("admin", "adult", "child")},
    {"id": "systems", "group": "technical", "title": "Servers and network",
     "detail": "NAS, apps, Home Assistant device health, internet", "roles": ("admin",)},
    {"id": "devices", "group": "technical", "title": "New devices", "detail": "A phone or tablet joined",
     "roles": ("admin",)},
    {"id": "updates", "group": "technical", "title": "App updates", "detail": "A new build of Thomas Creek or the TV app",
     "roles": ("admin",)},
    {"id": "feedback", "group": "technical", "title": "Family feedback", "detail": "Notes sent with Tell Dylan",
     "roles": ("admin",)},
]
CATEGORY = {c["id"]: c for c in CATEGORIES}
GROUPS = {"household": "For the household", "personal": "Just for you", "technical": "Technical (admins)"}
# Kept for older callers: the admin's defaults.
DEFAULT_PREFS = {c["id"]: "admin" in c["roles"] for c in CATEGORIES}


def role_defaults(role: str | None) -> dict[str, bool]:
    return {c["id"]: (role or "") in c["roles"] for c in CATEGORIES}


def categories_for(role: str | None, prefs: dict[str, bool] | None = None,
                   holidays: bool = True) -> list[dict[str, Any]]:
    """The category list a person sees: technical ones only for admins, or when an admin switched one on. The
    holiday lights' one only in season (hub/holidays.py); what was chosen for it is kept."""
    out = []
    for c in CATEGORIES:
        if c["id"] == "wall_timer" and role not in ("admin", "adult"):
            continue
        if c["id"] == "holiday" and not holidays:
            continue
        if c["group"] == "technical" and role != "admin" and not (prefs or {}).get(c["id"]):
            continue
        out.append({"id": c["id"], "title": c["title"], "detail": c["detail"], "group": c["group"],
                    "default": (role or "") in c["roles"], "locked": c["group"] == "technical" and role != "admin"})
    return out


LEVELS = ("act_now", "decision", "maintenance", "fyi")
# Alerts that are over soon after they happen leave the Lock Screen by themselves: the push carries
# `expires` and, once it passes, the hub sends a silent "clear" push and the app removes them
# (ios/Shared/NotificationTidy.swift). The app also tidies whenever it opens or a new alert arrives.
EXPIRES = {"cameras": 30 * 60, "doors": 30 * 60}
DOORBELL_EXPIRES_S = 10 * 60
CLEAR_GRACE_S = 15


class Notifier:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self._clear_due: dict[str, tuple[float, str, str]] = {}  # device id -> (when, token, env)
        self._clear_task: asyncio.Task | None = None
        from .notify_sort import Sorter

        self.sorter = Sorter(hub)

    # -- who wants what ----------------------------------------------------
    def _overrides(self, person_id: str) -> dict[str, bool] | None:
        return self.hub.db.kv_get(f"notify.cats.{person_id}")

    def _seed(self, person: dict[str, Any]) -> dict[str, bool]:
        """First read for a person: carry over a category they switched off on every phone before prefs
        moved from each device to the person."""
        old_default = {"doors", "cameras", "requests", "media", "chores", "kitchen", "weather", "house",
                       "systems", "devices", "updates", "feedback"}
        devs = [d for d in self.hub.db.devices(person["id"]) if d["status"] == "active" and d.get("prefs")]
        seeded: dict[str, bool] = {}
        if devs:
            mine = role_defaults(person.get("role"))
            for cat in old_default:
                if mine.get(cat) and all((d.get("prefs") or {}).get(cat) is False for d in devs):
                    seeded[cat] = False
        self.hub.db.kv_set(f"notify.cats.{person['id']}", seeded)
        return seeded

    def prefs(self, person: dict[str, Any] | str) -> dict[str, bool]:
        """A person's categories: their role's defaults with their own (or an admin's) changes on top."""
        p = self.hub.db.person(person) if isinstance(person, str) else person
        if not p:
            return {}
        over = self._overrides(p["id"])
        if over is None:
            over = self._seed(p)
        out = role_defaults(p.get("role"))
        for k, v in over.items():
            if k in out and isinstance(v, bool):
                out[k] = v
        return out

    def set_prefs(self, person_id: str, changes: dict[str, Any], *, by_admin: bool) -> dict[str, bool]:
        """Change some categories. Only an admin can switch a technical one on for someone who isn't one."""
        p = self.hub.db.person(person_id)
        if not p:
            return {}
        cur = self.prefs(p)
        over = dict(self._overrides(p["id"]) or {})
        base = role_defaults(p.get("role"))
        for k, v in changes.items():
            c = CATEGORY.get(k)
            if not c or not isinstance(v, bool):
                continue
            if v and c["group"] == "technical" and p.get("role") != "admin" and not by_admin and not cur.get(k):
                continue
            if v == base[k]:
                over.pop(k, None)
            else:
                over[k] = v
        self.hub.db.kv_set(f"notify.cats.{p['id']}", over)
        return self.prefs(p)

    def wants(self, person: dict[str, Any], cat: str, *, named: bool = False) -> bool:
        """`named`: the sender picked this person on purpose (an automation sent "to: kids"). That beats the
        role default for a household or personal kind, but not the person's own "off", and never a technical one."""
        c = CATEGORY.get(cat)
        if c is None:  # an unlisted kind: whoever the sender chose
            return True
        if named and c["group"] != "technical":
            return (self._overrides(person["id"]) or {}).get(cat, True) is not False
        return self.prefs(person).get(cat, False)

    def _recipients(self, person_ids: Iterable[str] | None, roles: Iterable[str] | None) -> list[dict[str, Any]]:
        db = self.hub.db
        out: dict[str, dict[str, Any]] = {}
        for pid in person_ids or []:
            p = db.person(pid)
            if p:
                out[p["id"]] = p
        if roles:
            for p in db.people_with_role(*roles):
                out[p["id"]] = p
        return list(out.values())

    async def send(
        self,
        *,
        title: str,
        body: str | None,
        cat: str,
        level: str = "fyi",
        person_ids: Iterable[str] | None = None,
        roles: Iterable[str] | None = None,
        actions: list[dict[str, Any]] | None = None,
        ref: str | None = None,
        group_key: str | None = None,
        exclude_person: str | None = None,
        push_category: str | None = None,
        silent: bool = False,
        image: str | None = None,
        interruption: str | None = None,
        extra: dict[str, Any] | None = None,
        named: bool = False,
        sort: bool = True,
        trace: Any = None,
        rollup: bool = True,
    ) -> list[str]:
        """`trace` (hub/alertlife.Trace) notes when the inbox row was written and when Apple took each push."""
        assert level in LEVELS
        db = self.hub.db
        # Fixed categories (doorbell, doors, NAS ...) go straight out. Free text is sorted first,
        # but an urgent one never waits for the AI.
        urgent = level == "act_now" or interruption in ("time-sensitive", "critical")
        if sort:
            cat = await self.sorter.sort(cat=cat, title=title, body=body, urgent=urgent)
        ids = []
        for p in self._recipients(person_ids, roles):
            if p["id"] == exclude_person:
                continue
            if not self.wants(p, cat, named=named):
                continue
            iid = new_id("inb")
            db.insert("inbox", {
                "id": iid, "ts": time.time(), "person_id": p["id"], "level": level, "cat": cat, "title": title,
                "body": body, "actions": actions or [], "ref": ref, "group_key": group_key,
            })
            ids.append(iid)
            use = getattr(self.hub, "uselog", None)
            if use is not None:
                use.record(f"person:{p['id']}"[:80], f"notify:{cat}", "shown", screen="inbox")
            self.hub.bus.publish({"type": "inbox", "data": self.item(db.one("SELECT * FROM inbox WHERE id=?", [iid]))},
                                 person_id=p["id"])
            if trace is not None:
                trace.mark("inbox")
            if not self._editor_pushes(p, iid, cat=cat, level=level, title=title, body=body, group_key=group_key,
                                       interruption=interruption, ref=ref, silent=silent):
                # The editor (editor.py) made this one inbox-only: a repeat, or the house mode is quiet. The
                # roll-up still mentions it.
                digests = getattr(self.hub, "digests", None)
                if digests is not None:
                    digests.hold(p["id"], inbox_id=iid, cat=cat, title=title, body=body, ref=ref)
                continue
            digests = getattr(self.hub, "digests", None)
            if rollup and digests is not None and digests.should_hold(
                    p, cat=cat, level=level, interruption=interruption, group_key=group_key, silent=silent):
                # A quiet notice: in the inbox now, its push waits for the next roll-up (hub/digest.py).
                digests.hold(p["id"], inbox_id=iid, cat=cat, title=title, body=body, ref=ref)
                continue
            await self._push_person(p["id"], title, body, cat=cat, level=level, inbox_id=iid, ref=ref,
                                    category=push_category, silent=silent, image=image,
                                    interruption=interruption, extra=extra, group_key=group_key, trace=trace)
        notice = self.tv_notice(level, cat, title, body, group_key, ref)
        if notice and ids and self._editor_tv_ok(ids[0], cat=cat, level=level, title=title, body=body,
                                                 group_key=group_key, interruption=interruption, ref=ref):
            # One copy for every TV. No snapshot and no actions: a TV can show it, not approve it.
            self.hub.bus.publish({"type": "inbox", "data": notice}, tvs=True)
        return ids

    def _editor_pushes(self, person: dict[str, Any], inbox_id: str, *, cat: str, level: str, title: str,
                       body: str | None, group_key: str | None, interruption: str | None, ref: str | None,
                       silent: bool) -> bool:
        """Whether this notice still buzzes the person's phones after the house's one editor. True when there is
        no editor, on any failure, and always for safety (the doorbell, doors, hazards, anything critical)."""
        editor = getattr(self.hub, "editor", None)
        if editor is None or silent:
            return True
        try:
            from .editor import from_notice, is_safety

            it = from_notice(inbox_id=inbox_id, cat=cat, level=level, title=title, body=body, group_key=group_key,
                             interruption=interruption, ref=ref)
            if is_safety(it):
                editor.run([it], editor.ctx(None, "push", owner=f"person:{person['id']}"))  # noted, never held
                return True
            got = editor.run([it], editor.ctx(None, "push", owner=f"person:{person['id']}"))
            return any(i["id"] == inbox_id and not i.get("held") and "push" in (i.get("where") or []) for i in got)
        except Exception as exc:  # noqa: BLE001
            log.warning("editor failed on a notice: %s", exc)
            return True

    def _editor_tv_ok(self, inbox_id: str, **kw: Any) -> bool:
        """Whether the TVs pop this notice up, after the editor (a calm house mode keeps all but safety off)."""
        editor = getattr(self.hub, "editor", None)
        if editor is None:
            return True
        try:
            from .editor import from_notice

            it = from_notice(inbox_id=inbox_id, **kw)
            it["where"] = ["tv_banner"]
            return bool(editor.edit([it], editor.ctx(None, "tv_banner", owner="tvs")))
        except Exception as exc:  # noqa: BLE001
            log.warning("editor failed on a TV notice: %s", exc)
            return True

    @staticmethod
    def tv_notice(level: str, cat: str, title: str, body: str | None, group_key: str | None,
                  ref: str | None) -> dict[str, Any] | None:
        """The overlay a TV may show. Camera motion stays on the phones."""
        text = f"{title}\n{body or ''}\n{group_key or ''}".lower()
        if "doorbell" in text:
            shown = "doorbell"
        elif level == "act_now" and cat in ("house", "kitchen", "weather", "doors"):
            shown = cat
        elif level == "decision" and cat == "requests":
            shown = "requests"
        else:
            return None
        return {"level": level, "cat": shown, "title": title, "body": body, "ref": ref}

    async def push_update(self, person_id: str, title: str, body: str | None = None, **kw: Any) -> None:
        """Push again for an alert already in the inbox. The phone replaces the one on screen."""
        await self._push_person(person_id, title, body, **kw)

    async def _push_person(self, person_id: str, title: str, body: str | None, **kw: Any) -> None:
        apns = self.hub.apns
        if not apns.enabled:
            return
        # The group is both the collapse id (a repeat replaces the alert) and the
        # thread (related alerts sit together). No group: still thread by category,
        # and don't collapse unrelated alerts into one.
        collapse = collapse_identifier(kw.get("group_key"))
        thread = collapse or kw["cat"]
        devices = self.hub.db.all(
            "SELECT * FROM devices WHERE person_id=? AND status='active' AND apns_token IS NOT NULL", [person_id])
        if not devices:
            return
        # Categories are the person's now (self.prefs), the same on every phone they use.
        ttl = DOORBELL_EXPIRES_S if kw.get("group_key") == "doorbell" else EXPIRES.get(kw["cat"])
        extra = dict(kw.get("extra") or {})
        if ttl:
            extra["expires"] = int(time.time() + ttl)
        if kw.get("group_key"):
            # The app removes delivered alerts by this name when the hub says the thing is over (clear_group).
            extra["group"] = kw["group_key"]
        payload = alert_payload(title, body, cat=kw["cat"], inbox_id=kw.get("inbox_id"), ref=kw.get("ref"),
                                category=kw.get("category"), level=kw.get("level", "fyi"), thread=thread,
                                silent=kw.get("silent", False), image=kw.get("image"),
                                interruption=kw.get("interruption"), extra=extra or None)
        trace = kw.get("trace")

        async def one(d: dict[str, Any]) -> None:
            env = d.get("apns_env") or "production"
            res = await apns.send(d["apns_token"], payload, env=env, collapse_id=collapse)
            if res.token_dead:
                self.hub.db.update("devices", "id", d["id"], {"apns_token": None})
            elif res.ok:
                if trace is not None:
                    trace.pushed()
                if ttl:
                    self._clear_later(d["id"], d["apns_token"], env, extra["expires"])

        # Every phone at once: one slow answer from Apple must not hold the next phone's doorbell.
        await asyncio.gather(*(one(d) for d in devices))

    # -- taking expired alerts off the Lock Screen ---------------------------
    def _clear_later(self, device_id: str, token: str, env: str, expires: float) -> None:
        when = expires + CLEAR_GRACE_S
        cur = self._clear_due.get(device_id)
        if not cur or when > cur[0]:
            self._clear_due[device_id] = (when, token, env)
        if self._clear_task is None or self._clear_task.done():
            try:
                self._clear_task = asyncio.get_running_loop().create_task(self._clear_loop())
            except RuntimeError:
                self._clear_task = None

    async def _clear_loop(self) -> None:
        while self._clear_due:
            now = time.time()
            due = [(dev, v) for dev, v in self._clear_due.items() if v[0] <= now]
            for dev, (_, token, env) in due:
                self._clear_due.pop(dev, None)
                try:
                    await self.send_clear(token, env)
                except Exception as exc:  # noqa: BLE001
                    log.info("clear push failed: %s", type(exc).__name__)
            if self._clear_due:
                await asyncio.sleep(max(1.0, min(v[0] for v in self._clear_due.values()) - time.time()))

    async def clear_group(self, group: str, person_ids: Iterable[str] | None = None, *, reason: str = "over",
                          except_device: str | None = None) -> int:
        """The thing this alert group was about is over. Its inbox rows are marked read (History keeps the
        alert), open apps drop the card at once (`alert_clear` event), and each phone gets a silent push that
        removes the delivered alerts carrying this group from the Lock Screen and Notification Center.
        `person_ids` None: everyone who got an alert in the group in the last day (read or not: a read inbox row
        can still sit on a Lock Screen). Returns how many people it reached."""
        db = self.hub.db
        rows = db.all("SELECT DISTINCT person_id FROM inbox WHERE group_key=? AND ts > ?", [group, time.time() - 86400])
        people = {r["person_id"] for r in rows if r.get("person_id")}
        if person_ids is not None:
            people = set(person_ids)
        if not people:
            return 0
        marks = ",".join("?" * len(people))
        db.execute(f"UPDATE inbox SET acked_at=? WHERE group_key=? AND acked_at IS NULL AND person_id IN ({marks})",
                   [time.time(), group, *people])
        data = {"group": group, "reason": reason}
        for pid in people:
            self.hub.bus.publish({"type": "alert_clear", "data": data}, person_id=pid)
        apns = self.hub.apns
        if not apns.enabled:
            return len(people)
        payload = {"aps": {"content-available": 1}, "clear": 1, "clear_groups": [group]}
        devices = [d for pid in people for d in db.all(
            "SELECT * FROM devices WHERE person_id=? AND status='active' AND apns_token IS NOT NULL", [pid])
            if d["id"] != except_device]

        async def one(d: dict[str, Any]) -> None:
            try:
                await apns.send(d["apns_token"], payload, env=d.get("apns_env") or "production",
                                push_type="background", priority=5, expiration=int(time.time() + 3600))
            except Exception as exc:  # noqa: BLE001
                log.info("clear push failed: %s", type(exc).__name__)

        await asyncio.gather(*(one(d) for d in devices))
        return len(people)

    async def send_clear(self, token: str, env: str) -> bool:
        """A silent push: the app wakes briefly and removes delivered alerts whose `expires` has passed.
        Apple may hold or drop background pushes; the app also tidies whenever it opens."""
        res = await self.hub.apns.send(token, {"aps": {"content-available": 1}, "clear": 1}, env=env,
                                       push_type="background", priority=5, expiration=int(time.time() + 3600))
        return res.ok

    async def push_admins_raw(self, payload: dict[str, Any]) -> None:
        for p in self.hub.db.people_with_role("admin"):
            for d in self.hub.db.devices(p["id"]):
                if d["status"] == "active" and d.get("apns_token"):
                    await self.hub.apns.send(d["apns_token"], payload, env=d.get("apns_env") or "production")

    @staticmethod
    def item(row: dict[str, Any] | None) -> dict[str, Any]:
        if row is None:
            return {}
        from .home import iso

        out = {"id": row["id"], "t": iso(row["ts"]), "level": row["level"], "cat": row["cat"],
               "title": row["title"], "body": row.get("body")}
        if row.get("actions"):
            out["actions"] = row["actions"]
        if row.get("ref"):
            out["ref"] = row["ref"]
        return out
