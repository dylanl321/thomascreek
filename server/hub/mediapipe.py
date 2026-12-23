"""The media pipeline, title by title: where every film and show is between "asked for" and "ready to watch".

Dylan (Dec 23 2026): "Both on the hub and the home app I want to see everything. Create a visual of the steps and
where they are broken." This is the model the admin map, the iPhone map and the fix actions all read
(`/mnt/project-files/api/media-pipeline-contract.md`). Seven steps, fixed order:

    ask -> find -> fetch -> bring -> file -> library -> watch
    Jellyseerr  Radarr/Sonarr  seedbox  SeedSync  Radarr/Sonarr  Plex  ready

The hub reads the arrs' queues (and SeedSync and the seedbox when they are set up) every FAST_S, and their wanted
lists, health, Jellyseerr requests and Plex's recently added every SLOW_S. It counts TITLES, not queue rows: the
Dec 23 "79 downloads stuck" card was 18 real downloads, 43 rows for films already on disk and 15 copies of season
packs that Sonarr lists once per episode. Rows whose title already has a file are "left over" (`queue-stale`), never
stuck.

Each problem the real system has had is an issue with a stable id (seedbox-quota, tracker-limit, bring-serial,
queue-stale, ...); `hub/mediafix.py` (the fix thread) says which fixes go with it. Titles keep their journey
(when they entered each step) in `pipeline_titles`, steps are snapshotted to `pipeline_snaps` every SNAP_S for the
history strip, and every step change is a row in `pipeline_events`.

Texts are scrubbed with `downloadwatch.clean` (an indexer or client address can carry a login). Release names are
kept: they are what an admin needs to recognise a download.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from .downloadwatch import clean

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.mediapipe")

FAST_S = 60.0
SLOW_S = 600.0
SNAP_S = 600.0
KEEP_DONE_S = 48 * 3600          # a finished title stays on the map this long ("arrived today")
KEEP_EVENTS_S = 30 * 86400
FIND_WINDOW_S = 30 * 86400       # a missing film added longer ago than this is backlog, not "in flight"
NO_RELEASE_S = 3 * 86400         # searched this long with nothing grabbed: say so
FILE_SLOW_S = 30 * 60            # home but not filed for this long: slow; STUCK after FILE_STUCK_S
FILE_STUCK_S = 2 * 3600
LIBRARY_SLOW_S = 30 * 60         # filed but Plex hasn't got it
FETCH_DEAD_S = 24 * 3600         # a download this slow (ETA past a week) or at 0% this long is dead
ETA_DEAD_S = 7 * 86400
QUOTA_AT = 0.97
BRING_BACKLOG = 10
QUIET_SLOW_S = 6 * 3600          # downloads in flight but nothing finished for this long: say so; bad past QUIET_BAD_S
QUIET_BAD_S = 12 * 3600
PAGE = 500
IMPORTED = {"page": 1, "pageSize": 1, "sortKey": "date", "sortDirection": "descending", "eventType": 3}

STEPS: tuple[tuple[str, str], ...] = (
    ("ask", "Asked for"), ("find", "Finding a copy"), ("fetch", "Downloading"), ("bring", "Coming home"),
    ("file", "Filing it"), ("library", "On Plex"), ("watch", "Ready to watch"),
)
STEP_IDS = [s for s, _ in STEPS]
ORDER = {s: i for i, s in enumerate(STEP_IDS)}
SERVICES = {  # which service a step leans on, for its service line and "<service>-down"
    "ask": ("jellyseerr", "Jellyseerr"), "find": ("prowlarr", "Prowlarr"), "fetch": ("seedbox", "Seedbox"),
    "bring": ("seedsync", "SeedSync"), "file": ("radarr", "Radarr"), "library": ("plex", "Plex"),
    "watch": ("plex", "Plex"),
}
DOWN_STEP = {"jellyseerr": "ask", "prowlarr": "find", "radarr": "file", "sonarr": "file", "seedbox": "fetch",
             "seedsync": "bring", "plex": "library"}
NAMES = {"jellyseerr": "Jellyseerr", "prowlarr": "Prowlarr", "radarr": "Radarr", "sonarr": "Sonarr",
         "seedbox": "Seedbox", "seedsync": "SeedSync", "plex": "Plex"}
STATUS_RANK = {"ok": 0, "off": 0, "unknown": 1, "slow": 2, "stuck": 3}
TITLE_RANK = {"stuck": 0, "slow": 1, "waiting": 2, "moving": 3, "done": 4}
SEVERITY_STATUS = {"bad": "stuck", "warn": "slow", "info": "ok"}

# Fix ids from the shared contract, used only until hub/mediafix.py (the fix thread) answers for an issue.
FALLBACK_FIXES: dict[str, list[dict[str, Any]]] = {
    "queue-stale": [{"id": "queue_clear_stale", "label": "Clear the leftover rows", "risk": "asks",
                     "confirm": "Removes queue rows for titles already on disk. Files and torrents stay."}],
    "seedbox-quota": [{"id": "seedbox_cleanup", "label": "Free space on the seedbox", "risk": "asks",
                       "confirm": "Removes finished torrents that are already home and on Plex."}],
    "seedbox-errored": [{"id": "qbit_restart_errored", "label": "Restart the stopped torrents", "risk": "safe"}],
    "seedbox-stalled": [{"id": "search_again", "label": "Find another copy", "risk": "asks",
                         "confirm": "Drops the dead downloads and searches for other copies."}],
    "tracker-limit": [{"id": "indexer_disable", "label": "Pause that tracker", "risk": "asks",
                       "confirm": "Stops searching the tracker that is over its torrent limit."}],
    "bring-serial": [{"id": "seedsync_parallel", "label": "Copy 4 at a time", "risk": "safe"}],
    "bring-down": [{"id": "seedsync_restart", "label": "Restart SeedSync", "risk": "safe"}],
    "seedsync-down": [{"id": "seedsync_restart", "label": "Restart SeedSync", "risk": "safe"}],
    "import-blocked": [{"id": "arr_import_scan", "label": "File them now", "risk": "safe"}],
    "library-missing": [{"id": "plex_scan", "label": "Scan Plex", "risk": "safe"}],
    "no-release": [{"id": "search_again", "label": "Search again", "risk": "safe"}],
}

_WORD = re.compile(r"[^a-z0-9]+")
_QUOTA = re.compile(r"quota|no space|disk (?:is )?full|not enough (?:free )?space", re.I)
_LIMIT = re.compile(r"limit reached|torrent limit|too many (?:active )?torrents|active torrents? limit", re.I)
_STALL = re.compile(r"stall|no connections|no seeds|not seeded", re.I)


def norm(text: Any) -> str:
    return _WORD.sub(" ", str(text or "").casefold()).strip()


def _ts(value: Any) -> float | None:
    """A Radarr/Sonarr/Jellyseerr ISO time as epoch seconds."""
    if not value:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    import datetime as dt

    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _messages(rec: dict[str, Any]) -> list[str]:
    out: list[str] = []
    if rec.get("errorMessage"):
        out.append(str(rec["errorMessage"]))
    for m in rec.get("statusMessages") or []:
        msgs = [str(x) for x in (m.get("messages") or []) if x]
        out.extend(msgs or ([str(m["title"])] if m.get("title") else []))
    return out


def _ep_label(ep: dict[str, Any]) -> str | None:
    if ep.get("seasonNumber") is None or ep.get("episodeNumber") is None:
        return None
    return f"S{int(ep['seasonNumber']):02d}E{int(ep['episodeNumber']):02d}"


@dataclass
class Reads:
    """Everything one pass read. None = not read (not set up, or the read failed: see `errors`)."""
    radarr_queue: list[dict[str, Any]] | None = None
    sonarr_queue: list[dict[str, Any]] | None = None
    radarr_wanted: list[dict[str, Any]] | None = None
    sonarr_wanted: list[dict[str, Any]] | None = None
    health: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    disks: list[dict[str, Any]] | None = None
    requests: list[dict[str, Any]] | None = None
    plex_recent: list[dict[str, Any]] | None = None
    seedbox_torrents: list[dict[str, Any]] | None = None
    seedbox_space: dict[str, Any] | None = None
    seedsync_status: dict[str, Any] | None = None
    seedsync_files: list[dict[str, Any]] | None = None
    seedsync_config: dict[str, Any] | None = None
    indexers: list[dict[str, Any]] | None = None
    enabled: dict[str, bool] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    refused: dict[str, int] = field(default_factory=dict)  # service -> 401/403: it answered, the hub's key was refused
    last_done: dict[str, Any] | None = None  # {at, name, source}: the newest finished download (seedbox) or import
    tz: Any = None  # the house's time zone, for "since 6:50 PM yesterday"


# -- one queue row -----------------------------------------------------------------------------------------------

def _seedsync_index(files: list[dict[str, Any]] | None) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """SeedSync files by torrent hash (exports are named `<release>--<hash>`) and by cleaned name."""
    by_hash: dict[str, dict[str, Any]] = {}
    by_name: dict[str, dict[str, Any]] = {}
    for f in files or []:
        name = str(f.get("name") or "")
        m = re.search(r"--([0-9a-fA-F]{40})$", name)
        if m:
            by_hash[m.group(1).upper()] = f
        by_name[norm(re.sub(r"--[0-9a-fA-F]{40}$", "", name))] = f
    return by_hash, by_name


def _seedsync_state(f: dict[str, Any]) -> str:
    return str(f.get("state") or "default").lower()


def row_place(rec: dict[str, Any], app: str, now: float, ss: tuple[dict[str, Any], dict[str, Any]] | None,
              torrents: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Where one queue row is: {step, status, note, progress, eta_s, size, issue, stale, rate}."""
    size = float(rec.get("size") or 0)
    left = float(rec.get("sizeleft") or 0)
    state = str(rec.get("trackedDownloadState") or "").lower()
    status = str(rec.get("status") or "").lower()
    msgs = _messages(rec)
    text = " ".join(msgs)
    media = rec.get("movie") if app == "radarr" else rec.get("episode")
    has_file = bool((media or {}).get("hasFile"))
    eta = None
    if rec.get("timeleft"):
        parts = [int(p) for p in re.findall(r"\d+", str(rec["timeleft"]))]
        if len(parts) >= 3:
            days = parts[0] if len(parts) == 4 else 0
            h_, m_, s_ = parts[-3:]
            eta = days * 86400 + h_ * 3600 + m_ * 60 + s_
    progress = round(1 - left / size, 3) if size else None
    out: dict[str, Any] = {"progress": progress, "eta_s": eta, "size": int(size) or None, "stale": False,
                           "issue": None, "rate": 0}
    tor = torrents.get(str(rec.get("downloadId") or "").upper())
    if tor is not None:
        out["rate"] = int(tor.get("dlspeed") or 0)
    done_downloading = size > 0 and left <= 0 or status == "completed" or state in ("importpending", "importblocked",
                                                                                     "importing", "imported")
    if has_file and (done_downloading or state in ("importpending", "importblocked", "imported", "failedpending")):
        out.update(step="file", status="done", stale=True, issue="queue-stale",
                   note="Already on disk; this queue row is left over")
        return out
    if status == "delay":
        out.update(step="fetch", status="waiting", note="Waiting out the delay before downloading")
        return out
    if state in ("failed", "failedpending") or status == "failed":
        out.update(step="fetch", status="stuck", issue="seedbox-errored",
                   note=clean(msgs[0], 120, hosts=False) if msgs else "The download failed")
        return out
    if not done_downloading:
        tstate = str((tor or {}).get("state") or "").lower()
        if _QUOTA.search(text):
            out.update(step="fetch", status="stuck", issue="seedbox-quota", note="Stopped: the seedbox is full")
        elif _LIMIT.search(text):
            out.update(step="fetch", status="stuck", issue="tracker-limit",
                       note="Stopped: the tracker says its torrent limit is reached")
        elif tstate in ("error", "missingfiles"):
            out.update(step="fetch", status="stuck", issue="seedbox-errored",
                       note="The seedbox stopped it with an error")
        elif (progress or 0) <= 0 and status in ("queued", "paused") or tstate in ("queueddl", "stoppeddl", "pauseddl"):
            out.update(step="fetch", status="waiting", note="Queued on the seedbox")
        elif (status == "warning" or _STALL.search(text) or (eta is not None and eta > ETA_DEAD_S)
              or tstate == "stalleddl"):
            dead = (progress or 0) <= 0 or eta is None or eta > ETA_DEAD_S
            out.update(step="fetch", status="slow", issue="seedbox-stalled",
                       note=("Barely any seeders: no progress" if (progress or 0) <= 0 else
                             f"Crawling: {int((progress or 0) * 100)}%, weeks to go" if dead else
                             clean(msgs[0], 120, hosts=False) if msgs else "Slow"), dead=dead)
        else:
            out.update(step="fetch", status="moving", note=f"{int((progress or 0) * 100)}% on the seedbox")
        return out
    # Finished on the seedbox: is it home yet?
    f = None
    if ss is not None:
        by_hash, by_name = ss
        f = by_hash.get(str(rec.get("downloadId") or "").upper()) or by_name.get(norm(rec.get("title")))
    if f is not None and _seedsync_state(f) in ("default", "queued", "downloading"):
        local, remote = float(f.get("local_size") or 0), float(f.get("remote_size") or 0)
        moving = _seedsync_state(f) == "downloading"
        out.update(step="bring", status="moving" if moving else "waiting",
                   progress=round(local / remote, 3) if remote else 0.0,
                   eta_s=int(f["eta"]) if moving and f.get("eta") else None,
                   rate=int(f.get("downloading_speed") or 0) if moving else 0,
                   note="Copying home" if moving else "Waiting its turn to copy home")
        return out
    blocked = state == "importblocked"
    out.update(step="file", status="stuck" if blocked else "moving", progress=1.0, eta_s=None,
               issue="import-blocked" if blocked else None,
               note=(clean(msgs[0], 140, hosts=False) if blocked and msgs else
                     "Home; waiting for Radarr or Sonarr to file it" if f is not None or ss is not None else
                     "Finished on the seedbox; filing it"))
    out["file_msg"] = clean(msgs[0], 140, hosts=False) if msgs else None
    return out


