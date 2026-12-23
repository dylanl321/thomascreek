"""AI shelves for the Ambiance section: what to put on the TVs this week, found on YouTube by the hub.

The fixed categories in ``ambient_scenes.CATEGORIES`` are always there. On top of them the hub plans a few
shelves for the moment: the season, holidays in the next three weeks, and what the house favorited. The plan
is Claude's (the house brain's cheap tier) and is only words: a title, a YouTube search and a one-line "why"
for each shelf. The hub runs the searches itself, with the same filters as the fixed categories (long videos
only, no live streams, the word filter, blocked channels).

Every AI step has a plain fallback (``PLAIN``): a table of shelves per occasion and season, plus a "More like
your favorites" shelf made from the newest favorite's channel. The plan is kept for a week, or until the
occasion or the favorites change.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from datetime import date, datetime, timedelta
from typing import Any

log = logging.getLogger("hub.ambient")

PLAN_EVERY_S = 7 * 24 * 3600
MAX_SHELVES = 6
LOOKAHEAD_DAYS = 21
_QUERY = re.compile(r"^[\w\s'&,.\-]{3,80}$", re.U)

# (id, first day, last day) as (month, day); a range may wrap the new year.
OCCASIONS: tuple[tuple[str, tuple[int, int], tuple[int, int]], ...] = (
    ("new_year", (12, 26), (1, 2)),
    ("valentines", (2, 1), (2, 14)),
    ("st_patricks", (3, 8), (3, 17)),
    ("july_4", (6, 25), (7, 4)),
    ("halloween", (10, 1), (10, 31)),
    ("christmas", (12, 1), (12, 26)),
)
OCCASION_WORDS = {
    "new_year": "New Year's", "valentines": "Valentine's Day", "st_patricks": "St. Patrick's Day",
    "july_4": "the Fourth of July", "halloween": "Halloween", "christmas": "Christmas",
    "easter": "Easter", "thanksgiving": "Thanksgiving",
}

# title, YouTube search, why. Each is family-friendly: the searches are fixed words, never typed on a TV.
PLAIN: dict[str, list[tuple[str, str, str]]] = {
    "christmas": [
        ("Christmas by the fire", "christmas fireplace ambience crackling fire 4k", "For the holidays"),
        ("Snowy Christmas village", "christmas village snowfall ambience 4k", "For the holidays"),
        ("Christmas lights at night", "christmas lights night ambience 4k relaxing", "For the holidays"),
        ("Holiday jazz cafe", "christmas jazz coffee shop ambience snow", "For the holidays"),
    ],
    "new_year": [
        ("New Year's Eve lights", "new years eve city lights snow ambience 4k", "For New Year's"),
        ("Cozy winter night", "cozy winter night cabin ambience snow", "For a winter evening"),
    ],
    "valentines": [("Valentine's cafe", "valentines day cozy cafe ambience jazz", "For Valentine's Day")],
    "st_patricks": [("Irish countryside", "irish countryside ambience 4k nature", "For St. Patrick's Day")],
    "easter": [("Spring garden", "spring garden flowers birds ambience 4k", "For Easter")],
    "july_4": [("Summer night fireworks", "summer night fireworks lake ambience", "For the Fourth of July")],
    "halloween": [("Haunted-ish harvest", "cozy halloween ambience pumpkins autumn night", "For Halloween")],
    "thanksgiving": [("Thanksgiving kitchen", "thanksgiving cozy kitchen autumn ambience", "For Thanksgiving")],
    "winter": [
        ("Snowy cabin", "snowy cabin winter ambience 4k", "For a winter evening"),
        ("Winter forest snowfall", "winter forest snowfall ambience 4k", "For a winter evening"),
    ],
    "spring": [("Spring rain", "spring rain garden ambience 4k", "For spring")],
    "summer": [("Lake at sunset", "lake sunset summer ambience 4k", "For summer")],
    "autumn": [("Autumn leaves", "autumn leaves forest ambience 4k", "For autumn")],
}

SYSTEM = """You plan the Ambiance section of a family's TVs: long YouTube "ambience" videos (fireplaces, snowy
cabins, holiday villages, cafes, nature) that play in the background. Two children (5 and 9) live in the house.

From the date, the occasions coming up, the season and what the family favorited, plan 3 to 6 shelves for this
week. Each shelf has:
- title: 2 to 5 words, plain, shown on the TV ("Christmas by the fire").
- query: the YouTube search words that find long ambience videos for it, 3 to 10 words, no quotes, no
  hashtags, family-friendly ("christmas fireplace ambience crackling fire 4k").
- why: one short line shown under the title ("For the holidays", "Because you saved Snowy Cabin Porch").
- kid_ok: false only if the shelf is not for young children (never pick scary, horror or adult themes).

