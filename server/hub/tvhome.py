"""The rest of a TV's Home, decided here so every screen shows the same page (AGENTS.md rule 1).

Explore already carries the shared rows (Top 10, new, popular, acclaimed, shuffle) and the personal ones (because,
picks, moment, season, anniversary). The TVs used to add their own rows from the playlist and from TMDB: newest
films and series, top rated, and a row for each of the commonest genres, in a block order of their own. Those
rows are built here now, from the house's library, and `layout` says the order of the whole page, the TV's own
blocks included:

  - an id of a row in `rows` draws that row;
  - `continue` is the up-next row (/v1/tv/upnext), `tiles` the quick tiles, `favch` favourite channels, `chnow`
    what is on now, `mylist` the person's list, `history` the recently watched: things the TV holds or reads
    elsewhere, placed here so the hub still decides where they go;
  - an id a screen doesn't know is skipped, and an empty block is left out.

Built when the feed is published (every few hours) and kept with it; nothing here calls the network.
"""

from __future__ import annotations

import re
from typing import Any

from . import adultcontent

SHELF_LIMIT = 20
SHELF_MIN = 3
TOP_MIN = 8
TOP_SCORE = 7.0
GENRE_ROWS = 3

# The screen's own blocks: what `layout` may name besides the rows.
DEVICE_BLOCKS = ("tiles", "continue", "favch", "chnow", "mylist", "history")

# The page, top to bottom. Personal rows sit high, the way a streaming home puts "Because you watched" near the top;
# genre rows go where `genres` is. A row the feed doesn't have this time is left out.
# "together" is the group's row when two or more people are picked (hub/together.py).
LAYOUT = ("tiles", "continue", "together", "top10", "because", "picks", "chnow", "favch", "new", "library", "popular",
          "moment", "season", "mylist", "new_movies", "acclaimed", "new_series", "anniversary", "top_movies",
          "top_series", "genres", "rewatch", "history")

# A sports match or event the provider lists as a film or a series stays out of the "new" rows (the TVs' rule,
# HomeRows.event in :tc-shared, moved here).
_EVENT_TITLE = re.compile(
    r"^\s*(WC|WORLD\s*CUP|UFC|WWE|AEW|NFL|NBA|NHL|MLB|MLS|EPL|UCL|UEL|F1|PPV|BOXING|EVENT(?=\s*[:|\-])|SPT|"
    r"GLORY\s+(?:\d|COLLISION)|BELLATOR|PFL|ONE\s*FC|NASCAR|MOTO\s*GP|INDYCAR|NCAAF?|CFB|LALIGA|BUNDESLIGA|"
    r"SERIE\s*A|PREMIER\s*LEAGUE|CHAMPIONS\s*LEAGUE|PGA|ATP|WTA|RUGBY|CRICKET|DAZN)\b", re.I)
_EVENT_GROUP = re.compile(
    r"\b(sports?|soccer|world\s*cup|ppv|events?|replays?|wwe|ufc|nfl|nba|nhl|mlb|f1|formula|boxing|wrestling|"
    r"matches|spt|mma|kickboxing|glory|fights?|racing|motorsports?|golf|tennis|rugby|cricket|ncaa|dazn)\b", re.I)
_LANG = re.compile(r"^\s*[\[(|]?\s*[A-Za-z]{2,3}\s*[\])|]?\s*[-–|:]\s*")

_TITLES = {"new_movies": "New movies", "new_series": "New series", "top_movies": "Top rated movies",
           "top_series": "Top rated series"}
_REASONS = {"new_movies": "Just added to the house's films", "new_series": "Just added to the house's shows",
            "top_movies": "The best-rated films you can play now",
            "top_series": "The best-rated shows you can play now"}
# Genres too broad to be a row of their own.
_NOT_A_ROW = {"drama", "kids", "family", "tv movie", "other", "unknown"}


def event(title: str, category: object) -> bool:
    """A sports match or event listed as a film or series ("UFC 300: ...", a "Sports | Replays" category)."""
    title = str(title or "")
    if _EVENT_TITLE.search(title) or _EVENT_TITLE.search(_LANG.sub("", title, count=1)):
        return True
    return bool(category) and bool(_EVENT_GROUP.search(str(category)))


