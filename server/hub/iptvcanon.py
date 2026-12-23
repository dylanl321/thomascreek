"""Fold provider rows into one catalog.

Matching runs when a refresh finds new or changed rows. A request only reads
the result. A pair is joined above a high score, or when an admin already
said so. Anything less stays two titles.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
import time
from difflib import SequenceMatcher
from typing import Any

from . import gentlejson
from .iptvnorm import AUTO_MERGE, UNSURE, Parsed, logo_key, loose_key, parse, score

log = logging.getLogger("hub.iptvcanon")

KV = "tv.catalog.canonical"
KV_WRITER = "tv.catalog.canonical.writer"
KV_DIGEST = "tv.catalog.canonical.digest"
KV_AI = "tv.catalog.ai"
KV_OVERRIDES = "tv.catalog.overrides"
KV_USAGE = "tv.catalog.ai.usage"
KV_ASKED = "tv.catalog.ai.asked"
KV_AUTO = "tv.catalog.auto"  # look-alikes folded by the sure rule (`settle_sure`), newest last
AUTO_KEEP = 2000
# Bump when the matching rules change, so the next refresh compares every row again.
# 5: dated titles keep their date; crowded groups split (Nov 19 2026)
# 6: films and series are matched under the name their card shows (Nov 21 2026)
# 7: loose spellings, any short provider tag, TMDB ids across spellings, lone years, near spellings to the model
# (Dec 22 2026)
# 8: sports events keep their whole name, a leading "The" alone goes to the model, series years 2 apart split
# (Dec 23 2026)
# 9: a word in front of a bare year is the title ("Tau - 2018"); one TMDB id never holds two film years
# (Dec 23 2026)
FINGERPRINT_VERSION = 9
SAME_PROVIDER_MAX = 8


MAIN_PROVIDER = "thomas-creek"


def sources_from_catalog(doc: dict[str, Any], provider: str = "thomas-creek") -> list[dict[str, Any]]:
    """The rows already stored for one provider. This does not download anything."""
    rows = []
    for kind, bucket, ref_key in (("movie", "movies", "id"), ("series", "series", "id"), ("live", "channels", "key")):
        for row in doc.get(bucket) or []:
            if not isinstance(row, dict):
                continue
            ref = str(row.get(ref_key) or "")
            stream_id = ref.split(":")[-1]
            name = row.get("name")
            if not stream_id or not name:
                continue
            rows.append({
                "provider": provider, "kind": kind, "stream_id": stream_id, "name": name,
                "year": row.get("year"), "ref": ref, "tvg_id": row.get("epg_id"),
                "logo": row.get("logo") or row.get("cover"), "tmdb": row.get("tmdb"),
            })
    return rows


def source_key(provider: str, kind: str, stream_id: str) -> str:
    return f"{provider}|{kind}|{stream_id}"


def observe(db: Any, sources: list[dict[str, Any]], *, decisions: dict[str, bool] | None = None,
            auto: float = AUTO_MERGE) -> dict[str, Any]:
    """Fold `sources` into the saved catalog. Unchanged rows are not compared again."""
    state = _state(db)
    overrides = _overrides(db)
    cache = dict(_ai(db))
    if decisions:
        for key, same in decisions.items():
            cache[key] = bool(same)
        db.kv_set(KV_AI, cache)
    fingerprints = dict(state.get("fingerprints") or {})
    previous = dict(state.get("by_source") or {})
    items = {item["id"]: item for item in (state.get("items") or []) if isinstance(item, dict) and item.get("id")}
    changed = False
    fresh: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in sources:
        row = _source(raw)
        if row is None:
            continue
        seen.add(row["key"])
        fp = _fingerprint(row)
        if fingerprints.get(row["key"]) == fp and row["key"] in previous:
            continue
        fingerprints[row["key"]] = fp
        fresh.append(row)
        changed = True
    if not changed and set(previous) == seen:
        return _public(list(items.values()))
    # Drop sources that disappeared.
    for key in list(previous):
        if key not in seen:
            _detach(items, previous, key)
            fingerprints.pop(key, None)
            changed = True
    existing = _rows_from_items(items)
    by_key = {row["key"]: row for row in existing}
    for row in fresh:
        by_key[row["key"]] = row
    forced = set()
    fresh_keys = {row["key"] for row in fresh}
    for bundle in overrides.get("merge") or []:
        if isinstance(bundle, list) and any(key in fresh_keys for key in bundle):
            forced.update(bundle)
    groups, unsure_rows = _group(list(by_key.values()), fresh, previous, cache, overrides, auto, forced)
    groups = _glue(groups, overrides)
    for group in groups:
        for row in group:
            _detach(items, previous, row["key"])
    # Bigger groups first: when providers share a TMDB id between films, the title most copies agree on keeps it.
    for group in sorted(groups, key=len, reverse=True):
        _place(group, items, previous, overrides)
    items = {item_id: item for item_id, item in items.items() if item.get("sources")}
    new_ids = {row["id"] for row in unsure_rows}
    kept = [row for row in state.get("unsure") or [] if isinstance(row, dict) and row.get("id") not in new_ids]
    state = {
        "items": [item for item in items.values() if item.get("id") != "__unsure__"],
        "by_source": previous,
        "fingerprints": fingerprints,
        "unsure": _open_pairs(unsure_rows + kept, items, previous, cache)[:500],
        "by_tmdb": _tmdb_index(list(by_key.values()), previous),
    }
    _put_state(db, state)
    return _public(state["items"])


def search(db: Any, q: str = "", kind: str | None = None, *, last_built: bool = False) -> dict[str, Any]:
    """`last_built`: read the last index built (`peek`) instead of rebuilding after each write of the state, for a
    caller that runs often and can show a list a few minutes old (Explore)."""
    needle = q.strip().casefold()
    items = []
    found = (settled(db) if last_built else None) or index(db)
    for item in _public(found.items)["items"]:  # the cached read: the state is several MB of JSON
        if kind and item.get("kind") != kind:
            continue
        if needle and needle not in str(item.get("title") or "").casefold() and not any(
                needle in str(source.get("name") or "").casefold() for source in item.get("sources") or []):
            continue
        items.append(item)
    items.sort(key=lambda item: (str(item.get("title") or "").casefold(), item["id"]))
    return {"items": items}


_COPIES: dict[int, tuple[Any, dict[str, Any]]] = {}


def copies(db: Any) -> dict[str, Any]:
    """Movies and series the provider lists more than once, best copy first.

    A TV shows one row per title and plays it through the hub. Titles with one copy are left out.
    Read from the last index built (`recent`), and worked out once per index: each TV asks every few minutes, and
    reading the several-MB state again after the title matcher saved it held the hub still 10 to 14 s while a TV
    was on (Nov 21 2026, /v1/ping/stalls)."""
    found = recent(db)
    memo = _COPIES.get(id(db))
    if memo is not None and memo[0] is found:
        return memo[1]
    body = _copies(found)
    _COPIES[id(db)] = (found, body)
    return body


def _copies(found: Any) -> dict[str, Any]:
    groups = []
    for item in found.items:
        if item.get("kind") not in ("movie", "series") or item.get("season") is not None:
            continue
        sources = sorted(item.get("sources") or [], key=lambda source: _quality_rank(source.get("quality")))
        refs = list(dict.fromkeys(str(source.get("ref")) for source in sources if source.get("ref")))
        if len(refs) > 1:
            groups.append({"id": item["id"], "refs": refs})
    groups.sort(key=lambda group: group["id"])
    version = hashlib.sha256(json.dumps(groups, sort_keys=True).encode()).hexdigest()[:12]
    return {"version": version, "groups": groups}


def unsure(db: Any, limit: int | None = 20) -> dict[str, Any]:
    """Pairs still waiting for an answer. A pair already folded, kept apart or gone is left out. Read from the
    cached index: parsing the several-MB state here, twice per call, held the interpreter lock 3 to 4 s while the
    matcher ran (Nov 20 2026)."""
    found = index(db)
    rows = _open_pairs(list(found.unsure), found.by_id, found.by_source, _ai(db))
    return {"unsure": rows[:limit] if limit else rows, "total": len(rows)}


def fold_stats(db: Any) -> dict[str, int]:
    """How many copies the AI (or an earlier admin answer) merged, and how many look-alikes it kept apart."""
    merged = sum(max(0, len(bundle) - 1) for bundle in _overrides(db).get("merge") or [] if isinstance(bundle, list))
    apart = sum(1 for same in _ai(db).values() if same is False)
    return {"merged": merged, "apart": apart}


def keep_apart(db: Any, pair_id: str) -> bool:
    """An admin said the pair are different titles. It is not asked about again."""
    if not pair_id:
        return False
    cache = dict(_ai(db))
    cache[pair_id] = False
    db.kv_set(KV_AI, cache)
    state = _state(db)
    state["unsure"] = [row for row in state.get("unsure") or [] if isinstance(row, dict) and row.get("id") != pair_id]
    _put_state(db, state)
    return True


def _open_pairs(rows: list[Any], items: dict[str, dict[str, Any]], by_source: dict[str, str],
                cache: dict[str, Any]) -> list[dict[str, Any]]:
    out, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or row.get("id") in seen or row.get("id") in cache:
            continue
        left = by_source.get(str(row.get("left_key") or "")) or row.get("left")
        right = by_source.get(str(row.get("right_key") or "")) or row.get("right")
        if left not in items or right not in items or left == right:
            continue
        seen.add(row["id"])
        out.append({**row, "left": left, "right": right})
    return out


def merge(db: Any, ids: list[str]) -> dict[str, Any]:
    items = {item["id"]: item for item in _items(db)}
    overrides = _overrides(db)
    keep = _merge_into(items, overrides, ids)
    if keep is None:
        return {}
    _save_items(db, list(items.values()), overrides)
    return {"ok": True, "id": keep}


def _merge_into(items: dict[str, dict[str, Any]], overrides: dict[str, Any], ids: list[str]) -> str | None:
    """Folds these titles into the first one, in `items` and `overrides` (saved by the caller). The kept id."""
    chosen = [items[item_id] for item_id in ids if item_id in items]
    if len(chosen) < 2:
        return None
    keep = chosen[0]
    keys = []
    for other in chosen:
        for source in other.get("sources") or []:
            keys.append(source_key(source["provider"], keep.get("kind") or "live", source["stream_id"]))
    for other in chosen[1:]:
        keep["sources"] = _dedupe_sources(list(keep.get("sources") or []) + list(other.get("sources") or []))
        items.pop(other["id"], None)
    items[keep["id"]] = keep
    merges = list(overrides.get("merge") or [])
    bundle = sorted(set(keys))
    if bundle not in merges:
        merges.append(bundle)
    overrides["merge"] = merges
    return str(keep["id"])


def _apply(db: Any, batch: list[dict[str, Any]], decisions: dict[str, Any]) -> tuple[int, int]:
    """The model's answers for one batch, read and saved once (folded, kept apart). Before, each answer read and
    wrote the whole several-MB state, about 50 times a batch, on the event loop (Nov 19 2026)."""
    state = _state(db)  # read once: the items and the waiting pairs come from the same parse
    items = {item["id"]: item for item in state.get("items") or []
             if isinstance(item, dict) and item.get("id") and item["id"] != "__unsure__"}
    overrides = _overrides(db)
    cache = dict(_ai(db))
    folded = apart = 0
    apart_ids: set[str] = set()
    for row in batch:
        same = decisions.get(row["id"])
        if same is True and _merge_into(items, overrides, [row["left_id"], row["right_id"]]):
            folded += 1
        elif same is False and row.get("id"):
            cache[row["id"]] = False
            apart_ids.add(row["id"])
            apart += 1
    if apart_ids:
        db.kv_set(KV_AI, cache)
    if folded or apart_ids:
        state["unsure"] = [r for r in state.get("unsure") or [] if isinstance(r, dict) and r.get("id") not in apart_ids]
        _save_items(db, list(items.values()), overrides, state=state)
    return folded, apart


def split(db: Any, item_id: str, provider: str, stream_id: str) -> dict[str, Any]:
    items = {item["id"]: item for item in _items(db)}
    item = items.get(item_id)
    if item is None:
        return {}
    kind = item.get("kind") or "live"
    key = source_key(provider, str(kind), stream_id)
    kept = [source for source in item.get("sources") or [] if source_key(source["provider"], str(kind), source["stream_id"]) != key]
    moving = [source for source in item.get("sources") or [] if source_key(source["provider"], str(kind), source["stream_id"]) == key]
    if not moving:
        return {}
    item["sources"] = kept
    new_id = "can_" + hashlib.sha256(f"split|{key}".encode()).hexdigest()[:16]
    items[new_id] = {**item, "id": new_id, "sources": moving, "title": moving[0].get("name") or item.get("title")}
    if not kept:
        items.pop(item_id, None)
    overrides = _overrides(db)
    splits = list(overrides.get("split") or [])
    if key not in splits:
        splits.append(key)
    overrides["split"] = splits
    kept_merges = []
    for bundle in overrides.get("merge") or []:
        if not isinstance(bundle, list):
            continue
        rest = [item for item in bundle if item != key]
        if len(rest) >= 2:
            kept_merges.append(rest)
    overrides["merge"] = kept_merges
    _save_items(db, list(items.values()), overrides)
    return {"ok": True, "id": new_id}


def playable(db: Any, *, kind: str, title: str, year: int | None = None, tmdb: str | None = None) -> dict[str, Any] | None:
    """The best source for a title, or nothing when the catalog has not folded it in."""
    want = "series" if kind == "series" else "movie"
    found = index(db)
    best = None
    if tmdb:
        item_id = found.by_tmdb.get(f"{want}:{tmdb}")
        best = found.by_id.get(item_id) if item_id else None
    if best is None:
        key = parse(title, year, titles=True).key
        best = next((item for item in found.by_title(want, key) if year is None or item.get("year") in (None, year)), None)
    if best is None:
        return None
    # The ref opens the title's page, which the main provider's catalog has, so its copy comes first; other
    # providers' copies are still used when the canonical id is tuned.
    sources = list(best.get("sources") or [])
    sources.sort(key=lambda source: (source.get("provider") != MAIN_PROVIDER, _quality_rank(source.get("quality"))))
    chosen = sources[0] if sources else None
    if chosen is None:
        return None
    return {"canonical_id": best["id"], "ref": chosen.get("ref"), "provider": chosen.get("provider")}


class Index:
    """The folded catalog for reading, built once per change of the saved state. The state holds every title in
    the house (tens of thousands, several MB of JSON): reading and scanning it on every play and every search result
    took seconds per request and timed out phone search. Readers must not change what it returns."""

    def __init__(self, state: dict[str, Any]) -> None:
        self.items = [item for item in (state.get("items") or [])
                      if isinstance(item, dict) and item.get("id") and item["id"] != "__unsure__"]
        self.by_id = {item["id"]: item for item in self.items}
        self.by_tmdb = {str(k): str(v) for k, v in (state.get("by_tmdb") or {}).items()} \
            if isinstance(state.get("by_tmdb"), dict) else {}
        self.by_source: dict[str, str] = dict(state.get("by_source") or {}) \
            if isinstance(state.get("by_source"), dict) else {}
        self.by_ref: dict[str, dict[str, Any]] = {}
        for item in self.items:
            for source in item.get("sources") or []:
                if isinstance(source, dict) and source.get("ref"):
                    self.by_ref.setdefault(str(source["ref"]), item)
        self.unsure: list[dict[str, Any]] = [row for row in (state.get("unsure") or []) if isinstance(row, dict)]
        self._titles: dict[tuple[str, str], list[dict[str, Any]]] | None = None

    def by_title(self, kind: str, key: str) -> list[dict[str, Any]]:
        """Titles of this kind whose cleaned name has this key, in saved order. Parsed once, on first use."""
        if self._titles is None:
            titles: dict[tuple[str, str], list[dict[str, Any]]] = {}
            for item in self.items:
                if item.get("kind") in ("movie", "series"):
                    parsed = parse(str(item.get("title") or ""), titles=True).loose
                    titles.setdefault((str(item["kind"]), parsed), []).append(item)
            self._titles = titles
        return self._titles.get((kind, loose_key(key))) or []


_INDEX: dict[int, tuple[Any, Index]] = {}


def _stamp(db: Any) -> Any:
    """When the state was last written. Only `updated_at` (microseconds) is read: `length(value)` made SQLite read
    every page of the several-MB state on every call, several times per play (Nov 19 2026)."""
    if hasattr(db, "kv_stamp") and hasattr(db, "one"):
        try:
            stamp = db.kv_stamp(KV)  # its own small table: see hub/db.py hub_kv_stamps
        except Exception:  # noqa: BLE001 - a fake or closed database just means no cache
            return None
        return (float(stamp),) if stamp is not None else ("none",)
    return None


def _size(db: Any) -> int:
    """The saved state's size; read only when no index was built yet (it scans the whole value)."""
    try:
        row = db.one("SELECT length(value) AS size FROM hub_kv WHERE key=?", [KV])
    except Exception:  # noqa: BLE001
        return 0
    return int(row["size"]) if row else 0


