"""Fix problems before showing them, and keep chores off Home.

Dec 23 2026 (Dylan's pick, idea 3): when something breaks the hub tries its own safe fixes and looks again before
anyone is told; it says what it fixed; and upkeep chores move off Home to a "House upkeep" list under Systems with
one reminder on Sunday.

**Fix actions.** Every fix the hub knows how to do is an `Action` here, shared by "Why is this broken?"
(hub/whybroken.py), this module's self-healing, and the media pipeline's fixer (hub/mediafix.py, which writes its
runs into the same log with `log`). `safe=True` means it deletes nothing and is easy to undo, so the hub may run it
alone; `auto=False` keeps it to an admin's press (Frigate restarts are already run by hub/frigatewatch.py, which
writes them here too). Anything that deletes data or is hard to undo is never an action here: it still needs
Dylan's yes on its own page.

**Self-healing** (`SelfFix.heal`, run by hub/needsyou.py on every pass, before it pushes):

1. A broken item ("bad" on the Needs you list) that has lasted HEAL_AFTER_S gets the first safe, automatic fix
   offered for it, once per incident.
2. The fix runs, then the hub looks again (`needsyou.items` worked out fresh). Fixes that need time to settle (a
   NAS app starting) hold the item for `settle_s` and are judged on a later pass.
3. Gone: one row in the fix log ("Fixed by itself"), nobody is pushed, and the House upkeep list shows it for a
   week. Still there: the row says it didn't help, and the push goes out at once with what was tried.
   While a fix runs or settles the item is held: off the Home card and out of the push.

**House upkeep** (`upkeep`): warnings on the Needs you list are chores, not emergencies: a key that expires soon,
a TV with an update waiting, a feature to set up, an app crash, downloads running slow. They leave the Home card
and the push, and wait here with what the hub fixed this week. Other parts of the hub add their own chores with
`add_upkeep_source` (the weekly house IT outlook does). Every Sunday at REMIND_HOUR (hub time) admins get one push
if there is anything to do.

Kinds left alone: "media_fix" (the pipeline fixer already tried and gave up), TVs an agent let in for testing,
phones waiting to be approved (someone is waiting at the door) and push itself being off (Home is the only place
that can show it).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from .db import new_id

if TYPE_CHECKING:
    from .state import Hub

_log = logging.getLogger("hub.selffix")

HEAL_AFTER_S = 90.0          # a blip that clears by itself on the next check is never "fixed"
FIXED_SHOWN_S = 7 * 86400.0  # "Fixed by itself" rows stay on the upkeep list for a week
KV_ATTEMPTS = "selffix.attempts"
KV_SUNDAY = "selffix.sunday"
REMIND_WEEKDAY = 6           # Sunday
REMIND_HOUR = 10
# Never healed automatically: already tried elsewhere, test devices, and to-dos rather than breakages.
NO_HEAL = {"media_fix", "tv_test", "feature_setup", "devices", "push_off", "ai_key", "key_missing"}
# Warnings that still belong on Home and in the push: someone waiting to be let in; push itself being off.
STAYS_ON_HOME = {"devices", "push_off"}
# Chores even when marked bad: a TV an agent let in is the agent's business, not the family's.
ALWAYS_UPKEEP = {"tv_test", "feature_setup"}

Run = Callable[["Hub", dict[str, Any]], Awaitable[tuple[bool, str]]]
Offer = Callable[["Hub", dict[str, Any]], bool]


@dataclass(frozen=True)
class Action:
    id: str
    label: str
    detail: str
    run: Run
    area: str = "house"           # house | media
    safe: bool = True             # deletes nothing, easy to undo
    auto: bool = True             # the hub may run it alone (needs safe)
    settle_s: float = 0.0         # wait this long before judging whether it worked
    offer: Offer | None = None    # whether it fits a Needs you item; None = only when asked for by id
    done_words: str = ""          # "Checked again" for the log and the push


ACTIONS: dict[str, Action] = {}


def register(a: Action) -> Action:
    if a.auto and not a.safe:
        raise ValueError(f"{a.id}: only safe fixes may run by themselves")
    ACTIONS[a.id] = a
    return a


# -- the record of what was fixed -----------------------------------------------------------------------------------
_TABLE = """CREATE TABLE IF NOT EXISTS fix_log (
    id TEXT PRIMARY KEY, ts REAL NOT NULL, key TEXT NOT NULL, area TEXT NOT NULL, action TEXT NOT NULL,
    by TEXT NOT NULL, ok INTEGER NOT NULL, words TEXT, title TEXT, subject TEXT)"""


def _ensure(h: "Hub") -> None:
    if getattr(h.db, "_fix_log_ready", False):
        return
    h.db.execute(_TABLE)
    h.db.execute("CREATE INDEX IF NOT EXISTS fix_log_ts ON fix_log(ts)")
    h.db._fix_log_ready = True  # type: ignore[attr-defined]


def log_fix(h: "Hub", *, key: str, area: str, action: str, by: str, ok: bool, words: str,
            subject: dict[str, Any] | None = None, title: str | None = None,
            now: float | None = None) -> dict[str, Any]:
    """One row in the shared fix log. Never raises: a fix that worked still worked if the log can't be written.

    `by` is "hub" for something the hub did alone, or "admin:<name or id>"."""
    row = {"id": new_id("fix"), "ts": time.time() if now is None else now, "key": str(key)[:200],
           "area": area, "action": str(action)[:60], "by": str(by)[:80], "ok": 1 if ok else 0,
           "words": str(words or "")[:400], "title": str(title or (subject or {}).get("title") or "")[:200] or None,
           "subject": json.dumps(subject, default=str)[:2000] if subject else None}
    try:
        _ensure(h)
        h.db.insert("fix_log", row)
    except Exception as exc:  # noqa: BLE001
        _log.info("fix log: %s", type(exc).__name__)
    return {**row, "ok": bool(ok)}


log = log_fix  # the shared entry point for other modules (hub/mediafix.py calls `selffix.log(...)`)


def action_label(action_id: str) -> str:
    """A fix's plain name: ours, the media fixer's (hub/mediafix.py), else the id in words."""
    if action_id in ACTIONS:
        return ACTIONS[action_id].label
    try:
        from .mediafix import FIXES as MEDIA

        if action_id in MEDIA:
            return str(MEDIA[action_id].label)
    except Exception:  # noqa: BLE001
        pass
    words = action_id.replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def recent(h: "Hub", since: float | None = None, area: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    """The fix log, newest first."""
    try:
        _ensure(h)
        sql = "SELECT * FROM fix_log WHERE ts>=?"
        args: list[Any] = [since or 0.0]
        if area:
            sql += " AND area=?"
            args.append(area)
        rows = h.db.all(sql + " ORDER BY ts DESC LIMIT ?", [*args, int(limit)])
    except Exception as exc:  # noqa: BLE001
        _log.info("fix log read: %s", type(exc).__name__)
        return []
    return [{"id": r["id"], "at": r["ts"], "key": r["key"], "area": r["area"], "action": r["action"],
             "label": action_label(r["action"]),
             "by": "hub" if r["by"] == "hub" else "admin", "ok": bool(r["ok"]), "words": r["words"] or "",
             "title": r["title"] or ""} for r in rows]


# -- the house's own actions ----------------------------------------------------------------------------------------
def _svc(h: "Hub", item: dict[str, Any]) -> dict[str, Any] | None:
    from .whybroken import _service_for

    try:
        return _service_for(h, item)
    except Exception:  # noqa: BLE001
        return None


def _secret_for(h: "Hub", item: dict[str, Any]) -> str | None:
    a = next((x for x in h.adapters if x.name == (_svc(h, item) or {}).get("id")), None)
    cfg = getattr(a, "cfg", None)
    return getattr(cfg, "token_secret", None) or getattr(cfg, "password_secret", None)


async def _recheck(h: "Hub", item: dict[str, Any]) -> tuple[bool, str]:
    try:
        await asyncio.wait_for(h.probe_once(), timeout=25)
    except asyncio.TimeoutError:
        pass
    svc = _svc(h, item)
    if svc and svc.get("error"):
        return False, f"Checked again: {svc['title']} still isn't answering."
    return True, "Checked again: it answers now."


async def _key_retest(h: "Hub", item: dict[str, Any]) -> tuple[bool, str]:
    if item.get("kind") == "key_check":
        done = await h.keychecks.run(ids=[item["key"].split(":")[1]])
    else:
        secret = _secret_for(h, item)
        done = await h.keychecks.run(secret=secret) if secret else []
    if not done:
        return False, "The hub has no test for that key."
    bad = [c.title for c, r in done if r.get("state") in ("bad", "down")]
    return (not bad), ("Tested again: " + (f"still not working ({', '.join(bad)})." if bad else "it works now."))


async def _frigate_restart(h: "Hub", item: dict[str, Any]) -> tuple[bool, str]:
    ok, why = await h.frigate_watch.restart(reason="why")
    return ok, ("Frigate is restarting. The cameras come back in about five minutes." if ok
                else f"Frigate wasn't restarted: {why}.")


async def _downloads_recheck(h: "Hub", item: dict[str, Any]) -> tuple[bool, str]:
    sent = []
    for a in h.download_watch.apps():
        for cmd in ("RefreshMonitoredDownloads", "CheckHealth"):
            try:
                await a.post_json("/api/v3/command", {"name": cmd})
                sent.append(a.name)
            except Exception as exc:  # noqa: BLE001
                _log.info("fix: %s %s failed: %s", a.name, cmd, type(exc).__name__)
    await h.download_watch.check()
    if not sent:
        return False, "Neither Radarr nor Sonarr took the request."
    d = h.download_watch.latest or {}
    return True, f"Asked {' and '.join(sorted(set(sent))).title()} to look again. {d.get('stuck', 0)} still stuck."


STOPPED = ("CRASHED", "STOPPED", "STOPPED_UNEXPECTEDLY")


def _port(url: Any) -> tuple[str, int | None]:
    from urllib.parse import urlparse

    try:
        u = urlparse(str(url or ""))
        return (u.hostname or "", u.port or (443 if u.scheme == "https" else 80 if u.scheme == "http" else None))
    except ValueError:
        return "", None


def nas_app_for(h: "Hub", item: dict[str, Any], apps: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The NAS app behind a service that stopped answering: same name, else the app published on its port.
    Never the hub's own app or one that carries remote access."""
    svc = _svc(h, item) or {}
    sid = str(svc.get("id") or item.get("key", "").partition(":")[2]).lower()
    a = next((x for x in h.adapters if x.name == svc.get("id")), None)
    host, port = _port(getattr(getattr(a, "cfg", None), "url", None))
    pick = None
    for app in apps:
        name = str(app.get("name") or "").lower()
        if sid and (name == sid or name.replace("-", "") == sid.replace("_", "")):
            pick = app
            break
    if pick is None and port:
        for app in apps:
            h2, p2 = _port((app.get("links") or {}).get("lan"))
            if p2 == port and (not host or not h2 or h2 == host):
                pick = app
                break
    if pick is None or pick.get("protected"):
        return None
    return pick


