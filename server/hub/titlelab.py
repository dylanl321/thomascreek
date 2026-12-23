"""One title or channel across every provider, for the Playlists lab on the hub web page (Dec 6 2026).

Dylan: "be able to see what exists in each [provider] like a table". The folded catalog (iptvcanon) already knows
which provider rows are one title; this reads the last folded index built and, for each copy, what that provider's
own row says: the name as written, its category, TMDB id, artwork, and for a channel its guide id and programmes.
Read-only, from lists already stored. Admin page only: names, ids, categories and counts, never a login or an
address.
"""

from __future__ import annotations

from typing import Any

from . import iptvcanon, iptvnorm, iptvplay, playlists

MAX_RESULTS = 12
KIND_WORDS = {"movie": "Film", "series": "Series", "live": "Channel"}
_BUCKET = {"movie": "movies", "series": "series", "live": "channels"}
_REPORT_KIND = {"movie": "films", "series": "series", "live": "live"}
_maps: dict[str, tuple[int, dict[str, dict[str, dict[str, Any]]]]] = {}


def _rows(pid: str, doc: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    """Each bucket of one provider's stored list, by id, made once per loaded copy."""
    memo = _maps.get(pid)
    if memo is not None and memo[0] == id(doc):
        return memo[1]
    maps = {
        "movies": {str(r.get("id")): r for r in doc.get("movies") or [] if isinstance(r, dict)},
        "series": {str(r.get("id")): r for r in doc.get("series") or [] if isinstance(r, dict)},
        "channels": {str(r.get("key")): r for r in doc.get("channels") or [] if isinstance(r, dict)},
    }
    _maps[pid] = (id(doc), maps)
    return maps


def _doc(catalog: Any, pid: str) -> dict[str, Any]:
    if pid == iptvcanon.MAIN_PROVIDER:
        return catalog.load() or {}
    return catalog.extra(pid) or {}


def _copy(catalog: Any, kind: str, source: dict[str, Any], main_doc: dict[str, Any]) -> dict[str, Any]:
    pid = str(source.get("provider") or "")
    doc = _doc(catalog, pid)
    row = _rows(pid, doc)[_BUCKET[kind]].get(str(source.get("ref") or "")) or {}
    out: dict[str, Any] = {
        "name": source.get("name") or row.get("name"), "quality": source.get("quality"),
        "language": source.get("language"), "ref": source.get("ref"), "stream_id": source.get("stream_id"),
        "category": playlists._category_of(doc, _REPORT_KIND[kind], row) if row else None,
    }
    if kind == "live":
        out["guide_id"] = row.get("epg_id")
        out["programmes"] = len((main_doc.get("guide") or {}).get(str(source.get("ref"))) or [])
        out["catchup_days"] = row.get("catchup_days") or None
        out["art"] = ["logo"] if row.get("logo") else []
    else:
        out["tmdb"] = row.get("tmdb")
        out["year"] = row.get("year")
        out["art"] = [w for w, f in (("poster", "cover"), ("backdrop", "backdrop")) if row.get(f)]
    return out


def find(h: Any, q: str, *, kind: str | None = None, limit: int = MAX_RESULTS) -> dict[str, Any]:
    """The folded titles whose name, or any copy's name, holds `q`: the most widely carried first. Each has every
    provider, carrying it or not, with its copies. Blocking (reads stored lists): call it in a worker thread."""
    q = (q or "").strip()[:80]
    providers = iptvplay.providers(h)
    names = {p["id"]: p["name"] for p in providers}
    out: dict[str, Any] = {"query": q, "results": [], "more": 0,
                           "providers": [{"id": p["id"], "name": p["name"], "main": p["main"]} for p in providers]}
    if len(q) < 2:
        return out
    catalog = h.tv_catalog
    found = iptvcanon.search(h.db, q, kind if kind in KIND_WORDS else None, last_built=True)["items"]
    needle = q.casefold()

    def rank(item: dict[str, Any]) -> tuple[int, int, int, str]:
        title = str(item.get("title") or "").casefold()
        carried = len({s.get("provider") for s in item.get("sources") or []})
        return (0 if title == needle else 1 if title.startswith(needle) else 2, -carried,
                len(title), title)

    found = [item for item in found if item.get("season") is None]  # whole titles, not single episodes
    found.sort(key=rank)
    out["more"] = max(0, len(found) - limit)
    main_doc = catalog.load() or {}
    for item in found[:limit]:
        k = str(item.get("kind"))
        by_provider: dict[str, list[dict[str, Any]]] = {}
        for source in item.get("sources") or []:
            by_provider.setdefault(str(source.get("provider")), []).append(_copy(catalog, k, source, main_doc))
        rows = [{"id": p["id"], "name": p["name"], "main": p["main"], "copies": by_provider.pop(p["id"], [])}
                for p in providers]
        # A provider the fold still has rows from (removed since) is shown under its id.
        rows += [{"id": pid, "name": names.get(pid, pid), "main": False, "copies": copies}
                 for pid, copies in by_provider.items()]
        out["results"].append({
            "id": item["id"], "kind": k, "kind_word": KIND_WORDS.get(k, k), "title": item.get("title"),
            "year": item.get("year"), "carried_by": sum(1 for r in rows if r["copies"]),
            "copies": sum(len(r["copies"]) for r in rows), "providers": rows,
        })
    return out


# -- every source of a title, and titles that look like one (Dec 23 2026) ---------------------------------------------
# Dylan: "I want a way to search for a movie and it shows what sources that movie exists in. Also some sources have
# multiple copies that we need to combine." Plex joins the providers as a source; each source's copies are summed up
# in one line; results the fold kept apart that look like one title are paired, so an admin can combine them (a fold
# saved as an override in iptvcanon: nothing is deleted, the TVs and phones get the same one card).

PLEX = "plex"


def _loose(title: object) -> str:
    return iptvnorm.loose_key(iptvnorm.title_key(iptvnorm.strip_tags(str(title or ""))))


def _year(value: object) -> int | None:
    text = str(value or "")[:4]
    return int(text) if text.isdigit() else None


def _tmdbs(result: dict[str, Any]) -> set[str]:
    return {str(c.get("tmdb")).strip().lower() for p in result.get("providers") or [] for c in p.get("copies") or []
            if c.get("tmdb") not in (None, "", "0")}


def _years(result: dict[str, Any]) -> set[int]:
    out = {y for y in (_year(result.get("year")),) if y}
    out |= {y for p in result.get("providers") or [] for c in p.get("copies") or [] for y in (_year(c.get("year")),)
            if y}
    return out


def _same(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Two results that look like one title: the same kind and either a shared TMDB id, or the same loose name with
    years no more than one apart (or unknown). Two different TMDB ids are never one title."""
    if left["kind"] != right["kind"] or left["kind"] == "live":
        return False
    lt, rt = _tmdbs(left), _tmdbs(right)
    if lt & rt:
        return True
    if lt and rt:
        return False
    if _loose(left.get("title")) != _loose(right.get("title")):
        return False
    ly, ry = _years(left), _years(right)
    return not ly or not ry or any(abs(a - b) <= 1 for a in ly for b in ry)


def pair_twins(found: dict[str, Any]) -> dict[str, Any]:
    """Mark each result with the ids of other results that look like the same title (`twins`)."""
    results = found.get("results") or []
    for r in results:
        r["twins"] = [o["id"] for o in results if o is not r and _same(r, o)
                      and not str(o["id"]).startswith(PLEX + ":") and not str(r["id"]).startswith(PLEX + ":")]
    return found


def summary(copies: list[dict[str, Any]]) -> dict[str, Any]:
    """One line for a source's copies: how many, which qualities and languages, best first."""
    order = {"4K": 0, "UHD": 0, "2160P": 0, "FHD": 1, "1080P": 1, "HD": 2, "720P": 2, "SD": 3}
    qualities = sorted({str(c.get("quality")).upper() for c in copies if c.get("quality")},
                       key=lambda q: (order.get(q, 4), q))
    languages = sorted({str(c.get("language")).upper() for c in copies if c.get("language")})
    return {"count": len(copies), "qualities": qualities, "languages": languages}


def _plex_label(resolution: object) -> str | None:
    text = str(resolution or "").lower()
    return {"4k": "4K", "1080": "1080P", "720": "720P", "sd": "SD", "480": "SD", "576": "SD"}.get(text) or (
        text.upper() or None)


def add_plex(found: dict[str, Any], rows: list[dict[str, Any]] | None, *, kind: str | None = None) -> dict[str, Any]:
    """Join Plex's search answer to the results: a Plex film or show goes with the folded title it matches (TMDB id,
    else the loose name and a year within one), or becomes a result of its own. `rows` None means Plex is off or
    didn't answer; the results then say nothing about Plex."""
    if rows is None:
        return found
    found["plex"] = True
    want = {"movie": "movie", "series": "show"}.get(kind or "", None)
    if kind == "live":
        return found
    names = [{"id": p["id"], "name": p["name"], "main": p["main"], "copies": []} for p in found.get("providers") or []]
    for row in rows:
        rkind = row.get("kind")
        if rkind not in ("movie", "show") or (want and rkind != want):
            continue
        fkind = "movie" if rkind == "movie" else "series"
        copy = {"name": row.get("title"), "quality": _plex_label(row.get("resolution")), "language": None,
                "ref": str(row.get("id") or ""), "category": "Plex library", "tmdb": row.get("tmdb"),
                "year": row.get("year"), "art": ["poster"] if row.get("poster_url") or row.get("thumb") else []}
        probe = {"kind": fkind, "title": row.get("title"), "year": row.get("year"),
                 "providers": [{"copies": [copy]}]}
        fits = [r for r in found["results"] if r["kind"] == fkind and not str(r["id"]).startswith(PLEX + ":")
                and _same(r, probe)]
        # The best fit: a shared TMDB id, then the same year, then the title with most copies.
        fits.sort(key=lambda r: (not (_tmdbs(r) & _tmdbs(probe)), _year(row.get("year")) not in _years(r),
                                 -int(r.get("copies") or 0)))
        home = fits[0] if fits else None
        if home is None:
            home = {"id": f"{PLEX}:{row.get('id')}", "kind": fkind, "kind_word": KIND_WORDS.get(fkind, fkind),
                    "title": row.get("title"), "year": row.get("year"), "carried_by": 0, "copies": 0,
                    "providers": [dict(n, copies=[]) for n in names]}
            found["results"].append(home)
        source = next((p for p in home["providers"] if p["id"] == PLEX), None)
        if source is None:
            source = {"id": PLEX, "name": "Plex", "main": False, "plex": True, "copies": []}
            home["providers"].append(source)
        source["copies"].append(copy)
    for r in found["results"]:
        if not any(p["id"] == PLEX for p in r["providers"]):
            r["providers"].append({"id": PLEX, "name": "Plex", "main": False, "plex": True, "copies": []})
        r["carried_by"] = sum(1 for p in r["providers"] if p["copies"])
        r["copies"] = sum(len(p["copies"]) for p in r["providers"])
    return found