# -- the model ---------------------------------------------------------------------------------------------------

def build(r: Reads, prev: dict[str, dict[str, Any]],
          now: float) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Every title in flight, with its journey carried over from `prev`. Returns (titles, events)."""
    ss = _seedsync_index(r.seedsync_files) if r.seedsync_files is not None else None
    torrents = {str(t.get("hash") or "").upper(): t for t in r.seedbox_torrents or []}
    asked: dict[tuple[str, int], dict[str, Any]] = {}
    for req in r.requests or []:
        media = req.get("media") or {}
        kind = media.get("mediaType") or req.get("type")
        ext = media.get("tmdbId") if kind == "movie" else media.get("tvdbId")
        if ext:
            asked[("movie" if kind == "movie" else "tv", int(ext))] = req
    cur: dict[str, dict[str, Any]] = {}

    def title_for(key: str, kind: str, name: Any, year: Any, ids: dict[str, Any], media_id: Any) -> dict[str, Any]:
        t = cur.get(key)
        if t is None:
            t = cur[key] = {"key": key, "name": str(name or "") or "Unknown", "kind": kind, "year": year,
                            "poster": f"/v1/pipeline/poster/{key}", "tmdb_id": ids.get("tmdb"),
                            "rows": [], "media_id": media_id}
            req = asked.get(("movie", int(ids["tmdb"]))) if kind == "movie" and ids.get("tmdb") else \
                asked.get(("tv", int(ids["tvdb"]))) if kind == "series" and ids.get("tvdb") else None
            if req is not None:
                t["requested_by"] = clean(((req.get("requestedBy") or {}).get("displayName")), 40, hosts=False) or None
                t["requested_at"] = _ts(req.get("createdAt"))
        return t

    stale_rows = 0
    for app, rows in (("radarr", r.radarr_queue), ("sonarr", r.sonarr_queue)):
        for rec in rows or []:
            if app == "radarr":
                mv = rec.get("movie") or {}
                mid = rec.get("movieId") or mv.get("id")
                if mid is None:
                    continue
                t = title_for(f"radarr:{mid}", "movie", mv.get("title") or rec.get("title"), mv.get("year"),
                              {"tmdb": mv.get("tmdbId")}, mid)
            else:
                se = rec.get("series") or {}
                sid = rec.get("seriesId") or se.get("id")
                if sid is None:
                    continue
                t = title_for(f"sonarr:{sid}", "series", se.get("title") or rec.get("title"), se.get("year"),
                              {"tvdb": se.get("tvdbId"), "tmdb": se.get("tmdbId")}, sid)
            place = row_place(rec, app, now, ss, torrents)
            place["download_id"] = str(rec.get("downloadId") or "")
            place["release"] = clean(rec.get("title"), 140, hosts=False)
            place["queue_id"] = rec.get("id")
            place["episode"] = _ep_label(rec.get("episode") or {}) if app == "sonarr" else None
            stale_rows += 1 if place["stale"] else 0
            t["rows"].append(place)

    # Films still wanted (released, added lately or asked for) with no download yet: "Finding a copy".
    for mv in r.radarr_wanted or []:
        mid = mv.get("id")
        key = f"radarr:{mid}"
        if mid is None or key in cur or mv.get("hasFile") or not mv.get("monitored", True):
            continue
        added = _ts(mv.get("added"))
        wreq = asked.get(("movie", int(mv["tmdbId"]))) if mv.get("tmdbId") else None
        if not mv.get("isAvailable", True) and wreq is None:
            continue  # not out yet: nothing to find
        if wreq is None and (added is None or now - added > FIND_WINDOW_S):
            continue
        t = title_for(key, "movie", mv.get("title"), mv.get("year"), {"tmdb": mv.get("tmdbId")}, mid)
        t["wanted_since"] = added
    for ep in r.sonarr_wanted or []:
        se = ep.get("series") or {}
        sid = ep.get("seriesId") or se.get("id")
        aired = _ts(ep.get("airDateUtc"))
        if sid is None or aired is None or now - aired > FIND_WINDOW_S or aired > now:
            continue
        key = f"sonarr:{sid}"
        if key in cur and cur[key]["rows"]:
            continue
        t = title_for(key, "series", str(se.get("title") or ""), se.get("year"),
                      {"tvdb": se.get("tvdbId"), "tmdb": se.get("tmdbId")}, sid)
        t.setdefault("wanted_eps", []).append(_ep_label(ep) or "")
        t["wanted_since"] = min(t.get("wanted_since") or aired, aired)

    # Approved requests nothing is tracking yet.
    tracked = {("movie", int(t["tmdb_id"])) for t in cur.values() if t["kind"] == "movie" and t.get("tmdb_id")}
    for (kind, ext), req in asked.items():
        status = int(req.get("status") or 0)
        mstatus = int((req.get("media") or {}).get("status") or 0)
        created = _ts(req.get("createdAt")) or now
        if mstatus in (4, 5) or status in (3, 5) or now - created > FIND_WINDOW_S or (kind, ext) in tracked:
            continue
        if kind == "tv" or (kind, ext) in tracked:
            continue  # a show's request lines up with Sonarr by tvdb id only when its queue shows it
        key = f"ask:{kind}:{ext}"
        name = (req.get("media") or {}).get("title") or req.get("title") or f"Request {req.get('id')}"
        t = title_for(key, "movie", name, None, {"tmdb": ext}, None)
        t["poster"] = None
        t["requested_by"] = clean(((req.get("requestedBy") or {}).get("displayName")), 40, hosts=False) or None
        t["requested_at"] = created
        t["ask_status"] = status
        t["ask_mstatus"] = mstatus

    events: list[dict[str, Any]] = []
    out: dict[str, dict[str, Any]] = {}
    plex_names = _plex_index(r.plex_recent)
    for key, t in cur.items():
        _place_title(t, now)
        old = prev.get(key) or {}
        _carry(t, old, now, events)
        out[key] = t
    # Titles that left the queue: on disk -> library -> watch; gone without a file -> back to finding a copy.
    for key, old in prev.items():
        if key in out:
            continue
        t = dict(old)
        if old.get("status") == "done" and old.get("step") == "watch":
            if now - float(old.get("since") or now) < KEEP_DONE_S:
                out[key] = t
            continue
        if key.startswith("ask:"):
            continue
        last = old.get("step")
        if last in ("file", "library") or old.get("had_file"):
            in_plex = _in_plex(old, plex_names)
            if in_plex:
                t.update(step="watch", status="done", note="Ready to watch", progress=1.0, eta_s=None, issue=None)
            elif r.plex_recent is None:
                t.update(step="library", status="moving", note="Filed; checking Plex", issue=None)
            else:
                waited = now - float(old.get("since") or now) if last == "library" else 0
                t.update(step="library", status="slow" if waited > LIBRARY_SLOW_S else "moving",
                         note=("Filed, but Plex hasn't shown it yet" if waited > LIBRARY_SLOW_S
                               else "Filed; Plex is adding it"),
                         issue="library-missing" if waited > LIBRARY_SLOW_S else None, progress=1.0, eta_s=None)
        elif last in ("fetch", "bring") and r.radarr_queue is not None:
            t.update(step="find", status="waiting", note="The download was removed; looking for another copy",
                     issue=None, progress=None, eta_s=None)
        else:
            continue
        t["rows"] = []
        _carry(t, old, now, events)
        out[key] = t
    return out, events


def _plex_index(items: list[dict[str, Any]] | None) -> set[str]:
    names: set[str] = set()
    for i in items or []:
        if i.get("kind") in ("episode", "season", "show"):
            names.add("s|" + norm(i.get("show") or i.get("title")))
        else:
            names.add("m|" + norm(i.get("title")) + "|" + str(i.get("year") or ""))
            names.add("m|" + norm(i.get("title")) + "|")
    return names


def _in_plex(t: dict[str, Any], names: set[str]) -> bool:
    if t.get("kind") == "series":
        return "s|" + norm(t.get("name")) in names
    return ("m|" + norm(t.get("name")) + "|" + str(t.get("year") or "")) in names


def _place_title(t: dict[str, Any], now: float) -> None:
    """A title's step and status from its rows (the least advanced live row decides, the worst status wins)."""
    rows = t.get("rows") or []
    live = [p for p in rows if not p.get("stale")]
    if live:
        step = min((p["step"] for p in live), key=lambda s: ORDER[s])
        here = [p for p in live if p["step"] == step]
        worst = min(here, key=lambda p: TITLE_RANK.get(p["status"], 9))
        sizes = [p.get("size") or 0 for p in here]
        prog = [p.get("progress") for p in here if p.get("progress") is not None]
        uniq = {p.get("download_id") for p in here}
        t.update(step=step, status=worst["status"], note=worst.get("note"), issue=worst.get("issue"),
                 progress=round(sum(prog) / len(prog), 3) if prog else None,
                 eta_s=max((p.get("eta_s") or 0 for p in here), default=0) or None,
                 size_bytes=(sum({p.get("download_id"): p.get("size") or 0 for p in here}.values())
                             or (sum(sizes) or None)),
                 rate=sum({p.get("download_id"): p.get("rate") or 0 for p in here}.values()),
                 downloads=len(uniq), dead=any(p.get("dead") for p in here),
                 file_msg=next((p.get("file_msg") for p in here if p.get("file_msg")), None))
        eps = sorted({p["episode"] for p in live if p.get("episode")})
        if eps:
            t["detail"] = ", ".join(eps[:3]) + (f" and {len(eps) - 3} more" if len(eps) > 3 else "")
        elif t["kind"] == "movie":
            t["detail"] = live[0].get("release")
        t["release"] = live[0].get("release")
        t["download_ids"] = sorted(d for d in uniq if d)
        return
    if rows:  # only left-over rows: it is on disk
        t.update(step="library", status="moving", note="On disk; checking Plex", issue=None, progress=1.0,
                 eta_s=None, had_file=True)
        return
    if t["key"].startswith("ask:"):
        mstatus = t.get("ask_mstatus") or 0
        if int(t.get("ask_status") or 0) == 1:
            t.update(step="ask", status="waiting", note="Waiting for approval", issue=None)
        else:
            waited = now - float(t.get("requested_at") or now)
            t.update(step="ask", status="stuck" if waited > 3600 else "waiting",
                     note="Approved, but Radarr hasn't picked it up" if waited > 3600 else "Sending to Radarr",
                     issue="ask-unsent" if waited > 3600 else None, ask_media=mstatus)
        return
    eps = [e for e in t.get("wanted_eps") or [] if e]
    if eps:
        eps = sorted(set(eps))
        t["detail"] = ", ".join(eps[:3]) + (f" and {len(eps) - 3} more" if len(eps) > 3 else "")
    t.update(step="find", status="waiting", note="Looking for a copy", issue=None, progress=None, eta_s=None)


