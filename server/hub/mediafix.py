"""Fixes for the media pipeline: one place to mend what keeps going wrong between "asked for" and "on Plex".

Every fix is built from something that really broke (project notes, Dec 20-23 2026): a stopped app, one SeedSync
transfer at a time while 29 films waited, 43 leftover queue rows for films already on disk, a full seedbox quota with
127 torrents stopped, a tracker over its torrent limit, dead torrents at 0 %, a film that finished but never filed.

Each fix does the same five things:

1. **Preview** (`dry_run`): looks at the live services and says exactly what it would do, item by item, with sizes.
   Nothing changes. "Nothing to do" is an answer too.
2. **Run**: does it, one step at a time, and records each step so a page can show progress (`get_run`).
3. **Check**: reads the service again to see that it worked ("verified"), and says so in plain words.
4. **Record**: every run is kept (`media_fix_runs`) and in the activity log, with who or what started it.
5. **Risk**: `safe` fixes may run by themselves (`auto`); `asks` fixes change a choice (an indexer switched off, a
   release blocklisted) and run only on a press; `danger` fixes remove torrents or files and run only with the
   token from their own preview, after the admin saw the exact list (Dylan's standing rule). Neither of the last
   two ever runs by itself.

The automatic pass (`MediaFix.tick`, every AUTO_S) runs safe fixes that are switched on, when the pipeline map
(hub/mediapipe.py, the detect thread) reports an issue they answer or their own preview finds work. It waits
COOLDOWN_S between runs of the same fix on the same thing, runs a fix at most MAX_AUTO_PER_DAY times a day, and
stops a fix by itself after BREAKER_FAILS runs that didn't check out, putting it on the admin's Needs you list.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from .adapters.base import AdapterError, ServiceError
from .downloadwatch import clean

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.mediafix")

AUTO_S = 300.0
FIRST_AUTO_S = 180.0
COOLDOWN_S = 30 * 60.0
MAX_AUTO_PER_DAY = 6
BREAKER_FAILS = 3
TOKEN_S = 600.0
KEEP_RUNS_DAYS = 60
GIB = 1024 ** 3
DEAD_AFTER_S = 2 * 86400.0       # a torrent at 0 % this long is dead
SETTLE_S = 15.0                  # how long started torrents get before checking they stayed started
FULL_AT = 0.97                   # seedbox this full: restarting stopped torrents would only stop them again
KV_AUTO = "mediafix.auto"        # {fix id: on}
KV_AUTO_ALL = "mediafix.auto_all"
KV_PAUSED = "mediafix.paused"    # {fix id: {"at", "why"}} stopped by the breaker
CHAIN = ("radarr", "sonarr", "prowlarr", "seedsync", "plex", "jellyseerr")
FINISHED_STOPPED = {"stoppedUP", "pausedUP"}
STUCK_DL = {"stoppedDL", "pausedDL", "stalledDL", "metaDL", "error", "missingFiles"}
ERRORED = {"error", "stoppedDL", "pausedDL"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS media_fix_runs (
    id TEXT PRIMARY KEY, fix TEXT NOT NULL, scope TEXT, issue TEXT, title TEXT, by_who TEXT, auto INTEGER DEFAULT 0,
    state TEXT NOT NULL, started REAL NOT NULL, ended REAL, message TEXT, verified INTEGER, preview TEXT, steps TEXT
);
CREATE INDEX IF NOT EXISTS media_fix_runs_fix ON media_fix_runs (fix, started);
"""


class FixError(RuntimeError):
    """A fix that can't go on, with a sentence for the admin."""


# -- the shapes -------------------------------------------------------------------------------------------------------
@dataclass
class Preview:
    summary: str
    items: list[dict[str, Any]] = field(default_factory=list)   # [{"name", "detail"}] shown to the admin
    count: int = 0
    bytes: int | None = None
    nothing: bool = False                                       # nothing to do
    data: dict[str, Any] = field(default_factory=dict)          # what the run acts on (ids, hashes); never shown
    scope: str | None = None

    def public(self) -> dict[str, Any]:
        out: dict[str, Any] = {"summary": self.summary, "items": self.items[:200], "count": self.count,
                               "nothing": self.nothing}
        if self.bytes is not None:
            out["bytes"] = self.bytes
        return out

    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(self.data, sort_keys=True, default=str).encode()).hexdigest()[:24]


@dataclass
class Ctx:
    h: "Hub"
    fix: "Fix"
    issue: str | None
    title: str | None
    facts: dict[str, Any]
    run: "Run | None" = None

    def step(self, text: str, state: str = "done") -> None:
        if self.run is not None:
            self.run.step(text, state)

    @property
    def scope(self) -> str | None:
        if self.title:
            return self.title
        if self.issue and ":" in self.issue:
            return self.issue.split(":", 1)[1]
        return self.facts.get("scope") or None


Finder = Callable[[Ctx], Awaitable[Preview]]
Doer = Callable[[Ctx, Preview], Awaitable[str]]
Checker = Callable[[Ctx, Preview], Awaitable["tuple[bool | None, str]"]]


@dataclass
class Fix:
    id: str
    label: str
    step: str                      # pipeline step id (ask, find, fetch, bring, file, library, watch) or "any"
    risk: str                      # safe | asks | danger
    about: str
    find: Finder
    do: Doer
    check: Checker | None = None
    auto: bool = False             # default for "runs by itself" (safe fixes only)
    scans: bool = False            # its own preview finds work, so the automatic pass may try it without an issue
    needs: tuple[str, ...] = ()    # hub attributes that must be set up (h.seedbox, ...)
    cooldown_s: float = COOLDOWN_S

    def ready(self, h: "Hub") -> tuple[bool, str | None]:
        for n in self.needs:
            a = getattr(h, n, None)
            if a is None or not getattr(a, "enabled", False):
                return False, f"{NEED_TITLES.get(n, n)} isn't connected to the hub yet"
        return True, None

    def public(self, h: "Hub") -> dict[str, Any]:
        ok, why = self.ready(h)
        return {"id": self.id, "label": self.label, "step": self.step, "risk": self.risk, "about": self.about,
                "auto": auto_on(h, self) if self.risk == "safe" else False, "can_auto": self.risk == "safe",
                "ready": ok, "not_ready": why, "paused": paused(h).get(self.id)}


NEED_TITLES = {"seedbox": "The seedbox", "seedsync": "SeedSync", "prowlarr": "Prowlarr", "radarr": "Radarr",
               "sonarr": "Sonarr", "plex": "Plex", "truenas": "The NAS", "jellyseerr": "Jellyseerr"}


class Run:
    def __init__(self, h: "Hub", fix: Fix, ctx: Ctx, by: str, auto: bool, preview: Preview | None):
        self.h, self.fix, self.ctx = h, fix, ctx
        self.id = uuid.uuid4().hex[:12]
        self.by, self.auto = by, auto
        self.state = "running"
        self.started = time.time()
        self.ended: float | None = None
        self.message = f"{fix.label}…"
        self.verified: bool | None = None
        self.preview = preview
        self.steps: list[dict[str, Any]] = []
        self.task: asyncio.Task[None] | None = None
        ctx.run = self
        h.db.execute("INSERT INTO media_fix_runs (id, fix, scope, issue, title, by_who, auto, state, started, preview,"
                     " steps) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     [self.id, fix.id, ctx.scope, ctx.issue, ctx.title, by, int(auto), self.state, self.started,
                      json.dumps(preview.public() if preview else None), "[]"])

    def step(self, text: str, state: str = "done") -> None:
        if self.steps and self.steps[-1]["state"] == "running":
            self.steps[-1]["state"] = "done"
        self.steps.append({"text": clean(text, 200, hosts=False), "state": state, "at": time.time()})
        self._save()

    def finish(self, ok: bool, message: str, verified: bool | None) -> None:
        if self.steps and self.steps[-1]["state"] == "running":
            self.steps[-1]["state"] = "done" if ok else "failed"
        self.state = "done" if ok else "failed"
        self.message = clean(message, 300, hosts=False)
        self.verified = verified
        self.ended = time.time()
        self._save()
        _shared_log(self, ok)
        self.h.db.log("pipeline.fix", "ok" if ok else "failed", target=self.fix.id,
                      params={"run": self.id, "issue": self.ctx.issue, "title": self.ctx.title, "auto": self.auto,
                              "by": self.by, "verified": verified},
                      detail=None if ok else self.message, source="auto" if self.auto else "app")

    def _save(self) -> None:
        self.h.db.execute("UPDATE media_fix_runs SET state=?, ended=?, message=?, verified=?, steps=? WHERE id=?",
                          [self.state, self.ended, self.message,
                           None if self.verified is None else int(self.verified), json.dumps(self.steps), self.id])

    def public(self) -> dict[str, Any]:
        return {"run": self.id, "fix": self.fix.id, "label": self.fix.label, "risk": self.fix.risk,
                "state": self.state, "ok": self.state != "failed", "message": self.message,
                "verified": self.verified, "steps": self.steps, "started": self.started, "ended": self.ended,
                "by": self.by, "auto": self.auto, "issue": self.ctx.issue, "title": self.ctx.title,
                "preview": self.preview.public() if self.preview else None}


