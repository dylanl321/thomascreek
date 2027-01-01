""""Show all" on a Home row that has no page of its own: the row's longer list, a page at a time.

A row with `opens` ("movies", "series") opens that page. Every other row used to open a page holding only the
titles already in the row (Dylan, Dec 22 2026: "when I click show more on the classics it only ever just shows
what was there"). The rows below can say more than their 12 to 30 titles, so `/v1/tv/explore` marks them
`more: true` and `GET /v1/tv/row` lists them in full:

  - `rewatch` (Shuffle a favourite): every show on the comfort list the house can play, in the row's daily order;
  - `genre_movies:<g>` / `genre_series:<g>`: every title of that genre, newest first;
  - `library` (Recently added): the whole library, newest first;
  - the personal rows (`season`, `moment`, `because`, `picks`, `anniversary`): the same rule, read from a deeper
    pool, keeping the row's subject (the same "Because you watched" title, part of day, season and year).

The list starts with the row exactly as Home showed it, so the first cards never jump, and the rest follow in the
row's own order. It is built from the same profile library as the row (a kids' library only holds what a child
may see) with the adult filter applied again; the route narrows it to the child's rating level like /explore.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from . import adultcontent

log = logging.getLogger("hub.rowmore")

PAGE = 40
PAGE_MAX = 100
DEEP_MAX = 500          # the longest list a row's "Show all" holds
DEEP_DEPTH = 10         # tvpicks.build_pool takes this many times its usual few per genre, year and season
DEEP_POOL = 8000
MEMO_S = 600

PERSONAL = ("season", "moment", "because", "picks", "anniversary")


class RowGone(Exception):
    """The row isn't on this person's Home any more (the feed was rebuilt) and can't be rebuilt from its id."""


def extends(row: dict[str, Any]) -> bool:
    """Whether this row's "Show all" lists more than the row: a row without a page of its own that the hub can
    say more about."""
    rid = str(row.get("id") or "")
    if row.get("opens"):
        return False
    return rid in PERSONAL or rid in ("rewatch", "library") or rid.startswith(("genre_movies:", "genre_series:"))


def mark(body: Any) -> Any:
    """`more: true` on each row whose "Show all" reads `/v1/tv/row` (an optional field; older apps ignore it)."""
    if isinstance(body, dict):
        for row in body.get("rows") or []:
            if isinstance(row, dict) and extends(row):
                row["more"] = True
    return body


def page(h: Any, profile: str, who: str | None, row_id: str, *, offset: int = 0, limit: int = PAGE,
         narrow: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None) -> dict[str, Any]:
    """One page of a row's long list: {id, title, reason, items, offset, total, next}. `next` is the offset of
    the following page, or null at the end. `narrow` (the route's child rating rule) runs on the whole list
    before paging. Raises RowGone for a row this caller's Home doesn't have."""
    from .tvpicks import key_of, personal_feed

    offset = max(0, int(offset))
    limit = max(1, min(int(limit), PAGE_MAX))
    feed = personal_feed(h, profile, who)
    shown = next((row for row in feed.get("rows") or [] if isinstance(row, dict) and row.get("id") == row_id), None)
    if shown is not None and not extends(shown):
        items = list(shown.get("items") or [])
    elif shown is None and not extends({"id": row_id}):
        raise RowGone(row_id)
    else:
        deep = _deep(h, profile, who, row_id, shown or {})
        if shown is None and not deep:
            raise RowGone(row_id)
        reason = (shown or {}).get("reason")
        items, keys = [], set()
        for card in list((shown or {}).get("items") or []) + deep:
            key = key_of(card)
            if key in keys or adultcontent.row(card):
                continue
            keys.add(key)
            if reason and card.get("reason") != reason and row_id != "rewatch":
                card = {**card, "reason": reason}
            items.append(card)
            if len(items) >= DEEP_MAX:
                break
    if narrow is not None:
        items = narrow(items)
    total = len(items)
    end = offset + limit
    title = (shown or {}).get("title") or _title(row_id)
    return {"id": row_id, "title": title, "reason": (shown or {}).get("reason") or "",
            "items": items[offset:end], "offset": offset, "total": total, "next": end if end < total else None}


def _title(row_id: str) -> str:
    from .tvexplore import _ROW_TITLES

    if row_id.startswith(("genre_movies:", "genre_series:")):
        head, _, slug = row_id.partition(":")
        return f"{slug.replace('-', ' ').title()} {'movies' if head == 'genre_movies' else 'series'}"
    return _ROW_TITLES.get(row_id, "More")


def _deep(h: Any, profile: str, who: str | None, row_id: str, shown: dict[str, Any]) -> list[dict[str, Any]]:
    from . import tvexplore, tvhome

    kids = profile == "kids"
    library = _library(h, profile)
    if row_id == "rewatch":
        return tvexplore._rewatch_cards(library, tvexplore._rewatch_names(h), kids=kids, limit=DEEP_MAX)
    if row_id == "library":
        return [tvexplore._library_card(row) for row in tvexplore._recent(library, DEEP_MAX)]
    if row_id.startswith(("genre_movies:", "genre_series:")):
        return tvhome.genre_titles(library, row_id, DEEP_MAX)
    if row_id in PERSONAL:
        return _personal(h, profile, who, row_id, shown)
    return []


def _personal(h: Any, profile: str, who: str | None, row_id: str, shown: dict[str, Any]) -> list[dict[str, Any]]:
    from .tvpicks import plain_rows, seen
    from .upnext import GROUP_PREFIX, _history

    pool = _pool(h, profile)
    history = _history(h, who) if who else {}
    if not history and not (who or "").startswith(GROUP_PREFIX):
        # People watching together read only what they watched together (hub/together.py), never the profile's.
        history = _history(h, profile)
    watched = seen(h, history, pool)
    built = plain_rows(pool, watched, kids=profile == "kids", now=h.policy.now(), taken=set(), limit=DEEP_MAX,
                       only=row_id, like=shown, festive=h.holidays.on())
    return list((built.get(row_id) or {}).get("items") or [])


# The profile library and the deeper pool, made once per catalog snapshot and profile and kept a few minutes:
# walking the whole library takes a moment, and paging through one row asks again for every page.
_MEMO: dict[tuple[str, str], tuple[float, Any, Any]] = {}
_LOCK = threading.Lock()


def _stamp(h: Any) -> Any:
    catalog = getattr(h, "tv_catalog", None)
    try:
        return id(catalog.load()) if catalog is not None else None
    except Exception:  # noqa: BLE001
        return None


def _kept(h: Any, what: str, profile: str, make: Any) -> Any:
    stamp = _stamp(h)
    now = time.monotonic()
    with _LOCK:
        hit = _MEMO.get((what, profile))
        if hit and hit[1] == stamp and now - hit[0] < MEMO_S:
            return hit[2]
    value = make()
    with _LOCK:
        _MEMO[(what, profile)] = (now, stamp, value)
    return value


def _library(h: Any, profile: str) -> list[dict[str, Any]]:
    from .tvexplore import _library as library

    return _kept(h, "library", profile, lambda: library(h, profile == "kids"))


def _pool(h: Any, profile: str) -> list[dict[str, Any]]:
    from .tvpicks import build_pool

    return _kept(h, "pool", profile, lambda: build_pool(_library(h, profile), today=h.policy.now().date(),
                                                        depth=DEEP_DEPTH, limit=DEEP_POOL))


def forget() -> None:
    """Drop the kept libraries (tests, and after a catalog rewrite that kept the same snapshot object)."""
    with _LOCK:
        _MEMO.clear()
