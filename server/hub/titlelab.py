"""One title or channel across every provider, for the Playlists lab on the hub web page (Dec 6 2026).

Dylan: "be able to see what exists in each [provider] like a table". The folded catalog (iptvcanon) already knows
which provider rows are one title; this reads the last folded index built and, for each copy, what that provider's
own row says: the name as written, its category, TMDB id, artwork, and for a channel its guide id and programmes.
Read-only, from lists already stored. Admin page only: names, ids, categories and counts, never a login or an
address.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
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
    found = iptvcanon.find_titles(h.db, q, kind if kind in KIND_WORDS else None)
    needle = q.casefold()

    def rank(item: dict[str, Any]) -> tuple[int, int, int, str]:
        title = str(item.get("title") or "").casefold()
        carried = len({s.get("provider") for s in item.get("sources") or []})
        return (0 if title == needle else 1 if title.startswith(needle) else 2, -carried,
                len(title), title)

    found.sort(key=rank)
    out["more"] = max(0, len(found) - limit)
    main_doc = catalog.load() or {}

    def build(item: dict[str, Any]) -> dict[str, Any]:
        k = str(item.get("kind"))
        by_provider: dict[str, list[dict[str, Any]]] = {}
        for source in item.get("sources") or []:
            by_provider.setdefault(str(source.get("provider")), []).append(_copy(catalog, k, source, main_doc))
        rows = [{"id": p["id"], "name": p["name"], "main": p["main"], "copies": by_provider.pop(p["id"], [])}
                for p in providers]
        # A provider the fold still has rows from (removed since) is shown under its id.
        rows += [{"id": pid, "name": names.get(pid, pid), "main": False, "copies": copies}
                 for pid, copies in by_provider.items()]
        return {
            "id": item["id"], "kind": k, "kind_word": KIND_WORDS.get(k, k), "title": item.get("title"),
            "year": item.get("year"), "carried_by": sum(1 for r in rows if r["copies"]),
            "copies": sum(len(r["copies"]) for r in rows), "providers": rows,
        }

    out["results"] = [build(item) for item in found[:limit]]
    # For `add_plex`: a Plex film past the limit is shown with its providers, never as "only in Plex".
    out["rest"], out["build"] = found[limit:], build
    return out


# -- every source of a title, and titles that look like one (Dec 23 2026) ---------------------------------------------
# Dylan: "I want a way to search for a movie and it shows what sources that movie exists in. Also some sources have
# multiple copies that we need to combine." Plex joins the providers as a source; each source's copies are summed up
# in one line; results the fold kept apart that look like one title are paired, so an admin can combine them (a fold
# saved as an override in iptvcanon: nothing is deleted, the TVs and phones get the same one card).

PLEX = "plex"


@lru_cache(maxsize=30000)  # a search compares the whole Plex library's names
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
    text = str(resolution or "").lower().removesuffix("p")
    return {"4k": "4K", "2160": "4K", "1080": "1080P", "720": "720P", "sd": "SD", "480": "SD", "576": "SD"}.get(
        text) or (text.upper() or None)


def plex_rows(doc: dict[str, Any], q: str) -> list[dict[str, Any]]:
    """The films and shows of the hub's kept Plex library (hub/tvplex.py) whose name holds `q`."""
    needle, loose = q.strip().casefold(), _loose(q)
    return [row for row in (doc.get("movies") or []) + (doc.get("shows") or [])
            if needle in str(row.get("title") or "").casefold() or (len(loose) > 3 and loose in _loose(row["title"]))]


def _plain(title: object) -> str:
    return "".join(ch for ch in str(title or "").casefold() if ch.isalnum())


def _near_year(left: object, right: object) -> bool:
    a, b = _year(left), _year(right)
    return a is None or b is None or abs(a - b) <= 1


def _plex_probe(row: dict[str, Any]) -> dict[str, Any] | None:
    """A Plex row in the shape of a result, with Plex as its one source. None for anything but a film or show."""
    kind = {"movie": "movie", "show": "series", "series": "series"}.get(str(row.get("kind")))
    if kind is None:
        return None
    copy = {"name": row.get("title"), "quality": _plex_label(row.get("resolution")), "language": None,
            "ref": str(row.get("id") or ""), "category": "Plex library", "tmdb": row.get("tmdb"),
            "year": row.get("year"), "art": ["poster"] if row.get("poster_url") or row.get("thumb") else []}
    return {"id": f"{PLEX}:{row.get('id')}", "kind": kind, "kind_word": KIND_WORDS[kind], "title": row.get("title"),
            "year": row.get("year"), "carried_by": 1, "copies": 1, "providers": [{"copies": [copy]}]}