def _nas_offer(h: "Hub", item: dict[str, Any]) -> bool:
    t = getattr(h, "truenas", None)
    return item.get("kind") == "service" and bool(t is not None and t.enabled and _svc(h, item))


async def _nas_start(h: "Hub", item: dict[str, Any]) -> tuple[bool, str]:
    try:
        apps = await h.truenas.apps()
    except Exception as exc:  # noqa: BLE001
        return False, f"The NAS didn't answer ({type(exc).__name__})."
    app = nas_app_for(h, item, apps)
    if app is None:
        return False, "No NAS app found for it."
    if str(app.get("state") or "").upper() not in STOPPED:
        return False, f"Its NAS app ({app['name']}) is running, so starting it won't help."
    try:
        await h.truenas.app_op(app["name"], "start")
    except Exception as exc:  # noqa: BLE001
        return False, f"The NAS wouldn't start {app['name']} ({type(exc).__name__})."
    return True, f"Started {app['name']} on the NAS; it had stopped."


def _is_service(h: "Hub", item: dict[str, Any]) -> bool:
    return item.get("kind") == "service"


def _has_key(h: "Hub", item: dict[str, Any]) -> bool:
    if item.get("kind") == "key_check":
        return True
    s = _secret_for(h, item) if item.get("kind") in ("service", "key_missing") else None
    return bool(s and h.vault.has(s))