def index(db: Any) -> Index:
    """`Index` of the saved state, rebuilt only when the state was written again (its stamp changes).

    One build at a time: a caller that finds another thread building waits for it and takes its index instead
    of parsing the several-MB state beside it. Three parses at once (the matcher, the background refresh and the
    title build) starved plays of the interpreter lock for 2 to 4 s (Nov 20 2026)."""
    stamp = _stamp(db)
    cached = _INDEX.get(id(db))
    if cached is not None and stamp is not None and cached[0] == stamp:
        return cached[1]
    with _parse_lock(db):
        stamp = _stamp(db)
        cached = _INDEX.get(id(db))
        if cached is not None and stamp is not None and cached[0] == stamp:
            return cached[1]  # another thread built it while this one waited
        started = time.perf_counter()
        why = "first" if cached is None else "written" if cached[0] != stamp else "no stamp"
        built = Index(_state_gently(db))
        _INDEX[id(db)] = (stamp, built)
        _BUILT_AT[id(db)] = time.monotonic()
        gentlejson.settle(_size(db) if len(built.items) > 5000 else 0)
        took = time.perf_counter() - started
        _count_build(took, why, stamp)
        if took > 1:
            log.info("iptvcanon: read %d folded titles in %.1f s", len(built.items), took)
        return built