def _carry(t: dict[str, Any], old: dict[str, Any], now: float, events: list[dict[str, Any]]) -> None:
    """Keep `since` and the journey while the step stays; add a journey stop and an event when it moves."""
    journey = list(old.get("journey") or [])
    first_seen = old.get("first_seen") or now
    t["first_seen"] = first_seen
    if not journey:
        if t.get("requested_at"):
            who = t.get("requested_by")
            journey.append({"step": "ask", "status": "ok", "at": t["requested_at"],
                            "note": f"{who} asked for it" if who else "Asked for"})
        if t["step"] != "ask" and ORDER[t["step"]] > ORDER["find"] and t.get("wanted_since"):
            journey.append({"step": "find", "status": "ok", "at": t["wanted_since"], "note": "Added to Radarr/Sonarr"})
    moved = old.get("step") != t["step"]
    if moved or not journey or journey[-1]["step"] != t["step"]:
        since = now if old else (t.get("wanted_since") if t["step"] == "find" else None) or now
        if t["step"] == "ask" and t.get("requested_at"):
            since = t["requested_at"]
        journey = [j for j in journey if ORDER.get(j["step"], 0) < ORDER[t["step"]]]
        journey.append({"step": t["step"], "status": t["status"], "at": since, "note": t.get("note")})
        t["since"] = since
        if old:
            events.append({"at": now, "key": t["key"], "name": t["name"], "step": t["step"],
                           "from_step": old.get("step"), "status": t["status"], "note": t.get("note")})
    else:
        t["since"] = old.get("since") or now
        journey[-1].update(status=t["status"], note=t.get("note"))
        if old.get("status") != t["status"] and t["status"] in ("stuck", "done"):
            events.append({"at": now, "key": t["key"], "name": t["name"], "step": t["step"],
                           "from_step": t["step"], "status": t["status"], "note": t.get("note")})
    t["journey"] = journey[-12:]
    # Time-based status: filed too slowly, searching too long, dead downloads.
    waited = now - float(t["since"])
    if t["step"] == "file" and t["status"] == "moving":
        if waited > FILE_STUCK_S:
            t.update(status="stuck", issue="import-blocked",
                     note=t.get("file_msg") or "Home for hours, but not filed")
        elif waited > FILE_SLOW_S:
            t.update(status="slow", note="Home, but not filed yet")
    if t["step"] == "find" and t["status"] == "waiting":
        searched = now - float(t.get("wanted_since") or t["since"])
        if searched > NO_RELEASE_S:
            t.update(status="slow", issue="no-release", note=f"No copy found in {int(searched // 86400)} days")
    if t["step"] == "fetch" and t["status"] == "slow" and t.get("dead") and waited > FETCH_DEAD_S:
        t.update(status="stuck", note=(t.get("note") or "No progress") + " for a day")
    if t["status"] == "done" or t["step"] == "watch":
        t["status"] = "done"