def _is_frigate(h: "Hub", item: dict[str, Any]) -> bool:
    if item.get("kind") == "camera":  # one dark camera while Frigate is fine: restarting Frigate wouldn't help
        return False
    svc = (_svc(h, item) or {}).get("title", "") if item.get("kind") in ("service", "key_check") else ""
    return bool(getattr(getattr(h, "frigate_watch", None), "enabled", False)) and (
        svc in ("Camera feeds", "Frigate") or "camera" in str(item.get("title") or "").lower())


def _is_downloads(h: "Hub", item: dict[str, Any]) -> bool:
    if item.get("kind") == "downloads":
        return True
    return item.get("kind") == "service" and (_svc(h, item) or {}).get("title") == "Downloads"


register(Action("recheck", "Check every service again", "Asks each service for an answer now.", _recheck,
                offer=_is_service, done_words="Checked it again"))
register(Action("nas_start", "Start its app on the NAS", "Starts the app if it crashed or stopped. Deletes nothing.",
                _nas_start, settle_s=90.0, offer=_nas_offer, done_words="Started its app on the NAS"))
register(Action("key_retest", "Test the key again", "Runs this key's check once more.", _key_retest,
                offer=_has_key, done_words="Tested its key again"))
register(Action("frigate_restart", "Restart Frigate",
                "Restarts the camera recorder; pictures come back in about five minutes.", _frigate_restart,
                auto=False, settle_s=360.0, offer=_is_frigate, done_words="Restarted Frigate"))
