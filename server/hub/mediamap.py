"""What the media pipeline map draws: seven steps from "asked for" to "ready to watch", where each one is stuck, and
the fixes for it.

The shape is the shared contract in the project's `api/media-pipeline-contract.md`, so the hub page and the iPhone
draw the same thing. The full reading of every service comes from the detection module (`hub/mediapipe.py`, when
present); until it answers, `fallback` builds a thinner map from what the hub already watches (the services' own
status and the stuck-download watch), so the page is never blank. `demo` is a fixed map made from real failures
(Dec 20-22 2026) for the page's "Show an example" view and for tests.

Every sentence that leaves here passes through `downloadwatch.clean`, which takes out addresses.
"""

from __future__ import annotations

import inspect
import logging
import time
from typing import TYPE_CHECKING, Any

from .downloadwatch import clean

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.mediamap")

STEPS: tuple[tuple[str, str, str], ...] = (
    ("ask", "Asked for", "Requests and wanted titles"),
    ("find", "Finding a copy", "Indexers and searches"),
    ("fetch", "Downloading", "The seedbox"),
    ("bring", "Coming home", "SeedSync to the NAS"),
    ("file", "Filing it", "Radarr and Sonarr import"),
    ("library", "On Plex", "Plex scan and match"),
    ("watch", "Ready to watch", "TVs and phones"),
)
STEP_IDS = tuple(s[0] for s in STEPS)
STATUSES = ("ok", "slow", "stuck", "off", "unknown")
WORDS = {"ok": "Flowing", "slow": "Slow", "stuck": "Stuck", "off": "Off", "unknown": "Can't see"}
RANK = {"stuck": 4, "slow": 3, "unknown": 2, "off": 1, "ok": 0}
TITLE_STATUSES = ("moving", "waiting", "slow", "stuck", "done")


def _title_status(v: Any) -> str:
    v = str(v or "").lower()
    v = {"ok": "moving", "bad": "stuck", "warn": "slow", "off": "waiting", "unknown": "waiting"}.get(v, v)
    return v if v in TITLE_STATUSES else "waiting"


def _status(v: Any) -> str:
    v = str(v or "").lower()
    return {"warn": "slow", "bad": "stuck", "down": "stuck", "error": "stuck", "na": "unknown"}.get(v, v) \
        if v not in STATUSES else v


POSTER_PREFIXES = ("/v1/admin/pipeline/poster/", "/v1/pipeline/poster/")


def page_poster(v: Any) -> str | None:
    """A poster address the signed-in admin page can load: the device routes want a bearer, which an <img> or a
    CSS background never sends, so pipeline posters go through the page's own cookie route."""
    v = str(v or "")
    for pre in POSTER_PREFIXES:
        if v.startswith(pre):
            return "/admin/media/poster/" + v[len(pre):]
    return v if v.startswith("/admin/") else None


