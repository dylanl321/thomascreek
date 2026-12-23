"""Where one film or series can be watched in the house: every IPTV provider that carries it and the home Plex
library, for a "Sources" list on a title's page (Dylan, Dec 23 2026: "search for a movie and it shows what sources
that movie exists in. Also some sources have multiple copies that we need to combine").

The folded catalog (iptvcanon) already holds which provider rows are one title. This groups them by provider:
one line per provider, its copies folded under it as versions (4K, 1080p, another language), best first. Plex is
one more line when the Plex index has the same TMDB id, or the same name and year.

Never an address or a login: names, quality and language only. A child, a kids' TV or a grown-up watching as a
child gets a title only when it is on the kids' list and their level allows it, and only the copies and the Plex
line that pass the same rules.
"""

from __future__ import annotations

from typing import Any

from . import adultcontent, iptvcanon, iptvplay, kidratings
from .iptvnorm import parse

QUALITY_WORDS = {"2160p": "4K", "1080p": "1080p", "720p": "720p", "sd": "SD"}
LANGUAGE_WORDS = {"en": "English", "es": "Spanish", "fr": "French", "de": "German", "it": "Italian",
                  "pt": "Portuguese", "nl": "Dutch"}
_RANK = {"2160p": 0, "1080p": 1, "720p": 2, None: 3, "sd": 4}
PLEX = "plex"


def _bucket(ref: str) -> str | None:
    head = ref.split(":", 1)[0]
    return {"vod": "movies", "series": "series"}.get(head)


def _row(h: Any, ref: str) -> dict[str, Any] | None:
    """The provider's own row for a copy, with the kids flag the catalog gives it."""
    cat = h.tv_catalog
    bucket = _bucket(ref)
    if bucket is None:
        return None
    row = cat.movie(ref) if bucket == "movies" else cat.known_row("series", ref)
    if row is None:
        return None
    if bucket == "series":
        row = {**row, "kids": cat._is_kids(row.get("category"))}
    return row


