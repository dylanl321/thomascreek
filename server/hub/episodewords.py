"""What an episode is called, in the words every screen shows: the show, and "S3 E9 · Mr. Monk and the Blackout".

The TV's player and the wall tablet said only "S3E9" (Dylan, Dec 26 2026). A TV reports the episode it plays by its
id, so the hub names it here, once, instead of each screen making up its own line (rule 1). A provider's episode is
read from the catalog. A Plex episode is asked for once (`learn`) and then kept in memory; until that answer is here,
or when Plex is down, a screen keeps the words the TV sent."""

from __future__ import annotations

import logging
from typing import Any

from . import episodenames, tvnames, upnext

log = logging.getLogger("hub.episodewords")

KEEP = 500      # Plex episodes remembered; the oldest go first


def _kept(h: Any) -> dict[str, dict[str, Any]]:
    found = getattr(h, "_episode_words", None)
    if not isinstance(found, dict):
        found = h._episode_words = {}
    return found


def _words(show: object, season: object, number: object, name: object) -> dict[str, Any] | None:
    """`{show?, season?, number?, name?, line?}`, whichever parts are known. None when nothing is."""
    called = " ".join(str(show or "").split())[:100]
    num, own = upnext.episode_parts({"season": season, "number": number, "title": name, "series_name": called})
    own = own[:100].strip()
    out: dict[str, Any] = {"show": called or None, "name": own or None,
                           "line": " · ".join(p for p in (num, own) if p) or None}
    for key, value in (("season", season), ("number", number)):
        if isinstance(value, int) and not isinstance(value, bool):
            out[key] = value
    return {k: v for k, v in out.items() if v is not None} or None


def name(cat: Any, row: dict[str, Any]) -> str:
    """A provider episode's own name, out of a file name like "EN - Monk (2002) - S01E02 - Two". `row` has its `title`,
    `season`, `number`, `series_id` and `series_name`. One without a name ("Episode 9") gets the real one from TMDB
    where the house knows it."""
    return episodenames.better(cat, row, upnext.bare_name(row))


def of(h: Any, episode_id: object) -> dict[str, Any] | None:
    """The episode's words from what the hub has at hand; never waits. None when it doesn't know the episode."""
    ref = str(episode_id or "")
    if not ref.startswith("ep:"):
        return _kept(h).get(ref)
    cat = getattr(h, "tv_catalog", None)
    try:
        row = cat.episode(ref) if cat is not None else None
    except Exception as exc:  # noqa: BLE001  a catalog still loading: the TV's own words stay
        log.info("episode words: the catalog didn't answer (%s)", type(exc).__name__)
        return None
    if not row:
        return None
    return _words(tvnames.polish(str(row.get("series_name") or ""))[0], row.get("season"), row.get("number"),
                  name(cat, row))


def remember(h: Any, episode_id: str, *, show: object, season: object, number: object,
             name: object) -> dict[str, Any] | None:
    """A Plex episode's words, as Plex gave them."""
    words = _words(show, season, number, name)
    if words is not None and episode_id.isdigit():
        kept = _kept(h)
        kept.pop(episode_id, None)
        kept[episode_id] = words
        while len(kept) > KEEP:
            kept.pop(next(iter(kept)))
    return words


async def learn(h: Any, episode_id: object) -> dict[str, Any] | None:
    """The words, asking Plex once for an episode of its own. A provider's nameless episode is looked up behind."""
    ref = str(episode_id or "")
    words = of(h, ref)
    if ref.startswith("ep:"):
        episodenames.kick(h.tv_catalog)
    if words is not None or not ref.isdigit() or not getattr(getattr(h, "plex", None), "enabled", False):
        return words
    from .playersegments import plex_item

    item = await plex_item(h, ref)
    if item is None or item.get("kind") != "episode":
        return None
    return remember(h, ref, show=item.get("show"), season=item.get("season"), number=item.get("number"),
                    name=item.get("title"))


def title(words: dict[str, Any] | None) -> str | None:
    """Both in one line, "Monk · S3 E9 · Mr. Monk and the Blackout"; None without words."""
    return " · ".join(p for p in ((words or {}).get("show"), (words or {}).get("line")) if p) or None