def normalize(raw: dict[str, Any] | None, now: float | None = None) -> dict[str, Any]:
    """Any snapshot made safe to draw: all seven steps in order, known status words, cleaned sentences."""
    raw = raw or {}
    now = time.time() if now is None else now
    given = {str(s.get("id")): s for s in raw.get("steps") or [] if isinstance(s, dict)}
    steps = []
    for sid, name, about in STEPS:
        s = given.get(sid, {})
        st = _status(s.get("status")) if s else "unknown"
        st = st if st in STATUSES else "unknown"
        steps.append({
            "id": sid, "name": str(s.get("name") or name), "about": str(s.get("about") or about),
            "status": st, "word": WORDS[st],
            "headline": clean(s.get("headline") or ("Not read yet" if not s else WORDS[st]), 160),
            "counts": {k: int(v) for k, v in (s.get("counts") or {}).items() if isinstance(v, (int, float))},
            "meter": s.get("meter") if isinstance(s.get("meter"), dict) else None,
            "issues": [str(i) for i in s.get("issues") or []],
            "service": clean((s.get("service") or {}).get("name") if isinstance(s.get("service"), dict)
                             else s.get("service") or "", 60, hosts=False),
            "rate": (s.get("rate") or {}).get("bytes_per_s") if isinstance(s.get("rate"), dict) else None,
        })
    issues = []
    for i in raw.get("issues") or []:
        if not isinstance(i, dict) or not i.get("id"):
            continue
        st = _status(i.get("status"))
        issues.append({
            "id": str(i["id"]), "step": str(i.get("step") or ""), "status": st if st in STATUSES else "slow",
            "title": clean(i.get("title") or "Something is wrong", 120),
            "why": clean(i.get("why") or "", 400), "since": i.get("since"), "count": int(i.get("count") or 0),
            "titles": [clean(t, 80, hosts=False) for t in (i.get("titles") or [])[:8]],
            "title_keys": [str(k) for k in (i.get("title_keys") or [])[:200]],
            "evidence": [clean(x, 200) for x in (i.get("evidence") or [])[:6]],
            "fixes": [{"id": str(f.get("id")), "label": clean(f.get("label") or f.get("id"), 80),
                       "risk": f.get("risk") if f.get("risk") in ("safe", "asks", "danger") else "asks",
                       "confirm": clean(f.get("confirm") or "", 240)}
                      for f in (i.get("fixes") or []) if isinstance(f, dict) and f.get("id")],
        })
    issues.sort(key=lambda i: (-RANK.get(str(i["status"]), 0),
                               STEP_IDS.index(str(i["step"])) if i["step"] in STEP_IDS else 9))
    titles = []
    for t in (raw.get("titles") or [])[:200]:
        if not isinstance(t, dict) or not t.get("key"):
            continue
        st = _title_status(t.get("status"))
        titles.append({
            "key": str(t["key"]), "name": clean(t.get("name") or "Untitled", 100, hosts=False),
            "kind": t.get("kind") if t.get("kind") in ("movie", "show", "episode") else "movie",
            "year": t.get("year"), "poster": page_poster(t.get("poster")),
            "step": t.get("step") if t.get("step") in STEP_IDS else "ask",
            "status": st, "note": clean(t.get("note") or "", 140),
            "detail": clean(t.get("detail") or "", 80, hosts=False), "eta_s": t.get("eta_s"),
            "size_bytes": t.get("size_bytes"), "requested_by": clean(t.get("requested_by") or "", 40),
            "since": t.get("since"), "progress": t.get("progress"), "issue": t.get("issue"),
        })
    worst = max(steps, key=lambda s: RANK[str(s["status"])])
    overall = _status(raw.get("status")) if raw.get("status") else worst["status"]
    headline = raw.get("headline") or (issues[0]["title"] if issues else
                                       "Everything is flowing" if worst["status"] == "ok" else worst["headline"])
    history = []
    for snap in raw.get("history") or []:
        if not isinstance(snap, dict) or not isinstance(snap.get("steps"), dict):
            continue
        history.append({"at": snap.get("at"), "steps": {
            k: _status(v.get("status") if isinstance(v, dict) else v) for k, v in snap["steps"].items()}})
    return {"at": raw.get("at") or now, "status": overall if overall in STATUSES else "unknown",
            "word": WORDS.get(str(overall), "Can't see"), "headline": clean(headline, 160), "steps": steps,
            "issues": issues, "titles": titles, "history": history[-160:], "source": raw.get("source") or "detect",
            "words": WORDS, "version": str(raw.get("version") or ""),
            "counts": {k: int(v) for k, v in (raw.get("counts") or {}).items() if isinstance(v, (int, float))}}


def detector(h: "Hub") -> Any:
    """The detection module (`hub.mediapipe`, class MediaPipe), when this hub has it."""
    obj = getattr(h, "mediapipe", None)
    return obj if obj is not None and hasattr(obj, "map") else None


async def _maybe(v: Any) -> Any:
    return await v if inspect.isawaitable(v) else v


async def snapshot(h: "Hub", fresh: bool = False) -> dict[str, Any]:
    d = detector(h)
    if d is not None:
        try:
            if fresh and hasattr(d, "check"):
                try:
                    await _maybe(d.check(slow=True))
                except TypeError:
                    await _maybe(d.check())
            out = await _maybe(d.map())
            if isinstance(out, dict) and out.get("steps"):
                return normalize(out)
        except Exception as exc:  # noqa: BLE001 - the thinner map still draws
            log.info("media map: detector failed: %s", type(exc).__name__)
    return normalize(fallback(h))