def score(value: object) -> float | None:
    """The provider's rating as a 0 to 10 score, or None when it is an age rating ("PG-13") or missing."""
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if 0 < number <= 10 else None


def build_shelves(library: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The library rows for one profile, from that profile's already-filtered library (a kids' library only holds
    what a child may see). New and top rated rows have `opens` ("movies" or "series"): the page their "Show all"
    opens. A genre row has none, so its "Show all" lists its own titles."""
    from .tvexplore import _view
    from .tvpicks import genres_of

    usable = _usable(library)
    by_kind: dict[str, list[dict[str, Any]]] = {"movie": [], "series": []}
    for row in usable:
        by_kind["series" if row.get("kind") == "series" else "movie"].append(row)

    def card(row: dict[str, Any], reason: str) -> dict[str, Any]:
        shown = _view(row, reason="library", badges=[])
        shown["reason"] = reason
        return shown

    def shelf(row_id: str, title: str, reason: str, rows: list[dict[str, Any]], opens: str | None,
              least: int = SHELF_MIN) -> dict[str, Any] | None:
        seen: set[str] = set()
        cards = []
        for row in rows:
            key = str(row.get("tmdb_id") or row.get("movie_id") or row.get("series_id") or row.get("plex_id")
                      or row.get("title")).casefold()
            if key in seen:
                continue
            seen.add(key)
            cards.append(card(row, reason))
            if len(cards) >= SHELF_LIMIT:
                break
        if len(cards) < least:
            return None
        out = {"id": row_id, "title": title, "reason": reason, "items": cards}
        if opens:
            out["opens"] = opens
        return out

    out: list[dict[str, Any]] = []
    for kind, opens, suffix in (("movie", "movies", "movies"), ("series", "series", "series")):
        rows = by_kind[kind]
        built = shelf(f"new_{suffix}", _TITLES[f"new_{suffix}"], _REASONS[f"new_{suffix}"], newest(rows), opens)
        if built:
            out.append(built)
        rated = [(s, row) for row in rows if (s := score(row.get("rating"))) is not None and s >= TOP_SCORE]
        rated.sort(key=lambda pair: (-pair[0], not pair[1].get("backdrop_url"), -(pair[1].get("year") or 0)))
        built = shelf(f"top_{suffix}", _TITLES[f"top_{suffix}"], _REASONS[f"top_{suffix}"],
                      [row for _s, row in rated], opens, least=TOP_MIN)
        if built:
            out.append(built)
    for kind, opens, noun in (("movie", "movies", "films"), ("series", "series", "shows")):
        counts: dict[str, list[dict[str, Any]]] = {}
        for row in by_kind[kind]:
            for genre in genres_of(row.get("genres")):
                if genre not in _NOT_A_ROW:
                    counts.setdefault(genre, []).append(row)
        ranked = sorted(counts.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:GENRE_ROWS]
        for genre, rows in ranked:
            label = genre.title() if genre != "science fiction" else "Sci-Fi"
            title = f"{label} {'movies' if kind == 'movie' else 'series'}"
            # No `opens`: "Show all" lists this genre's own titles, not the whole Movies or Series page.
            built = shelf(f"genre_{opens}:{_slug(genre)}", title, f"{label} {noun} in the house", newest(rows), None)
            if built:
                out.append(built)
    return out


def _usable(library: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Titles a library row may show: playable, in the house's language, with a picture, not a sports event,
    a recording or an adult title."""
    from .tvexplore import _foreign, _has_art

    return [row for row in library
            if not row.get("match_only") and (row.get("availability") or "play") == "play" and row.get("title")
            and not row.get("recording_id") and not _foreign(row) and _has_art(row)
            and not event(str(row.get("title")), row.get("category")) and not adultcontent.row(row)]