register(Action("downloads_recheck", "Ask Radarr and Sonarr to look again",
                "Refreshes their download list and health check. Deletes nothing.", _downloads_recheck,
                offer=_is_downloads, done_words="Asked Radarr and Sonarr to look again"))


def offered(h: "Hub", item: dict[str, Any], area: str = "house") -> list[Action]:
    out = []
    for a in ACTIONS.values():
        if a.area != area or a.offer is None:
            continue
        try:
            if a.offer(h, item):
                out.append(a)
        except Exception:  # noqa: BLE001 - one broken offer doesn't hide the others
            continue
    return out


async def run_action(h: "Hub", item: dict[str, Any], action_id: str, by: str) -> tuple[bool, str]:
    """Run one action for an item now (an admin's press, or the hub itself) and log it."""
    a = ACTIONS.get(action_id)
    if a is None:
        return False, "Unknown fix."
    try:
        ok, words = await a.run(h, item)
    except Exception as exc:  # noqa: BLE001
        ok, words = False, f"{a.label} failed ({type(exc).__name__})."
    log_fix(h, key=item.get("key", ""), area=a.area, action=a.id, by=by, ok=ok, words=words,
            title=item.get("title"), subject={"kind": item.get("kind"), "title": item.get("title")})
    return ok, words


# -- what belongs where ---------------------------------------------------------------------------------------------
def is_note(job: dict[str, Any]) -> bool:
    """A source's summary line ("info", or a key ending ":line"), shown over its group, never a chore or a count."""
    return job.get("level") == "info" or str(job.get("key") or "").endswith(":line")