# -- steps, issues, headline -------------------------------------------------------------------------------------

def _issue(issues: dict[str, dict[str, Any]], iid: str, step: str, severity: str, title: str, why: str,
           **extra: Any) -> dict[str, Any]:
    it = issues.get(iid)
    if it is None:
        it = issues[iid] = {"id": iid, "step": step, "severity": severity, "status": SEVERITY_STATUS[severity],
                            "title": title, "why": why, "count": 0, "titles": [], "title_keys": [], "evidence": [],
                            "facts": {}}
    it.update({k: v for k, v in extra.items() if k not in ("facts", "evidence")})
    if extra.get("facts"):
        it["facts"].update(extra["facts"])
    for line in extra.get("evidence") or []:
        if line not in it["evidence"]:
            it["evidence"].append(line)
    return it


def _add_title(it: dict[str, Any], t: dict[str, Any]) -> None:
    it["count"] += 1
    if len(it["title_keys"]) < 200:
        it["title_keys"].append(t["key"])
    if len(it["titles"]) < 5:
        it["titles"].append(t["name"])
    since = t.get("since")
    seen = t.get("first_seen")
    if since and seen and float(since) < float(seen):
        since = seen  # an issue is as old as the hub has seen it: not a film's add date from years ago
    if since and (it.get("since") is None or since < it["since"]):
        it["since"] = since


def _when(at: float, now: float, tz: Any) -> str:
    """'6:50 PM yesterday', 'today 9:10 AM', 'Mon 6:50 PM' in the house's time zone."""
    then, today = datetime.fromtimestamp(at, tz), datetime.fromtimestamp(now, tz)
    clock = then.strftime("%I:%M %p").lstrip("0")
    days = (today.date() - then.date()).days
    if days == 0:
        return f"today {clock}"
    if days == 1:
        return f"{clock} yesterday"
    return f"{then.strftime('%a')} {clock}" if days < 7 else then.strftime("%b %d").replace(" 0", " ")


