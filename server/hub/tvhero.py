"""The hero: what the top of every screen steps through, each with a line that is true.

Dylan, Dec 22 2026: "a better hero page that changes based on the current and popular picks. Or what was recently
released and added to plex. We need to not lie."

Every title here plays in the house now (no requests, no "coming soon"), has a wide picture, and carries a `reason`
built only from a date or a rank the hub holds:

- added to Plex (Plex's own addedAt), or a new episode of a Plex show: "Added to Plex yesterday", "New episode on Plex"
- released lately (TMDB's release date, within tvexplore.NEW_RELEASE_DAYS): "Released Dec 12"
- trending (TMDB's weekly trending place): "#3 trending this week"
- just added by the provider, when it is also a recent film or show (the provider's `added` time): "Added Dec 20"

A title with none of these is not called new or trending; it only fills in, as "From your library", when the house
has too few of the others. The four kinds take turns, so the hero changes between fresh, popular and just added.
"""

from __future__ import annotations

from datetime import datetime, timedelta, tzinfo
from typing import Any

HERO_LIMIT = 10
PLEX_DAYS = 14       # Plex additions count as just added for two weeks
PROVIDER_DAYS = 7    # a provider's additions for one week (they add in bulk; only recent titles count)
LIBRARY = "From your library"


def build(rows: dict[str, list[dict[str, Any]]], facts: dict[str, dict[str, Any]], library: list[dict[str, Any]],
          *, now: datetime) -> list[dict[str, Any]]:
    """The hero list for one profile's feed. `rows` are the feed's resolved TMDB rows by id (cards already narrowed
    to this profile), `facts` the date and trending place of each by key_of, `library` this profile's library rows
    (Plex additions and provider titles with their `added` time)."""
    from .tvexplore import _foreign, _view
    from .tvpicks import key_of

    plex, released, trending, provider = [], [], [], []
    for card in rows.get("new") or []:
        fact = facts.get(key_of(card)) or {}
        line = released_line(fact.get("released"), now)
        if line and _playable(card):
            released.append(_with(card, line))
    for card in rows.get("popular") or []:
        rank = (facts.get(key_of(card)) or {}).get("trend_rank")
        if isinstance(rank, int) and _playable(card):
            trending.append(_with(card, f"#{rank} trending this week"))
    this_year = now.year
    for row in library:
        if row.get("match_only") or not row.get("backdrop_url") or _foreign(row):
            continue
        added = row.get("added")
        if not isinstance(added, (int, float)) or added <= 0:
            continue
        if row.get("plex_added"):
            line = plex_line(added, now, episode=bool(row.get("new_episode")))
            if line:
                plex.append((added, _with(_view(row, reason="library", badges=["New"]), line)))
        elif (row.get("year") or 0) >= this_year - 1:
            line = added_line(added, now, PROVIDER_DAYS)
            if line:
                provider.append((added, _with(_view(row, reason="library", badges=["New"]), line)))
    plex_cards = [card for _, card in sorted(plex, key=lambda pair: -pair[0])]
    provider_cards = [card for _, card in sorted(provider, key=lambda pair: -pair[0])]
    out = _turns([trending, plex_cards, released, provider_cards])
    if len(out) < 3:
        out = _fill(out, library)
    return out[:HERO_LIMIT]


def _playable(card: dict[str, Any]) -> bool:
    return card.get("availability") == "play" and bool(card.get("backdrop_url"))


def _with(card: dict[str, Any], line: str) -> dict[str, Any]:
    return {**card, "reason": line}


def _turns(lists: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """One from each kind in turn, each title once (by id and by name)."""
    from .tvpicks import _name, key_of

    out: list[dict[str, Any]] = []
    keys: set[str] = set()
    names: set[str] = set()
    queues = [list(cards) for cards in lists]
    while len(out) < HERO_LIMIT and any(queues):
        for queue in queues:
            while queue:
                card = queue.pop(0)
                k, name = key_of(card), _name(card.get("title"))
                if k in keys or name in names:
                    continue
                keys.add(k)
                names.add(name)
                out.append(card)
                break
    return out


def _fill(out: list[dict[str, Any]], library: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Too little news: library titles with a picture, said plainly ("From your library"), never "new"."""
    from .tvexplore import _foreign, _has_art, _view
    from .tvpicks import _name

    names = {_name(card.get("title")) for card in out}
    ordered = sorted((row for row in library if not row.get("match_only") and row.get("backdrop_url")
                      and (row.get("availability") or "play") == "play" and not _foreign(row)),
                     key=lambda row: (not _has_art(row), -(row.get("added") or 0), -(row.get("year") or 0),
                                     str(row.get("title")).casefold()))
    for row in ordered:
        if len(out) >= 3:
            break
        name = _name(row.get("title"))
        if name in names:
            continue
        names.add(name)
        out.append(_with(_view(row, reason="library", badges=[]), LIBRARY))
    return out


# -- the words ------------------------------------------------------------------------------------------------------
def plex_line(added: float, now: datetime, *, episode: bool = False) -> str | None:
    """"Added to Plex today" / "yesterday" / "on Monday" / "Dec 14"; a show's new episode says so. None when older
    than PLEX_DAYS or in the future."""
    when = _when(added, now, PLEX_DAYS)
    if when is None:
        return None
    if episode:
        return "New episode on Plex" if when in ("today", "yesterday") else f"New episode on Plex {when}"
    return f"Added to Plex {when}"


def added_line(added: float, now: datetime, days: int) -> str | None:
    when = _when(added, now, days)
    return None if when is None else f"Added {when}"


def released_line(released: object, now: datetime) -> str | None:
    """"Released today" / "Released Dec 12", from TMDB's date; None for a date in the future or too long ago."""
    from .tvexplore import NEW_RELEASE_DAYS

    try:
        day = datetime.strptime(str(released), "%Y-%m-%d").date()
    except ValueError:
        return None
    age = (now.date() - day).days
    if age < 0 or age > NEW_RELEASE_DAYS:
        return None
    if age == 0:
        return "Released today"
    if age == 1:
        return "Released yesterday"
    return f"Released {_month_day(day, now)}"


def _when(stamp: float, now: datetime, days: int) -> str | None:
    tz: tzinfo | None = now.tzinfo
    try:
        then = datetime.fromtimestamp(float(stamp), tz)
    except (OverflowError, OSError, ValueError):
        return None
    age = (now.date() - then.date()).days
    if age < 0 or now - then > timedelta(days=days):
        return None
    if age == 0:
        return "today"
    if age == 1:
        return "yesterday"
    if age < 7:
        return f"on {then.strftime('%A')}"
    return _month_day(then.date(), now)


def _month_day(day: Any, now: datetime) -> str:
    text = f"{day.strftime('%b')} {day.day}"
    return text if day.year == now.year else f"{text}, {day.year}"