# Index builds since the hub started (read on /v1/ping/timings `canon`): each one parses the several-MB state while
# holding the interpreter lock in turns, so how often and how long they run tells what the next stall is.
BUILDS: dict[str, Any] = {"n": 0, "max_ms": 0.0, "last_ms": 0.0, "last_at": 0.0}


_RECENT_BUILDS: list[dict[str, Any]] = []


def _count_build(took_s: float, why: str = "", stamp: Any = None) -> None:
    ms = round(took_s * 1000, 1)
    BUILDS["n"] += 1
    BUILDS["last_ms"] = ms
    BUILDS["max_ms"] = max(BUILDS["max_ms"], ms)
    BUILDS["last_at"] = round(time.time())
    # Why each build ran, and when the state it read was written (Nov 22 2026: rebuilds every 30 min with no
    # provider read; the writer wasn't known).
    written = stamp[0] if isinstance(stamp, tuple) and stamp and isinstance(stamp[0], float) else None
    _RECENT_BUILDS.append({"at": BUILDS["last_at"], "ms": ms, "why": why, "thread": threading.current_thread().name,
                           "written_at": round(written or 0)})
    del _RECENT_BUILDS[:-10]


def tally(db: Any = None) -> dict[str, Any]:
    import os

    out: dict[str, Any] = {**BUILDS, "builds": list(_RECENT_BUILDS), "pid": os.getpid()}
    if db is not None and hasattr(db, "kv_get"):
        try:
            out["writer"] = db.kv_get(KV_WRITER)
        except Exception:  # noqa: BLE001 - the page still answers
            pass
    return out


_PARSE_LOCKS: dict[int, threading.Lock] = {}
_PARSE_LOCKS_GUARD = threading.Lock()


def _parse_lock(db: Any) -> threading.Lock:
    with _PARSE_LOCKS_GUARD:
        return _PARSE_LOCKS.setdefault(id(db), threading.Lock())


def _remember(db: Any, state: dict[str, Any]) -> None:
    """After the hub itself saved the state, index what it saved instead of parsing it back: the matcher saved
    after each batch of model answers, and each save made the next reader parse several MB again (Nov 20 2026).
    Called with the write lock held, so the stamp read here is this write's own. Writers build `state` fresh and
    drop it after saving; the index readers never change what it holds."""
    stamp = _stamp(db)
    if stamp is None:
        return
    _INDEX[id(db)] = (stamp, Index(state))
    _BUILT_AT[id(db)] = time.monotonic()


def recent(db: Any) -> Index:
    """`index`, but a call after the state was written gets the last index at once and the rebuild runs in a
    worker. The live lineup and every play read this: rebuilding inline after each fold or batch of model answers
    parsed several MB while holding the interpreter lock, and lineups took 8 to 10 s from abroad (Nov 19 2026).
    Folded ids change slowly; the first call after a start still builds."""
    stamp = _stamp(db)
    cached = _INDEX.get(id(db))
    if cached is None or stamp is None:
        return index(db)
    if cached[0] != stamp and time.monotonic() - _BUILT_AT.get(id(db), 0.0) >= REFRESH_EVERY_S:
        with _BUILD_LOCK:
            start = id(db) not in _REFRESHING
            if start:
                _REFRESHING.add(id(db))
        if start:
            threading.Thread(target=_refresh, args=(db,), name="iptvcanon-refresh", daemon=True).start()
    return cached[1]


_REFRESHING: set[int] = set()
_BUILT_AT: dict[int, float] = {}
# `recent` rebuilds at most this often. The provider lists are folded again every few minutes (event channels
# rename themselves), and each rebuild reads the whole state; folded ids change slowly (Nov 20 2026).
REFRESH_EVERY_S = 300.0


def _refresh(db: Any) -> None:
    try:
        index(db)
        copies(db)  # worked out here, so the first TV after the rebuild doesn't pay for it (3 s live, Nov 21 2026)
    except Exception:  # noqa: BLE001 - the last index keeps answering
        log.exception("iptvcanon: refresh failed")
    finally:
        with _BUILD_LOCK:
            _REFRESHING.discard(id(db))


# A state this small is indexed on the spot; a bigger one (the live house: several MB) in the background.
SMALL_STATE = 2_000_000
SMALL_ITEMS = 5_000  # a titled index this big marks the house as big: later rebuilds run in the background
_BUILDING: set[int] = set()
_BIG: dict[int, Any] = {}  # dbs whose saved state was found big once (the db is kept so a reused id never matches)
_BUILD_LOCK = threading.Lock()


def peek(db: Any) -> Index | None:
    """The index with its title map, without making the caller wait for a rebuild of a big catalog: the last one
    with titles built (even if the state changed since), or None before the first. A rebuild then runs in the
    background. Search uses this to add `canonical_id`, which the apps treat as optional (Nov 19 2026: rebuilding
    inside search took 27 to 47 s on the live hub and timed the phone out).

    Only an index whose titles are already parsed is handed back: plays and copies build the index without them,
    and handing that one back made the search parse every title itself (2.2 to 2.5 s per search, Nov 19 2026)."""
    stamp = _stamp(db)
    cached = _INDEX.get(id(db))
    if cached is not None and stamp is not None and cached[0] == stamp and cached[1]._titles is not None:
        _TITLED[id(db)] = (db, cached[1])
        return cached[1]
    titled = _TITLED.get(id(db))
    last = titled[1] if titled is not None and titled[0] is db else None
    # A house known to be big skips the size check: `length(value)` reads the whole several-MB state, and the
    # state is written often enough that this ran on most searches (0.6 to 0.9 s, Nov 19 2026).
    # So does one whose state was already found big: until the first title map is ready (a minute or so after a
    # start) every search read the size again, 490 ms each on the live hub (Dec 6 2026).
    big = (last is not None and len(last.items) >= SMALL_ITEMS) or _BIG.get(id(db)) is db
    size = SMALL_STATE if big else (_size(db) if hasattr(db, "one") else 0)
    if size >= SMALL_STATE:
        _BIG[id(db)] = db
    if size < SMALL_STATE:
        found = index(db)
        found.by_title("movie", "")
        _TITLED[id(db)] = (db, found)
        return found
    built_at = _TITLED_AT.get(id(db))
    if last is not None and built_at is not None and time.monotonic() - built_at < REBUILD_EVERY_S:
        # The state is written often (each fold and each batch of model answers). Rebuilding the title map
        # after every write parsed several MB while holding the interpreter lock, which held the search itself
        # for about 1 s each time (Nov 19 2026). Canonical ids are optional and change slowly: once in a while.
        return last
    with _BUILD_LOCK:
        start = id(db) not in _BUILDING
        if start:
            _BUILDING.add(id(db))
    if start:
        threading.Thread(target=_build, args=(db,), name="iptvcanon-index", daemon=True).start()
    return last