def _shared_log(r: "Run", ok: bool) -> None:
    """The house's one record of what was fixed (hub/selffix.py, when it is there), as well as our own."""
    try:
        from . import selffix  # type: ignore[attr-defined]
    except ImportError:
        return
    write = getattr(selffix, "log", None)
    if write is None:
        return
    try:
        write(r.h, key=f"media:{r.ctx.issue or r.ctx.title or r.fix.id}", area="media", action=r.fix.id,
              by="hub" if r.auto else f"admin:{r.by}", ok=ok, words=r.message,
              subject={"run": r.id, "verified": r.verified}, title=r.fix.label)
    except Exception as exc:  # noqa: BLE001 - our own record above is the one that matters here
        log.info("media fix: shared log failed: %s", type(exc).__name__)


# -- small helpers ----------------------------------------------------------------------------------------------------
def gb(n: int | float | None) -> str:
    n = float(n or 0)
    return f"{n / GIB:.1f} GB" if n < 100 * GIB else f"{n / GIB:.0f} GB"


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def arr_of(h: "Hub", key: str | None) -> tuple[Any, int] | tuple[None, None]:
    """'radarr:12' -> (h.radarr, 12)."""
    if not key or ":" not in key:
        return None, None
    app, _, raw = key.partition(":")
    a = getattr(h, app, None) if app in ("radarr", "sonarr") else None
    try:
        return (a, int(raw)) if a is not None and a.enabled else (None, None)
    except ValueError:
        return None, None


def arrs(h: "Hub") -> list[Any]:
    return [a for a in (getattr(h, "radarr", None), getattr(h, "sonarr", None)) if a is not None and a.enabled]


async def queue_rows(a: Any) -> list[dict[str, Any]]:
    extra = {"includeMovie": "true"} if a.name == "radarr" else {"includeEpisode": "true", "includeSeries": "true"}
    q = await a.get_json("/api/v3/queue", params={"pageSize": 1000, **extra})
    rows = list((q or {}).get("records") or []) if isinstance(q, dict) else []
    await _fresh_has_file(a, rows)
    return rows


async def _fresh_has_file(a: Any, rows: list[dict[str, Any]]) -> None:
    """The queue carries the film or episode as it was when grabbed, so its hasFile stays false after the import
    (Dec 23: 43 leftover rows looked like real downloads). Ask the library for each finished row's title now."""
    done = [r for r in rows if str(r.get("trackedDownloadState") or "").lower() != "downloading"]
    if not done:
        return
    if a.name == "radarr":
        want = {int(r["movieId"]) for r in done if r.get("movieId")}
        have: set[int] = set()
        if len(want) > 40:
            have = {int(m["id"]) for m in await a.get_json("/api/v3/movie") or [] if m.get("hasFile")}
        else:
            for i in want:
                m = await a.get_json(f"/api/v3/movie/{i}") or {}
                if m.get("hasFile"):
                    have.add(i)
        for r in done:
            if r.get("movieId") and int(r["movieId"]) in have:
                r.setdefault("movie", {})["hasFile"] = True
        return
    ids = sorted({int(r["episodeId"]) for r in done if r.get("episodeId")})
    have = set()
    for k in range(0, len(ids), 100):
        eps = await a.get_json("/api/v3/episode", params={"episodeIds": ids[k:k + 100]}) or []
        have |= {int(e["id"]) for e in eps if isinstance(e, dict) and e.get("hasFile")}
    for r in done:
        if r.get("episodeId") and int(r["episodeId"]) in have:
            r.setdefault("episode", {})["hasFile"] = True


def row_has_file(a: Any, r: dict[str, Any]) -> bool:
    obj = r.get("movie") if a.name == "radarr" else r.get("episode")
    return bool((obj or {}).get("hasFile"))


def row_title_key(a: Any, r: dict[str, Any]) -> str | None:
    rid = r.get("movieId") if a.name == "radarr" else r.get("seriesId")
    return f"{a.name}:{rid}" if rid else None


def row_name(a: Any, r: dict[str, Any]) -> str:
    if a.name == "radarr":
        m = r.get("movie") or {}
        return clean(f"{m.get('title') or r.get('title')}" + (f" ({m['year']})" if m.get("year") else ""), 90, False)
    s, e = r.get("series") or {}, r.get("episode") or {}
    tag = f" S{int(e.get('seasonNumber') or 0):02d}E{int(e.get('episodeNumber') or 0):02d}" if e else ""
    return clean(f"{s.get('title') or r.get('title')}{tag}", 90, False)


async def imported_hashes(h: "Hub", pages: int = 5) -> set[str]:
    """Download ids (torrent hashes) Radarr and Sonarr imported from: those downloads are home and in the library."""
    out: set[str] = set()
    for a in arrs(h):
        for page in range(1, pages + 1):
            d = await a.get_json("/api/v3/history", params={"page": page, "pageSize": 1000, "eventType": 3,
                                                            "sortKey": "date", "sortDirection": "descending"})
            rows = list((d or {}).get("records") or [])
            for r in rows:
                ev = str(r.get("eventType") or "")
                if r.get("downloadId") and ev in ("downloadFolderImported", "3"):
                    out.add(str(r["downloadId"]).upper())
            if len(rows) < 1000:
                break
    return out


async def wait_for(test: Callable[[], Awaitable[bool]], total_s: float, every_s: float = 5.0) -> bool:
    deadline = time.monotonic() + total_s
    while True:
        try:
            if await test():
                return True
        except AdapterError:
            pass
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(every_s)


def settings(h: "Hub") -> Any:
    return h.config.media_fix


# -- 1. look again ----------------------------------------------------------------------------------------------------
async def _find_recheck(c: Ctx) -> Preview:
    return Preview("Read Radarr, Sonarr, the seedbox, SeedSync and Plex again now.", count=1)


async def _do_recheck(c: Ctx, p: Preview) -> str:
    mp = getattr(c.h, "mediapipe", None)
    c.step("Reading every service again", "running")
    if mp is not None and hasattr(mp, "check"):
        await _redraw(c.h)
    dw = getattr(c.h, "download_watch", None)
    if dw is not None:
        await dw.check()
    return "Read everything again. The map is up to date."


# -- 2. restart a stopped service -------------------------------------------------------------------------------------
def _nas_app(h: "Hub", svc: str) -> str | None:
    return (settings(h).nas_apps or {}).get(svc)


async def _answers(h: "Hub", svc: str) -> bool:
    """Whether the app itself is up. Any answer counts, a refused login included: a restart can't fix a key, and
    restarting an app the hub merely can't sign in to only interrupts it (Dec 23: Prowlarr and SeedSync were
    restarted by themselves while the hub had no key for them)."""
    a = getattr(h, svc, None)
    if a is None or not a.enabled:
        return False
    try:
        await a.ping()
        return True
    except ServiceError:
        return True
    except AdapterError:
        return False


def _service_of(c: Ctx) -> list[str]:
    s = c.facts.get("service") or (c.issue or "").split(":", 1)[0].removesuffix("-down")
    return [s] if s in CHAIN else []


async def _find_restart(c: Ctx) -> Preview:
    wanted = _service_of(c) if (c.issue or c.facts.get("service")) else list(CHAIN)
    down = []
    for svc in wanted:
        a = getattr(c.h, svc, None)
        if a is None or not a.enabled or not _nas_app(c.h, svc):
            continue
        if not await _answers(c.h, svc):
            down.append(svc)
    if not down:
        return Preview("Every app in the chain answers. Nothing to restart.", nothing=True)
    names = [getattr(c.h, s).title if s not in ("radarr", "sonarr") else s.title() for s in down]
    return Preview(f"Restart {', '.join(names)} on the NAS. It stopped answering.",
                   [{"name": n, "detail": "Not answering; restarts on the NAS, about a minute"} for n in names],
                   count=len(down), data={"services": down}, scope=",".join(down))


async def _do_restart(c: Ctx, p: Preview) -> str:
    done = []
    for svc in p.data["services"]:
        name = svc.title()
        if await _answers(c.h, svc):
            c.step(f"{name} answers again by itself: no restart needed")
            continue
        app = _nas_app(c.h, svc)
        from .actions import SELF_APP

        if not app or app == SELF_APP:
            continue
        c.step(f"Restarting {name} on the NAS", "running")
        await c.h.truenas.restart_app(app)
        done.append(svc)
    p.data["restarted"] = done
    return f"Restarted {', '.join(s.title() for s in done)}." if done else "Everything answers again."