Lead with the nearest holiday when one is close, then the season. When there are favorites, make one shelf
(called for_you) that finds more like them, and say which favorite in its why. Do not repeat the fixed
categories listed. Reply as JSON."""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "shelves": {"type": "array", "items": {
            "type": "object",
            "properties": {"title": {"type": "string"}, "query": {"type": "string"}, "why": {"type": "string"},
                           "kid_ok": {"type": "boolean"}},
            "required": ["title", "query", "why", "kid_ok"], "additionalProperties": False}},
        "for_you": {"anyOf": [{"type": "null"}, {
            "type": "object",
            "properties": {"title": {"type": "string"}, "query": {"type": "string"}, "why": {"type": "string"}},
            "required": ["title", "query", "why"], "additionalProperties": False}]},
    },
    "required": ["shelves", "for_you"],
    "additionalProperties": False,
}


def easter(year: int) -> date:
    """Western Easter (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month = (h + m - 7 * n + 114) // 31
    day = (h + m - 7 * n + 114) % 31 + 1
    return date(year, month, day)


def thanksgiving(year: int) -> date:
    first = date(year, 11, 1)
    return first + timedelta(days=(3 - first.weekday()) % 7 + 21)


def _in(day: date, start: tuple[int, int], end: tuple[int, int]) -> bool:
    md = (day.month, day.day)
    return start <= md <= end if start <= end else (md >= start or md <= end)


def occasions(moment: datetime, ahead: int = LOOKAHEAD_DAYS) -> list[str]:
    """Holidays on now or within `ahead` days, nearest first."""
    today = moment.date()
    found: dict[str, int] = {}
    for offset in range(ahead + 1):
        day = today + timedelta(days=offset)
        for oid, start, end in OCCASIONS:
            if oid not in found and _in(day, start, end):
                found[oid] = offset
        for oid, when, lead in (("easter", easter(day.year), 14), ("thanksgiving", thanksgiving(day.year), 21)):
            if oid not in found and when - timedelta(days=lead) <= day <= when:
                found[oid] = offset
    return sorted(found, key=lambda k: found[k])


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]
    return "ai-" + (s or "shelf")


def clean_query(text: object) -> str | None:
    q = " ".join(str(text or "").replace('"', " ").split())
    return q if _QUERY.fullmatch(q) else None


def plain_plan(moment: datetime, favorites: list[dict[str, Any]], season: str) -> dict[str, Any]:
    shelves: list[dict[str, Any]] = []
    for key in occasions(moment) + [season]:
        for title, query, why in PLAIN.get(key, []):
            shelves.append({"title": title, "query": query, "why": why, "kid_ok": True})
    for_you = None
    if favorites:
        fav = favorites[0]
        base = fav.get("channel") or fav.get("title") or ""
        found = clean_query(f"{base} ambience")
        if found:
            for_you = {"title": "More like your favorites", "query": found,
                       "why": f"Because you saved {str(fav.get('title') or '')[:60]}"}
    return {"by": "plain", "shelves": shelves[:MAX_SHELVES], "for_you": for_you}


def plan_key(moment: datetime, favorites: list[dict[str, Any]]) -> str:
    week = moment.isocalendar()
    favs = ",".join(sorted(str(f.get("id")) for f in favorites[:30]))
    raw = f"{week[0]}-{week[1]}|{','.join(occasions(moment))}|{favs}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _shelf(raw: Any, banned: re.Pattern[str], taken: set[str]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    title = " ".join(str(raw.get("title") or "").split())[:40]
    query = clean_query(raw.get("query"))
    why = " ".join(str(raw.get("why") or "").split())[:80]
    if not title or not query or banned.search(title + " " + query) or slug(title) in taken:
        return None
    taken.add(slug(title))
    return {"title": title, "query": query, "why": why, "kid_ok": raw.get("kid_ok") is not False}


async def ai_plan(hub: Any, moment: datetime, favorites: list[dict[str, Any]], season: str,
                  fixed: list[str], banned: re.Pattern[str]) -> dict[str, Any] | None:
    """The brain's plan, or None (no key, brain off, timeout, nothing usable) so the plain one is used."""
    brain = getattr(hub, "brain", None)
    if brain is None or not brain.on or not brain.has_key():
        return None
    payload = {
        "date": moment.strftime("%A %B %d %Y"),
        "season": season,
        "occasions_soon": [OCCASION_WORDS.get(o, o) for o in occasions(moment)],
        "fixed_categories": fixed,
        "favorites": [{"title": f.get("title"), "channel": f.get("channel")} for f in favorites[:20]],
    }
    started = time.monotonic()
    try:
        thought = await brain.router.think(system=SYSTEM, payload=payload, schema=SCHEMA, tier="cheap",
                                           escalate=False, max_tokens=900, feature="ambient", trigger="plan")
    except Exception as exc:  # noqa: BLE001
        log.info("ambient plan: %s", type(exc).__name__)
        return None
    data = thought.data or {}
    taken: set[str] = set()
    shelves = [s for s in (_shelf(r, banned, taken) for r in data.get("shelves") or []) if s][:MAX_SHELVES]
    for_you = _shelf(data.get("for_you"), banned, taken) if favorites else None
    if not shelves:
        return None
    log.info("ambient plan by AI: %d shelves in %d ms", len(shelves), int((time.monotonic() - started) * 1000))
    return {"by": "ai", "shelves": shelves, "for_you": for_you}
