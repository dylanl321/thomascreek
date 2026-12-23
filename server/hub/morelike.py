""""More like this" for a title page, on every TCTV screen (Dec 22 2026, Dylan: "show me relevant shows").

The candidates are the profile's Explore pool (tvexplore.pool): playable titles in the house's language with a
picture, already narrowed to what a kids' profile may see. A title scores by the genres it shares with the one on
screen, the same kind (a series for a series) a little higher, a nearby year a little higher, and, for a named
person, how well it fits their taste profile (hub/taste.py); what they said "Not for me" to, or want less of, never
shows. Plain Python, no model call: it answers in milliseconds and costs nothing.
"""

from __future__ import annotations

from typing import Any

LIMIT = 12
MIN = 3


def _source(h: Any, cards: list[dict[str, Any]], *, movie_id: str | None, series_id: str | None,
            tmdb_id: str | None, title: str | None) -> dict[str, Any] | None:
    """The title on screen, with its genres: from the pool, else the catalog row, else the title alone."""
    from .tvpicks import _catalog_rows, _clean_title, _name

    ids = {str(v) for v in (movie_id, series_id, tmdb_id) if v}
    name = _name(_clean_title(title)) if title else ""
    for card in cards:
        mine = {str(card.get(k)) for k in ("movie_id", "series_id", "tmdb_id") if card.get(k)}
        if ids & mine:
            return card
    for ident in (movie_id, series_id):
        row = _catalog_rows(h).get(str(ident)) if ident else None
        if row:
            return {"title": _clean_title(row.get("name")), "genres": row.get("genre") or [],
                    "kind": "series" if ident == series_id else "movie", "year": row.get("year"),
                    "movie_id": movie_id, "series_id": series_id}
    if name:
        for card in cards:
            if _name(card.get("title")) == name:
                return card
    return None


def more_like(h: Any, *, profile: str, who: str | None, movie_id: str | None = None, series_id: str | None = None,
              tmdb_id: str | None = None, title: str | None = None, kind: str | None = None) -> dict[str, Any]:
    from .tvexplore import pool
    from .tvpicks import _affinity, _clean_title, _name, genres_of, key_of, seen, taste
    from .upnext import _history

    cards = pool(h, profile)
    src = _source(h, cards, movie_id=movie_id, series_id=series_id, tmdb_id=tmdb_id, title=title)
    shown_title = _clean_title((src or {}).get("title") or title or "")
    genres = set(genres_of((src or {}).get("genres"))) - {"kids", "family"} or set(genres_of((src or {}).get("genres")))
    out: dict[str, Any] = {"id": "like", "title": "More like this", "reason": "", "items": []}
    if not genres:
        out["reason"] = "Not enough is known about this title yet to find others like it."
        return out
    the_kind = kind or (src or {}).get("kind") or ("series" if series_id else "movie")
    try:
        year = int((src or {}).get("year") or 0)
    except (TypeError, ValueError):
        year = 0
    prefs = None
    weights: dict[str, float] = {}
    if who and who.startswith("person:"):
        from . import taste as tastes

        prefs = tastes.prefs(h.db, who.split(":", 1)[1])
        watched = tastes.adjust(seen(h, _history(h, who), cards), prefs)
        weights = taste(watched, h.policy.now().timestamp(), prefs)
    ids = {str(v) for v in (movie_id, series_id, tmdb_id) if v}
    if src:
        ids |= {str(src.get(k)) for k in ("movie_id", "series_id", "tmdb_id") if src.get(k)}
    name = _name(shown_title)

    def score(card: dict[str, Any]) -> float:
        theirs = set(genres_of(card.get("genres")))
        shared = len(genres & theirs)
        if not shared:
            return 0.0
        s = shared / len(genres | theirs) * 10 + shared
        if card.get("kind") == the_kind:
            s += 2
        try:
            gap = abs(int(card.get("year") or 0) - year) if year else 99
        except (TypeError, ValueError):
            gap = 99
        s += 1.5 if gap <= 5 else 0.5 if gap <= 15 else 0
        if weights:
            s += max(-5.0, min(3.0, _affinity(card, weights) / 5))
        if card.get("backdrop_url"):
            s += 0.5
        return s

    from .taste import avoided

    scored = []
    used: set[str] = set()
    for card in cards:
        k = key_of(card)
        mine = {str(card.get(x)) for x in ("movie_id", "series_id", "tmdb_id") if card.get(x)}
        if k in used or ids & mine or _name(card.get("title")) == name or avoided(card, prefs):
            continue
        if (card.get("availability") or "play") != "play":
            continue
        s = score(card)
        if s > 0:
            used.add(k)
            scored.append((s, card))
    scored.sort(key=lambda pair: (-pair[0], str(pair[1].get("title") or "").casefold()))
    top = sorted(genres)[:2]
    words = top[0] if len(top) == 1 else f"{top[0]} and {top[1]}"
    reason = f"More {words}, like {shown_title}" if shown_title else f"More {words}"
    out["reason"] = reason
    out["items"] = [{**card, "reason": reason} for _s, card in scored[:LIMIT]] if len(scored) >= MIN else []
    if not out["items"]:
        out["reason"] = f"Nothing else in the house is much like {shown_title or 'this'} yet."
    if src is not None:
        out["source_title"] = shown_title
    return out