def _best_fit(fits: list[dict[str, Any]], probe: dict[str, Any]) -> dict[str, Any]:
    """The title a Plex row belongs to: a shared TMDB id, then the same year, then the one with most copies."""
    ids, year = _tmdbs(probe), _year(probe["year"])
    return min(fits, key=lambda r: (not (_tmdbs(r) & ids), year not in _years(r), -int(r.get("copies") or 0)))


def add_plex(found: dict[str, Any], rows: list[dict[str, Any]] | None, *, kind: str | None = None,
             limit: int = MAX_RESULTS) -> dict[str, Any]:
    """Join Plex's rows to the results: a Plex film or show goes with the folded title it matches (TMDB id, else the
    loose name and a year within one). The closest `limit` others become results of their own, with their providers
    when a title past the page's limit is the same one; the rest are counted in `more`. `rows` None means Plex is off
    or didn't answer; the results then say nothing about Plex."""
    rest: list[dict[str, Any]] = found.pop("rest", [])
    build: Callable[[dict[str, Any]], dict[str, Any]] | None = found.pop("build", None)
    if rows is None or kind == "live":
        return found
    found["plex"] = True
    shown = list(found["results"])
    ids = {(r["kind"], t) for r in shown for t in _tmdbs(r)}
    looses = {(r["kind"], _loose(r.get("title"))) for r in shown}
    alone: list[dict[str, Any]] = []

    def put(home: dict[str, Any], probe: dict[str, Any]) -> None:
        source = next((p for p in home["providers"] if p["id"] == PLEX), None)
        if source is None:
            source = {"id": PLEX, "name": "Plex", "main": False, "plex": True, "copies": []}
            home["providers"].append(source)
        source["copies"] += probe["providers"][0]["copies"]

    for row in rows:
        probe = _plex_probe(row)
        if probe is None or (kind and probe["kind"] != kind):
            continue
        fits = []
        if (probe["kind"], str(row.get("tmdb"))) in ids or (probe["kind"], _loose(probe["title"])) in looses:
            fits = [r for r in shown if _same(r, probe)]
        if not fits:
            alone.append(probe)
            continue
        put(_best_fit(fits, probe), probe)
    needle = str(found.get("query") or "").casefold()

    def rank(probe: dict[str, Any]) -> tuple[int, int, str]:
        title = str(probe["title"] or "").casefold()
        return 0 if title == needle else 1 if title.startswith(needle) else 2, len(title), title

    alone.sort(key=rank)
    found["more"] = int(found.get("more") or 0) + max(0, len(alone) - limit)
    alone = alone[:limit]
    wanted = {(p["kind"], _plain(p["title"])) for p in alone}
    past: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in rest if wanted else []:
        key = (str(item.get("kind")), _plain(item.get("title")))
        if key in wanted:
            past.setdefault(key, []).append(item)
    built: dict[str, dict[str, Any]] = {}
    for probe in alone:
        near = [i for i in past.get((probe["kind"], _plain(probe["title"])), [])
                if _near_year(i.get("year"), probe["year"])]
        near.sort(key=lambda i: i.get("year") != probe["year"])
        home = None
        for item in near[:3] if build else []:
            got = built.get(item["id"]) or build(item)  # type: ignore[misc]
            if _same(got, probe):
                home = got
                if item["id"] not in built:
                    built[item["id"]] = got
                    found["results"].append(got)
                    found["more"] -= 1
                break
        if home is None:
            home = {**probe, "providers": [
                {"id": p["id"], "name": p["name"], "main": p["main"], "copies": []}
                for p in found.get("providers") or []]}
            found["results"].append(home)
        put(home, probe)
    for r in found["results"]:
        if not any(p["id"] == PLEX for p in r["providers"]):
            r["providers"].append({"id": PLEX, "name": "Plex", "main": False, "plex": True, "copies": []})
        r["carried_by"] = sum(1 for p in r["providers"] if p["copies"])
        r["copies"] = sum(len(p["copies"]) for p in r["providers"])
    return found