def _answers_fn(h: "Hub", svc: str) -> Callable[[], Awaitable[bool]]:
    async def test() -> bool:
        return await _answers(h, svc)

    return test


async def _check_restart(c: Ctx, p: Preview) -> tuple[bool | None, str]:
    svcs = p.data.get("restarted") or []
    if not svcs:
        return True, "Everything answers."
    c.step("Waiting for it to answer again", "running")
    bad = []
    for svc in svcs:
        if not await wait_for(_answers_fn(c.h, svc), settings(c.h).restart_wait_s, 10):
            bad.append(svc.title())
    if bad:
        return False, f"{', '.join(bad)} still isn't answering after the restart. Look at its log on the NAS."
    return True, "Restarted and answering again."


# -- 3. SeedSync ------------------------------------------------------------------------------------------------------
def _lftp(cfg: dict[str, Any]) -> dict[str, Any]:
    return cfg.get("lftp") or {}


async def _find_parallel(c: Ctx) -> Preview:
    want = int(settings(c.h).seedsync_parallel)
    cfg = await c.h.seedsync.config()
    now = int(_lftp(cfg).get("num_max_parallel_downloads") or 1)
    if now >= want:
        return Preview(f"SeedSync already copies {now} at a time.", nothing=True)
    return Preview(f"Let SeedSync copy {want} downloads at a time instead of {now}.",
                   [{"name": "Copies at once", "detail": f"{now} → {want}"}], count=1, data={"from": now, "to": want})


async def _do_parallel(c: Ctx, p: Preview) -> str:
    c.step(f"Setting SeedSync to {p.data['to']} copies at a time", "running")
    await c.h.seedsync.set_config("lftp", "num_max_parallel_downloads", p.data["to"])
    return f"SeedSync now copies {p.data['to']} at a time (was {p.data['from']})."


async def _check_parallel(c: Ctx, p: Preview) -> tuple[bool | None, str]:
    now = int(_lftp(await c.h.seedsync.config()).get("num_max_parallel_downloads") or 0)
    return (now >= p.data["to"]), (f"SeedSync reads back {now} at a time." if now >= p.data["to"]
                                   else f"SeedSync still says {now} at a time: the setting didn't stick.")


async def _find_sync_restart(c: Ctx) -> Preview:
    st = await c.h.seedsync.status()
    server, ctrl = st.get("server") or {}, st.get("controller") or {}
    if server.get("up", True) and not ctrl.get("latest_remote_scan_failed") and not c.issue:
        return Preview("SeedSync is up and reading the seedbox.", nothing=True)
    why = clean(server.get("error_msg") or ctrl.get("latest_remote_scan_error") or "copies stopped", 120)
    return Preview("Restart SeedSync's copier.", [{"name": "SeedSync", "detail": why}], count=1)


async def _do_sync_restart(c: Ctx, p: Preview) -> str:
    """A clean redeploy of the NAS app, not SeedSync's own restart command: repeated in-process restarts ran
    it out of file descriptors ("Errno 24", seen on the house's SeedSync). The command is only the fallback
    when the hub can't reach the NAS."""
    app = _nas_app(c.h, "seedsync")
    truenas = getattr(c.h, "truenas", None)
    if app and truenas is not None and getattr(truenas, "enabled", False):
        c.step("Restarting SeedSync on the NAS", "running")
        await truenas.restart_app(app)
        return "SeedSync is restarting on the NAS."
    c.step("Restarting SeedSync", "running")
    await c.h.seedsync.restart()
    return "SeedSync is restarting."


async def _check_sync_restart(c: Ctx, p: Preview) -> tuple[bool | None, str]:
    async def up() -> bool:
        st = await c.h.seedsync.status()
        return bool((st.get("server") or {}).get("up")) and not (st.get("controller") or {}).get(
            "latest_remote_scan_failed")

    await asyncio.sleep(5)
    ok = await wait_for(up, float(settings(c.h).restart_wait_s), 6)
    return ok, ("SeedSync is back and reading the seedbox." if ok
                else "SeedSync restarted but still can't read the seedbox. Its seedbox login may have changed.")