def last_done(torrents: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """The newest finished torrent on the seedbox: {at, name, source}."""
    best = max((t for t in torrents or [] if float(t.get("completion_on") or 0) > 0),
               key=lambda t: float(t["completion_on"]), default=None)
    if best is None:
        return None
    return {"at": float(best["completion_on"]), "name": clean(best.get("name"), 80, hosts=False), "source": "seedbox"}


def issues_for(r: Reads, titles: dict[str, dict[str, Any]], now: float) -> dict[str, dict[str, Any]]:
    issues: dict[str, dict[str, Any]] = {}
    # Downloads in flight, but nothing has finished for hours: the plainest sign the line has stopped.
    # Only downloads that should have finished by now count: ones on the seedbox longer than the quiet window, or
    # already slow or stuck. A quiet day with nothing asked for, or a download grabbed minutes ago, says nothing.
    flying = [t for t in titles.values() if t.get("step") == "fetch" and t.get("status") != "done" and
              (t.get("status") in ("slow", "stuck") or now - float(t.get("since") or now) > QUIET_SLOW_S)]
    ld = r.last_done
    if ld and flying and now - float(ld["at"]) > QUIET_SLOW_S:
        hours = int((now - float(ld["at"])) // 3600)
        seedbox = ld.get("source") in ("seedbox", "hub")
        what = "finished downloading" if seedbox else "been filed"
        it = _issue(issues, "nothing-finishing", "fetch" if seedbox else "file",
                    "bad" if now - float(ld["at"]) > QUIET_BAD_S else "warn",
                    f"Nothing has {what} since {_when(float(ld['at']), now, r.tz)}",
                    f"{len(flying)} download{'s are' if len(flying) != 1 else ' is'} on the way, but nothing has "
                    f"{what} for {hours} hours. Look at the seedbox first: slow or dead copies, a full quota or a "
                    "tracker limit stop everything behind them.",
                    facts={"last_done_at": float(ld["at"]), "source": ld.get("source"), "in_flight": len(flying)})
        if ld.get("watching"):
            it["title"] = f"Nothing has finished downloading since {_when(float(ld['at']), now, r.tz)}"
            it["evidence"].append("The hub hasn't seen a download finish since it started watching then; add the "
                                  "seedbox login on the admin page for the exact time")
        else:
            it["evidence"].append(f"Last {'finished' if seedbox else 'filed'}: {ld['name']}" if ld.get("name") else
                                  f"Last {'finished' if seedbox else 'filed'} {hours} hours ago")
        for t in flying:
            _add_title(it, t)
        it["since"] = float(ld["at"])
    for svc, err in r.errors.items():
        step = DOWN_STEP.get(svc, "file")
        name = NAMES.get(svc, svc)
        if svc in r.refused:  # it answered: a restart can't help, saving the key on Connections does
            it = _issue(issues, f"{svc}-login", step, "warn", f"The hub's key for {name} is refused",
                        f"{name} answered {r.refused[svc]}, so the hub can't see this step. Save {name}'s login on "
                        "the admin page (Connections); restarting it won't help.",
                        evidence=[clean(err, 160)], facts={"service": svc, "http": r.refused[svc]})
            it["status"] = "unknown"
            continue
        _issue(issues, f"{svc}-down", step, "bad", f"{NAMES.get(svc, svc)} isn't answering",
               f"The hub couldn't read {NAMES.get(svc, svc)}: {clean(err, 120)}. Titles behind it can't move.",
               evidence=[clean(err, 160)], facts={"service": svc})
    stale = [p for t in titles.values() for p in t.get("rows") or [] if p.get("stale")]
    if stale:
        keys = [t for t in titles.values() if any(p.get("stale") for p in t.get("rows") or [])]
        it = _issue(issues, "queue-stale", "file", "warn" if len(stale) >= 10 else "info",
                    f"{len(stale)} leftover queue row{'s' if len(stale) != 1 else ''}",
                    "Radarr and Sonarr still list downloads whose titles are already on disk. They look stuck "
                    "but aren't; clearing them changes nothing on disk.",
                    facts={"rows": [{"app": "radarr" if t["key"].startswith("radarr") else "sonarr",
                                     "queue_id": p.get("queue_id"), "download_id": p.get("download_id")}
                                    for t in keys for p in t["rows"] if p.get("stale")][:500]})
        it["evidence"].append(f"{len(stale)} rows say 'No files found are eligible for import' or similar, "
                              "but the title has a file")
        for t in keys:
            _add_title(it, t)
        it["count"] = len(stale)
    words = {
        "seedbox-quota": ("fetch", "bad", "The seedbox is full",
                          "Downloads stopped with 'Quota exceeded'. Nothing new downloads until space is freed."),
        "tracker-limit": ("fetch", "bad", "A tracker's torrent limit is reached",
                          "The tracker refuses new torrents while the account is over its active limit."),
        "seedbox-errored": ("fetch", "bad", "Downloads stopped with an error", "The seedbox stopped these downloads."),
        "seedbox-stalled": ("fetch", "warn", "Downloads barely moving",
                            "Too few people share these copies. They may never finish; another copy usually does."),
        "import-blocked": ("file", "bad", "Home but not filed",
                           "These finished and came home, but Radarr or Sonarr hasn't moved them into the library."),
        "no-release": ("find", "warn", "No copy found yet",
                       "Radarr or Sonarr has looked for days and found nothing it accepts."),
        "library-missing": ("library", "warn", "Filed but not on Plex",
                            "The file is in the library folder but Plex hasn't added it."),
        "ask-unsent": ("ask", "bad", "Requests not sent on", "Approved in Jellyseerr, but Radarr isn't tracking them."),
    }
    for t in titles.values():
        iid = t.get("issue")
        if not iid or iid == "queue-stale" or iid not in words:
            continue
        step, sev, title, why = words[iid]
        if iid == "seedbox-stalled" and t.get("status") == "stuck":
            sev = "bad"
        it = _issue(issues, iid, step, sev, title, why)
        if sev == "bad" and it["severity"] != "bad":
            it.update(severity="bad", status="stuck")
        _add_title(it, t)
        line = t.get("file_msg") if iid == "import-blocked" else t.get("note")
        if line and len(it["evidence"]) < 3:
            it["evidence"].append(f"{t['name']}: {clean(line, 120)}")
        if iid in ("seedbox-stalled", "seedbox-errored", "import-blocked"):
            it["facts"].setdefault("downloads", []).extend(
                {"key": t["key"], "download_ids": t.get("download_ids") or []} for _ in [0])
        if iid in ("no-release", "library-missing"):
            it["facts"].setdefault("keys", []).append(t["key"])
    st = issues.get("seedbox-stalled")
    if st and st["count"]:
        st["title"] = f"{st['count']} download{'s' if st['count'] != 1 else ''} barely moving"
    # Seedbox space (a meter, and the quota issue even before a row says so).
    sp = r.seedbox_space or {}
    used, total = float(sp.get("used_bytes") or 0), float(sp.get("total_bytes") or 0)
    if total and used / total >= QUOTA_AT:
        it = _issue(issues, "seedbox-quota", "fetch", "bad", "The seedbox is full",
                    "Downloads stop with 'Quota exceeded' until space is freed.",
                    facts={"used_bytes": used, "total_bytes": total})
        it["evidence"].insert(0, f"{used / 2**30:.0f} of {total / 2**30:.0f} GB used")
    # SeedSync: one copy at a time with a queue behind it; down; backlog.
    bring_wait = [t for t in titles.values() if t.get("step") == "bring" and t.get("status") == "waiting"]
    cfg = r.seedsync_config or {}
    lftp: dict[str, Any] = cfg["lftp"] if isinstance(cfg.get("lftp"), dict) else {}
    raw_parallel = lftp.get("num_max_parallel_downloads")
    try:
        parallel = int(raw_parallel) if raw_parallel is not None else None
    except (TypeError, ValueError):
        parallel = None
    if parallel == 1 and len(bring_wait) >= 2:
        it = _issue(issues, "bring-serial", "bring", "warn", "Copying home one at a time",
                    f"SeedSync copies 1 file at a time, so {len(bring_wait)} finished downloads wait in line.",
                    facts={"parallel": parallel})
        it["evidence"].append("SeedSync: num_max_parallel_downloads = 1")
        for t in bring_wait:
            _add_title(it, t)
    elif len(bring_wait) >= BRING_BACKLOG:
        it = _issue(issues, "bring-backlog", "bring", "warn", f"{len(bring_wait)} waiting to come home",
                    "SeedSync has a long line of finished downloads to copy.", facts={"parallel": parallel})
        for t in bring_wait:
            _add_title(it, t)
    sst = r.seedsync_status or {}
    server = sst.get("server") or {}
    ctrl = sst.get("controller") or {}
    if r.seedsync_status is not None and (server.get("up") is False or ctrl.get("latest_remote_scan_failed")):
        why = server.get("error_msg") or ctrl.get("latest_remote_scan_error") or "its scan of the seedbox failed"
        _issue(issues, "bring-down", "bring", "bad", "SeedSync can't reach the seedbox",
               f"Nothing comes home while this lasts ({clean(why, 120)}).", evidence=[clean(why, 160)])
    if r.seedsync_status is not None and isinstance(cfg.get("autoqueue"), dict) and \
            cfg["autoqueue"].get("auto_delete_remote") is False:
        _issue(issues, "seedbox-autodelete-off", "bring", "info", "Copied files stay on the seedbox",
               "SeedSync's remote delete is off, so the seedbox fills up over time.")
    # Arr health: download client unreachable; indexers failing.
    for app, items in r.health.items():
        for i in items:
            src, kind = str(i.get("source") or ""), str(i.get("type") or "").lower()
            msg = clean(i.get("message"), 200)
            if kind == "error" and "downloadclient" in src.lower():
                _issue(issues, "client-down", "fetch", "bad", "Downloads can't reach the seedbox",
                       f"{NAMES.get(app, app)} can't talk to its download client.", evidence=[msg])
            elif "indexer" in src.lower() and kind in ("error", "warning"):
                _issue(issues, "indexer-failing", "find", "warn" if kind == "warning" else "bad",
                       "Search sites failing", "Some search sites aren't answering, so fewer copies are found.",
                       evidence=[msg])
    for ix in r.indexers or []:
        till = _ts(ix.get("disabled_till"))
        if ix.get("enable", True) and till and till > now:
            it = _issue(issues, "indexer-failing", "find", "warn", "Search sites failing",
                        "Some search sites are paused after errors, so fewer copies are found.")
            it["evidence"].append(f"{clean(ix.get('name'), 40)}: paused, {clean(ix.get('reason') or 'errors', 100)}")
    for d in r.disks or []:
        free, total_d = float(d.get("freeSpace") or 0), float(d.get("totalSpace") or 0)
        if total_d > 100 * 2**30 and free < min(0.02 * total_d, 50 * 2**30):
            it = _issue(issues, "disk-low", "file", "bad", "The library disk is nearly full",
                        "Radarr and Sonarr can't file anything new without room.")
            it["evidence"].append(f"{free / 2**30:.0f} GB free of {total_d / 2**30:.0f} GB")
    return issues


def _service_line(step: str, r: Reads, now: float) -> dict[str, Any]:
    svc, name = SERVICES[step]
    if step == "file":
        bad = [s for s in ("radarr", "sonarr") if s in r.errors and s not in r.refused]
        on = [s for s in ("radarr", "sonarr") if r.enabled.get(s)]
        if not on:
            return {"id": "radarr", "name": "Radarr and Sonarr", "status": "off", "detail": "Not set up on the hub"}
        return {"id": "radarr", "name": "Radarr and Sonarr", "status": "stuck" if bad else "ok",
                "detail": f"{', '.join(NAMES[b] for b in bad)} not answering" if bad else "Answering"}
    if not r.enabled.get(svc):
        how = {"seedbox": "Add the seedbox login on the admin page to see the torrents themselves",
               "seedsync": "Add SeedSync's address on the admin page to see copies home",
               "prowlarr": "Add Prowlarr's key on the admin page to see the search sites"}.get(
            svc, "Not set up on the hub")
        return {"id": svc, "name": name, "status": "unknown", "detail": how}
    if svc in r.refused:
        return {"id": svc, "name": name, "status": "unknown",
                "detail": f"Answering, but the hub's key is refused ({r.refused[svc]}): save it on Connections"}
    if svc in r.errors:
        return {"id": svc, "name": name, "status": "stuck", "detail": clean(r.errors[svc], 120)}
    detail = "Answering"
    if svc == "seedsync" and r.seedsync_status:
        scan = _ts((r.seedsync_status.get("controller") or {}).get("latest_remote_scan_time"))
        detail = f"Up, last looked at the seedbox {max(0, int((now - scan) // 60))} min ago" if scan else "Up"
    if svc == "seedbox" and r.seedbox_space and r.seedbox_space.get("total_bytes"):
        sp = r.seedbox_space
        detail = f"{float(sp['used_bytes']) / 2**30:.0f} of {float(sp['total_bytes']) / 2**30:.0f} GB used"
    return {"id": svc, "name": name, "status": "ok", "detail": detail}


def compose(r: Reads, titles: dict[str, dict[str, Any]], issues: dict[str, dict[str, Any]], now: float,
            done_24h: dict[str, int], history: list[dict[str, Any]], fixes: Any = None) -> dict[str, Any]:
    """The `GET /v1/admin/pipeline` body."""
    steps = []
    by_step: dict[str, list[dict[str, Any]]] = {s: [] for s in STEP_IDS}
    for t in titles.values():
        by_step.setdefault(t.get("step") or "find", []).append(t)
    for sid, name in STEPS:
        ts = by_step[sid]
        live = [t for t in ts if t.get("status") != "done"]
        stuck = [t for t in live if t.get("status") == "stuck"]
        slow = [t for t in live if t.get("status") == "slow"]
        moving = [t for t in live if t.get("status") == "moving"]
        waiting = [t for t in live if t.get("status") == "waiting"]
        mine = [i for i in issues.values() if i["step"] == sid]
        svc = _service_line(sid, r, now)
        status = "ok"
        for i in mine:
            if STATUS_RANK[i["status"]] > STATUS_RANK[status]:
                status = i["status"]
        if stuck and STATUS_RANK[status] < STATUS_RANK["stuck"]:
            status = "stuck"
        elif slow and status == "ok":
            status = "slow"
        if svc["status"] == "unknown" and not ts and status == "ok" and sid in ("bring", "fetch", "find"):
            status = "unknown"
        if sid in ("fetch", "file", "find") and not r.enabled.get("radarr") and not r.enabled.get("sonarr"):
            status = "off"
        top = max(mine, key=lambda i: (STATUS_RANK[i["status"]], i["count"]), default=None)
        if top and top["status"] != "ok":
            headline = top["title"]
        elif stuck or slow:
            parts = [f"{len(stuck)} stuck"] if stuck else []
            if slow:
                parts.append(f"{len(slow)} slow")
            headline = ", ".join(parts)
        elif moving or waiting:
            parts = []
            if moving:
                parts.append(f"{len(moving)} moving")
            if waiting:
                parts.append(f"{len(waiting)} waiting")
            headline = ", ".join(parts)
        elif sid == "watch":
            n = len([t for t in ts if t.get("status") == "done"])
            headline = f"{n} arrived in the last 2 days" if n else "Nothing new yet"
        else:
            headline = "Clear" if status == "ok" else svc["detail"]
        step: dict[str, Any] = {
            "id": sid, "name": name, "status": status, "headline": headline,
            "counts": {"moving": len(moving), "waiting": len(waiting), "slow": len(slow), "stuck": len(stuck),
                       "done_24h": done_24h.get(sid, 0)},
            "service": svc, "issues": [i["id"] for i in sorted(mine, key=lambda i: -STATUS_RANK[i["status"]])],
            "checked_at": now,
        }
        rate = sum(int(t.get("rate") or 0) for t in live)
        if rate:
            step["rate"] = {"bytes_per_s": rate}
        ld = r.last_done
        if ld and sid == ("fetch" if ld.get("source") in ("seedbox", "hub") else "file"):
            step["last_done"] = {"at": ld["at"], "name": ld.get("name"), "when": _when(float(ld["at"]), now, r.tz)}
        if sid == "fetch" and r.seedbox_space and r.seedbox_space.get("total_bytes"):
            sp = r.seedbox_space
            step["meter"] = {"used": round(float(sp["used_bytes"]) / 2**30),
                             "total": round(float(sp["total_bytes"]) / 2**30), "unit": "GB"}
        steps.append(step)
    issue_list = []
    for i in sorted(issues.values(), key=lambda i: (-STATUS_RANK[i["status"]], -i["count"])):
        body = {k: v for k, v in i.items() if k != "facts"}
        body["fixes"] = _fixes(fixes, i)
        issue_list.append(body)
    live = [t for t in titles.values() if t.get("status") != "done"]
    order = sorted(titles.values(), key=lambda t: (TITLE_RANK.get(t.get("status") or "", 9),
                                                   -float(t.get("since") or 0)))
    worst = max((s["status"] for s in steps), key=lambda s: STATUS_RANK[s], default="ok")
    real = [i for i in issue_list if i["status"] != "ok"]
    if real:
        top = real[0]
        plain = top["count"] <= 1 or top["title"][0].isdigit() or top["id"] == "nothing-finishing"
        headline = top["title"] if plain else f"{top['title']} ({top['count']})"
    elif live:
        headline = f"Everything is flowing: {len(live)} on the way"
    else:
        headline = "Nothing on the way"
    body = {
        "at": now, "checked_at": now, "status": worst, "headline": headline, "steps": steps, "issues": issue_list,
        "titles": [_wire(t) for t in order[:200]],
        "counts": {"moving": len([t for t in live if t.get("status") in ("moving", "waiting")]),
                   "stuck": len([t for t in live if t.get("status") == "stuck"]),
                   "slow": len([t for t in live if t.get("status") == "slow"]),
                   "done_24h": done_24h.get("watch", 0),
                   "leftover_rows": issues.get("queue-stale", {}).get("count", 0)},
        "history": history,
        "sources": [{"id": s, "name": NAMES[s],
                     "status": "unknown" if s in r.refused else "stuck" if s in r.errors else
                     "ok" if r.enabled.get(s) else "unknown",
                     "error": clean(r.errors[s], 120) if s in r.errors else None} for s in NAMES],
    }
    body["version"] = _version(body)
    return body


def _version(body: dict[str, Any]) -> str:
    sig = {"s": [(s["id"], s["status"], s["headline"], s["counts"]) for s in body["steps"]],
           "i": [(i["id"], i["count"]) for i in body["issues"]],
           "t": [(t["key"], t["step"], t["status"], round(float(t.get("progress") or 0) * 20)) for t in body["titles"]]}
    return hashlib.sha1(json.dumps(sig, sort_keys=True, default=str).encode()).hexdigest()[:12]


WIRE = ("key", "name", "kind", "year", "poster", "tmdb_id", "step", "status", "note", "since", "progress", "eta_s",
        "size_bytes", "detail", "requested_by", "requested_at", "issue", "downloads")


def _wire(t: dict[str, Any], journey: bool = False) -> dict[str, Any]:
    out = {k: t[k] for k in WIRE if t.get(k) is not None}
    if journey:
        out["journey"] = t.get("journey") or []
    return out


def _fixes(fixes: Any, issue: dict[str, Any]) -> list[dict[str, Any]]:
    if fixes is not None:
        try:
            got = fixes(issue["id"], issue["step"], issue.get("facts") or {})
            if isinstance(got, list):
                return got
        except Exception as exc:  # noqa: BLE001 - the map still draws without fixes
            log.info("fixes_for %s: %s", issue["id"], type(exc).__name__)
    base = issue["id"].split(":")[0]
    return [dict(f) for f in FALLBACK_FIXES.get(base, [])] + [{"id": "recheck", "label": "Check again", "risk": "safe"}]


# -- the running watcher -----------------------------------------------------------------------------------------

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS pipeline_titles (key TEXT PRIMARY KEY, data TEXT NOT NULL, updated REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS pipeline_events (id INTEGER PRIMARY KEY, at REAL NOT NULL, key TEXT NOT NULL,
        name TEXT, step TEXT, from_step TEXT, status TEXT, note TEXT)""",
    "CREATE INDEX IF NOT EXISTS pipeline_events_at ON pipeline_events(at)",
    "CREATE INDEX IF NOT EXISTS pipeline_events_key ON pipeline_events(key, at)",
    """CREATE TABLE IF NOT EXISTS pipeline_snaps (at REAL PRIMARY KEY, data TEXT NOT NULL)""",
)


class MediaPipe:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self.titles: dict[str, dict[str, Any]] = {}
        self.latest: dict[str, Any] | None = None
        self.issues_by_id: dict[str, dict[str, Any]] = {}
        self.reads = Reads()
        self._slow_at = 0.0
        self._snap_at = 0.0
        self._loaded = False
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._posters: dict[str, tuple[bytes, str]] = {}
        self._files: dict[str, tuple[float, bool]] = {}  # "radarr:<movie id>" -> (read at, has a file)

    # storage
    def _db(self) -> Any:
        db = self.hub.db
        if not self._loaded:
            for stmt in SCHEMA:
                db.execute(stmt)
            for row in db.all("SELECT key, data FROM pipeline_titles"):
                try:
                    self.titles[row["key"]] = json.loads(row["data"])
                except ValueError:
                    continue
            last = db.one("SELECT MAX(at) AS at FROM pipeline_snaps")
            self._snap_at = float((last or {}).get("at") or 0)
            self._loaded = True
        return db

    def _save(self, new: dict[str, dict[str, Any]], events: list[dict[str, Any]], now: float) -> None:
        db = self._db()
        for key, t in new.items():
            keep = {k: v for k, v in t.items() if k != "rows"}
            old = self.titles.get(key)
            if old is None or {k: v for k, v in old.items() if k != "rows"} != keep:
                db.execute("INSERT OR REPLACE INTO pipeline_titles (key, data, updated) VALUES (?,?,?)",
                           [key, json.dumps(keep, default=str), now])
        for key in self.titles.keys() - new.keys():
            db.execute("DELETE FROM pipeline_titles WHERE key=?", [key])
        for e in events:
            db.execute("INSERT INTO pipeline_events (at, key, name, step, from_step, status, note) "
                       "VALUES (?,?,?,?,?,?,?)",
                       [e["at"], e["key"], e["name"], e["step"], e.get("from_step"), e["status"], e.get("note")])

    def _snapshot(self, body: dict[str, Any], now: float) -> None:
        if now - self._snap_at < SNAP_S:
            return
        db = self._db()
        snap = {s["id"]: {"status": s["status"], "moving": s["counts"]["moving"] + s["counts"]["waiting"],
                          "slow": s["counts"]["slow"], "stuck": s["counts"]["stuck"]} for s in body["steps"]}
        db.execute("INSERT OR REPLACE INTO pipeline_snaps (at, data) VALUES (?,?)", [now, json.dumps(snap)])
        db.execute("DELETE FROM pipeline_snaps WHERE at < ?", [now - KEEP_EVENTS_S])
        db.execute("DELETE FROM pipeline_events WHERE at < ?", [now - KEEP_EVENTS_S])
        self._snap_at = now

    def _done_24h(self, now: float) -> dict[str, int]:
        """How many titles left each step in the last day (entered a later one)."""
        out: dict[str, int] = {}
        for e in self._db().all("SELECT step, from_step FROM pipeline_events WHERE at >= ?", [now - 86400]):
            src, dst = e.get("from_step"), e.get("step")
            if src in ORDER and dst in ORDER and ORDER[dst] > ORDER[src]:
                for s in STEP_IDS[ORDER[src]:ORDER[dst]]:
                    out[s] = out.get(s, 0) + 1
            if dst == "watch":
                out["watch"] = out.get("watch", 0) + 1
        return out

    # reading
    def _svc(self, name: str) -> Any:
        a = getattr(self.hub, name, None)
        return a if a is not None and getattr(a, "enabled", False) else None

    async def _read(self, r: Reads, name: str, coro: Any) -> Any:
        try:
            return await coro
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one service down leaves the others on the map
            r.errors[name] = getattr(exc, "reason", None) or str(exc) or type(exc).__name__
            code = getattr(exc, "status", None)
            if code in (401, 403):
                r.refused[name] = int(code)
            return None

    async def read(self, now: float, slow: bool) -> Reads:
        r = Reads()
        prev = self.reads
        for name in ("radarr", "sonarr", "jellyseerr", "plex", "seedbox", "seedsync", "prowlarr"):
            r.enabled[name] = self._svc(name) is not None
        jobs: dict[str, Any] = {}
        radarr, sonarr = self._svc("radarr"), self._svc("sonarr")
        if radarr:
            jobs["radarr_queue"] = self._read(r, "radarr", radarr.get_json(
                "/api/v3/queue", params={"pageSize": PAGE, "includeMovie": "true",
                                         "includeUnknownMovieItems": "false"}))
        if sonarr:
            jobs["sonarr_queue"] = self._read(r, "sonarr", sonarr.get_json(
                "/api/v3/queue", params={"pageSize": PAGE, "includeSeries": "true", "includeEpisode": "true",
                                         "includeUnknownSeriesItems": "false"}))
        seedbox, seedsync, prowlarr = self._svc("seedbox"), self._svc("seedsync"), self._svc("prowlarr")
        if seedbox:
            jobs["seedbox_torrents"] = self._read(r, "seedbox", seedbox.torrents())
            jobs["seedbox_space"] = self._read(r, "seedbox", seedbox.space())
        if seedsync:
            jobs["seedsync_status"] = self._read(r, "seedsync", seedsync.status())
            jobs["seedsync_files"] = self._read(r, "seedsync", seedsync.files())
        plex = self._svc("plex")
        needs_plex = any(t.get("step") in ("file", "library") for t in self.titles.values())
        if slow:
            if radarr:
                jobs["radarr_wanted"] = self._read(r, "radarr", radarr.get_json(
                    "/api/v3/wanted/missing", params={"pageSize": PAGE, "monitored": "true", "sortKey": "added",
                                                      "sortDirection": "descending"}))
                jobs["h_radarr"] = self._read(r, "radarr", radarr.get_json("/api/v3/health"))
                jobs["imported_radarr"] = self._read(r, "radarr", radarr.get_json("/api/v3/history", params=IMPORTED))
                jobs["disks"] = self._read(r, "radarr", radarr.get_json("/api/v3/diskspace"))
            if sonarr:
                jobs["sonarr_wanted"] = self._read(r, "sonarr", sonarr.get_json(
                    "/api/v3/wanted/missing", params={"pageSize": 200, "monitored": "true", "includeSeries": "true",
                                                      "sortKey": "airDateUtc", "sortDirection": "descending"}))
                jobs["h_sonarr"] = self._read(r, "sonarr", sonarr.get_json("/api/v3/health"))
                jobs["imported_sonarr"] = self._read(r, "sonarr", sonarr.get_json("/api/v3/history", params=IMPORTED))
            if self._svc("jellyseerr"):
                jobs["requests"] = self._read(r, "jellyseerr", self.hub.jellyseerr.all_requests(100))
            if seedsync:
                jobs["seedsync_config"] = self._read(r, "seedsync", seedsync.config())
            if prowlarr:
                jobs["indexers"] = self._read(r, "prowlarr", prowlarr.indexers())
        if plex and (slow or needs_plex):
            jobs["plex_recent"] = self._read(r, "plex", plex.recently_added(80))
        names = list(jobs)
        imported: dict[str, Any] | None = None
        got = await asyncio.gather(*jobs.values())
        for name, value in zip(names, got, strict=True):
            if name.startswith("h_"):
                r.health[name[2:]] = value if isinstance(value, list) else []
            elif name.startswith("imported_"):
                for rec in (value or {}).get("records") or [] if isinstance(value, dict) else []:
                    at = _ts(rec.get("date"))
                    if at and (imported is None or at > imported["at"]):
                        imported = {"at": at, "name": clean(rec.get("sourceTitle"), 80, hosts=False),
                                    "source": "import"}
            elif name.endswith("_queue") or name.endswith("_wanted"):
                setattr(r, name, list((value or {}).get("records") or []) if isinstance(value, dict) else
                        (value if isinstance(value, list) else None))
            else:
                setattr(r, name, value)
        if not slow:  # carry the slow reads over between slow passes
            for name in ("radarr_wanted", "sonarr_wanted", "disks", "requests", "seedsync_config", "indexers"):
                if getattr(r, name) is None:
                    setattr(r, name, getattr(prev, name))
            if not r.health:
                r.health = prev.health
            if r.plex_recent is None:
                r.plex_recent = prev.plex_recent
        policy = getattr(self.hub, "policy", None)
        r.tz = getattr(policy, "tz", None)
        # The newest finished download: the seedbox knows; without it, the newest import (kept between slow passes).
        r.last_done = last_done(r.seedbox_torrents) or self._last_fetch_exit(now) or imported or (
            prev.last_done if prev.last_done and prev.last_done.get("source") == "import" else None)
        await self._fresh_files(r, now)
        return r

    def _last_fetch_exit(self, now: float) -> dict[str, Any] | None:
        """Without the seedbox login: the last time the hub saw a download leave the seedbox step. If it hasn't
        seen one, the time it started watching (once that is long enough ago to mean something)."""
        db = self._db()
        row = db.one("SELECT at, name FROM pipeline_events WHERE from_step = 'fetch' AND step IN "
                     "('bring', 'file', 'library', 'watch') ORDER BY at DESC LIMIT 1")
        if row:
            return {"at": float(row["at"]), "name": row["name"], "source": "hub"}
        first = db.one("SELECT MIN(at) AS at FROM pipeline_snaps")
        if first and first["at"] and now - float(first["at"]) > QUIET_SLOW_S:
            return {"at": float(first["at"]), "name": None, "source": "hub", "watching": True}
        return None

    async def _fresh_files(self, r: Reads, now: float) -> None:
        """A queue row's movie or episode is the copy Radarr/Sonarr kept when it grabbed the download, so its
        `hasFile` stays false after the title is filed some other way (SeedSync's scan). Ask the library itself for
        finished rows, cached for SLOW_S, so leftovers are told apart from titles really waiting to be filed."""
        want: dict[str, tuple[Any, str, dict[str, Any]]] = {}
        for app, rows, kind, path in (("radarr", r.radarr_queue, "movie", "/api/v3/movie/{}"),
                                      ("sonarr", r.sonarr_queue, "episode", "/api/v3/episode/{}")):
            svc = self._svc(app)
            for rec in rows or []:
                media = rec.get(kind)
                done = float(rec.get("sizeleft") or 0) <= 0 or str(rec.get("status") or "").lower() == "completed"
                if svc is None or not isinstance(media, dict) or media.get("hasFile") or not done:
                    continue
                mid = media.get("id") or rec.get(f"{kind}Id")
                if mid is None:
                    continue
                key = f"{app}:{mid}"
                hit = self._files.get(key)
                if hit and now - hit[0] < SLOW_S:
                    media["hasFile"] = hit[1]
                    continue
                want.setdefault(key, (svc, path.format(mid), media))
        if not want:
            return
        gate = asyncio.Semaphore(6)

        async def one(key: str, svc: Any, path: str) -> None:
            async with gate:
                try:
                    body = await svc.get_json(path)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - keep the queue's own word for this row
                    return
            if isinstance(body, dict):
                self._files[key] = (now, bool(body.get("hasFile")))

        await asyncio.gather(*(one(k, svc, path) for k, (svc, path, _) in list(want.items())[:150]))
        for key, (_, _, media) in want.items():
            if key in self._files:
                media["hasFile"] = self._files[key][1]
        if len(self._files) > 4000:
            self._files = {k: v for k, v in self._files.items() if now - v[0] < SLOW_S}

    # the pass
    def _fixer(self) -> Any:
        """hub/mediafix.py's `fixes_for(h, issue_id, step, facts)` with the hub bound (it hides fixes whose service
        isn't connected), or None before that module is on this hub."""
        try:
            from . import mediafix  # type: ignore[attr-defined]
        except ImportError:
            return None
        fn = getattr(mediafix, "fixes_for", None)
        if fn is None:
            return None
        return lambda iid, step, facts: fn(self.hub, iid, step, facts)

    def _title_fixer(self) -> Any:
        try:
            from . import mediafix  # type: ignore[attr-defined]
        except ImportError:
            return None
        return getattr(mediafix, "fixes_for_title", None)

    def issues(self) -> list[dict[str, Any]]:
        """Every open issue with its facts (for the fix pass; the apps get them without facts)."""
        return [{"id": i["id"], "step": i["step"], "status": i["status"], "count": i["count"],
                 "facts": i.get("facts") or {}, "title_keys": list(i.get("title_keys") or [])}
                for i in self.issues_by_id.values()]

    async def check(self, now: float | None = None, slow: bool | None = None) -> dict[str, Any]:
        async with self._lock:
            now = time.time() if now is None else now
            self._db()
            if slow is None:
                slow = now - self._slow_at >= SLOW_S
            r = await self.read(now, slow)
            if slow:
                self._slow_at = now
            return self.apply(r, now)

    def apply(self, r: Reads, now: float) -> dict[str, Any]:
        """Work the map out from one pass of reads (tests call this with recorded bodies)."""
        self._db()
        titles, events = build(r, self.titles, now)
        issues = issues_for(r, titles, now)
        self._save(titles, events, now)
        self.titles, self.issues_by_id, self.reads = titles, issues, r
        history = self.history(24)["snapshots"]
        body = compose(r, titles, issues, now, self._done_24h(now),
                       [{"at": s["at"], "steps": {k: v["status"] for k, v in s["steps"].items()}} for s in history],
                       self._fixer())
        self._snapshot(body, now)
        old = (self.latest or {}).get("version")
        self.latest = body
        if old != body["version"]:
            bus = getattr(self.hub, "bus", None)
            if bus is not None:
                bus.publish({"type": "pipeline", "data": {"version": body["version"], "status": body["status"]}})
        return body

    # answers
    @property
    def ready(self) -> bool:
        return self.latest is not None

    def map(self) -> dict[str, Any] | None:
        return self.latest

    def title(self, key: str) -> dict[str, Any] | None:
        t = self.titles.get(key)
        if t is None:
            return None
        out = _wire(t, journey=True)
        out["release"] = t.get("release")
        out["downloads_detail"] = [{k: p.get(k) for k in ("release", "step", "status", "note", "progress", "eta_s",
                                                         "episode", "stale")}
                                   for p in t.get("rows") or []][:40]
        ids = {t.get("issue")} | ({"queue-stale"} if any(p.get("stale") for p in t.get("rows") or []) else set())
        out["issues"] = [{k: v for k, v in i.items() if k != "facts"} | {"fixes": _fixes(self._fixer(), i)}
                         for i in self.issues_by_id.values() if i["id"] in ids]
        fixes = [f for i in out["issues"] for f in i["fixes"]]
        per_title = self._title_fixer()
        got = None
        if per_title is not None:
            try:
                got = per_title(self.hub, key, t.get("step"), t.get("status"))
            except Exception as exc:  # noqa: BLE001 - the card still shows its issue's fixes
                log.info("fixes_for_title: %s", type(exc).__name__)
        if isinstance(got, list):
            fixes.extend(got)
        elif t.get("step") in ("find", "fetch") and t["key"].split(":")[0] in ("radarr", "sonarr"):
            fixes.append({"id": "search_again", "label": "Search again", "risk": "safe"})
        seen: set[str] = set()
        out["fixes"] = []
        for f in fixes:
            if f["id"] not in seen:
                seen.add(f["id"])
                out["fixes"].append(f)
        out["events"] = self._db().all(
            "SELECT at, step, from_step, status, note FROM pipeline_events WHERE key=? ORDER BY at DESC LIMIT 50",
            [key])
        return out

    def titles_list(self, step: str | None = None, status: str | None = None, q: str | None = None,
                    limit: int = 200) -> list[dict[str, Any]]:
        rows = list(self.titles.values())
        if step:
            rows = [t for t in rows if t.get("step") == step]
        if status:
            rows = [t for t in rows if t.get("status") == status]
        if q:
            needle = norm(q)
            rows = [t for t in rows if needle in norm(t.get("name")) or needle in norm(t.get("release"))]
        rows.sort(key=lambda t: (TITLE_RANK.get(t.get("status") or "", 9), -float(t.get("since") or 0)))
        return [_wire(t) for t in rows[:max(1, min(limit, 500))]]

    def history(self, hours: float = 72) -> dict[str, Any]:
        since = time.time() - max(1.0, min(hours, 24 * 30)) * 3600
        db = self._db()
        snaps = []
        for row in db.all("SELECT at, data FROM pipeline_snaps WHERE at >= ? ORDER BY at", [since]):
            try:
                snaps.append({"at": row["at"], "steps": json.loads(row["data"])})
            except ValueError:
                continue
        events = db.all("SELECT at, key, name, step, from_step, status, note FROM pipeline_events WHERE at >= ? "
                        "ORDER BY at DESC LIMIT 300", [since])
        return {"snapshots": snaps, "events": events}

    def attention(self) -> dict[str, str] | None:
        """The one "Needs you" line, counting titles honestly (replaces downloadwatch's row count). Only stuck
        titles or a stuck service make it `bad` (Home and the push); downloads that are merely slow are a `warn`
        (House upkeep), and titles still waiting for a copy aren't downloads at all."""
        body = self.latest
        if not body:
            return None
        real = [i for i in body["issues"] if i["status"] in ("stuck", "slow") and i["id"] != "queue-stale"]
        if not real:
            return None
        going = [t for t in self.titles.values() if t.get("step") not in ("ask", "find", "watch")]
        stuck = [t for t in going if t.get("status") == "stuck"]
        slow = [t for t in going if t.get("status") == "slow"]
        bad = [i for i in real if i["status"] == "stuck"]
        warn = [i for i in real if i["status"] == "slow"]

        def lower(title: str) -> str:
            return title if title[0].isdigit() else title[0].lower() + title[1:]

        if stuck:
            top = bad[0] if bad else real[0]
            n = len(stuck)
            text, level = f"{n} download{'s' if n != 1 else ''} stuck: {lower(top['title'])}", "bad"
        elif bad:
            top = bad[0]
            text, level = top["title"], "bad"
        elif slow:
            top = max((i for i in warn if i["step"] != "find"), key=lambda i: i["count"], default=warn[0])
            n = len(slow)
            text, level = f"{n} download{'s' if n != 1 else ''} running slow", "warn"
        else:
            top = warn[0]
            text, level = top["title"], "warn"
        return {"kind": "downloads", "key": f"downloads:pipeline-{top['id']}", "level": level, "text": text,
                "link": "/admin/pipeline"}

    async def poster(self, key: str) -> tuple[bytes, str] | None:
        """A small poster from Radarr's or Sonarr's cover cache, kept in memory (a few hundred at most)."""
        hit = self._posters.get(key)
        if hit is not None:
            return hit
        app, _, ident = key.partition(":")
        svc = self._svc(app) if app in ("radarr", "sonarr") else None
        if svc is None or not ident.isdigit():
            return None
        try:
            resp = await svc.request("GET", f"/api/v3/mediacover/{int(ident)}/poster-250.jpg")
        except Exception:  # noqa: BLE001 - the card draws without a picture
            return None
        media = resp.headers.get("content-type", "image/jpeg").split(";")[0]
        if not media.startswith("image/") or not resp.content:
            return None
        if len(self._posters) > 400:
            self._posters.clear()
        self._posters[key] = (resp.content, media)
        return self._posters[key]

    # loop
    def start(self) -> None:
        if self._task is None and (self._svc("radarr") or self._svc("sonarr")):
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(60)
        while True:
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - next pass tries again
                log.info("media pipeline: %s", type(exc).__name__)
            await asyncio.sleep(FAST_S)