def newest(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Newest by the provider's "added" time; without one, by year. A picture-less card never leads."""
    return sorted(rows, key=lambda row: (not row.get("backdrop_url"), -(row.get("added") or 0),
                                         -(row.get("year") or 0)))


def genre_titles(library: list[dict[str, Any]], row_id: str, limit: int) -> list[dict[str, Any]]:
    """Every title of a genre row (`genre_movies:comedy`), newest first, one card each: what its "Show all" lists
    beyond the row's 20. Empty for an id that isn't a genre row."""
    from .tvexplore import _view
    from .tvpicks import genres_of

    head, _, slug = row_id.partition(":")
    kind = {"genre_movies": "movie", "genre_series": "series"}.get(head)
    if kind is None or not slug:
        return []
    rows = [row for row in _usable(library)
            if ("series" if row.get("kind") == "series" else "movie") == kind
            and any(_slug(genre) == slug for genre in genres_of(row.get("genres")))]
    seen: set[str] = set()
    out = []
    for row in newest(rows):
        key = str(row.get("tmdb_id") or row.get("movie_id") or row.get("series_id") or row.get("plex_id")
                  or row.get("title")).casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(_view(row, reason="library", badges=[]))
        if len(out) >= limit:
            break
    return out


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-") or "other"


def layout(row_ids: list[str]) -> list[str]:
    """The page order for these rows: device blocks and rows in LAYOUT's order, genre rows where `genres` is, and
    any other row (a new kind of row an older layout doesn't know) before the last two blocks."""
    have = [rid for rid in dict.fromkeys(row_ids) if rid]
    genres = [rid for rid in have if rid.startswith("genre_")]
    known = set(LAYOUT)
    others = [rid for rid in have if rid not in known and not rid.startswith("genre_")]
    out: list[str] = []
    for block in LAYOUT:
        if block == "genres":
            out.extend(genres)
            out.extend(others)
        elif block in DEVICE_BLOCKS or block in have:
            out.append(block)
    return out


# The time of day lifts a few rows (score added on top of the page's base order). Weeknight evenings lead with
# what the person is in the middle of and new episodes; weekend afternoons lead with what is on live (sport).
def _time_lift(now: Any, kids: bool) -> dict[str, float]:
    hour, weekend = now.hour, now.weekday() >= 5
    if kids:
        return {"continue": 0.1, "picks": 0.1} if 6 <= hour < 10 else {}
    if weekend and 11 <= hour < 19:
        return {"chnow": 0.35, "favch": 0.2}
    if 17 <= hour < 23:
        return {"because": 0.15, "picks": 0.15, "new_series": 0.2, "moment": 0.1}
    if hour >= 23 or hour < 5:
        return {"top10": -0.2, "popular": -0.2, "moment": 0.1}
    return {}


def edit(h: Any, body: dict[str, Any], who: str | None, subject: Any = None, *, kids: bool = False) -> dict[str, Any]:
    """The TV Home after the house's one editor (editor.py): rows that repeat the rows above them go, the house
    mode and what this person uses move rows up and down, and the page keeps its best 8 to 10 blocks. `layout`
    lists only what is shown and `layout_complete` tells a screen not to add the rows it left out (they stay in
    `rows` for the Movies and Series pages and Show all). Never raises: on any failure the body comes back as is."""
    editor = getattr(h, "editor", None)
    layout_ids = list(body.get("layout") or [])
    if editor is None or not layout_ids:
        return body
    try:
        from .editor import from_row

        rows = {str(r.get("id")): r for r in body.get("rows") or []}
        ids = [rid for rid in layout_ids if rid in DEVICE_BLOCKS or rid in rows]
        ctx = editor.ctx(subject, "tv_home", owner=who, kids=kids)
        lift = _time_lift(ctx.now, kids)
        items = []
        for pos, rid in enumerate(ids):
            it = from_row(rid, pos, len(ids), rows.get(rid))
            it["score"] = max(0.0, min(1.0, it["score"] + lift.get(rid, 0.0)))
            items.append(it)
        shown = editor.edit(items, ctx)
        order = [i["id"] for i in shown]
        # The quick tiles and Continue watching open the page whatever else moved.
        # A group's own picks (watching together) sit right under them.
        head = [rid for rid in ("tiles", "continue", "together") if rid in order]
        out = dict(body)
        out["layout"] = head + [rid for rid in order if rid not in head]
        out["layout_complete"] = True
        return out
    except Exception as exc:  # noqa: BLE001
        import logging

        logging.getLogger("hub.tvhome").warning("TV Home edit failed: %s", exc)
        return body