def _waiting_files(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [f for f in files if str(f.get("state") or "").lower() in ("default", "") and f.get("remote_size")
            and not f.get("local_size")]


async def _find_sync_queue(c: Ctx) -> Preview:
    files = _waiting_files(await c.h.seedsync.files())[:40]
    if not files:
        return Preview("Nothing on the seedbox is waiting to come home.", nothing=True)
    total = sum(int(f.get("remote_size") or 0) for f in files)
    return Preview(f"Start copying {plural(len(files), 'download')} home ({gb(total)}).",
                   [{"name": clean(f.get("name"), 90, False), "detail": gb(f.get("remote_size"))} for f in files],
                   count=len(files), bytes=total, data={"files": [f.get("name") for f in files]})


async def _do_sync_queue(c: Ctx, p: Preview) -> str:
    n = 0
    for name in p.data["files"]:
        c.step(f"Queued {clean(name, 80, False)}", "running")
        await c.h.seedsync.queue(str(name))
        n += 1
    return f"Started copying {plural(n, 'download')} home."


# -- 4. Radarr and Sonarr ---------------------------------------------------------------------------------------------
async def _find_stale(c: Ctx) -> Preview:
    items: list[dict[str, Any]] = []
    ids: dict[str, list[int]] = {}
    for a in arrs(c.h):
        for r in await queue_rows(a):
            if str(r.get("trackedDownloadState") or "").lower() == "downloading" or not row_has_file(a, r):
                continue
            ids.setdefault(a.name, []).append(int(r["id"]))
            if len(items) < 200:
                items.append({"name": row_name(a, r), "detail": "Already in the library; leftover row"})
    n = sum(len(v) for v in ids.values())
    if not n:
        return Preview("No leftover rows: every queue row is a real download.", nothing=True)
    return Preview(f"Clear {plural(n, 'leftover queue row')} for titles already in the library. "
                   "Nothing on the seedbox or the NAS is deleted.", items, count=n, data={"ids": ids})


async def _queue_delete(a: Any, ids: list[int], *, from_client: bool, blocklist: bool, redownload: bool = False) -> int:
    params = {"removeFromClient": str(from_client).lower(), "blocklist": str(blocklist).lower(),
              "skipRedownload": str(not redownload).lower()}
    try:
        await a.request("DELETE", "/api/v3/queue/bulk", params=params, json={"ids": ids})
        return len(ids)
    except ServiceError as exc:
        if exc.status not in (404, 405):
            raise
    n = 0
    for i in ids:
        await a.request("DELETE", f"/api/v3/queue/{int(i)}", params=params)
        n += 1
    return n


async def _do_stale(c: Ctx, p: Preview) -> str:
    n = 0
    for app, ids in p.data["ids"].items():
        a = getattr(c.h, app)
        for k in range(0, len(ids), 50):
            n += await _queue_delete(a, ids[k:k + 50], from_client=False, blocklist=False)
            c.step(f"{app.title()}: cleared {min(k + 50, len(ids))} of {len(ids)}", "running")
    return f"Cleared {plural(n, 'leftover row')}."


async def _check_stale(c: Ctx, p: Preview) -> tuple[bool | None, str]:
    left = 0
    for app, ids in p.data["ids"].items():
        live = {int(r["id"]) for r in await queue_rows(getattr(c.h, app))}
        left += len(live & set(ids))
    return (left == 0), ("The queue shows only real downloads now." if not left
                         else f"{plural(left, 'row')} came back; Radarr may still be holding them.")


async def _find_refresh(c: Ctx) -> Preview:
    return Preview("Ask Radarr and Sonarr to look at their downloads and health again. Deletes nothing.", count=1)


async def _do_refresh(c: Ctx, p: Preview) -> str:
    sent = []
    for a in arrs(c.h):
        for cmd in ("RefreshMonitoredDownloads", "CheckHealth"):
            await a.post_json("/api/v3/command", {"name": cmd})
        sent.append(a.name.title())
        c.step(f"Asked {a.name.title()} to look again")
    return f"Asked {' and '.join(sent)} to look again." if sent else "Neither Radarr nor Sonarr is connected."


async def _find_import(c: Ctx) -> Preview:
    """Finished downloads that never filed: Radarr's own manual-import candidates for each, kept only when Radarr
    offers exactly the files it would take with no objection."""
    plan, items = [], []
    for a in arrs(c.h):
        for r in await queue_rows(a):
            state = str(r.get("trackedDownloadState") or "").lower()
            if state not in ("importpending", "importblocked", "importfailed") or row_has_file(a, r):
                continue
            if c.title and row_title_key(a, r) != c.title:
                continue
            did = r.get("downloadId")
            if not did:
                continue
            cands = await a.get_json("/api/v3/manualimport", params={"downloadId": did, "filterExistingFiles": "true"})
            good = [x for x in cands or [] if not x.get("rejections")]
            if not good:
                why = next((clean(j.get("reason"), 100) for x in cands or [] for j in x.get("rejections") or []), None)
                items.append({"name": row_name(a, r), "detail": why or "Radarr found no files for it at home yet"})
                continue
            plan.append({"app": a.name, "downloadId": did, "files": good, "name": row_name(a, r)})
            items.append({"name": row_name(a, r), "detail": f"File {plural(len(good), 'video')} into the library"})
    if not plan:
        return Preview("No finished download is waiting to be filed." if not items
                       else "Downloads are waiting to file, but none has a file at home Radarr can take yet.",
                       items, nothing=True)
    return Preview(f"File {plural(len(plan), 'finished download')} into the library.", items, count=len(plan),
                   data={"plan": plan})


def _import_file(app: str, f: dict[str, Any], did: str) -> dict[str, Any]:
    out = {"path": f.get("path"), "quality": f.get("quality"), "languages": f.get("languages"),
           "releaseGroup": f.get("releaseGroup"), "downloadId": did}
    if app == "radarr":
        out["movieId"] = (f.get("movie") or {}).get("id")
    else:
        out["seriesId"] = (f.get("series") or {}).get("id")
        out["episodeIds"] = [e.get("id") for e in f.get("episodes") or []]
    return out


async def _do_import(c: Ctx, p: Preview) -> str:
    n = 0
    for job in p.data["plan"]:
        a = getattr(c.h, job["app"])
        c.step(f"Filing {job['name']}", "running")
        await a.post_json("/api/v3/command", {"name": "ManualImport", "importMode": "auto",
                                              "files": [_import_file(job["app"], f, job["downloadId"])
                                                        for f in job["files"]]})
        n += 1
    return f"Asked Radarr and Sonarr to file {plural(n, 'download')}."


async def _check_import(c: Ctx, p: Preview) -> tuple[bool | None, str]:
    keys = {job["downloadId"] for job in p.data["plan"]}

    async def filed() -> bool:
        for a in arrs(c.h):
            for r in await queue_rows(a):
                if r.get("downloadId") in keys and not row_has_file(a, r):
                    return False
        return True

    ok = await wait_for(filed, 60, 8)
    return ok, ("Filed: they're in the library." if ok else "Radarr took the job but hasn't filed every one yet.")


async def _find_scan(c: Ctx) -> Preview:
    paths = settings(c.h).import_paths or {}
    todo = {a.name: paths[a.name] for a in arrs(c.h) if paths.get(a.name)}
    if not todo:
        return Preview("No download folder is set for a folder scan.", nothing=True)
    return Preview("Ask Radarr and Sonarr to scan the folder SeedSync copies into and file what they find.",
                   [{"name": k.title(), "detail": "Scan the download folder"} for k in todo], count=len(todo),
                   data={"todo": todo})


async def _do_scan(c: Ctx, p: Preview) -> str:
    for app, path in p.data["todo"].items():
        cmd = "DownloadedMoviesScan" if app == "radarr" else "DownloadedEpisodesScan"
        await getattr(c.h, app).post_json("/api/v3/command", {"name": cmd, "path": path, "importMode": "Auto"})
        c.step(f"{app.title()} is scanning the download folder")
    return "Scanning the download folder; new files appear in the library in a minute or two."


def _title_keys(c: Ctx, limit: int = 25) -> list[str]:
    f = c.facts
    keys = [c.title] if c.title else list(f.get("title_keys") or f.get("keys") or [])
    keys += [d.get("key") for d in f.get("downloads") or [] if isinstance(d, dict) and not c.title]
    return [k for k in keys if k and k.split(":", 1)[0] in ("radarr", "sonarr")][:limit]


async def _find_search(c: Ctx) -> Preview:
    keys = _title_keys(c)
    if not keys and not c.issue:
        return Preview("Name a title or an issue to search again for.", nothing=True)
    if not keys:
        return Preview("Ask Radarr and Sonarr to search for everything still missing.", count=1,
                       data={"missing": True})
    items: list[dict[str, Any]] = []
    plan: dict[str, list[int]] = {}
    for k in keys:
        a, i = arr_of(c.h, k)
        if a is None:
            continue
        if a.name == "radarr":
            m = await a.get_json(f"/api/v3/movie/{i}")
            items.append({"name": clean(f"{m.get('title')} ({m.get('year')})", 90, False), "detail": "Search again"})
            plan.setdefault("radarr", []).append(int(i or 0))
        else:
            eps = await a.get_json("/api/v3/episode", params={"seriesId": i})
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            miss = [e["id"] for e in eps or [] if e.get("monitored") and not e.get("hasFile")
                    and (e.get("airDateUtc") or "9") < now]
            if miss:
                s = await a.get_json(f"/api/v3/series/{i}")
                items.append({"name": clean(s.get("title"), 90, False),
                              "detail": f"Search for {plural(len(miss), 'missing episode')}"})
                plan.setdefault("sonarr", []).extend(miss[:50])
    if not plan:
        return Preview("Nothing in those titles is missing.", items, nothing=True)
    return Preview(f"Search again for {plural(len(items), 'title')}.", items, count=len(items), data={"plan": plan})


async def _do_search(c: Ctx, p: Preview) -> str:
    if p.data.get("missing"):
        for a in arrs(c.h):
            await a.post_json("/api/v3/command", {"name": "MissingMoviesSearch" if a.name == "radarr"
                                                  else "MissingEpisodeSearch"})
            c.step(f"{a.name.title()} is searching for everything missing")
        return "Searching for everything still missing."
    for app, ids in p.data["plan"].items():
        a = getattr(c.h, app)
        if app == "radarr":
            await a.post_json("/api/v3/command", {"name": "MoviesSearch", "movieIds": ids})
        else:
            await a.post_json("/api/v3/command", {"name": "EpisodeSearch", "episodeIds": ids})
        c.step(f"{app.title()} is searching")
    return f"Searching again for {plural(p.count, 'title')}."


async def _check_search(c: Ctx, p: Preview) -> tuple[bool | None, str]:
    plan = p.data.get("plan")
    if not plan:
        return None, "The search is running; Radarr and Sonarr grab whatever they find."
    c.step("Waiting to see what they find", "running")
    await asyncio.sleep(settings(c.h).search_wait_s)
    found = 0
    for app, ids in plan.items():
        a = getattr(c.h, app)
        field_ = "movieId" if app == "radarr" else "episodeId"
        found += len({r.get(field_) for r in await queue_rows(a)} & set(ids))
    if found:
        return True, f"Found and started {plural(found, 'download')}."
    return None, "No copy found yet. Radarr and Sonarr keep looking on their own."


async def _releases(a: Any, ref: dict[str, int]) -> list[dict[str, Any]]:
    # An interactive search asks every indexer, so it takes far longer than a normal read.
    resp = await a.request("GET", "/api/v3/release", params=ref, timeout=90.0)
    return list(resp.json() or [])


def _rank(r: dict[str, Any]) -> tuple[float, float, float]:
    return (-float(r.get("releaseWeight") or 0) if r.get("releaseWeight") is not None else 0.0,
            -float(r.get("customFormatScore") or 0), -float(r.get("seeders") or 0))


async def _find_other(c: Ctx) -> Preview:
    a, i = arr_of(c.h, c.title)
    if a is None:
        return Preview("Choose another copy works on one title at a time.", nothing=True)
    rows = [r for r in await queue_rows(a) if row_title_key(a, r) == c.title and not row_has_file(a, r)]
    if not rows:
        return Preview("That title isn't stuck in the queue.", nothing=True)
    cur = rows[0]
    ref: dict[str, int] = ({"movieId": int(i or 0)} if a.name == "radarr"
                           else {"episodeId": int(cur.get("episodeId") or 0)})
    bad_names = {str(r.get("title") or "").lower() for r in rows}
    cur_indexer = str(cur.get("indexer") or "").lower()
    cands = [r for r in await _releases(a, ref) if r.get("approved") and not r.get("rejected")
             and str(r.get("title") or "").lower() not in bad_names]
    if c.facts.get("avoid_indexer") or c.issue and c.issue.startswith("tracker-limit"):
        cands = [r for r in cands if str(r.get("indexer") or "").lower() != cur_indexer] or cands
    if not cands:
        return Preview("No other acceptable copy is out there right now. Searching again later may find one.",
                       [{"name": row_name(a, cur), "detail": "Only the stuck copy is available"}], nothing=True)
    best = sorted(cands, key=_rank)[0]
    seeds = f" · {best['seeders']} seeders" if best.get("seeders") is not None else ""
    stuck_why = clean(((cur.get("statusMessages") or [{}])[0].get("messages") or [cur.get("status") or "stuck"])[0], 80)
    return Preview(
        f"Swap the stuck copy of {row_name(a, cur)} for another one. The stuck copy is blocklisted so it isn't "
        "picked again; it stays on the seedbox until you clear dead torrents.",
        [{"name": f"Now: {clean(cur.get('title'), 100, False)}", "detail": stuck_why},
         {"name": f"Next: {clean(best.get('title'), 100, False)}",
          "detail": f"{gb(best.get('size'))} · {clean(best.get('indexer'), 40)}{seeds}"}],
        count=1, bytes=int(best.get("size") or 0),
        data={"app": a.name, "rows": [int(r["id"]) for r in rows], "guid": best.get("guid"),
              "indexerId": best.get("indexerId"), "ref": ref})


async def _do_other(c: Ctx, p: Preview) -> str:
    a = getattr(c.h, p.data["app"])
    c.step("Blocklisting the stuck copy", "running")
    await _queue_delete(a, p.data["rows"], from_client=False, blocklist=True)
    c.step("Grabbing the other copy", "running")
    await a.post_json("/api/v3/release", {"guid": p.data["guid"], "indexerId": p.data["indexerId"]})
    return "Swapped: the new copy is on its way to the seedbox."


async def _check_other(c: Ctx, p: Preview) -> tuple[bool | None, str]:
    a = getattr(c.h, p.data["app"])
    old = set(p.data["rows"])

    async def queued() -> bool:
        return any(row_title_key(a, r) == c.title and int(r["id"]) not in old for r in await queue_rows(a))

    ok = await wait_for(queued, 45, 5)
    return ok, ("The new copy is downloading." if ok else "Radarr took the choice but it isn't in the queue yet.")


# -- 5. the seedbox ---------------------------------------------------------------------------------------------------
async def _find_cleanup(c: Ctx) -> Preview:
    sb = c.h.seedbox
    torrents = await sb.torrents()
    home = await imported_hashes(c.h)
    done = [t for t in torrents if t.get("state") in FINISHED_STOPPED and float(t.get("progress") or 0) >= 1
            and str(t.get("hash") or "").upper() in home]
    if not done:
        return Preview("No finished torrent is both done seeding and already in the library.", nothing=True)
    done.sort(key=lambda t: -int(t.get("size") or 0))
    total = sum(int(t.get("size") or 0) for t in done)
    space = await sb.space()
    after = ""
    if space and space.get("total_bytes"):
        after = f" The seedbox goes from {gb(space['used_bytes'])} to about {gb(space['used_bytes'] - total)} " \
                f"of {gb(space['total_bytes'])}."
    return Preview(f"Remove {plural(len(done), 'finished torrent')} ({gb(total)}) from the seedbox. Each one is done "
                   f"seeding and already copied home and in the library; your library keeps every file.{after}",
                   [{"name": clean(t.get("name"), 100, False), "detail": f"{gb(t.get('size'))} · "
                     f"{clean(t.get('category') or '', 20)} · in the library"} for t in done],
                   count=len(done), bytes=total, data={"hashes": sorted(str(t["hash"]) for t in done)})


async def _do_cleanup(c: Ctx, p: Preview) -> str:
    hashes = p.data["hashes"]
    for k in range(0, len(hashes), 25):
        await c.h.seedbox.delete(hashes[k:k + 25], delete_files=True)
        c.step(f"Removed {min(k + 25, len(hashes))} of {len(hashes)}", "running")
    return f"Removed {plural(len(hashes), 'torrent')}, about {gb(p.bytes)} freed on the seedbox."


async def _check_gone(c: Ctx, p: Preview) -> tuple[bool | None, str]:
    left = {str(t.get("hash")) for t in await c.h.seedbox.torrents()} & set(p.data["hashes"])
    if left:
        return False, f"{plural(len(left), 'torrent')} is still on the seedbox."
    space = await c.h.seedbox.space()
    tail = f" The seedbox now holds {gb(space['used_bytes'])} of {gb(space['total_bytes'])}." if space else ""
    return True, "Gone from the seedbox." + tail


async def _space_full(h: "Hub") -> bool:
    s = await h.seedbox.space()
    return bool(s and s.get("total_bytes") and s["used_bytes"] >= FULL_AT * s["total_bytes"])


async def _find_restart_errored(c: Ctx) -> Preview:
    now = time.time()
    stopped = [t for t in await c.h.seedbox.torrents()
               if t.get("state") in ERRORED and float(t.get("progress") or 0) < 1
               and not (float(t.get("progress") or 0) == 0 and t.get("state") != "error"
                        and now - float(t.get("added_on") or now) > DEAD_AFTER_S)]
    if not stopped:
        return Preview("No download on the seedbox is stopped on an error.", nothing=True)
    if await _space_full(c.h):
        return Preview(f"{plural(len(stopped), 'download')} stopped, but the seedbox is still full: they'd stop "
                       "again. Free space first.", nothing=True)
    return Preview(f"Start {plural(len(stopped), 'stopped download')} again on the seedbox.",
                   [{"name": clean(t.get("name"), 100, False),
                     "detail": f"{int(float(t.get('progress') or 0) * 100)} % · {t.get('state')}"} for t in stopped],
                   count=len(stopped), data={"hashes": sorted(str(t["hash"]) for t in stopped)})


async def _do_restart_errored(c: Ctx, p: Preview) -> str:
    await c.h.seedbox.start(p.data["hashes"])
    c.step(f"Started {plural(len(p.data['hashes']), 'download')}")
    return f"Started {plural(len(p.data['hashes']), 'download')} again."


async def _check_running(c: Ctx, p: Preview) -> tuple[bool | None, str]:
    await asyncio.sleep(SETTLE_S)
    mine = set(p.data["hashes"])
    still = [t for t in await c.h.seedbox.torrents() if t.get("hash") in mine and t.get("state") in ERRORED]
    if len(still) == len(mine):
        return False, "They stopped again straight away. Look at the seedbox's space or the tracker."
    return True, (f"Downloading again ({len(mine) - len(still)} of {len(mine)})." if still else "Downloading again.")


async def _find_reannounce(c: Ctx) -> Preview:
    stalled = [t for t in await c.h.seedbox.torrents() if t.get("state") == "stalledDL"]
    if not stalled:
        return Preview("No download is stalled waiting for peers.", nothing=True)
    return Preview(f"Ask the trackers for fresh peers for {plural(len(stalled), 'stalled download')}.",
                   [{"name": clean(t.get("name"), 100, False),
                     "detail": f"{int(float(t.get('progress') or 0) * 100)} %"} for t in stalled],
                   count=len(stalled), data={"hashes": sorted(str(t["hash"]) for t in stalled)})


async def _do_reannounce(c: Ctx, p: Preview) -> str:
    await c.h.seedbox.reannounce(p.data["hashes"])
    return f"Asked for fresh peers for {plural(len(p.data['hashes']), 'download')}."


async def _find_dead(c: Ctx) -> Preview:
    now = time.time()
    dead_s = float(settings(c.h).dead_after_h) * 3600
    torrents = await c.h.seedbox.torrents()
    dead = [t for t in torrents if t.get("state") in STUCK_DL and float(t.get("progress") or 0) < 0.01
            and now - float(t.get("added_on") or now) > dead_s]
    if c.title:
        a, _ = arr_of(c.h, c.title)
        mine = {str(r.get("downloadId") or "").upper() for r in (await queue_rows(a) if a else [])
                if row_title_key(a, r) == c.title}
        dead = [t for t in torrents if str(t.get("hash") or "").upper() in mine and float(t.get("progress") or 0) < 1]
    if not dead:
        return Preview("No dead torrent on the seedbox.", nothing=True)
    by_hash: dict[str, tuple[str, int]] = {}
    for a in arrs(c.h):
        for r in await queue_rows(a):
            if r.get("downloadId"):
                by_hash.setdefault(str(r["downloadId"]).upper(), (a.name, int(r["id"])))
    rows: dict[str, list[int]] = {}
    loose = []
    for t in dead:
        hit = by_hash.get(str(t.get("hash") or "").upper())
        if hit:
            rows.setdefault(hit[0], []).append(hit[1])
        else:
            loose.append(str(t["hash"]))
    total = sum(int(t.get("size") or 0) for t in dead)
    return Preview(f"Remove {plural(len(dead), 'dead torrent')} from the seedbox and blocklist them, so Radarr and "
                   "Sonarr search for a better copy.",
                   [{"name": clean(t.get("name"), 100, False),
                     "detail": f"{int(float(t.get('progress') or 0) * 100)} % after "
                               f"{int((now - float(t.get('added_on') or now)) / 86400)} days · {t.get('state')}"}
                    for t in dead], count=len(dead), bytes=total,
                   data={"rows": rows, "loose": sorted(loose), "hashes": sorted(str(t["hash"]) for t in dead)})


async def _do_dead(c: Ctx, p: Preview) -> str:
    for app, ids in p.data["rows"].items():
        a = getattr(c.h, app)
        await _queue_delete(a, ids, from_client=True, blocklist=True, redownload=True)
        c.step(f"{app.title()}: removed and blocklisted {plural(len(ids), 'download')}; searching again")
    if p.data["loose"]:
        await c.h.seedbox.delete(p.data["loose"], delete_files=True)
        c.step(f"Removed {plural(len(p.data['loose']), 'torrent')} nobody was tracking")
    return f"Removed {plural(len(p.data['hashes']), 'dead torrent')}; Radarr and Sonarr are looking for better copies."


# -- 6. indexers, Plex, requests --------------------------------------------------------------------------------------
async def _find_indexer_test(c: Ctx) -> Preview:
    return Preview("Ask Prowlarr to test every indexer now.", count=1)


async def _do_indexer_test(c: Ctx, p: Preview) -> str:
    res = await c.h.prowlarr.test_all()
    bad = [r for r in res if not r.get("isValid")]
    p.data["bad"] = len(bad)
    return f"Tested {plural(len(res), 'indexer')}: " + (f"{len(bad)} failing." if bad else "all answer.")


async def _check_indexer_test(c: Ctx, p: Preview) -> tuple[bool | None, str]:
    return (p.data.get("bad", 0) == 0), ("Every indexer answers." if not p.data.get("bad")
                                         else "Some indexers still fail; switching one off may help.")


def _indexer_match(c: Ctx, rows: list[dict[str, Any]], on: bool) -> list[dict[str, Any]]:
    want = c.facts.get("indexer_id") or c.facts.get("indexer") or c.scope
    if want:
        w = str(want).lower()
        return [r for r in rows if str(r.get("id")) == w or str(r.get("name") or "").lower() == w]
    if on:  # switching on: those switched off
        return [r for r in rows if not r.get("enable")]
    return [r for r in rows if r.get("enable") and (r.get("disabled_till") or r.get("reason"))]


async def _find_indexer_off(c: Ctx) -> Preview:
    hits = [r for r in _indexer_match(c, await c.h.prowlarr.indexers(), False) if r.get("enable")]
    if not hits:
        return Preview("No failing indexer to switch off.", nothing=True)
    return Preview(f"Switch off {', '.join(str(r['name']) for r in hits)} in Prowlarr. Searches use the other "
                   "indexers; switch it back on here any time.",
                   [{"name": str(r["name"]), "detail": "Failing" if r.get("reason") or r.get("disabled_till")
                     else "On"} for r in hits], count=len(hits), data={"ids": [int(r["id"]) for r in hits]})


async def _find_indexer_on(c: Ctx) -> Preview:
    hits = [r for r in _indexer_match(c, await c.h.prowlarr.indexers(), True) if not r.get("enable")]
    if not hits:
        return Preview("Every indexer is already on.", nothing=True)
    return Preview(f"Switch {', '.join(str(r['name']) for r in hits)} back on in Prowlarr.",
                   [{"name": str(r["name"]), "detail": "Off"} for r in hits], count=len(hits),
                   data={"ids": [int(r["id"]) for r in hits]})


def _set_indexers(on: bool) -> Doer:
    async def do(c: Ctx, p: Preview) -> str:
        for i in p.data["ids"]:
            await c.h.prowlarr.set_enabled(i, on)
            c.step(f"Indexer {i} {'on' if on else 'off'}")
        return f"Switched {plural(len(p.data['ids']), 'indexer')} {'on' if on else 'off'}."

    return do


async def _find_plex(c: Ctx) -> Preview:
    secs = await c.h.plex.get_json("/library/sections")
    rows = [d for d in ((secs or {}).get("MediaContainer") or {}).get("Directory") or []
            if d.get("type") in ("movie", "show")]
    if not rows:
        return Preview("Plex has no film or TV library to scan.", nothing=True)
    return Preview("Ask Plex to scan its film and TV libraries for new files.",
                   [{"name": clean(d.get("title"), 60, False), "detail": "Scan for new files"} for d in rows],
                   count=len(rows), data={"keys": [str(d.get("key")) for d in rows]})


async def _do_plex(c: Ctx, p: Preview) -> str:
    for k in p.data["keys"]:
        await c.h.plex.request("GET", f"/library/sections/{k}/refresh")
    c.step("Plex is scanning")
    return "Plex is scanning; new titles appear in a few minutes."


async def _find_request_retry(c: Ctx) -> Preview:
    ids = [int(x) for x in c.facts.get("request_ids") or [] if str(x).isdigit()]
    if not ids:
        return Preview("No request is waiting to be sent again.", nothing=True)
    return Preview(f"Send {plural(len(ids), 'approved request')} to Radarr and Sonarr again.",
                   [{"name": clean(n, 90, False), "detail": "Approved but never sent"}
                    for n in (c.facts.get("titles") or [])[:len(ids)]], count=len(ids), data={"ids": ids})


async def _do_request_retry(c: Ctx, p: Preview) -> str:
    for i in p.data["ids"]:
        await c.h.jellyseerr.retry(i)
        c.step(f"Request {i} sent again")
    return f"Sent {plural(len(p.data['ids']), 'request')} again."


# -- the catalogue ----------------------------------------------------------------------------------------------------
FIXES: dict[str, Fix] = {f.id: f for f in [
    Fix("recheck", "Look at everything again", "any", "safe", "Reads every service now and redraws the map.",
        _find_recheck, _do_recheck),
    Fix("service_restart", "Restart the app that stopped", "any", "safe",
        "Restarts a stopped Radarr, Sonarr, Prowlarr, SeedSync, Plex or Jellyseerr on the NAS, then waits for it to "
        "answer.", _find_restart, _do_restart, _check_restart, auto=True, scans=True, needs=("truenas",),
        cooldown_s=20 * 60),
    Fix("seedsync_parallel", "Copy several downloads home at once", "bring", "safe",
        "SeedSync once copied one file at a time while 29 films waited. Sets it to copy several at once.",
        _find_parallel, _do_parallel, _check_parallel, auto=True, scans=True, needs=("seedsync",)),
    Fix("seedsync_restart", "Restart SeedSync's copier", "bring", "safe",
        "Restarts SeedSync when it stops reading the seedbox.", _find_sync_restart, _do_sync_restart,
        _check_sync_restart, auto=True, scans=True, needs=("seedsync",)),
    Fix("seedsync_queue", "Bring waiting downloads home", "bring", "asks",
        "Starts copying finished downloads SeedSync hasn't picked up.", _find_sync_queue, _do_sync_queue,
        needs=("seedsync",)),
    Fix("queue_clear_stale", "Clear leftover queue rows", "file", "safe",
        "Removes queue rows for titles already in the library (43 of them on Dec 23). Deletes no file or torrent.",
        _find_stale, _do_stale, _check_stale, auto=True, scans=True, needs=("radarr",)),
    Fix("arr_refresh", "Ask Radarr and Sonarr to look again", "file", "safe",
        "Refreshes their download list and health check. Deletes nothing.", _find_refresh, _do_refresh,
        needs=("radarr",)),
    Fix("arr_import", "File finished downloads", "file", "safe",
        "A download that finished but never filed (New York Minute, Dec 23): files it, when Radarr finds exactly the "
        "files to take with no objection.", _find_import, _do_import, _check_import, auto=True, needs=("radarr",)),
    Fix("arr_import_scan", "Scan the download folder", "file", "safe",
        "Asks Radarr and Sonarr to scan the folder SeedSync copies into.", _find_scan, _do_scan, needs=("radarr",)),
    Fix("search_again", "Search again", "find", "safe",
        "Asks Radarr or Sonarr to search for a title (or everything missing) again.", _find_search, _do_search,
        _check_search, auto=True, needs=("radarr",), cooldown_s=12 * 3600),
    Fix("other_release", "Choose another copy", "fetch", "asks",
        "Blocklists the stuck copy of one title and grabs the best other copy, shown before you press.",
        _find_other, _do_other, _check_other, needs=("radarr",)),
    Fix("qbit_restart_errored", "Start stopped downloads again", "fetch", "safe",
        "Starts downloads the seedbox stopped on an error (127 stopped on a full quota, Dec 22), once there's room.",
        _find_restart_errored, _do_restart_errored, _check_running, auto=True, scans=True, needs=("seedbox",)),
    Fix("seedbox_reannounce", "Ask for fresh peers", "fetch", "safe",
        "Asks the trackers again for downloads stalled waiting for peers.", _find_reannounce, _do_reannounce,
        auto=True, scans=True, needs=("seedbox",), cooldown_s=3 * 3600),
    Fix("seedbox_cleanup", "Free seedbox space", "fetch", "danger",
        "Removes finished torrents that are done seeding and already home in the library (819 GB freed Dec 22). "
        "Shows the exact list first.", _find_cleanup, _do_cleanup, _check_gone, needs=("seedbox", "radarr")),
    Fix("seedbox_drop_dead", "Clear dead torrents", "fetch", "danger",
        "Removes torrents stuck near 0 % for days and blocklists them so a better copy is found. Shows the list "
        "first.", _find_dead, _do_dead, _check_gone, needs=("seedbox", "radarr")),
    Fix("indexer_test", "Test the indexers", "find", "safe", "Asks Prowlarr to test every indexer.",
        _find_indexer_test, _do_indexer_test, _check_indexer_test, auto=True, needs=("prowlarr",),
        cooldown_s=3 * 3600),
    Fix("indexer_disable", "Switch off a failing indexer", "find", "asks",
        "Turns off an indexer that keeps failing (TorrentLeech over its torrent limit, Dec 20). Reversible.",
        _find_indexer_off, _set_indexers(False), needs=("prowlarr",)),
    Fix("indexer_enable", "Switch an indexer back on", "find", "asks", "Turns a switched-off indexer back on.",
        _find_indexer_on, _set_indexers(True), needs=("prowlarr",)),
    Fix("plex_scan", "Ask Plex to scan", "library", "safe", "Scans Plex's film and TV libraries for new files.",
        _find_plex, _do_plex, auto=True, needs=("plex",), cooldown_s=60 * 60),
    Fix("request_retry", "Send requests again", "ask", "safe",
        "Sends approved Jellyseerr requests that never reached Radarr or Sonarr again.", _find_request_retry,
        _do_request_retry, auto=True, needs=("jellyseerr",)),
]}

# Which fixes answer each issue the pipeline map reports (hub/mediapipe.py ids), best first.
FOR_ISSUE: dict[str, list[str]] = {
    "seedbox-quota": ["seedbox_cleanup", "qbit_restart_errored"],
    "tracker-limit": ["indexer_disable", "seedbox_drop_dead"],
    "seedbox-stalled": ["seedbox_reannounce", "seedbox_drop_dead"],
    "seedbox-errored": ["qbit_restart_errored"],
    "client-down": ["recheck"],
    "bring-serial": ["seedsync_parallel"],
    "bring-down": ["seedsync_restart", "service_restart"],
    "bring-backlog": ["seedsync_parallel", "seedsync_queue"],
    "queue-stale": ["queue_clear_stale"],
    "import-blocked": ["arr_import", "arr_import_scan", "arr_refresh"],
    "no-release": ["search_again", "indexer_test"],
    "indexer-failing": ["indexer_test", "indexer_disable", "indexer_enable"],
    "library-missing": ["plex_scan"],
    "disk-low": [],
    "ask-unsent": ["request_retry"],
}
# For one title, by where it's stuck.
FOR_TITLE: dict[str, list[str]] = {
    "ask": ["search_again"], "find": ["search_again", "other_release"],
    "fetch": ["other_release", "seedbox_drop_dead", "search_again"],
    "bring": ["seedsync_queue"], "file": ["arr_import", "arr_refresh"], "library": ["plex_scan"],
}


def _confirm_text(f: Fix) -> str | None:
    return {"seedbox_cleanup": "Removes these torrents and their files from the seedbox. "
                               "Your library keeps its copies.",
            "seedbox_drop_dead": "Removes these torrents and their partial files from the seedbox.",
            "other_release": "Blocklists the stuck copy and downloads the one shown.",
            "indexer_disable": "Searches stop using this indexer until you switch it back on."}.get(f.id)


def describe(h: "Hub", fid: str) -> dict[str, Any] | None:
    f = FIXES.get(fid)
    if f is None:
        return None
    ok, _ = f.ready(h)
    if not ok:
        return None
    out = {"id": f.id, "label": f.label, "risk": f.risk, "auto": f.risk == "safe" and auto_on(h, f)}
    if _confirm_text(f):
        out["confirm"] = _confirm_text(f)
    return out


def fixes_for(h: "Hub", issue_id: str, step: str | None = None, facts: dict[str, Any] | None = None) -> list[dict]:
    """The fixes to show on one issue: [{id, label, risk, auto, confirm?}]. `<service>-down` gets a restart."""
    base = issue_id.split(":", 1)[0]
    ids = list(FOR_ISSUE.get(base, []))
    if base.endswith("-down") and base not in FOR_ISSUE:
        ids.append("service_restart")
    ids.append("recheck")
    return [d for d in (describe(h, i) for i in dict.fromkeys(ids)) if d]


def fixes_for_title(h: "Hub", key: str, step: str | None, status: str | None = None) -> list[dict]:
    if status in ("done", "moving"):
        return []
    return [d for d in (describe(h, i) for i in FOR_TITLE.get(step or "", [])) if d]


# -- switches ---------------------------------------------------------------------------------------------------------
def auto_on(h: "Hub", f: Fix) -> bool:
    if f.risk != "safe" or not all_auto_on(h):
        return False
    saved = h.db.kv_get(KV_AUTO) or {}
    return bool(saved.get(f.id, f.auto)) and f.id not in paused(h)


def all_auto_on(h: "Hub") -> bool:
    v = h.db.kv_get(KV_AUTO_ALL)
    return bool(settings(h).auto) if v is None else bool(v)


def set_auto(h: "Hub", fix_id: str | None, on: bool) -> None:
    """One fix's "runs by itself" switch, or (fix_id None) the switch for all of them.
    Turning one on clears its pause."""
    if fix_id is None:
        h.db.kv_set(KV_AUTO_ALL, bool(on))
        return
    f = FIXES.get(fix_id)
    if f is None or f.risk != "safe":
        raise FixError("Only safe fixes can run by themselves.")
    saved = dict(h.db.kv_get(KV_AUTO) or {})
    saved[fix_id] = bool(on)
    h.db.kv_set(KV_AUTO, saved)
    if on:
        p = dict(paused(h))
        if p.pop(fix_id, None) is not None:
            h.db.kv_set(KV_PAUSED, p)


def paused(h: "Hub") -> dict[str, Any]:
    return dict(h.db.kv_get(KV_PAUSED) or {})


# -- confirm tokens ---------------------------------------------------------------------------------------------------
_tokens: dict[str, tuple[str, str, float]] = {}  # token -> (fix id, preview fingerprint, expires)


def _token_for(fix_id: str, p: Preview, now: float) -> str:
    for t, (_, _, exp) in list(_tokens.items()):
        if exp < now:
            _tokens.pop(t, None)
    t = secrets.token_urlsafe(18)
    _tokens[t] = (fix_id, p.fingerprint(), now + TOKEN_S)
    return t


def _token_ok(token: str | None, fix_id: str, p: Preview, now: float) -> bool:
    hit = _tokens.get(token or "")
    return bool(hit and hit[0] == fix_id and hit[1] == p.fingerprint() and hit[2] >= now)


# -- running ----------------------------------------------------------------------------------------------------------
_live: dict[str, Run] = {}


async def _work(run: Run, p: Preview) -> None:
    f, c = run.fix, run.ctx
    try:
        msg = await f.do(c, p)
        verified: bool | None = None
        if f.check is not None:
            run.step("Checking it worked", "running")
            verified, said = await f.check(c, p)
            msg = f"{msg} {said}".strip()
        run.finish(verified is not False, msg, verified)
        await _redraw(c.h)
    except asyncio.CancelledError:
        run.finish(False, "Stopped before it finished.", None)
        raise
    except (AdapterError, FixError) as exc:
        run.finish(False, _plain(exc), False)
    except Exception as exc:  # noqa: BLE001 - recorded, the admin sees what happened
        log.warning("media fix %s failed: %s", f.id, type(exc).__name__)
        run.finish(False, f"Something went wrong ({type(exc).__name__}). Nothing more was changed.", False)
    finally:
        _live.pop(run.id, None)
        if run.auto:
            _after_auto(run)


async def _redraw(h: "Hub") -> None:
    """The map reads everything again so the fixed step turns green without waiting for its next pass."""
    mp = getattr(h, "mediapipe", None)
    if mp is None or not hasattr(mp, "check"):
        return
    try:
        try:
            await mp.check(slow=True)
        except TypeError:
            await mp.check()
    except Exception as exc:  # noqa: BLE001 - the fix itself is done; the map catches up on its own
        log.info("media fix: map redraw failed: %s", type(exc).__name__)


def _plain(exc: Exception) -> str:
    text = clean(str(exc), 200)
    return text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")


async def run(h: "Hub", fix_id: str, *, issue: str | None = None, title: str | None = None, dry_run: bool = False,
              by: str = "admin", confirm: str | None = None, facts: dict[str, Any] | None = None,
              wait_s: float = 20.0, auto: bool = False) -> dict[str, Any]:
    """Preview or run one fix. See the module notes for the answer's shape."""
    f = FIXES.get(fix_id)
    if f is None:
        return {"ok": False, "state": "failed", "message": "There's no fix by that name."}
    ok, why = f.ready(h)
    if not ok:
        return {"ok": False, "state": "failed", "message": f"{why}, so this fix can't run."}
    if auto and f.risk != "safe":
        return {"ok": False, "state": "failed", "message": "Only safe fixes run by themselves."}
    if facts is None:
        facts = _issue_facts(h, issue)
    c = Ctx(h, f, issue, title, facts)
    now = time.time()
    try:
        p = await f.find(c)
    except (AdapterError, FixError) as exc:
        return {"ok": False, "state": "failed", "message": "Couldn't look: " + _plain(exc)}
    out: dict[str, Any] = {"fix": f.id, "label": f.label, "risk": f.risk, "preview": p.public()}
    if p.nothing:
        return {**out, "ok": True, "state": "done", "message": p.summary, "changed": False, "verified": True}
    if dry_run or (f.risk == "danger" and not _token_ok(confirm, f.id, p, now)):
        state = "preview" if dry_run else "needs_confirm"
        if f.risk == "danger":
            out["token"] = _token_for(f.id, p, now)
            out["confirm"] = _confirm_text(f)
        msg = p.summary if dry_run else "Look at the list and confirm to go ahead."
        if confirm and not dry_run:
            msg = "The list changed since the preview. Look at it again and confirm."
        return {**out, "ok": True, "state": state, "message": msg, "changed": False}
    if confirm:
        _tokens.pop(confirm, None)
    r = Run(h, f, c, by, auto, p)
    _live[r.id] = r
    r.task = asyncio.create_task(_work(r, p))
    try:
        await asyncio.wait_for(asyncio.shield(r.task), timeout=wait_s)
    except asyncio.TimeoutError:
        pass
    return {**r.public(), "changed": True}


def get_run(h: "Hub", run_id: str) -> dict[str, Any] | None:
    r = _live.get(run_id)
    if r is not None:
        return r.public()
    row = h.db.one("SELECT * FROM media_fix_runs WHERE id=?", [run_id])
    return _row(row) if row else None


def _row(row: dict[str, Any]) -> dict[str, Any]:
    f = FIXES.get(row["fix"])
    return {"run": row["id"], "fix": row["fix"], "label": f.label if f else row["fix"], "risk": f.risk if f else None,
            "state": row["state"] if row["state"] != "running" or row["id"] in _live else "failed",
            "ok": row["state"] != "failed", "message": row["message"],
            "verified": None if row["verified"] is None else bool(row["verified"]),
            "steps": json.loads(row["steps"] or "[]"), "started": row["started"], "ended": row["ended"],
            "by": row["by_who"], "auto": bool(row["auto"]), "issue": row["issue"], "title": row["title"],
            "preview": json.loads(row["preview"] or "null")}


def recent_runs(h: "Hub", limit: int = 30, fix: str | None = None) -> list[dict[str, Any]]:
    sql, args = "SELECT * FROM media_fix_runs", []
    if fix:
        sql += " WHERE fix=?"
        args.append(fix)
    return [_row(r) for r in h.db.all(sql + " ORDER BY started DESC LIMIT ?", [*args, int(limit)])]


def catalog(h: "Hub") -> dict[str, Any]:
    last = {r["fix"]: r for r in h.db.all(
        "SELECT r.* FROM media_fix_runs r JOIN (SELECT fix, MAX(started) m FROM media_fix_runs GROUP BY fix) x "
        "ON r.fix = x.fix AND r.started = x.m")}
    day = time.time() - 86400
    counts = {r["fix"]: r["n"] for r in h.db.all(
        "SELECT fix, COUNT(*) n FROM media_fix_runs WHERE started > ? AND auto = 1 GROUP BY fix", [day])}
    fixes = []
    for f in FIXES.values():
        d = f.public(h)
        d["last_run"] = _row(last[f.id]) if f.id in last else None
        d["auto_runs_24h"] = counts.get(f.id, 0)
        if _confirm_text(f):
            d["confirm"] = _confirm_text(f)
        fixes.append(d)
    return {"auto": all_auto_on(h), "fixes": fixes, "recent": recent_runs(h, 15)}


# -- the automatic pass -----------------------------------------------------------------------------------------------
def _issue_facts(h: "Hub", issue: str | None) -> dict[str, Any]:
    if not issue:
        return {}
    for i in _issues(h):
        if i.get("id") == issue:
            return {**(i.get("facts") or {}), "title_keys": i.get("title_keys") or (i.get("facts") or {}).get(
                "title_keys") or []}
    return {}


def _issues(h: "Hub") -> list[dict[str, Any]]:
    """The map's current issues with their facts (in-process only)."""
    mp = getattr(h, "mediapipe", None)
    if mp is None:
        return []
    try:
        if hasattr(mp, "issues"):
            return list(mp.issues() or [])
        return list((mp.map() or {}).get("issues") or [])
    except Exception as exc:  # noqa: BLE001
        log.info("media fix: map issues failed: %s", type(exc).__name__)
        return []


def _ran_recently(h: "Hub", f: Fix, scope: str | None, now: float) -> bool:
    row = h.db.one("SELECT started FROM media_fix_runs WHERE fix=? AND auto=1 AND COALESCE(scope,'')=? "
                   "ORDER BY started DESC LIMIT 1", [f.id, scope or ""])
    return bool(row and now - row["started"] < f.cooldown_s)


def _runs_today(h: "Hub", f: Fix, now: float) -> int:
    row = h.db.one("SELECT COUNT(*) n FROM media_fix_runs WHERE fix=? AND auto=1 AND started > ?", [f.id, now - 86400])
    return int(row["n"]) if row else 0


def _after_auto(run: Run) -> None:
    """The breaker: a fix whose last BREAKER_FAILS automatic runs didn't check out stops running by itself."""
    h = run.h
    rows = h.db.all("SELECT state, verified FROM media_fix_runs WHERE fix=? AND auto=1 ORDER BY started DESC LIMIT ?",
                    [run.fix.id, BREAKER_FAILS])
    if len(rows) == BREAKER_FAILS and all(r["state"] == "failed" or r["verified"] == 0 for r in rows):
        p = paused(h)
        p[run.fix.id] = {"at": time.time(), "why": run.message}
        h.db.kv_set(KV_PAUSED, p)
        log.warning("media fix: %s stopped running by itself after %d misses", run.fix.id, BREAKER_FAILS)


def attention(h: "Hub") -> list[dict[str, str]]:
    """Needs you lines for fixes the breaker stopped."""
    out = []
    for fid, p in paused(h).items():
        f = FIXES.get(fid)
        if f is None:
            continue
        out.append({"kind": "media_fix", "key": f"media_fix:{fid}", "level": "warn",
                    "text": f"Automatic fix stopped: {f.label}: {clean(p.get('why'), 160, hosts=False)}",
                    "link": "/admin/media#fixes"})
    return out


class MediaFix:
    def __init__(self, h: "Hub"):
        self.h = h
        self._task: asyncio.Task[None] | None = None
        h.db.execute("SELECT 1")  # the database is open
        for stmt in SCHEMA.strip().split(";"):
            if stmt.strip():
                h.db.execute(stmt)

    def start(self) -> None:
        if self._task is None and settings(self.h).enabled:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(FIRST_AUTO_S)
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - next pass tries again
                log.info("media fix pass: %s", type(exc).__name__)
            await asyncio.sleep(AUTO_S)

    async def tick(self, now: float | None = None) -> list[dict[str, Any]]:
        """One automatic pass. Returns what ran."""
        h = self.h
        now = time.time() if now is None else now
        if not all_auto_on(h):
            return []
        h.db.execute("DELETE FROM media_fix_runs WHERE started < ?", [now - KEEP_RUNS_DAYS * 86400])
        todo: list[tuple[Fix, str | None, str | None]] = []   # (fix, issue, title)
        for i in _issues(h):
            iid = str(i.get("id") or "")
            for d in fixes_for(h, iid, i.get("step"), i.get("facts")):
                f = FIXES[d["id"]]
                if d.get("auto") and f.id != "recheck":
                    todo.append((f, iid, None))
        for f in FIXES.values():
            if f.scans and not any(t[0].id == f.id for t in todo):
                todo.append((f, None, None))
        ran = []
        for f, issue, title in todo:
            if not auto_on(h, f) or not f.ready(h)[0] or _runs_today(h, f, now) >= MAX_AUTO_PER_DAY:
                continue
            scope = issue.split(":", 1)[1] if issue and ":" in issue else None
            if _ran_recently(h, f, scope, now):
                continue
            out = await run(h, f.id, issue=issue, title=title, by="automatic", auto=True, wait_s=0.5)
            if out.get("changed"):
                ran.append(out)
        if ran:
            log.info("media fix pass: ran %s", ", ".join(r["fix"] for r in ran))
        return ran


__all__ = ["FIXES", "MediaFix", "attention", "catalog", "fixes_for", "fixes_for_title", "get_run", "recent_runs",
           "run", "set_auto"]
