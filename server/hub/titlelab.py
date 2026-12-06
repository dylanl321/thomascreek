"""One title or channel across every provider, for the Playlists lab on the hub web page (Dec 6 2026).

Dylan: "be able to see what exists in each [provider] like a table". The folded catalog (iptvcanon) already knows
which provider rows are one title; this reads the last folded index built and, for each copy, what that provider's
own row says: the name as written, its category, TMDB id, artwork, and for a channel its guide id and programmes.
Read-only, from lists already stored. Admin page only: names, ids, categories and counts, never a login or an
address.
"""

from __future__ import annotations

from typing import Any

from . import iptvcanon, iptvplay, playlists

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
        "language": source.get("language"), "ref": source.get("ref"),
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