def settled(db: Any, wait_s: float = 180.0) -> Index | None:
    """`peek`, waiting (in the caller's worker thread, never on the loop) for the first background build instead
    of building a second copy beside it: two parses at once after a start starved the hub's loop for 20 s
    (Nov 19 2026). None if no index is ready within `wait_s`."""
    deadline = time.monotonic() + wait_s
    found = peek(db)
    while found is None and time.monotonic() < deadline:
        time.sleep(0.5)
        titled = _TITLED.get(id(db))
        found = titled[1] if titled is not None and titled[0] is db else None
        with _BUILD_LOCK:
            idle = id(db) not in _BUILDING
        if found is None and idle:
            found = peek(db)  # the build failed or never started: start one (or build a small house inline)
    return found


_TITLED: dict[int, tuple[Any, Index]] = {}  # (db, index): the db is kept so a reused id never matches
_TITLED_AT: dict[int, float] = {}  # when that index was built (monotonic)
REBUILD_EVERY_S = 300.0


def _build(db: Any) -> None:
    try:
        started = time.perf_counter()
        found = index(db)
        found.by_title("movie", "")
        _TITLED[id(db)] = (db, found)
        _TITLED_AT[id(db)] = time.monotonic()
        copies(db)
        log.info("iptvcanon: title index ready in %.1f s", time.perf_counter() - started)
    except Exception:  # noqa: BLE001 - search then simply goes without canonical ids
        log.exception("iptvcanon: title index failed")
    finally:
        with _BUILD_LOCK:
            _BUILDING.discard(id(db))


_INFO_FIELDS = ("name", "year", "category", "genre", "rating", "tmdb", "plot", "duration_s")