def is_upkeep(item: dict[str, Any]) -> bool:
    """A chore for the House upkeep list rather than a problem for Home and the push."""
    k = item.get("kind")
    if k in ALWAYS_UPKEEP:
        return True
    if k in STAYS_ON_HOME or k == "media_fix":
        return False
    return item.get("level") != "bad"


REFUSED = re.compile(r"\b401\b|\b403\b|unauthori[sz]ed|forbidden|refused the (key|login)|invalid (api )?key|"
                     r"bad credentials|login failed|key is refused|no (password|key|login) (saved|set)", re.I)


def _service_of(item: dict[str, Any]) -> str | None:
    """The service a broken item is about: service:<id>, or the pipeline's downloads:pipeline-<id>-down."""
    key = str(item.get("key") or "")
    if item.get("kind") == "service":
        return key.partition(":")[2] or None
    m = re.match(r"downloads:pipeline-([a-z_]+)-(down|login)$", key)
    return m.group(1) if m else None


def login_chore(h: "Hub", item: dict[str, Any]) -> dict[str, Any] | None:
    """A service that is up but has no login saved, or whose login is refused, is a chore for House upkeep
    ("SeedSync needs its login saved"), never a red "isn't answering" card (Dec 23 2026). None if it isn't that."""
    sid = _service_of(item)
    if not sid:
        return None
    a = next((x for x in h.adapters if getattr(x, "name", None) == sid), None)
    cfg = getattr(a, "cfg", None) or getattr(h.config, sid, None)
    secrets = [n for n in (getattr(cfg, "token_secret", None), getattr(cfg, "password_secret", None)) if n]
    name = getattr(a, "title", None) or sid.replace("_", " ").title()
    missing = bool(secrets) and not any(h.vault.has(n) for n in secrets)
    text = f"{item.get('title') or ''} {item.get('why') or ''}"
    if not missing and not REFUSED.search(text):
        return None
    title = f"{name} needs its login saved" if missing else f"{name} refused the hub's login"
    why = (f"{name} is set up on the hub but its login isn't saved, so the hub can't read it." if missing else
           f"{name} answered but turned down the saved login. Save a new one; restarting it won't help.")
    return {**item, "kind": "key_missing", "key": f"key_missing:{sid}", "level": "warn", "title": title,
            "why": why, "link": "/admin/connections#keys", "action": "Open",
            "ref": "thomascreek://hubweb?next=/admin/connections%23keys", "short": "Save its login", "name": name}