async def title(h: "Hub", key: str) -> dict[str, Any] | None:
    """One title's journey: the detector's own when it has one, else built from the map."""
    snap = await snapshot(h)
    d = detector(h)
    if d is not None and hasattr(d, "title"):
        try:
            got = await _maybe(d.title(key))
            if isinstance(got, dict) and got.get("journey"):
                base = journey(snap, key) or {}
                keep = ("name", "year", "kind", "poster", "note", "detail")
                out = {**base, **{k: got[k] for k in keep if got.get(k)}}
                if "poster" in out:
                    out["poster"] = page_poster(out["poster"])
                out["journey"] = _overlay(base.get("journey") or [], got["journey"])
                out["fixes"] = got.get("fixes") or base.get("fixes") or []
                return out
        except Exception as exc:  # noqa: BLE001
            log.info("media map: title failed: %s", type(exc).__name__)
    return journey(snap, key)


def _overlay(base: list[dict[str, Any]], events: list[Any]) -> list[dict[str, Any]]:
    """All seven steps from the map, with the time and words the detector recorded for each step.

    The detector keeps only the steps it saw happen, so on its own a stuck title can show one step with a tick.
    The map's statuses win; an event only adds when it happened and what was said."""
    names = {s[0]: s[1] for s in STEPS}
    seen: dict[str, dict[str, Any]] = {}
    for j in events:
        if isinstance(j, dict) and j.get("step") in STEP_IDS:
            seen[str(j["step"])] = j
    if not base:
        base = [{"step": sid, "name": names[sid], "status": "off", "note": "Not yet"} for sid in STEP_IDS]
    out = []
    for b in base:
        row = dict(b)
        j = seen.get(str(b.get("step")))
        if j is not None:
            row["at"] = j.get("at")
            note = clean(j.get("note") or "", 160)
            if note and row.get("status") != "off":
                row["note"] = note
        out.append(row)
    return out


def _svc(h: "Hub") -> dict[str, dict[str, Any]]:
    try:
        return {s["id"]: s for s in h.health()}
    except Exception:  # noqa: BLE001
        return {}


def fallback(h: "Hub") -> dict[str, Any]:
    """A map from what the hub already knows: each service up or down, and stuck downloads."""
    svc = _svc(h)

    def from_service(sid: str, ok_line: str) -> tuple[str, str]:
        s = svc.get(sid)
        if not s or not s.get("enabled"):
            return "unknown", "Not connected to the hub"
        if s.get("ok"):
            return "ok", ok_line
        return "stuck", f"Not answering: {clean(s.get('error') or 'no reply', 100)}"

    steps: dict[str, dict[str, Any]] = {}
    st, line = from_service("jellyseerr", "Taking requests")
    steps["ask"] = {"id": "ask", "status": st, "headline": line, "service": "Jellyseerr"}
    arr_ok = [from_service(a, "")[0] for a in ("radarr", "sonarr")]
    arr = "stuck" if "stuck" in arr_ok else "ok" if "ok" in arr_ok else "unknown"
    steps["find"] = {"id": "find", "status": arr, "headline": "Searching" if arr == "ok" else
                     "Radarr or Sonarr isn't answering" if arr == "stuck" else "Not connected", "service": "Prowlarr"}
    issues: list[dict[str, Any]] = []
    titles: list[dict[str, Any]] = []
    w = getattr(getattr(h, "download_watch", None), "latest", None)
    if w:
        stuck = int(w.get("stuck") or 0)
        fst = "stuck" if stuck >= 20 or w.get("client_down") else "slow" if stuck >= 5 else "ok"
        top = (w.get("reasons") or [{}])[0]
        steps["fetch"] = {"id": "fetch", "status": fst, "service": "Seedbox",
                          "headline": f"{stuck} stopped: {top.get('reason')}" if stuck else
                          f"{w.get('total', 0)} in the queue, none stopped",
                          "counts": {"waiting": int(w.get("total") or 0) - stuck, "stuck": stuck}}
        for n, g in enumerate(w.get("reasons") or []):
            iid = f"downloads-{n}"
            issues.append({"id": iid, "step": "fetch", "status": "stuck" if g["count"] >= 20 else "slow",
                           "title": f"{g['count']} downloads: {g['reason']}", "count": g["count"],
                           "why": "Radarr and Sonarr list these as stopped. Open Why? for the likely cause.",
                           "titles": g.get("titles") or [],
                           "fixes": [{"id": "downloads_recheck", "label": "Ask Radarr and Sonarr to look again",
                                      "risk": "safe"}]})
            for t in g.get("titles") or []:
                titles.append({"key": f"q:{iid}:{t}", "name": t, "step": "fetch", "status": "stuck",
                               "note": g["reason"], "issue": iid})
            steps["fetch"].setdefault("issues", []).append(iid)
    else:
        steps["fetch"] = {"id": "fetch", "status": "unknown", "headline": "Download watch hasn't read the queue yet"}
    steps["bring"] = {"id": "bring", "status": "unknown", "headline": "SeedSync isn't read by the hub yet",
                      "service": "SeedSync"}
    steps["file"] = {"id": "file", "status": arr, "service": "Radarr and Sonarr",
                     "headline": "Importing" if arr == "ok" else "Can't see imports"}
    st, line = from_service("plex", "Library answering")
    steps["library"] = {"id": "library", "status": st, "headline": line, "service": "Plex"}
    steps["watch"] = {"id": "watch", "status": "ok" if st == "ok" else "unknown", "service": "Hub",
                      "headline": "The hub can play from Plex" if st == "ok" else "Waits for Plex"}
    return {"source": "fallback", "steps": list(steps.values()), "issues": issues, "titles": titles}