def ai_payload(pairs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the model is allowed to see: titles, years and the provider's own description. No logos or links."""
    safe = []
    for pair in pairs:
        row = {
            "id": pair["id"],
            "kind": pair["kind"],
            "left": pair["left"],
            "right": pair["right"],
            "left_year": pair.get("left_year"),
            "right_year": pair.get("right_year"),
        }
        for side in ("left_info", "right_info"):
            copies = []
            for info in pair.get(side) or []:
                if isinstance(info, dict):
                    copies.append({k: info[k] for k in _INFO_FIELDS if info.get(k) not in (None, "")})
            if copies:
                row[side] = copies[:3]
        if "same_provider" in pair:
            row["same_provider"] = bool(pair["same_provider"])
        safe.append(row)
    return safe


SYSTEM = (
    "You decide whether two entries in an IPTV provider's catalog are the same movie, show, or channel. "
    "Each pair has the cleaned titles, years, and left_info/right_info: the provider's raw names, year, category, "
    "genre, rating, TMDB id, plot and running time for each copy, when known. Use all of it. "
    "same is true when they are the same work: the same film in another quality, language category or folder, "
    "under its title in another language, spelled differently, or dated a year apart by two providers counts as "
    "the same. same is false for remakes, reboots, sequels and other parts of a series, years more than one apart, "
    "different TMDB ids, or a different plot. Use null when the information can't tell them apart. "
    "Reply with JSON only: {\"decisions\":[{\"id\":\"...\",\"same\":true}]}."
)


async def ask_model(hub: Any, pairs: list[dict[str, Any]]) -> dict[str, bool]:
    """Ask the cheap model about pairs the rules would not decide. A miss leaves them apart."""
    if not pairs:
        return {}
    secret = hub.config.assistant.key_secret
    key = hub.vault.get(secret) if hub.vault.has(secret) else None
    if not key:
        return {}
    cap = int(getattr(hub.config, "iptv_match", None).daily_tokens if getattr(hub.config, "iptv_match", None) else 20000)
    used = _used_today(hub.db)
    if used >= cap:
        log.info("catalog match: daily token cap reached")
        return {}
    from . import aiusage

    if aiusage.blocked(hub, "catalog_match"):
        return {}
    model = getattr(getattr(hub.config, "iptv_match", None), "model", None) or "claude-haiku-5-5"
    try:
        import anthropic
        client = anthropic.AsyncAnthropic(api_key=str(key), max_retries=1, timeout=60)
        response = await client.messages.create(
            model=model, max_tokens=2000, system=SYSTEM,
            messages=[{"role": "user", "content": json.dumps(ai_payload(pairs))}],
        )
    except Exception as exc:  # noqa: BLE001
        log.info("catalog match: %s", type(exc).__name__)
        return {}
    tokens = int(getattr(getattr(response, "usage", None), "input_tokens", 0) or 0)
    tokens += int(getattr(getattr(response, "usage", None), "output_tokens", 0) or 0)
    _add_usage(hub.db, tokens)
    aiusage.record(hub, "catalog_match", model=getattr(response, "model", None) or model,
                   usage=getattr(response, "usage", None), trigger=f"pairs:{len(pairs)}")
    text = "".join(getattr(block, "text", "") for block in response.content)
    return _read_decisions(text)


ASK_AGAIN_S = 7 * 86400
BATCH = 25


async def settle(hub: Any, *, ask: Any = None, now: float | None = None, force: bool = False) -> dict[str, int]:
    """Ask the model about the waiting pairs, then fold the ones it calls the same and keep apart the rest.
    A pair it can't tell stays on the admin page, and isn't asked about again for a week."""
    db = hub.db
    now = time.time() if now is None else now
    ask = ask or ask_model
    raw = db.kv_get(KV_ASKED)
    asked = {k: v for k, v in raw.items() if now - float(v or 0) < ASK_AGAIN_S} if isinstance(raw, dict) else {}
    # The reading and writing of the state runs off the event loop (several MB of JSON each way).
    await asyncio.to_thread(settle_sure, db, now=now)  # the sure ones first: the model isn't asked about them
    pending = (await asyncio.to_thread(unsure, db, None))["unsure"]
    waiting = [row for row in pending if force or row["id"] not in asked]
    folded = apart = 0
    catalog = getattr(hub, "tv_catalog", None)
    for start in range(0, len(waiting), BATCH):
        batch = await asyncio.to_thread(_with_contexts, db, catalog, waiting[start:start + BATCH])
        decisions = await ask(hub, batch)
        for row in batch:
            asked[row["id"]] = now
        db.kv_set(KV_ASKED, asked)
        if not decisions:
            if _used_today(db) >= _cap(hub):
                break
            continue
        got = await asyncio.to_thread(_apply, db, batch, decisions)
        folded += got[0]
        apart += got[1]
    if folded or apart:
        log.info("catalog match: model folded %d, kept apart %d", folded, apart)
    left = (await asyncio.to_thread(unsure, db, None))["unsure"]
    return {"folded": folded, "apart": apart, "left": len(left)}


def _sure_pair(left: dict[str, Any], right: dict[str, Any], tmdb_of: dict[str, set[str]]) -> bool:
    """Two waiting titles that are certainly one (Dec 23 2026, Dylan: "some sources have multiple copies that we need
    to combine"): the same kind (not a channel or an episode), the same spelling once spelling differences are set
    aside, the same known year, the same country and variant, and no two different TMDB ids. Anything less stays
    with the model and the admin's Combine button."""
    kind = left.get("kind")
    if kind not in ("movie", "series") or kind != right.get("kind"):
        return False
    if left.get("season") is not None or right.get("season") is not None:
        return False
    if not isinstance(left.get("year"), int) or left.get("year") != right.get("year"):
        return False
    if (left.get("region") or None) != (right.get("region") or None):
        return False
    if (left.get("variant") or None) != (right.get("variant") or None):
        return False
    a = parse(str(left.get("title") or ""), titles=True).loose
    b = parse(str(right.get("title") or ""), titles=True).loose
    if not a or a != b:
        return False
    ids_a, ids_b = tmdb_of.get(str(left["id"]), set()), tmdb_of.get(str(right["id"]), set())
    return not (ids_a and ids_b and not ids_a & ids_b)


def settle_sure(db: Any, *, now: float | None = None) -> int:
    """Fold the waiting look-alikes the sure rule (`_sure_pair`) calls one title, before the model is asked: a
    library this size has too many to press Combine on one by one, and without a model key they waited forever.
    Each fold is an admin-style merge override (nothing deleted; Separate on the Playlists page undoes it) and is
    recorded in `KV_AUTO` with its reason. The pairs are judged from the cached index; the saved state is read and
    written once, only when something folds. Blocking: call it in a worker thread. The number folded."""
    found = index(db)
    cache = _ai(db)
    tmdb_of: dict[str, set[str]] = {}
    for key, item_id in found.by_tmdb.items():
        tmdb_of.setdefault(str(item_id), set()).add(str(key).split(":", 1)[-1].lower())
    apart = set(_overrides(db).get("split") or [])  # copies an admin separated: never folded back by a rule
    sure = [row for row in _open_pairs(list(found.unsure), found.by_id, found.by_source, cache)
            if row.get("left_key") not in apart and row.get("right_key") not in apart
            and _sure_pair(found.by_id[row["left"]], found.by_id[row["right"]], tmdb_of)]
    if not sure:
        return 0
    state = _state(db)
    items = {item["id"]: item for item in state.get("items") or []
             if isinstance(item, dict) and item.get("id") and item["id"] != "__unsure__"}
    overrides = _overrides(db)
    record = list(db.kv_get(KV_AUTO) or [])
    at = time.time() if now is None else now
    folded = 0
    done: set[str] = set()
    where: dict[str, str] = {}  # a title folded away in this run -> the one that took it
    for row in sure:
        left_id, right_id = row["left"], row["right"]
        while left_id in where:
            left_id = where[left_id]
        while right_id in where:
            right_id = where[right_id]
        left, right = items.get(left_id), items.get(right_id)
        if not left or not right or left is right:
            continue
        keep, other = (left, right) if len(left.get("sources") or []) >= len(right.get("sources") or []) else (
            right, left)
        title, year, copies, other_id = keep.get("title"), keep.get("year"), len(other.get("sources") or []), \
            str(other["id"])
        if _merge_into(items, overrides, [str(keep["id"]), other_id]) is None:
            continue
        where[other_id] = str(keep["id"])
        done.add(str(row["id"]))
        folded += 1
        record.append({"at": at, "pair": row["id"], "keep": keep["id"], "other": other_id, "title": title,
                       "year": year, "copies": copies, "why": "same name and year"})
    if not folded:
        return 0
    state["unsure"] = [r for r in state.get("unsure") or [] if isinstance(r, dict) and r.get("id") not in done]
    _save_items(db, list(items.values()), overrides, state=state)
    db.kv_set(KV_AUTO, record[-AUTO_KEEP:])
    log.info("catalog match: sure rule folded %d look-alikes", folded)
    return folded


def auto_stats(db: Any) -> dict[str, Any]:
    """For the Playlists page: how many look-alikes the sure rule folded (with the latest few), and how many pairs
    still wait for the model or an admin (from the last index built; None before the first)."""
    record = [r for r in db.kv_get(KV_AUTO) or [] if isinstance(r, dict)]
    found = peek(db)
    left = None
    if found is not None:
        left = len(_open_pairs(list(found.unsure), found.by_id, found.by_source, _ai(db)))
    return {"auto": len(record), "latest": record[-5:][::-1], "left": left}


def _cap(hub: Any) -> int:
    cfg = getattr(hub.config, "iptv_match", None)
    return int(cfg.daily_tokens) if cfg else 20000


def _with_contexts(db: Any, catalog: Any, batch: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`_with_context` for a batch, reading the folded titles and the catalog once. Each pair used to parse the
    whole several-MB state and rebuild the catalog maps: 25 parses a batch, each holding the interpreter lock for
    seconds (Nov 20 2026)."""
    items = index(db).by_id
    doc = catalog.load() if catalog is not None else {}
    details = catalog._details() if catalog is not None and hasattr(catalog, "_details") else {}
    maps: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    out = []
    for row in batch:
        bucket = _catalog_bucket(row)
        if bucket not in maps:
            ref_key = "key" if bucket == "channels" else "id"
            maps[bucket] = ({str(r.get(ref_key)): r for r in doc.get(bucket) or [] if isinstance(r, dict)},
                            (details.get(bucket) or {}) if isinstance(details, dict) else {})
        out.append(_context(items, *maps[bucket], row))
    return out


def _catalog_bucket(row: dict[str, Any]) -> str:
    return "series" if row.get("kind") == "series" else "movies" if row.get("kind") == "movie" else "channels"


def _with_context(db: Any, catalog: Any, row: dict[str, Any]) -> dict[str, Any]:
    return _with_contexts(db, catalog, [row])[0]


def _context(items: dict[str, dict[str, Any]], rows: dict[str, Any], more: dict[str, Any],
             row: dict[str, Any]) -> dict[str, Any]:

    def info(item_id: str) -> tuple[list[dict[str, Any]], set[str]]:
        out, providers = [], set()
        for source in (items.get(item_id) or {}).get("sources") or []:
            providers.add(str(source.get("provider")))
            ref = str(source.get("ref") or "")
            base = rows.get(ref) or {}
            extra = more.get(ref) if isinstance(more.get(ref), dict) else {}
            plot = extra.get("plot")
            out.append({
                "name": source.get("name") or base.get("name"), "year": base.get("year") or extra.get("year"),
                "category": base.get("category"), "genre": base.get("genre") or extra.get("genre"),
                "rating": base.get("rating"), "tmdb": base.get("tmdb"),
                "plot": str(plot)[:240] if plot else None, "duration_s": extra.get("duration_s"),
            })
        return out, providers

    left, left_p = info(row["left"])
    right, right_p = info(row["right"])
    return {**row, "left": row.get("title"), "right": row.get("other"), "left_id": row["left"], "right_id": row["right"],
            "left_info": left, "right_info": right, "same_provider": bool(left_p & right_p)}


def _rows_from_items(items: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for item in items.values():
        if not isinstance(item, dict) or item.get("id") in (None, "__unsure__"):
            continue
        for source in item.get("sources") or []:
            row = _source({**source, "kind": item.get("kind"), "year": item.get("year")})
            if row is not None:
                rows.append(row)
    return rows


def _group(rows: list[dict[str, Any]], fresh: list[dict[str, Any]], previous: dict[str, str],
           cache: dict[str, Any], overrides: dict[str, Any], auto: float,
           forced: set[str] | None = None) -> tuple[list[list[dict[str, Any]]], list[dict[str, Any]]]:
    """Rows that are one title, grouped. Only the buckets (kind and loose spelling, `_bucket`) a fresh row touches are
    looked at, plus rows that share a TMDB or IMDb id with them. Inside that set:

    - two rows of one bucket are scored (`iptvnorm.score`): above `auto`, or already answered "same", they are one;
      between UNSURE and `auto` they wait for the model;
    - rows of different buckets that carry the same TMDB or IMDb id and agree on the year are one (Dec 22 2026: a
      film spelled "Spider-Man" by one provider and "Spiderman" or "El Hombre Araña" by another never met);
    - a copy without a year joins the copies of its bucket when they all name one year;
    - near spellings across buckets (`_near`) wait for the model, or join on its earlier "same";
    - two rows with different TMDB ids never end up in one title (`_split_ids`)."""
    fresh_keys = {row["key"] for row in fresh}
    splits = set(overrides.get("split") or [])
    held = forced or set()
    touched = {_bucket(row) for row in fresh}
    ids_of = {_hard_id(row, field) for row in fresh for field in ("tmdb", "imdb")} - {None}
    near = {_near_block(row) for row in fresh} - {None}
    picked = [row for row in rows if _bucket(row) in touched or row["key"] in fresh_keys or row["key"] in held
              or any(_hard_id(row, field) in ids_of for field in ("tmdb", "imdb")) or _near_block(row) in near]
    picked = [row for row in picked if row["key"] not in splits]
    parent = list(range(len(picked)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(i: int, j: int) -> None:
        parent[find(j)] = find(i)

    unsure_rows: list[dict[str, Any]] = []

    def wait(left: dict[str, Any], right: dict[str, Any], value: float, pair_id: str) -> None:
        unsure_rows.append({
            "id": pair_id, "left_key": left["key"], "right_key": right["key"],
            "title": left["parsed"].display, "other": right["parsed"].display,
            "score": round(value, 2), "kind": left["kind"],
            "left_year": left["parsed"].year, "right_year": right["parsed"].year,
        })

    buckets: dict[str, list[int]] = {}
    for i, row in enumerate(picked):
        buckets.setdefault(_bucket(row), []).append(i)
    for members in buckets.values():
        for a, i in enumerate(members):
            left = picked[i]
            for j in members[a + 1:]:
                right = picked[j]
                if left["key"] not in fresh_keys and right["key"] not in fresh_keys:
                    if previous.get(left["key"]) and previous.get(left["key"]) == previous.get(right["key"]):
                        join(i, j)
                    continue
                value = _pair_score(left, right)
                pair_id = _pair_id(left, right)
                if value >= auto or cache.get(pair_id) is True:
                    join(i, j)
                elif UNSURE <= value < auto and pair_id not in cache:
                    wait(left, right, value, pair_id)
        _lone_years(picked, members, join, find)
    _by_hard_id(picked, join)
    for i, j, value in _near(picked, fresh_keys):
        pair_id = _pair_id(picked[i], picked[j])
        if cache.get(pair_id) is True:
            join(i, j)
        elif pair_id not in cache and find(i) != find(j):
            wait(picked[i], picked[j], value, pair_id)
    made: dict[int, list[dict[str, Any]]] = {}
    for i, row in enumerate(picked):
        made.setdefault(find(i), []).append(row)
    groups = [part for group in made.values() for ids_part in _split_ids(group) for part in _split_apart(ids_part)]
    return _crowded(groups, held), unsure_rows


def _hard_id(row: dict[str, Any], field: str) -> str | None:
    value = row["ids"].get(field)
    return f"{row['kind']}|{field}|{str(value).lower()}" if value and row["kind"] != "live" else None


def _lone_years(picked: list[dict[str, Any]], members: list[int], join: Any, find: Any) -> None:
    """A film copy without a year joins its bucket's copies when those all name one year: there is only one film it
    can be. With two years in the bucket (a remake), it waits for the model as before."""
    if len(members) < 2 or picked[members[0]]["kind"] != "movie":
        return
    yeared = [i for i in members if picked[i]["parsed"].year]
    years = {picked[i]["parsed"].year for i in yeared}
    if len(years) != 1:
        return
    lead = yeared[0]
    for i in members:
        if not picked[i]["parsed"].year and not _ids_clash(picked[i], picked[lead]):
            join(lead, i)


def _ids_clash(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return any(left["ids"].get(f) and right["ids"].get(f)
               and str(left["ids"][f]).lower() != str(right["ids"][f]).lower() for f in ("tmdb", "imdb"))


def _by_hard_id(picked: list[dict[str, Any]], join: Any) -> None:
    """Join rows of any spelling that carry the same TMDB or IMDb id, when their years agree (one apart at most, or
    one has none). Some providers give a film another film's id (it played instead of "The Dark Knight"): a year
    more than one apart, or a series against a film, keeps them apart."""
    by_id: dict[str, list[int]] = {}
    for i, row in enumerate(picked):
        for field in ("tmdb", "imdb"):
            key = _hard_id(row, field)
            if key:
                by_id.setdefault(key, []).append(i)
    for members in by_id.values():
        if len(members) < 2:
            continue
        lead = members[0]
        for i in members[1:]:
            a, b = picked[lead]["parsed"].year, picked[i]["parsed"].year
            if a and b and abs(a - b) > 1:
                continue
            if picked[lead]["parsed"].variant != picked[i]["parsed"].variant:
                continue  # dated episodes filed as films share the show's id
            join(lead, i)


def _near_block(row: dict[str, Any]) -> tuple[str, str] | None:
    loose = row["parsed"].loose
    if row["kind"] == "live" or len(loose) < 4 or row["parsed"].variant:
        return None
    return row["kind"], loose[:3]


NEAR_RATIO = 0.88
NEAR_BLOCK_MAX = 400


def _near(picked: list[dict[str, Any]], fresh_keys: set[str]) -> list[tuple[int, int, float]]:
    """Film and series rows of different buckets whose loose spellings are close ("Harry Potter and the Sorcerers
    Stone" and "... Sorcerer's Stone", a typo, a dropped word) and whose years agree: the model is asked about these,
    since a close spelling alone also fits a sequel ("Cars", "Cats"). Compared within a block of the same kind,
    first three letters and year, one spelling against another (not every copy against every copy), and only where
    one side is fresh, so a refresh that changed little costs little."""
    blocks: dict[tuple[str, str, int | None], list[int]] = {}
    for i, row in enumerate(picked):
        block = _near_block(row)
        if block is not None:
            blocks.setdefault((*block, row["parsed"].year), []).append(i)
    out = []
    for (kind, prefix, year), members in blocks.items():
        if year is not None:
            members = members + blocks.get((kind, prefix, None), [])  # a copy without a year may be any of them
        spellings: dict[str, list[int]] = {}
        for i in members:
            spellings.setdefault(picked[i]["parsed"].loose, []).append(i)
        if len(spellings) < 2 or len(spellings) > NEAR_BLOCK_MAX:
            continue
        reps = []
        for loose, rows in spellings.items():
            fresh = next((i for i in rows if picked[i]["key"] in fresh_keys), None)
            yeared = next((i for i in rows if picked[i]["parsed"].year), None)
            reps.append((loose, fresh, rows[0] if fresh is None else fresh, yeared is not None))
        for a, (x, x_fresh, i, x_year) in enumerate(reps):
            for y, y_fresh, j, y_year in reps[a + 1:]:
                if x_fresh is None and y_fresh is None:
                    continue
                if year is not None and not x_year and not y_year:
                    continue  # two spellings without a year: their own block compares them
                if abs(len(x) - len(y)) > max(2, len(x) // 8):
                    continue
                matcher = SequenceMatcher(None, x, y)
                if matcher.quick_ratio() < NEAR_RATIO:
                    continue
                ratio = matcher.ratio()
                if ratio >= NEAR_RATIO and not _ids_clash(picked[i], picked[j]) and not _numbers_change(x, y):
                    out.append((i, j, round(min(0.85, ratio - 0.1), 2)))
    return out


def _numbers_change(left: str, right: str) -> bool:
    """"Rocky 2" and "Rocky 3", "Toy Story" and "Toy Story 4": a different number is another film."""
    return re.findall(r"\d+", left) != re.findall(r"\d+", right)


def _split_apart(group: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """One group that names two countries (series) or years too far apart is several titles: a copy without a year or
    country joined each of them by name, and the rule held only pair by pair (Dec 22 2026, live library: Doctor Who
    1963/2005/2024, The Wonder Years 1988/2021, The Family KR/TR were each one title). Copies an admin or the model
    joined stay together through `_glue`. Copies without a year or country go with the biggest part."""
    if len(group) < 2 or group[0]["kind"] == "live":
        return [group]
    parts = [group]
    if group[0]["kind"] == "series":
        parts = [p for part in parts for p in _split_by(part, lambda row: row["parsed"].region)]
    # Series too: two years apart is another show of the same name more often than one show dated twice (Dec 23
    # 2026: Marvel's "What If...?" 2021 held Netflix's "WHAT / IF" 2019; Eden 2019/2021). One TMDB id keeps it whole.
    # Films are never kept whole by an id: a provider's wrong TMDB id glued Abigail 2019 into Abigail 2024 and
    # 47 Meters Down 2017 into its 2019 sequel (Dec 23 2026, live).
    if group[0]["kind"] == "series" and len(
            {str(row["ids"]["tmdb"]).lower() for row in group if row["ids"].get("tmdb")}) == 1:
        return parts
    return [p for part in parts for p in _split_years(part, 1)]


def _split_by(group: list[dict[str, Any]], key: Any) -> list[list[dict[str, Any]]]:
    parts: dict[Any, list[dict[str, Any]]] = {}
    loose: list[dict[str, Any]] = []
    for row in group:
        value = key(row)
        (parts.setdefault(value, []) if value else loose).append(row)
    if len(parts) < 2:
        return [group]
    biggest = max(parts, key=lambda k: len(parts[k]))
    parts[biggest].extend(loose)
    return list(parts.values())


def _split_years(group: list[dict[str, Any]], gap: int) -> list[list[dict[str, Any]]]:
    years = sorted({row["parsed"].year for row in group if row["parsed"].year})
    if len(years) < 2 or years[-1] - years[0] <= gap:
        return [group]
    runs: list[list[int]] = [[years[0]]]
    for year in years[1:]:
        if year - runs[-1][-1] <= gap:
            runs[-1].append(year)
        else:
            runs.append([year])
    if len(runs) < 2:
        return [group]
    run_of = {year: n for n, run in enumerate(runs) for year in run}
    return _split_by(group, lambda row: run_of.get(row["parsed"].year, -1) + 1 if row["parsed"].year else None)


def _split_ids(group: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """One group whose rows carry two TMDB ids is two titles (a copy without an id joined both by name). Rows without
    an id go with the id whose spelling and year they share, else with the biggest part."""
    ids = {str(row["ids"]["tmdb"]).lower() for row in group if row["ids"].get("tmdb")}
    if len(ids) < 2:
        return [group]
    parts: dict[str, list[dict[str, Any]]] = {}
    loose: list[dict[str, Any]] = []
    for row in group:
        tmdb = row["ids"].get("tmdb")
        if tmdb:
            parts.setdefault(str(tmdb).lower(), []).append(row)
        else:
            loose.append(row)
    for row in loose:
        same = [k for k, part in parts.items() if any(other["parsed"].loose == row["parsed"].loose
                                                       and other["parsed"].year == row["parsed"].year for other in part)]
        home = same[0] if len(same) == 1 else max(parts, key=lambda k: len(parts[k]))
        parts[home].append(row)
    return list(parts.values())


def _crowded(groups: list[list[dict[str, Any]]], held: set[str]) -> list[list[dict[str, Any]]]:
    """A provider that lists one name many times is listing different things under it (Nov 19 2026: 79 "WWE
    SmackDown" episodes filed as films became one title, so Play opened any of them). Groups that would land on
    the same title id are counted per provider; past SAME_PROVIDER_MAX copies from one provider, without a TMDB or
    IMDb id or an admin merge, each of that provider's copies stays its own title.

    Only copies with the very same name count: one provider's copies of a popular film under a dozen language tags
    ("AL - Kung Fu Panda 3", "GR - ...", 13 on the live library, Dec 22 2026) are one film, not a crowd."""
    counts: dict[tuple[str, str, str], int] = {}
    target: list[str] = []
    for group in groups:
        lead = group[0]
        tid = _new_id(lead["kind"], lead) if lead["kind"] != "live" else ""
        target.append(tid)
        for row in group:
            same = (tid, row["provider"], _same_name(row))
            counts[same] = counts.get(same, 0) + 1
    out: list[list[dict[str, Any]]] = []
    for tid, group in zip(target, groups, strict=True):
        keep, apart = [], []
        for row in group:
            hard = row["ids"].get("tmdb") or row["ids"].get("imdb")
            crowd = counts[(tid, row["provider"], _same_name(row))]
            if tid and crowd > SAME_PROVIDER_MAX and not hard and row["key"] not in held:
                apart.append([{**row, "apart": True}])
            else:
                keep.append(row)
        out.extend(([keep] if keep else []) + apart)
    return out


def _same_name(row: dict[str, Any]) -> str:
    return " ".join(str(row["name"]).casefold().split())


def _glue(groups: list[list[dict[str, Any]]], overrides: dict[str, Any]) -> list[list[dict[str, Any]]]:
    """Admin merges stay together even when the names would not."""
    bundles = [set(bundle) for bundle in overrides.get("merge") or [] if isinstance(bundle, list)]
    if not bundles:
        return groups
    parent = list(range(len(groups)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    where = {}
    for index, group in enumerate(groups):
        for row in group:
            where[row["key"]] = index
    for bundle in bundles:
        found = [where[key] for key in bundle if key in where]
        for other in found[1:]:
            parent[find(other)] = find(found[0])
    made: dict[int, list[dict[str, Any]]] = {}
    for index, group in enumerate(groups):
        made.setdefault(find(index), []).extend(group)
    return list(made.values())


def _place(group: list[dict[str, Any]], items: dict[str, dict[str, Any]], previous: dict[str, str],
           overrides: dict[str, Any]) -> None:
    if not group:
        return
    existing = [previous[row["key"]] for row in group if previous.get(row["key"]) in items and previous.get(row["key"]) != "__unsure__"]
    forced = _forced(group, overrides, items)
    item_id = forced or (existing[0] if existing else _new_id(group[0]["kind"], group[0]))
    current = items.get(item_id)
    spellings = {row["parsed"].loose for row in group}
    if current and not forced and current.get("sources") and parse(
            str(current.get("title") or ""), titles=group[0]["kind"] != "live").loose not in spellings:
        # Another title already holds this id: providers give the wrong TMDB id to some films, and a
        # shared id must never pour a different film into this one (it played instead of "The Dark Knight").
        item_id = _new_id(group[0]["kind"], group[0], keyed=True)
        current = items.get(item_id)
    if current and not forced and current.get("sources") and group[0]["kind"] == "movie":
        held_year, year_now = current.get("year"), _title_year(group)[1]
        if isinstance(held_year, int) and year_now and abs(held_year - year_now) > 1:
            # One TMDB id on two films of one name years apart (a provider's wrong id: Abigail 2019 and 2024).
            item_id = _new_id("movie", group[0], keyed=True, year=year_now)
            current = items.get(item_id)
    current = current or {"id": item_id, "kind": group[0]["kind"], "sources": []}
    by_key = {source_key(source["provider"], current.get("kind") or group[0]["kind"], source["stream_id"]): source
              for source in current.get("sources") or []}
    for row in group:
        by_key[row["key"]] = _public_source(row)
        previous[row["key"]] = item_id
    sources = list(by_key.values())
    sources.sort(key=lambda source: (source["provider"], source["stream_id"]))
    parsed = group[0]["parsed"]
    title, year = _title_year(group)
    items[item_id] = {
        "id": item_id,
        "kind": group[0]["kind"],
        "title": title,
        "year": year,
        "region": parsed.region,
        "variant": parsed.variant,
        "timeshift": parsed.timeshift,
        "season": next((row.get("season") for row in group if row.get("season")), None),
        "episode": next((row.get("episode") for row in group if row.get("episode")), None),
        "sources": sources,
    }


def _title_year(group: list[dict[str, Any]]) -> tuple[str, int | None]:
    """The name and year most copies give. The main provider's spelling breaks a tie, then the shorter name. A
    group joined by a TMDB id may hold another language's name ("El Rey Leon"); before, the shortest name won."""
    names: dict[str, list[int]] = {}
    for row in group:
        display = row["parsed"].display
        if display:
            score_ = names.setdefault(display, [0, 0, -len(display)])
            score_[0] += 1
            score_[1] = max(score_[1], int(row["provider"] == MAIN_PROVIDER))
    title = max(names, key=lambda name: tuple(names[name])) if names else group[0]["parsed"].display
    years: dict[int, int] = {}
    for row in group:
        if row["parsed"].year:
            years[row["parsed"].year] = years.get(row["parsed"].year, 0) + 1
    year = max(years, key=lambda y: (years[y], -y)) if years else None
    return title, year


def _pair_score(left: dict[str, Any], right: dict[str, Any]) -> float:
    if left["kind"] != right["kind"]:
        return 0.0
    return score(left["parsed"], right["parsed"], kind=left["kind"], left_ids=left["ids"], right_ids=right["ids"],
                 left_logo=left["logo"], right_logo=right["logo"], left_season=left.get("season"),
                 right_season=right.get("season"), left_episode=left.get("episode"), right_episode=right.get("episode"))


def _source(raw: dict[str, Any]) -> dict[str, Any] | None:
    provider = str(raw.get("provider") or "").strip()
    stream_id = str(raw.get("stream_id") or "").strip()
    kind = raw.get("kind")
    name = str(raw.get("name") or "").strip()
    if not provider or not stream_id or kind not in ("movie", "series", "live") or not name:
        return None
    parsed = parse(name, raw.get("year"), raw.get("language"), titles=kind != "live")
    ids = {}
    for field in ("tmdb", "imdb", "tvg_id"):
        if raw.get(field):
            ids[field] = str(raw[field])
    return {
        "key": source_key(provider, kind, stream_id),
        "provider": provider, "kind": kind, "stream_id": stream_id, "name": name,
        "parsed": parsed, "ids": ids, "logo": logo_key(raw.get("logo")),
        "season": raw.get("season") if isinstance(raw.get("season"), int) else None,
        "episode": raw.get("episode") if isinstance(raw.get("episode"), int) else None,
        "ref": raw.get("ref") or _ref(kind, provider, stream_id),
    }


def _public_source(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "provider": row["provider"], "stream_id": row["stream_id"], "ref": row["ref"],
        "quality": row["parsed"].quality, "language": row["parsed"].language, "name": row["name"],
    }


def _public(items: list[dict[str, Any]]) -> dict[str, Any]:
    shown = []
    for item in items:
        if item.get("id") == "__unsure__":
            continue
        row = {
            "id": item["id"], "kind": item["kind"], "title": item.get("title"), "year": item.get("year"),
            "sources": item.get("sources") or [],
        }
        if item.get("kind") == "live":
            row["region"] = item.get("region")
            row["variant"] = item.get("variant")
            row["timeshift"] = int(item.get("timeshift") or 0)
        if item.get("kind") == "series" and item.get("season") is not None:
            row["season"] = item["season"]
            row["episode"] = item.get("episode")
        shown.append(row)
    shown.sort(key=lambda item: item["id"])
    return {"items": shown}


def _bucket(row: dict[str, Any]) -> str:
    return f"{row['kind']}|{row['parsed'].loose}|{row['parsed'].variant or ''}|{row['parsed'].timeshift}"


def _pair_id(left: dict[str, Any], right: dict[str, Any]) -> str:
    ends = tuple(sorted((left["parsed"].key + "|" + str(left["parsed"].year), right["parsed"].key + "|" + str(right["parsed"].year))))
    return hashlib.sha256((left["kind"] + "\n" + "\n".join(ends)).encode()).hexdigest()[:20]


def _new_id(kind: str, row: dict[str, Any], keyed: bool = False, year: int | None = None) -> str:
    hard = row["ids"].get("tmdb") or row["ids"].get("imdb") or row["ids"].get("tvg_id")
    if hard and keyed:
        hard = f"{hard}|{row['parsed'].key}" + (f"|{year}" if year else "")
    identity = f"{kind}|{hard}" if hard else f"{kind}|{row['parsed'].key}|{row['parsed'].year}|{row['parsed'].variant}|{row['parsed'].timeshift}|{row['parsed'].region}"
    if row.get("apart"):
        identity += "|" + str(row["key"])  # one of a crowded provider's copies, kept as its own title
    return "can_" + hashlib.sha256(identity.encode()).hexdigest()[:16]


def _fingerprint(row: dict[str, Any]) -> str:
    payload = json.dumps({
        "v": FINGERPRINT_VERSION, "name": row["name"], "year": row["parsed"].year, "ids": row["ids"], "logo": row["logo"],
        "season": row.get("season"), "episode": row.get("episode"),
    }, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _ref(kind: str, provider: str, stream_id: str) -> str:
    prefix = {"movie": "vod", "series": "series", "live": "xc"}[kind]
    return f"{prefix}:{provider}:{stream_id}"


def _tmdb_index(rows: list[dict[str, Any]], previous: dict[str, str]) -> dict[str, str]:
    found = {}
    for row in rows:
        tmdb = row["ids"].get("tmdb")
        item_id = previous.get(row["key"])
        if tmdb and item_id and (f"{row['kind']}:{tmdb}" not in found or item_id == _new_id(row["kind"], row)):
            found[f"{row['kind']}:{tmdb}"] = item_id
    return found


def _quality_rank(quality: object) -> int:
    return {"2160p": 0, "1080p": 1, "720p": 2, "sd": 3}.get(str(quality or ""), 4)


def _detach(items: dict[str, dict[str, Any]], previous: dict[str, str], key: str) -> None:
    item_id = previous.pop(key, None)
    item = items.get(item_id or "")
    if not item:
        return
    kind = item.get("kind")
    item["sources"] = [source for source in item.get("sources") or []
                       if source_key(source["provider"], str(kind), source["stream_id"]) != key]
    if not item["sources"]:
        items.pop(item_id, None)


def _forced(group: list[dict[str, Any]], overrides: dict[str, Any], items: dict[str, dict[str, Any]]) -> str | None:
    return None


def _dedupe_sources(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    found = {}
    for source in sources:
        found[(source.get("provider"), source.get("stream_id"))] = source
    return list(found.values())


def _items(db: Any) -> list[dict[str, Any]]:
    return [item for item in (_state(db).get("items") or []) if isinstance(item, dict) and item.get("id") and item["id"] != "__unsure__"]


def _state(db: Any) -> dict[str, Any]:
    """The saved fold state (several MB), read without holding the interpreter lock for the whole parse
    (`gentlejson`). A fake database without `one` gets the plain read."""
    if not hasattr(db, "one"):
        raw = db.kv_get(KV) or {}
        return raw if isinstance(raw, dict) else {}
    try:
        row = db.one("SELECT value FROM hub_kv WHERE key=?", [KV])
    except Exception:  # noqa: BLE001 - a fake database: the plain read
        raw = db.kv_get(KV) or {}
        return raw if isinstance(raw, dict) else {}
    if not row:
        return {}
    value = row["value"]
    raw = gentlejson.loads(value) if isinstance(value, str) else (db.kv_get(KV) or {})
    return raw if isinstance(raw, dict) else {}


_state_gently = _state


def _put_state(db: Any, state: dict[str, Any]) -> None:
    """Save the fold state, written gently (`gentlejson.dumps`) where the database takes ready JSON, and keep
    its index (`_remember`) so nobody parses it back."""
    if hasattr(db, "kv_set_text"):
        text = gentlejson.dumps(state)
        digest = hashlib.sha256(text.encode()).hexdigest()
        if db.kv_get(KV_DIGEST) == digest and db.kv_stamp(KV) is not None:
            # The same state again (a provider read that changed nothing, such as an hourly retry of a provider
            # that can't be reached). Rewriting it made the hub parse the whole state again, 12 to 14 s of
            # interleaved interpreter time, when the write came from the provider-read child (Nov 22 2026).
            return
        with _parse_lock(db):
            db.kv_set_text(KV, text)
            _remember(db, state)
        db.kv_set(KV_DIGEST, digest)
        _note_writer(db)
    else:
        db.kv_set(KV, state)


def _note_writer(db: Any) -> None:
    """Which process and step last wrote the state, kept beside it: a write from the provider-read child is not
    remembered by the hub, and makes the hub's next reader parse the whole state again."""
    import os
    import sys

    frame = sys._getframe(2)
    try:
        db.kv_set(KV_WRITER, {"at": round(time.time()), "pid": os.getpid(), "step": frame.f_code.co_name,
                              "thread": threading.current_thread().name})
    except Exception:  # noqa: BLE001 - only a note
        pass


def _ai(db: Any) -> dict[str, Any]:
    raw = db.kv_get(KV_AI) or {}
    return raw if isinstance(raw, dict) else {}


def _overrides(db: Any) -> dict[str, Any]:
    raw = db.kv_get(KV_OVERRIDES) or {}
    return raw if isinstance(raw, dict) else {}


def _save_items(db: Any, items: list[dict[str, Any]], overrides: dict[str, Any],
                state: dict[str, Any] | None = None) -> None:
    state = _state(db) if state is None else state
    by_source = {}
    for item in items:
        if item.get("id") == "__unsure__":
            continue
        for source in item.get("sources") or []:
            by_source[source_key(source["provider"], item.get("kind") or "live", source["stream_id"])] = item["id"]
    state["items"] = items
    state["by_source"] = by_source
    _put_state(db, state)
    db.kv_set(KV_OVERRIDES, overrides)


def _load_unsure(items: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    raw = items.get("__unsure__") or {}
    rows = raw.get("rows") if isinstance(raw, dict) else None
    return list(rows or [])


def _used_today(db: Any) -> int:
    raw = db.kv_get(KV_USAGE) or {}
    day = time.strftime("%Y-%m-%d", time.gmtime())
    if not isinstance(raw, dict) or raw.get("day") != day:
        return 0
    return int(raw.get("tokens") or 0)


def _add_usage(db: Any, tokens: int) -> None:
    day = time.strftime("%Y-%m-%d", time.gmtime())
    raw = db.kv_get(KV_USAGE) or {}
    current = int(raw.get("tokens") or 0) if isinstance(raw, dict) and raw.get("day") == day else 0
    db.kv_set(KV_USAGE, {"day": day, "tokens": current + tokens})


def _read_decisions(text: str) -> dict[str, bool]:
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        return {}
    try:
        payload = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return {}
    out = {}
    for row in payload.get("decisions") or []:
        if isinstance(row, dict) and isinstance(row.get("id"), str) and isinstance(row.get("same"), bool):
            out[row["id"]] = row["same"]
    return out