def login_chores(h: "Hub", found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The list with every missing or refused login turned into one chore per service."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i in found:
        if i.get("kind") == "key_missing":
            if i["key"] in seen:
                continue
            seen.add(i["key"])
            out.append(i)
            continue
        try:
            c = login_chore(h, i)
        except Exception:  # noqa: BLE001 - keep the item as it was
            c = None
        if c is None:
            out.append(i)
        elif c["key"] not in seen:
            seen.add(c["key"])
            out.append(c)
    return out


UpkeepSource = Callable[["Hub", float], list[dict[str, Any]]]
_SOURCES: dict[str, UpkeepSource] = {}


def add_upkeep_source(name: str, fn: UpkeepSource) -> None:
    """Another part of the hub adds its own chores (e.g. the weekly house IT outlook). `fn(hub, now)` must be quick
    (its own cached result, no network) and return jobs {key, title, why, level, ref?, link?, short?}."""
    _SOURCES[name] = fn


@dataclass
class Attempt:
    action: str
    at: float
    settle_until: float
    title: str = ""
    judged: bool = False
    ok: bool | None = None
    words: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


class SelfFix:
    """Heals what it safely can before Needs you tells anyone, and keeps the House upkeep list."""

    def __init__(self, hub: "Hub"):
        self.hub = hub
        self.attempts: dict[str, Attempt] = {}
        self._loaded = False
        self.items_fn: Callable[..., list[dict[str, Any]]] | None = None

    # attempts survive a restart, so a hub that restarts mid-fix doesn't try the same thing again at once
    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        raw = self.hub.db.kv_get(KV_ATTEMPTS) or {}
        for k, v in raw.items() if isinstance(raw, dict) else []:
            try:
                self.attempts[k] = Attempt(**v)
            except TypeError:
                continue

    def _save(self) -> None:
        self.hub.db.kv_set(KV_ATTEMPTS, {k: a.__dict__ for k, a in self.attempts.items()})

    def _items(self, now: float) -> list[dict[str, Any]]:
        from . import needsyou

        fn = self.items_fn or needsyou.items
        return fn(self.hub, now)

    def held(self, now: float | None = None) -> set[str]:
        """Keys being fixed right now: off Home and out of the push until judged."""
        self._load()
        return {k for k, a in self.attempts.items() if not a.judged}

    def tried(self, key: str) -> Attempt | None:
        self._load()
        a = self.attempts.get(key)
        return a if a is not None and a.judged and not a.ok else None

    async def heal(self, found: list[dict[str, Any]], first_seen: dict[str, float], now: float) -> list[dict[str, Any]]:
        """One pass. Returns the list as it stands after any fixes (fixed items gone)."""
        self._load()
        live = {i["key"]: i for i in found}
        changed = False
        # 1. Judge fixes whose settling time is over; forget attempts whose problem has gone.
        for key, a in list(self.attempts.items()):
            if key not in live:
                if not a.judged:
                    act = ACTIONS.get(a.action)
                    log_fix(self.hub, key=key, area=act.area if act else "house", action=a.action, by="hub", ok=True,
                            words=a.words or ((act.done_words if act else a.action) + ": fixed."), title=a.title,
                            now=now)
                    _log.info("self-fix: %s fixed by %s", key.split(":")[0], a.action)
                del self.attempts[key]
                changed = True
                continue
            if not a.judged and now >= a.settle_until:
                a.judged, a.ok = True, False
                act = ACTIONS.get(a.action)
                a.words = (act.done_words if act else a.action) + ". It didn't help."
                log_fix(self.hub, key=key, area=act.area if act else "house", action=a.action, by="hub", ok=False,
                        words=a.words, title=a.title, now=now)
                changed = True
        # 2. Try the safe fixes for each broken thing that has lasted, in order, each once per incident, until one
        #    works or one needs time to settle.
        for i in found:
            k = i["key"]
            prev = self.attempts.get(k)
            if prev is not None and not (prev.judged and not prev.ok):
                continue  # still settling
            if i.get("level") != "bad" or i.get("kind") in NO_HEAL or is_upkeep(i):
                continue
            if now - first_seen.get(k, now) < HEAL_AFTER_S:
                continue
            tried: list[str] = list((prev.extra.get("tried") if prev else None) or ([prev.action] if prev else []))
            todo = [a for a in offered(self.hub, i) if a.auto and a.safe and a.id not in tried]
            if not todo:
                continue
            words_tried: list[str] = [prev.words] if prev and prev.words else []
            att: Attempt | None = None
            fixed = holding = False
            for act in todo:
                tried.append(act.id)
                try:
                    ok, words = await act.run(self.hub, i)
                except Exception as exc:  # noqa: BLE001
                    ok, words = False, f"{act.label} failed ({type(exc).__name__})."
                att = Attempt(action=act.id, at=now, settle_until=now + act.settle_s, title=str(i.get("title") or ""),
                              words=words, extra={"tried": list(tried)})
                changed = True
                if not ok:
                    words_tried.append(words)
                    log_fix(self.hub, key=k, area=act.area, action=act.id, by="hub", ok=False, words=words,
                            title=att.title, now=now)
                    continue
                if act.settle_s:
                    holding = True
                    break  # held; judged on a later pass
                fixed = k not in {x["key"] for x in self._items(now)}
                said = words if fixed else f"{act.done_words or act.label}. It didn't help."
                log_fix(self.hub, key=k, area=act.area, action=act.id, by="hub", ok=fixed, words=said,
                        title=att.title, now=now)
                if fixed:
                    break
                words_tried.append(said)
            if att is None:
                continue
            if fixed:
                self.attempts.pop(k, None)
                live.pop(k, None)
                continue
            self.attempts[k] = att
            if not holding:
                att.judged, att.ok = True, False
                att.words = " ".join(w if w.endswith(".") else w + "." for w in words_tried[-2:])
        if changed:
            self._save()
        return [i for i in found if i["key"] in live]

    # -- House upkeep ----------------------------------------------------------------------------------------------
    def jobs(self, found: list[dict[str, Any]], now: float | None = None) -> list[dict[str, Any]]:
        """Every chore: upkeep items off the Needs you list, plus other modules' sources."""
        from .needsyou import NO_WHY, why_ref

        now = time.time() if now is None else now
        out = []
        for i in found:
            if not is_upkeep(i):
                continue
            out.append({"key": i["key"], "kind": i["kind"], "group": "Hub", "level": i.get("level") or "warn",
                        "title": i.get("title") or i.get("name") or "", "why": i.get("why") or "",
                        "short": i.get("short") or "", "ref": i.get("ref"), "link": i.get("link"),
                        "why_ref": why_ref(i["key"]) if i["kind"] not in NO_WHY else None})
        for name, fn in list(_SOURCES.items()):
            try:
                got = fn(self.hub, now) or []
            except Exception as exc:  # noqa: BLE001 - one source failing doesn't empty the list
                _log.info("upkeep source %s: %s", name, type(exc).__name__)
                continue
            for j in got:
                if not isinstance(j, dict) or not j.get("key") or not j.get("title"):
                    continue
                out.append({"key": str(j["key"]), "kind": name, "group": name, "level": j.get("level") or "warn",
                            "title": str(j["title"])[:160], "why": str(j.get("why") or "")[:400],
                            "short": str(j.get("short") or ""), "ref": j.get("ref"), "link": j.get("link"),
                            "why_ref": None})
        return out

    def body(self, found: list[dict[str, Any]], now: float | None = None) -> dict[str, Any]:
        """GET /v1/upkeep."""
        now = time.time() if now is None else now
        held = self.held(now)
        fixing = [{"key": k, "title": a.title, "label": action_label(a.action),
                   "since": a.at} for k, a in self.attempts.items() if k in held]
        fixed = [r for r in recent(self.hub, since=now - FIXED_SHOWN_S, limit=40)]
        every = self.jobs(found, now)
        jobs = [j for j in every if not is_note(j)]
        notes = [{"group": j["group"], "text": j["title"]} for j in every if is_note(j)]
        return {"jobs": jobs, "notes": notes, "fixing": fixing, "fixed": fixed,
                "fixed_by_itself": sum(1 for r in fixed if r["ok"] and r["by"] == "hub"),
                "next_reminder": next_sunday(self.hub, now).isoformat(),
                "summary": summary_line(len(jobs), fixed)}

    # -- Sunday reminder -------------------------------------------------------------------------------------------
    async def sunday(self, found: list[dict[str, Any]], now: float | None = None) -> bool:
        """Once each Sunday from REMIND_HOUR: one push to admins if there is anything on the list."""
        now = time.time() if now is None else now
        tz = ZoneInfo(self.hub.config.hub.timezone)
        local = datetime.fromtimestamp(now, tz)
        if local.weekday() != REMIND_WEEKDAY or local.hour < REMIND_HOUR:
            return False
        week = local.strftime("%G-W%V")
        if self.hub.db.kv_get(KV_SUNDAY) == week:
            return False
        self.hub.db.kv_set(KV_SUNDAY, week)
        all_jobs = self.jobs(found, now)
        extra = " ".join(j["title"].rstrip(".") + "." for j in all_jobs if is_note(j)) or None
        jobs = [j for j in all_jobs if not is_note(j)]
        fixed = [r for r in recent(self.hub, since=now - 7 * 86400, limit=100) if r["ok"] and r["by"] == "hub"]
        if not jobs and not extra:
            return False
        title, body = sunday_words(jobs, len(fixed), extra)
        await self.hub.notify.send(title=title, body=body, cat="systems", level="maintenance", roles=["admin"],
                                   ref="thomascreek://upkeep", group_key="upkeep.sunday", sort=False)
        return True


def summary_line(n_jobs: int, fixed: list[dict[str, Any]]) -> str:
    by_itself = sum(1 for r in fixed if r["ok"] and r["by"] == "hub")
    parts = [f"{n_jobs} job{'s' if n_jobs != 1 else ''} to do" if n_jobs else "Nothing to do"]
    if by_itself:
        parts.append(f"the hub fixed {by_itself} thing{'s' if by_itself != 1 else ''} by itself this week")
    return ", ".join(parts) + "."


def sunday_words(jobs: list[dict[str, Any]], fixed: int, extra: str | None = None) -> tuple[str, str]:
    n = len(jobs)
    title = f"House upkeep: {n} job{'s' if n != 1 else ''} this week" if n else "House upkeep this week"
    lines = [j["title"] for j in jobs[:3]]
    body = "; ".join(lines)
    if n > 3:
        body += f"; and {n - 3} more"
    if body:
        body += "."
    if extra:
        body = (body + " " if body else "") + extra.rstrip(".") + "."
    if fixed:
        body += f" The hub fixed {fixed} thing{'s' if fixed != 1 else ''} by itself."
    return title[:120], body.strip()[:600]


def local_when(h: "Hub", ts: float) -> str:
    """"Sun 10:05" in the hub's time zone."""
    return datetime.fromtimestamp(ts, ZoneInfo(h.config.hub.timezone)).strftime("%a %H:%M")


def next_sunday(h: "Hub", now: float) -> datetime:
    tz = ZoneInfo(h.config.hub.timezone)
    local = datetime.fromtimestamp(now, tz)
    days = (REMIND_WEEKDAY - local.weekday()) % 7
    at = (local + timedelta(days=days)).replace(hour=REMIND_HOUR, minute=0, second=0, microsecond=0)
    if at <= local:
        at += timedelta(days=7)
    return at


# -- the screen editor's "fix" step (hub/editor.py, when it is there) -----------------------------------------------
def fix_step(items: list[dict[str, Any]], ctx: Any) -> list[dict[str, Any]]:
    """Holds items about something the hub is fixing; sends chores to the House upkeep list."""
    h = getattr(ctx, "hub", None)
    sf = getattr(h, "self_fix", None) if h is not None else None
    if sf is None:
        return items
    held = sf.held()
    holding = {k: sf.attempts[k] for k in held if k in sf.attempts}
    subjects = {}
    for k, a in holding.items():
        kind, _, rest = k.partition(":")
        if kind in ("service", "tv"):
            subjects[f"{kind}:{rest.split(':')[0]}"] = a
    for it in items:
        if it.get("urgency") == "safety":
            continue
        payload = it.get("payload") or {}
        key = payload.get("key") or it.get("id")
        a = holding.get(key) or subjects.get(it.get("subject") or "")
        if a is not None:
            act = ACTIONS.get(a.action)
            it["held"] = {"by": "fix", "reason": act.label if act else "Fixing it"}
            continue
        if it.get("source") == "needs_you" and payload.get("kind") and is_upkeep(payload):
            it["where"] = ["upkeep"]
    return items


def wire(h: "Hub") -> None:
    """Register the editor step when the editor exists."""
    ed = getattr(h, "editor", None)
    if ed is not None and hasattr(ed, "add_step"):
        try:
            ed.add_step("fix", fix_step)
        except Exception as exc:  # noqa: BLE001
            _log.info("self-fix: editor step not added: %s", type(exc).__name__)
