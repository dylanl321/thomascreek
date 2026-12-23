"""Watching together: the page a TV shows when two or more people are picked on it.

The TV's picker names the person who picked and who sits with them (hub/tvwho.py, `with`). The hub then lays out
the page for the group, not for one of them:

  - What they watch together. Plays on that TV count for each of them and for the group's own history bucket
    (`group:<ids>`, upnext.who_key). Continue watching, "Because you watched" and the hero's line read that bucket
    only, so nobody's private viewing shows on the shared screen.
  - "Picks for Dylan and Avery" (row `together`): titles none of them has seen that fit every one of them. Each
    person's genre weights come from their own history and choices (hub/taste.py) and never leave the hub: a card
    says only that it suits the group, never who watched what.
  - Nobody's "Not for me" title, and no genre anyone wants less of, appears anywhere on the page.
  - A child in the group makes it the kids' page, narrowed to the strictest child's rating level (the routes do
    that with `allowed`).

No model call: the row is plain arithmetic over what the hub already knows, so it is there at once.
"""

from __future__ import annotations

import time
from typing import Any

from .upnext import GROUP_PREFIX

ROW_ID = "together"
ROW_LIMIT = 12
ROW_MIN = 3


def members(h: Any, who: str | None) -> list[dict[str, Any]]:
    """The household people a group bucket names (`group:<id>+<id>`), in that order; [] for any other bucket."""
    if not who or not who.startswith(GROUP_PREFIX):
        return []
    from .tvwho import people

    everyone = {p["id"]: p for p in people(h)}
    out = [everyone[pid] for pid in who[len(GROUP_PREFIX):].split("+") if pid in everyone]
    return out if len(out) > 1 else []


def kids(group: list[dict[str, Any]]) -> bool:
    """A child in the group makes it the kids' page."""
    return any(p.get("role") == "child" for p in group)


def allowed(h: Any, group: list[dict[str, Any]]) -> set[str] | None:
    """The ratings every child in the group may see (the strictest level wins); None when there is no child."""
    from . import kidratings

    sets = [kidratings.for_person(h, p["id"]) for p in group if p.get("role") == "child"]
    if not sets:
        return None
    out = set(sets[0])
    for more in sets[1:]:
        out &= more
    return out


def prefs(h: Any, group: list[dict[str, Any]]) -> dict[str, Any]:
    """Everyone's own choices folded into one: a title anyone said "Not for me" to and a genre anyone wants less
    of stay off the page; a genre counts as "more" only when everyone asked for it. Plays forgotten or paused by
    one person don't matter here: the group reads its own bucket."""
    from . import taste

    each = [taste.prefs(h.db, p["id"]) for p in group]
    hidden: dict[str, str] = {}
    less: list[str] = []
    for p in each:
        hidden.update(p["hidden"])
        less += [g for g in p["less"] if g not in less]
    more = [g for g in each[0]["more"] if all(g in p["more"] for p in each[1:]) and g not in less] if each else []
    return {"more": more, "less": less, "hidden": hidden, "base": {}, "paused_at": None, "pause_base": {}}


def title(group: list[dict[str, Any]]) -> str:
    from .tvwho import names

    return f"Picks for {names(group)}"


def reason(group: list[dict[str, Any]]) -> str:
    return "Something you'd both enjoy" if len(group) == 2 else "Something you'd all enjoy"


def row(h: Any, group: list[dict[str, Any]], cards: list[dict[str, Any]], *, watched_together: list[dict[str, Any]],
        taken: set[str], limit: int = ROW_LIMIT, now: float | None = None) -> dict[str, Any] | None:
    """"Picks for …": the cards that fit every person in the group best, none of them seen by any of them.

    A card ranks by the least any one person likes it (each person's genre weights scaled to their own strongest),
    then by how much they like it on average, so a title that suits everyone comes before one only some of them
    would pick, and one anyone leans against is left out; ties go to a picture and the better rated. A person with
    no history yet doesn't pull the score down. What fits nobody's history in particular (a kids' page for grown-ups
    who watch thrillers) still fills the row, well-rated titles with a picture first. None when fewer than ROW_MIN
    titles are left."""
    from . import taste
    from .tvpicks import _affinity, _name, key_of, seen
    from .tvhome import score as score_of
    from .tvpicks import taste as weigh

    now = time.time() if now is None else now
    scaled: list[dict[str, float]] = []
    seen_names = {_name(item["title"]) for item in watched_together}
    seen_keys = {item["key"] for item in watched_together}
    avoid: list[dict[str, Any]] = []
    for person in group:
        own = taste.prefs(h.db, person["id"])
        avoid.append(own)
        history = taste.adjust(seen(h, h.db.watch_bucket(f"person:{person['id']}"[:80]), cards), own)
        seen_names |= {_name(item["title"]) for item in history}
        seen_keys |= {item["key"] for item in history}
        weights = weigh(history, now, own)
        top = max([w for w in weights.values() if w > 0] or [0.0])
        if top > 0:
            scaled.append({g: w / top for g, w in weights.items()})

    def score(card: dict[str, Any]) -> tuple[float, float]:
        if not scaled:
            return 0.0, 0.0
        each = [_affinity(card, w) for w in scaled]
        return min(each), sum(each) / len(each)

    def rating(card: dict[str, Any]) -> float:
        return score_of(card.get("rating")) or score_of(card.get("vote_average")) or 0.0

    picked: list[tuple[float, float, float, bool, dict[str, Any]]] = []
    keys: set[str] = set()
    for card in cards:
        key = key_of(card)
        if not key or key in keys or key in taken:
            continue
        ids = {key, str(card.get("movie_id") or ""), str(card.get("series_id") or "")}
        if ids & seen_keys or _name(card.get("title")) in seen_names:
            continue
        if any(taste.avoided(card, p) for p in avoid):
            continue
        least, mean = score(card)
        if least < 0:
            continue
        keys.add(key)
        picked.append((least, mean, rating(card), bool(card.get("backdrop_url") or card.get("poster_url")), card))
    picked.sort(key=lambda t: (-t[0], -t[1], not t[3], -t[2]))
    line = reason(group)
    items = [{**card, "reason": line} for *_, card in picked[:limit]]
    if len(items) < ROW_MIN:
        return None
    return {"id": ROW_ID, "title": title(group), "reason": line, "items": items}