class _Plex:
    """The Plex index by id, TMDB id and loose name, made once per saved index: parsing every name in the library on
    each title page would take longer than the rest of the answer."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.by_id: dict[tuple[str, str], dict[str, Any]] = {}
        self.by_tmdb: dict[tuple[str, str], dict[str, Any]] = {}
        self.by_name: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in rows:
            kind = "series" if row.get("kind") == "series" else "movie"
            self.by_id[(kind, str(row["id"]))] = row
            if row.get("tmdb"):
                self.by_tmdb.setdefault((kind, str(row["tmdb"])), row)
            name = parse(str(row["title"]), row.get("year"), titles=True).loose
            if name:
                self.by_name.setdefault((kind, name), []).append(row)


_PLEX: dict[int, tuple[float | None, _Plex]] = {}


def _plex_index(h: Any) -> _Plex:
    from .tvexplore import PLEX_INDEX

    stamp = h.db.kv_stamp(PLEX_INDEX)
    held = _PLEX.get(id(h.db))
    if held is not None and held[0] == stamp:
        return held[1]
    raw = h.db.kv_get(PLEX_INDEX)
    made = _Plex([r for r in raw if isinstance(r, dict) and r.get("id") and r.get("title")]
                 if isinstance(raw, list) else [])
    _PLEX[id(h.db)] = (stamp, made)
    return made


def _plex_match(h: Any, kind: str, title: str, year: int | None, tmdb: str | None) -> dict[str, Any] | None:
    """The Plex film or show that is this title: the same TMDB id, else the same loose name and a year within one.
    Without a year on both sides the name alone decides only when Plex holds one title of that name."""
    plex = _plex_index(h)
    if tmdb and (kind, tmdb) in plex.by_tmdb:
        return plex.by_tmdb[(kind, tmdb)]
    name = parse(title, year, titles=True).loose if title else ""
    named = plex.by_name.get((kind, name)) or [] if name else []
    # Two films of one name: a TMDB id each, never one title.
    named = [r for r in named if not (tmdb and r.get("tmdb"))]
    if year is not None:
        dated = [r for r in named if r.get("year") is not None and abs(int(r["year"]) - year) <= 1]
        if dated:
            return min(dated, key=lambda r: abs(int(r["year"]) - year))
        named = [r for r in named if r.get("year") is None]
    return named[0] if len(named) == 1 else None


def _item_for(h: Any, kind: str, title: str, year: int | None, tmdb: str | None) -> dict[str, Any] | None:
    """The folded title for a Plex page: by TMDB id, else by name and year."""
    found = iptvcanon.recent(h.db)
    if tmdb:
        item_id = found.by_tmdb.get(f"{kind}:{tmdb}")
        if item_id and found.by_id.get(item_id):
            return found.by_id[item_id]
    key = parse(title, year, titles=True).key
    return next((i for i in found.by_title(kind, key) if i.get("season") is None
                 and (year is None or i.get("year") in (None, year))), None)


def _version(source: dict[str, Any]) -> dict[str, Any]:
    quality = source.get("quality")
    language = source.get("language")
    words = [w for w in (QUALITY_WORDS.get(str(quality)) if quality else None,
                         LANGUAGE_WORDS.get(str(language), str(language).upper()) if language else None) if w]
    return {"ref": source.get("ref"), "name": source.get("name"), "quality": QUALITY_WORDS.get(str(quality)) if quality
            else None, "language": LANGUAGE_WORDS.get(str(language)) if language else None,
            "label": " · ".join(words) or "Standard"}


def _summary(versions: list[dict[str, Any]]) -> str:
    best = next((v["quality"] for v in versions if v.get("quality")), None)
    if len(versions) == 1:
        return versions[0]["label"]
    return f"{len(versions)} versions" + (f" · up to {best}" if best else "")


def sources(h: Any, ref: str, *, allowed: set[str] | None) -> dict[str, Any] | None:
    """The Sources list for the title `ref` names (`vod:…`, `series:…`, `vod:plex:<id>`, `series:plex:<id>`), or
    None when the caller may not see it. `allowed`: the child's ratings, None for a grown-up."""
    kind = "series" if ref.startswith("series:") else "movie"
    kids = allowed is not None
    parts = ref.split(":")
    own_plex = len(parts) == 3 and parts[1] == PLEX
    title_row: dict[str, Any] | None
    if own_plex:
        plex = _plex_index(h).by_id.get((kind, parts[2]))
        if plex is None:
            return None
        title_row = {"name": plex["title"], "year": plex.get("year"), "tmdb": plex.get("tmdb"),
                     "rating": plex.get("rating")}
        if kids and not _plex_ok(allowed or set(), plex):
            return None
        item = _item_for(h, kind, str(plex["title"]), plex.get("year"),
                         str(plex["tmdb"]) if plex.get("tmdb") else None)
    else:
        title_row = _row(h, ref)
        if title_row is None:
            return None
        if kids and not (title_row.get("kids") and kidratings.allows_item(allowed or set(), title_row, _certs(h))):
            return None
        item = iptvplay._holding(h, ref)
        plex = None
    providers = iptvplay.providers(h)
    names = {**{p["id"]: p["name"] for p in providers}, **iptvplay.provider_names(h)}
    order = {p["id"]: i for i, p in enumerate(providers)}
    main = iptvcanon.MAIN_PROVIDER
    raw = list((item or {}).get("sources") or [])
    if item is None and not own_plex:
        # Not folded yet: the one copy the page holds.
        raw = [{"provider": parts[1] if len(parts) == 3 else main, "ref": ref, "name": title_row.get("name"),
                "quality": parse(str(title_row.get("name") or ""), titles=True).quality, "language": None}]
    by_provider: dict[str, list[dict[str, Any]]] = {}
    for source in raw:
        src_ref = str(source.get("ref") or "")
        if not src_ref or not source.get("provider"):
            continue
        row = _row(h, src_ref)
        if row is not None and adultcontent.row(row):
            continue
        if kids and (row is None or not row.get("kids")
                     or not kidratings.allows_item(allowed or set(), row, _certs(h))):
            continue
        by_provider.setdefault(str(source["provider"]), []).append(source)
    lines: list[dict[str, Any]] = []
    for pid, copies in sorted(by_provider.items(), key=lambda kv: (kv[0] != main, order.get(kv[0], 99), kv[0])):
        copies.sort(key=lambda s: (_RANK.get(s.get("quality"), 3), str(s.get("name") or "")))
        versions = [_version(s) for s in copies]
        lines.append({"source": names.get(pid) or ("Main provider" if pid == main else pid), "kind": "iptv",
                      "main": pid == main, "summary": _summary(versions), "versions": versions})
    tmdb = str(title_row.get("tmdb") or "") or None
    if plex is None and not own_plex:
        plex = _plex_match(h, kind, str((item or {}).get("title") or title_row.get("name") or ""),
                           (item or {}).get("year") or title_row.get("year"), tmdb)
    if plex is not None and kids and not _plex_ok(allowed or set(), plex):
        plex = None
    if plex is not None:
        head = "series" if kind == "series" else "vod"
        version = {"ref": f"{head}:plex:{plex['id']}", "name": plex["title"], "quality": None, "language": None,
                   "label": "Home library"}
        lines.insert(0, {"source": "Plex", "kind": "plex", "main": False, "summary": "Home library",
                         "versions": [version]})
    return {
        "kind": kind,
        "title": (item or {}).get("title") or title_row.get("name"),
        "year": (item or {}).get("year") or title_row.get("year"),
        "lines": lines,
        "copies": sum(len(line["versions"]) for line in lines),
        "line": _headline(lines),
    }


def _plex_ok(allowed: set[str], plex: dict[str, Any]) -> bool:
    """A child sees a Plex copy only with a rating their level allows: Plex has no kids' list to fall back on."""
    rating = str(plex.get("rating") or "").strip().upper()
    return rating in allowed and not kidratings.denied(plex.get("title"))


def _headline(lines: list[dict[str, Any]]) -> str:
    if not lines:
        return "No source carries this right now"
    n = len(lines)
    copies = sum(len(line["versions"]) for line in lines)
    head = f"In {n} source{'s' if n != 1 else ''}"
    return head + (f" · {copies} versions" if copies > n else "")


def _certs(h: Any) -> Any:
    from . import kidcerts

    return kidcerts.store(h)