def demo(now: float | None = None) -> dict[str, Any]:
    """A map of the real Dec 21-22 2026 jam, for the example view and tests."""
    now = time.time() if now is None else now
    h = 3600.0
    steps = [
        {"id": "ask", "status": "ok", "headline": "14 asked for this week", "counts": {"waiting": 3, "done_24h": 6},
         "service": "Jellyseerr"},
        {"id": "find", "status": "slow", "headline": "TorrentLeech is switched off; 2 indexers searching",
         "counts": {"waiting": 9}, "issues": ["indexer-tl"], "service": "Prowlarr"},
        {"id": "fetch", "status": "stuck", "headline": "Seedbox full: 1770 of 1770 GB",
         "counts": {"waiting": 127, "moving": 0, "stuck": 127}, "meter": {"used": 1770, "total": 1770, "unit": "GB"},
         "issues": ["seedbox-quota"], "service": "Ultra.cc qBittorrent"},
        {"id": "bring", "status": "slow", "headline": "29 finished films waiting behind one transfer",
         "counts": {"waiting": 29, "moving": 1}, "meter": {"used": 25, "total": 85, "unit": "MB/s"},
         "issues": ["seedsync-one"], "service": "SeedSync"},
        {"id": "file", "status": "slow", "headline": "149 old queue rows say importPending",
         "counts": {"waiting": 149}, "issues": ["stale-queue"], "service": "Radarr and Sonarr"},
        {"id": "library", "status": "ok", "headline": "Plex added 6 today", "counts": {"done_24h": 6},
         "service": "Plex"},
        {"id": "watch", "status": "ok", "headline": "Everything on Plex plays on the TVs", "service": "Hub"},
    ]
    issues = [
        {"id": "seedbox-quota", "step": "fetch", "status": "stuck", "title": "The seedbox is full",
         "why": "Finished torrents are never removed from the seedbox, so it reached its 1770 GB limit and 127 new "
                "downloads stopped with Quota exceeded. 140 of the finished ones are already home and on Plex.",
         "since": now - 26 * h, "count": 127, "titles": ["The Odyssey", "Wicker", "Nosferatu", "Sinners"],
         "fixes": [{"id": "seedbox_cleanup", "label": "Remove finished torrents already on Plex", "risk": "asks",
                    "confirm": "Removes 140 torrents (819 GB) that are already home and imported. Frees the seedbox."},
                   {"id": "qbit_restart_errored", "label": "Restart the stopped downloads", "risk": "safe"}]},
        {"id": "seedsync-one", "step": "bring", "status": "slow", "title": "Only one film comes home at a time",
         "why": "SeedSync is set to 1 parallel transfer, so 29 finished films wait behind one 25 MB/s copy.",
         "since": now - 9 * h, "count": 29, "titles": ["Conclave", "Anora", "Flow"],
         "fixes": [{"id": "seedsync_parallel", "label": "Bring 4 home at once", "risk": "safe"},
                   {"id": "seedsync_restart", "label": "Restart SeedSync", "risk": "safe"}]},
        {"id": "stale-queue", "step": "file", "status": "slow", "title": "Old rows clog the import queue",
         "why": "Seedbox exports are named release--hash/payload, so Radarr never matches them and rows stay at "
                "importPending after SeedSync's scan already filed the film.",
         "since": now - 50 * h, "count": 149, "titles": [],
         "fixes": [{"id": "queue_clear_stale", "label": "Clear rows whose film is already filed", "risk": "asks",
                    "confirm": "Removes 67 queue rows. The films stay on Plex; nothing is deleted from disk."}]},
        {"id": "indexer-tl", "step": "find", "status": "slow", "title": "TorrentLeech is off",
         "why": "It answered torrent limit reached, so it was switched off on Dec 20. Searches use the others.",
         "since": now - 70 * h, "count": 0, "titles": [],
         "fixes": [{"id": "indexer_enable", "label": "Turn TorrentLeech back on", "risk": "safe"}]},
    ]
    films = [("Wicker", 2026, "fetch", "stuck", "Quota exceeded", "seedbox-quota", 0.0),
             ("The Odyssey", 2026, "fetch", "stuck", "Quota exceeded", "seedbox-quota", 0.0),
             ("Nosferatu", 2024, "fetch", "stuck", "Quota exceeded", "seedbox-quota", 0.12),
             ("Sinners", 2025, "fetch", "stuck", "Quota exceeded", "seedbox-quota", 0.0),
             ("Conclave", 2024, "bring", "slow", "Waiting for a transfer slot", "seedsync-one", 0.0),
             ("Anora", 2024, "bring", "slow", "Coming home, 61%", "seedsync-one", 0.61),
             ("Flow", 2024, "bring", "slow", "Waiting for a transfer slot", "seedsync-one", 0.0),
             ("Mickey 17", 2025, "find", "moving", "Searching 2 indexers", None, None),
             ("Severance", 2025, "ask", "waiting", "Asked for by Dylan", None, None),
             ("The Brutalist", 2024, "file", "moving", "Importing", None, 0.9),
             ("Wicked", 2024, "library", "done", "Added to Plex 2 h ago", None, None),
             ("Dune: Part Two", 2024, "watch", "done", "Ready on every TV", None, None)]
    titles = [{"key": f"demo:{n}", "name": t, "year": y, "kind": "show" if t == "Severance" else "movie",
               "step": s, "status": st, "note": note, "issue": iss, "progress": p, "since": now - (n + 1) * 2 * h}
              for n, (t, y, s, st, note, iss, p) in enumerate(films)]
    history = []
    for k in range(48):
        at = now - (47 - k) * 1800
        hrs = (now - at) / h
        history.append({"at": at, "steps": {
            "ask": "ok", "find": "slow" if hrs < 70 else "ok", "fetch": "stuck" if hrs < 26 else "slow" if hrs < 30
            else "ok", "bring": "slow" if hrs < 9 else "ok", "file": "slow", "library": "ok",
            "watch": "ok" if k % 17 else "slow"}})
    return {"at": now, "source": "demo", "status": "stuck", "headline": "127 downloads stopped: the seedbox is full",
            "steps": steps, "issues": issues, "titles": titles, "history": history}


def journey(snap: dict[str, Any], key: str) -> dict[str, Any] | None:
    """One title's walk through the steps, built from the map when the detector has no journey of its own."""
    t = next((x for x in snap.get("titles") or [] if x["key"] == key), None)
    if t is None:
        return None
    at = STEP_IDS.index(t["step"])
    issue = next((i for i in snap.get("issues") or [] if i["id"] == t.get("issue")), None)
    steps = []
    for n, (sid, name, _) in enumerate(STEPS):
        if n < at:
            st, note = "ok", "Done"
        elif n == at:
            st = {"stuck": "stuck", "slow": "slow", "done": "ok"}.get(t["status"], "ok")
            note = t.get("note") or t["status"].capitalize()
            if t["status"] in ("moving", "waiting"):
                st = "now"
        else:
            st, note = "off", "Not yet"
        steps.append({"step": sid, "name": name, "status": st, "note": note})
    return {**t, "journey": steps, "fixes": (issue or {}).get("fixes") or [], "why": (issue or {}).get("why") or ""}
