"""Find something to watch: a few quick questions, then titles the house can play now, chosen with fresh news.

Dylan, Dec 11 2026: "Add a find what to watch which asks some questions and uses ai to determine making sure it uses
up to date sources." The hub asks the questions (`questions`), so every TV and phone shows the same ones; the screens
draw them and send the answers back (`find`).

Where the freshness comes from:
- TMDB's trending, now-playing and top-rated lists, which the Explore feed reads every six hours (tvexplore), already
  matched to the house's own copies.
- "The week's news": what films and shows people are talking about this week, written by the model after a web search
  (`refresh_news`, kept for `find_news_hours`, refreshed in the background when a screen opens the questions).

What makes a title worth offering (Dylan, Dec 24 2026: "these arent good. and are mostly animes"): how well known it
is (TMDB popularity), what this person watches and what they have not seen yet, and a mix rather than a wall of one
thing. A score out of ten alone says little: a handful of fans give an unknown anime a 9. Titles on another language's
shelf come last, and cartoons take a place or two of a grown-up's answer unless that is what they watch.

Only titles the caller may play are ever candidates: the kids' library for a child, a kids' TV, or when a grown-up
answers "the whole family" or "the kids"; porn never (tvexplore._library). The model only picks among those numbers
and writes the one-line why; without it (no key, off, over the cap, a child asking) plain scoring answers. A child's
own answers are never sent to the model, like Ask (tvask).
"""

from __future__ import annotations

import asyncio
import hashlib
import heapq
import logging
import math
import re
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, NamedTuple
from urllib.parse import unquote

log = logging.getLogger("hub.tvfind")

JOB = "tv_find"
NEWS_JOB = "tv_find_news"
NEWS_KV = "tv.find.news"
LIMIT = 8
CANDIDATES = 40
# The model answers in a few seconds; past this the plain picks answer so nobody waits on a slow model.
MODEL_TIMEOUT_S = 12.0
# A press is answered within this, whatever else the hub is doing: the screens give up a little after 8 s. The
# model gets what is left of it after the library and the ranking; past it the plain picks answer.
PRESS_DEADLINE_S = 6.0
# A screen that already shows the plain picks waits longer for the model's: nobody is looking at a blank screen, and
# giving up early left the plain picks there for good (Dec 24 2026 live check: two of three asks).
BEHIND_PLAIN_S = 14.0
# A model call that failed at once is tried again when this much of its time is left.
RETRY_LEFT_S = 4.0
# With film or series left open, at least this many of each among LIMIT picks, and among the model's candidates
# (Dec 24 2026 live check: "Big action" came back as eight series).
EACH_KIND = 2
EACH_KIND_CANDIDATES = 12
# Fewer than this from the model and the best plain picks fill the row, so an answer is never one lonely card.
FILL_TO = 6
# In one answer of LIMIT: how many cartoons (any animation) and how many anime a grown-up gets, and how many when the
# mood is one that cartoons suit or the person watches them. A child's answer has no limit on cartoons, only on anime.
CARTOONS, CARTOONS_MOOD, CARTOONS_FAN = 2, 3, 5
ANIME, ANIME_FAN = 1, 4
CARTOON_MOODS = ("feelgood", "cozy", "adventure")
# Moods a cartoon doesn't answer, unless the person watches them (Dec 24 2026 live check: Twisted-Wonderland for "Edge
# of my seat").
NO_CARTOON_MOODS = ("thrill", "scary", "romance", "learn")
# Genres that say a title is not really the mood, whatever else it carries (Dec 24 2026 live check: Monk, Psych and
# Desperate Housewives for "Edge of my seat", a comedy game show for "Big action"): crime with jokes is not tense.
OFF_MOOD: dict[str, frozenset[str]] = {
    "thrill": frozenset({"comedy", "romance", "family", "soap", "reality", "talk", "kids", "music"}),
    "action": frozenset({"comedy", "romance", "soap", "reality", "talk", "music"}),
    "scary": frozenset({"comedy", "family", "kids", "romance", "reality"}),
    "laugh": frozenset({"horror", "war", "documentary", "thriller", "crime"}),
}
OFF_MOOD_STEP = 5.0
# For grown-ups these leave the list altogether while KEEP_TRUE others are left: marked down, a title on this week's
# trending list still came back (Dec 24 2026 live check: Club Kid, a drama, for "A good laugh"; The Cat In The Hat for
# "Big action"). An action comedy stays, only marked down.
NOT_THE_MOOD: dict[str, frozenset[str]] = {
    **OFF_MOOD,
    "action": frozenset({"family", "kids", "romance", "soap", "reality", "talk", "music"}),
}
# As a title's first genre this says the mood is only a touch of it.
NOT_FIRST: dict[str, frozenset[str]] = {"laugh": frozenset({"drama"})}
KEEP_TRUE = 24
# TMDB says the title was made in another language: it can still win on being a hit, but not over the house's own.
OTHER_LANGUAGE_STEP = 4.0
# A title offered lately steps back in the next answers, so asking again brings something else (Dec 24 2026 live
# check: three titles were in three of four answers).
# They are left out of the list the model sees too, or it picks the same famous ones again (Dec 24 2026: the same
# eight, 17 minutes later), as long as this many others are left.
OFFERED_S = 24 * 3600.0
OFFERED_LEAVES = 16
# TMDB popularity from which a title counts as known, so its score out of ten means something.
KNOWN_POP = 5.0
RELAXED_REPLY = "Nothing in the library is that short, so here are the closest fits."
POOL_TTL_S = 600.0
# An old pool still answers this long, while the next is built behind it.
POOL_KEEP_S = 12 * 3600.0
# A ranking is kept per answer set (before "Show me others" skips), its best this many and the total.
RANK_KEEP = 300
# Pictures of the best candidates are fetched into the art cache while the model chooses, so the picks don't
# arrive as initials.
WARM_ART = 16
NEWS_TIMEOUT_S = 120.0
ANSWER_TTL_S = 600.0
# The skip list a screen sends is at most this long (the route's limit), so no page is fetched ahead past it.
SKIP_MAX = 60

# The words a screen shows while the model thinks, in order. The hub says them so every screen says the same.
STEPS = ("Reading this week's news", "Looking through your library", "Choosing for you")
STEPS_PLAIN = ("Looking through your library", "Choosing for you")

ANY = {"id": "any", "label": "Surprise me"}

# Each mood: its label, and the genre words that fit it (matched against the catalog's genre text).
MOODS: dict[str, tuple[str, tuple[str, ...]]] = {
    "laugh": ("A good laugh", ("comedy", "sitcom")),
    "thrill": ("Edge of my seat", ("thriller", "action", "crime", "mystery", "suspense")),
    "feelgood": ("Feel-good", ("family", "comedy", "romance", "music", "animation")),
    "cozy": ("Something cozy", ("family", "animation", "romance", "comedy", "christmas", "holiday")),
    "mind": ("Mind-bending", ("science fiction", "sci-fi", "mystery", "fantasy", "thriller")),
    "action": ("Big action", ("action", "adventure", "war", "western")),
    "learn": ("Learn something", ("documentary", "history", "nature", "biography")),
    "scary": ("Scary", ("horror", "thriller")),
    "romance": ("Romance", ("romance",)),
    "adventure": ("An adventure", ("adventure", "fantasy", "animation", "family")),
}
ADULT_MOODS = ("laugh", "thrill", "feelgood", "mind", "action", "learn", "scary", "romance")
KIDS_MOODS = ("laugh", "adventure", "cozy", "learn", "action")

TIMES: dict[str, tuple[str, int | None]] = {
    "short": ("Under 30 minutes", 35 * 60),
    "hour": ("About an hour", 75 * 60),
    "film": ("A whole film", 150 * 60),
    "evening": ("All evening", None),
}

SYSTEM = """You help a family find something to watch tonight from their own library.

You get their answers to a few quick questions, today's date, and numbered candidates. Every candidate is playable \
and allowed for whoever is watching. Some carry fresh signals: "trending" (TMDB's list this week, with its place), \
"news" (what the web is saying about it this week) or "acclaimed".

Answer with:
- picks: 6 to 8 objects {n, why} when that many fit, best fit first. n is a candidate number; why is one short \
line (under 70 characters) saying why it fits them now. Prefer fresh signals when they asked for new or trending \
titles; every pick must fit the mood they chose (a crime drama is not a good laugh); never invent facts beyond \
what a candidate says. Prefer titles most people have heard of ("known" is TMDB popularity, higher is better known), \
and use "likes" and "watched", when given, for what suits them. Vary the picks: different kinds of titles, and at \
most one anime unless they watch anime. When they did not choose between a film and a series, give some of each.
- reply: one warm line (under 90 characters) introducing the picks. No exclamation marks.

Use only numbers you were given. Fewer picks only when few candidates fit at all."""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "picks": {"type": "array", "items": {
            "type": "object", "properties": {"n": {"type": "integer"}, "why": {"type": "string"}},
            "required": ["n", "why"], "additionalProperties": False}},
        "reply": {"type": "string"},
    },
    "required": ["picks", "reply"], "additionalProperties": False,
}

NEWS_SYSTEM = """You keep a family's TV hub up to date on what people are watching this week.

Search the web for films and TV series that are new, trending or being talked about right now (new releases in \
cinemas and on streaming, finales, awards buzz, holiday favorites people are watching this week). Use sources from \
the last two weeks.

Answer with JSON only, no other words:
{"items": [{"title": "...", "year": 2026, "kind": "movie" or "series", "news": "one short line on why people are \
watching it this week"}]}
Up to 40 items, most talked about first. Titles as they are officially written."""

_answers: dict[str, tuple[float, dict[str, Any]]] = {}
_pools: dict[bool, tuple[float, Any]] = {}
_ranks: dict[str, tuple[float, list[Any], int, bool]] = {}
# Answers being worked out now (a guess from `prefetch`, the next "Show me others" page, or a press), by memo key.
_inflight: dict[str, asyncio.Task[Any]] = {}
# One build of each pool at a time: guesses and presses that arrive together wait for the same build (QA, Dec 12:
# four guesses each walking the whole library after a restart took 50 s).
_pool_builds: dict[bool, asyncio.Task[Any]] = {}
_news_task: asyncio.Task[Any] | None = None
_pool_task: asyncio.Task[Any] | None = None


def questions(*, kids: bool, child: bool) -> list[dict[str, Any]]:
    """The questions, in order. A child's screen is not asked who is watching and gets the kids' moods."""
    out: list[dict[str, Any]] = []
    if not child:
        out.append({"id": "who", "text": "Who's watching?", "options": [
            {"id": "me", "label": "Just me"}, {"id": "grownups", "label": "Grown-ups"},
            {"id": "family", "label": "The whole family"}, {"id": "kids", "label": "The kids"}]})
    moods = KIDS_MOODS if (kids or child) else ADULT_MOODS
    out.append({"id": "mood", "text": "What are you in the mood for?",
                "options": [{"id": m, "label": MOODS[m][0]} for m in moods] + [ANY]})
    out.append({"id": "time", "text": "How much time have you got?",
                "options": [{"id": t, "label": label} for t, (label, _) in TIMES.items()] + [ANY]})
    out.append({"id": "kind", "text": "A film or a show?", "options": [
        {"id": "movie", "label": "A film"}, {"id": "series", "label": "A show"}, {"id": "any", "label": "Either"}]})
    out.append({"id": "fresh", "text": "Something new or an old favorite?", "options": [
        {"id": "new", "label": "Brand new"}, {"id": "trending", "label": "What everyone's watching"},
        {"id": "classic", "label": "A classic"}, {"id": "any", "label": "Don't mind"}]})
    return out


def page(h: Any, *, kids: bool, child: bool) -> dict[str, Any]:
    """`GET /v1/tv/find`: the questions, the progress words and how fresh the news is. Old news starts a refresh."""
    news = _news(h)
    ai = _ready(h) and not child
    if ai:
        kick_news(h)
    # The library pool is built while the person answers, so the answer doesn't wait for it.
    kick_pool(h, [True] if kids else [False, True])
    return {
        "title": "Find something to watch",
        "questions": questions(kids=kids, child=child),
        "steps": list(STEPS if ai else STEPS_PLAIN),
        "ai": ai,
        "news_at": _iso(news.get("at")) if news.get("at") else None,
        "sources": _sources(h, news),
    }


def clean_answers(raw: Any) -> dict[str, str]:
    """Only known questions and options; anything else is dropped, never trusted."""
    allowed = {q["id"]: {o["id"] for o in q["options"]} for q in questions(kids=False, child=False)}
    allowed["mood"] = set(MOODS) | {"any"}
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            if key in allowed and isinstance(value, str) and value in allowed[key]:
                out[key] = value
    return out


def kids_for(answers: dict[str, str], kids: bool) -> bool:
    """Kids' library: a child or a kids' screen always; a grown-up when they answer family or kids."""
    return kids or answers.get("who") in ("family", "kids")


def _memo_key(answers: dict[str, str], skip_set: set[str], *, kids: bool, child: bool, who: str | None,
              allow_key: str) -> str:
    return f"{who}|{kids}|{child}|{allow_key}|{sorted(answers.items())}|{sorted(skip_set)}"


async def find(h: Any, answers: dict[str, str], *, who: str | None, **kw: Any) -> dict[str, Any]:
    """`_find`, noting what it offered so the next answers bring something else."""
    answer = await _find(h, answers, who=who, **kw)
    _note_offered(who, answers, answer.get("items") or [])
    return answer


def _note_offered(who: str | None, answers: dict[str, str], items: list[dict[str, Any]]) -> None:
    if len(_offered) > 50:
        _offered.clear()
    mine, now = _offered.setdefault(who or "", {}), time.time()
    for name in [n for n, (at, _a) in mine.items() if now - at > OFFERED_S]:
        del mine[name]
    for item in items:
        name = norm(str(item.get("title") or ""))
        # The first time these answers brought it counts: the plain picks and the full answer are one ask.
        if name not in mine or mine[name][1] != str(sorted(answers.items())):
            mine[name] = (now, str(sorted(answers.items())))


def _tired(who: str | None, answers: dict[str, str]) -> set[str]:
    """Names offered lately to this viewer: by other answers, or by these long enough ago to be another ask."""
    now, asked = time.time(), str(sorted(answers.items()))
    return {name for name, (at, by) in list(_offered.get(who or "", {}).items())
            if now - at < OFFERED_S and (by != asked or now - at > ANSWER_TTL_S)}


def _untired(scored: list[Any], who: str | None, answers: dict[str, str]) -> list[Any]:
    """The ranking without what was offered lately; with too few others left, those come first and the rest after."""
    tired = _tired(who, answers)
    if not tired:
        return scored
    fresh = [row for row in scored if _plain_name(row[0]) not in tired]
    if len(fresh) >= OFFERED_LEAVES:
        return fresh
    return fresh + [row for row in scored if _plain_name(row[0]) in tired]


# What each viewer was offered: name -> (when, by which answers). In memory: a restart only forgets it.
_offered: dict[str, dict[str, tuple[float, str]]] = {}


async def _find(h: Any, answers: dict[str, str], *, kids: bool, child: bool, who: str | None,
               skip: list[str] | None = None, timing: dict[str, int] | None = None,
               allow: Callable[[dict[str, Any]], bool] | None = None, allow_key: str = "",
               ahead: bool = True, plain: bool = False) -> dict[str, Any]:
    """{reply, items, by: ai|rules, sources, news_at, pending}. Never raises for a model problem; plain scoring
    stands in.
    `timing` (optional) gets the milliseconds of each part (pool, rank, model), for the route's Server-Timing.
    `allow` (optional) keeps only the cards a child's rating level allows, before ranking, so the model and the
    fill choose among titles the watcher may see; `allow_key` names that level for the memo.

    An answer already being worked out (a guess started by `prefetch`, or the same press twice) is waited for, not
    asked again. With `ahead`, the next "Show me others" page is started in the background once this one is out.

    With `plain`, the plain picks come back at once and the full answer is started behind them; `pending` says the
    same press without `plain` may bring the model's picks (a screen sends both and swaps when the second lands;
    Dec 23 2026 walk: the result took 6 s while the news was read)."""
    timing = timing if timing is not None else {}
    # Whose taste and history count: not a grown-up's own when they answer for the family or the kids.
    viewer = who if (child or not kids) else None
    skip_set = set(skip or [])
    memo_key = _memo_key(answers, skip_set, kids=kids, child=child, who=who, allow_key=allow_key)
    t0 = time.monotonic()
    hit = _answers.get(memo_key)
    if hit and time.time() - hit[0] < ANSWER_TTL_S:
        timing["memo"] = 0
        answer = hit[1]
    elif plain and not child and _ready(h):
        if memo_key not in _inflight:
            _start(memo_key, _work(h, answers, kids=kids, child=child, who=who, skip_set=skip_set,
                                   timing={}, allow=allow, allow_key=allow_key, memo_key=memo_key))
        timing["plain"] = 1
        if len(_plain_shown) > 100:
            _plain_shown.clear()
        _plain_shown[memo_key] = time.monotonic()
        with _pressing(_rank_key(answers, _news(h), kids=kids, allow_key=allow_key, viewer=viewer)):
            quick = await _plain_now(h, answers, kids=kids, viewer=viewer, who=who, skip_set=skip_set, allow=allow,
                                     allow_key=allow_key, build=True)
        return {**quick, "pending": True}
    else:
        task = _inflight.get(memo_key)
        if task is None:
            task = _start(memo_key, _work(h, answers, kids=kids, child=child, who=who, skip_set=skip_set,
                                          timing=timing, allow=allow, allow_key=allow_key, memo_key=memo_key))
        else:
            timing["ahead"] = 1  # started earlier by a guess or another press: only the wait is left
        try:
            with _pressing(_rank_key(answers, _news(h), kids=kids, allow_key=allow_key, viewer=viewer)):
                try:
                    answer = await asyncio.wait_for(asyncio.shield(task), PRESS_DEADLINE_S + 0.5)
                except asyncio.TimeoutError:
                    if time.monotonic() - _plain_shown.get(memo_key, -1e9) > BEHIND_PLAIN_S:
                        raise
                    answer = await asyncio.wait_for(asyncio.shield(task), BEHIND_PLAIN_S - PRESS_DEADLINE_S - 0.5)
        except asyncio.TimeoutError:
            # Still working (a cold start, a slow model): the plain picks now, the full answer later from memo.
            timing["late"] = 1
            late = await _plain_now(h, answers, kids=kids, viewer=viewer, who=who, skip_set=skip_set, allow=allow,
                                    allow_key=allow_key)
            return {**late, "pending": True}
        if timing.get("ahead"):
            timing["wait"] = round((time.monotonic() - t0) * 1000)
    if ahead and answer.get("more") and len(skip_set) + len(answer.get("items") or []) <= SKIP_MAX:
        nxt = skip_set | {str(i.get("key") or key_of(i)) for i in answer.get("items") or []}
        nkey = _memo_key(answers, nxt, kids=kids, child=child, who=who, allow_key=allow_key)
        if nkey not in _inflight and nkey not in _answers:
            _start(nkey, _work(h, answers, kids=kids, child=child, who=who, skip_set=nxt, timing={},
                               allow=allow, allow_key=allow_key, memo_key=nkey))
    return {**answer, "pending": False}


# When the plain picks for an answer set were asked for, by memo key: that screen is not blank while it waits.
_plain_shown: dict[str, float] = {}

# How the model did since the start, for /v1/ping/timings: counts, times and why it missed, nothing of the answers.
_tally: dict[str, Any] = {"answered": 0, "missed": 0, "retried": 0, "last_ms": 0, "max_ms": 0, "why": {}}


def _count(miss: str | None, ms: int) -> None:
    _tally["answered" if miss is None else "missed"] += 1
    _tally["last_ms"], _tally["max_ms"] = ms, max(ms, _tally["max_ms"])
    if miss is not None:
        why = re.sub(r"[^A-Za-z0-9 _]", "", miss)[:40] or "unknown"
        if why in _tally["why"] or len(_tally["why"]) < 12:
            _tally["why"][why] = _tally["why"].get(why, 0) + 1
        log.info("find: no picks from the model after %d ms: %s", ms, why)


def tally() -> dict[str, Any]:
    return {**_tally, "why": dict(_tally["why"])}


def prefetch(h: Any, answers: dict[str, str], *, kids: bool, child: bool, who: str | None,
             allow: Callable[[dict[str, Any]], bool] | None = None, allow_key: str = "") -> int:
    """With one question left, start the answer for each of its options in the background, so the last press
    finds its picks ready or nearly so. Only when the AI would be asked (plain picks are quick anyway). The
    number of answers started."""
    if child or not _ready(h):
        return 0
    left = [q for q in questions(kids=kids, child=child) if q["id"] not in answers]
    if len(left) != 1:
        return 0
    started = 0
    for option in left[0]["options"]:
        full = {**answers, left[0]["id"]: option["id"]}
        key = _memo_key(full, set(), kids=kids, child=child, who=who, allow_key=allow_key)
        hit = _answers.get(key)
        if key in _inflight or (hit and time.time() - hit[0] < ANSWER_TTL_S):
            continue
        _start(key, _work(h, full, kids=kids, child=child, who=who, skip_set=set(), timing={}, allow=allow,
                          allow_key=allow_key, memo_key=key))
        started += 1
    return started


def _start(key: str, work: Any) -> asyncio.Task[Any]:
    if len(_inflight) > 40:  # a runaway guard; a dropped guess is only asked again when pressed
        for old in [k for k, t in _inflight.items() if t.done()]:
            _inflight.pop(old, None)
    task: asyncio.Task[Any] = asyncio.get_running_loop().create_task(work)
    _inflight[key] = task
    task.add_done_callback(lambda _t: _inflight.pop(key, None))
    return task


async def _work(h: Any, answers: dict[str, str], *, kids: bool, child: bool, who: str | None, skip_set: set[str],
                timing: dict[str, int], allow: Callable[[dict[str, Any]], bool] | None, allow_key: str,
                memo_key: str) -> dict[str, Any]:
    t0 = time.monotonic()
    cards, fresh = await _pool_cached(h, kids)
    t1 = time.monotonic()
    news = _news(h)
    viewer = who if (child or not kids) else None
    best, total, relaxed = await _ranked(h, cards, fresh, news, answers, kids=kids, allow=allow, allow_key=allow_key,
                                         viewer=viewer)
    person = _viewers.get(viewer or "", (0.0, NOBODY))[1]
    caps = _caps(answers, kids=kids, person=person)
    scored = [row for row in best if key_of(row[0]) not in skip_set] if skip_set else best
    # A mood asked for is kept to when enough titles fit it: a crime drama is no answer to "a good laugh".
    scored = _untired(_keep_mood(scored, answers, kids=kids), who, answers)
    t2 = time.monotonic()
    timing["pool"], timing["rank"] = round((t1 - t0) * 1000), round((t2 - t1) * 1000)
    _warm_art(h, scored[:WARM_ART])
    answer: dict[str, Any] | None = None
    asked = bool(scored) and _ready(h) and not child
    if asked:
        # The model gets its full time however long this waited its turn: a press has its own deadline (`_find`), and
        # a guess that ran short was kept as plain picks for the next ten minutes.
        pool = _both_kinds(scored[:CANDIDATES], scored, answers, EACH_KIND_CANDIDATES, kids=kids)
        answer = await _ask_model(h, answers, pool, who=who, person=person, caps=caps)
        timing["model"] = round((time.monotonic() - t2) * 1000)
        if answer is not None and len(answer["items"]) < FILL_TO:
            have = {key_of(i) for i in answer["items"]}
            chosen = [row for row in scored if key_of(row[0]) in have]
            rest = [row for row in scored if key_of(row[0]) not in have]
            for card, why, _sig in _mixed(rest, caps, FILL_TO - len(chosen), chosen):
                answer["items"].append(_shown(card, why))
        if answer is not None:
            named = {key_of(i): i for i in answer["items"]}
            rows = _both_kinds([(i, i["reason"], {}) for i in answer["items"]], scored, answers, EACH_KIND, kids=kids)
            answer["items"] = [named.get(key_of(card)) or _shown(card, why) for card, why, _sig in rows]
    if answer is None:
        picked = _both_kinds(_mixed(scored, caps, LIMIT), scored, answers, EACH_KIND, kids=kids)
        answer = {"reply": _plain_reply(answers, picked), "items": [_shown(c, why) for c, why, _s in picked],
                  "by": "rules"}
    if relaxed and answer["items"]:
        answer["reply"] = RELAXED_REPLY
    answer["sources"] = _sources(h, news)
    answer["news_at"] = _iso(news.get("at")) if news.get("at") else None
    answer["more"] = total - len(skip_set) > len(answer["items"])
    _learn(h, scored[:CANDIDATES])
    best = [card for card, _why_, _sig in scored[:CANDIDATES]]
    log.info("find: %d picks by %s from %d titles; of the best %d: %d animated, %d anime, %d well known",
             len(answer["items"]), answer["by"], total, len(best), sum(map(_cartoon, best)), sum(map(_anime, best)),
             sum(map(_known, best)))
    if len(_answers) > 200:
        _answers.clear()
    # A miss is not kept: the press asks the model again rather than finding a guess's plain picks (Dec 24 2026 live
    # check: that screen never got the model's answer).
    if not asked or answer["by"] == "ai":
        _answers[memo_key] = (time.time(), answer)
    return answer


# ---- candidates and plain scoring ----------------------------------------------------------------------------


def kick_pool(h: Any, kinds: list[bool]) -> None:
    """Build the pools in the background when they are old; one build at a time. Never waits for it."""
    global _pool_task
    if _pool_task is not None and not _pool_task.done():
        return
    stale = [k for k in kinds if not (_pools.get(k) and time.time() - _pools[k][0] < POOL_TTL_S)]
    if not stale:
        return

    async def build() -> None:
        for k in stale:
            try:
                await _pool_cached(h, k)
            except Exception as exc:  # noqa: BLE001  the answer builds it again and says what went wrong
                log.warning("find pool build failed: %s", type(exc).__name__)

    try:
        _pool_task = asyncio.get_running_loop().create_task(build())
    except RuntimeError:
        pass


async def _pool_cached(h: Any, kids: bool) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """The pool, kept: building it walks the whole library, the same for every answer. An old one answers while the
    next is built behind it (Dec 24 2026: a press waited 11 s for a rebuild); only the first, or one older than
    POOL_KEEP_S, is waited for, by everyone who arrives meanwhile."""
    hit = _pools.get(kids)
    age = time.time() - hit[0] if hit else POOL_KEEP_S
    if hit and age < POOL_TTL_S:
        return hit[1]  # type: ignore[no-any-return]
    build = _pool_builds.get(kids)
    if build is None or build.done():
        async def make() -> Any:
            try:
                got = await asyncio.to_thread(_pool, h, kids)
            except Exception as exc:
                log.warning("find pool build failed: %s", type(exc).__name__)
                raise
            _pools[kids] = (time.time(), got)
            return got

        build = asyncio.get_running_loop().create_task(make())
        build.add_done_callback(lambda t: t.cancelled() or t.exception())  # looked at, also when nobody waits
        _pool_builds[kids] = build
    if hit and age < POOL_KEEP_S and not kids:  # what a child may see can have changed since: kids get the new one
        return hit[1]  # type: ignore[no-any-return]
    return await asyncio.shield(build)  # type: ignore[no-any-return]


def _rank_key(answers: dict[str, str], news: dict[str, Any], *, kids: bool, allow_key: str, viewer: str | None) -> str:
    return f"{viewer}|{kids}|{allow_key}|{sorted(answers.items())}|{news.get('at')}"


async def _ranked(h: Any, cards: list[dict[str, Any]], fresh: dict[str, dict[str, Any]], news: dict[str, Any],
                  answers: dict[str, str], *, kids: bool, allow: Callable[[dict[str, Any]], bool] | None,
                  allow_key: str, viewer: str | None = None) -> tuple[list[Any], int, bool]:
    """The ranking for one answer set (its best RANK_KEEP, the total, and whether the time answer was dropped),
    kept so Show me others and the guesses reuse it. Scored off the event loop: on the NAS a big library takes a
    moment, so one is scored at a time, and one somebody waits for goes before the guesses (`_rank_turn`).

    When no title is that short (a film under 30 minutes), the closest titles of any length (QA, Dec 12: that answer
    came back empty after 7 s), still of the mood asked for."""
    rank_key = _rank_key(answers, news, kids=kids, allow_key=allow_key, viewer=viewer)
    kept = _ranks.get(rank_key)
    if kept and time.time() - kept[0] < POOL_TTL_S:
        return kept[1], kept[2], kept[3]

    def ranked() -> tuple[list[Any], int, bool]:
        pool = _allowed_cards(cards, allow, allow_key)
        person = _viewer(h, viewer, cards)
        caps = _caps(answers, kids=kids, person=person)
        timed, moody = answers.get("time") not in (None, "any"), answers.get("mood") in MOODS
        index = _news_index(news)
        # Mood and time, then the mood at any length, then the time in any mood, then anything.
        for by_time, by_mood in ((True, True), (False, True), (True, False), (False, False)):
            if (not by_time and not timed) or (not by_mood and not moody):
                continue
            rows, total = _ranking(pool, answers, fresh, index, set(), by_time=by_time, by_mood=by_mood,
                                   person=person, keep=RANK_KEEP)
            if rows:
                return _spread(rows, caps, RANK_KEEP), total, not by_time
        return [], 0, False

    job = _rank_jobs.get(rank_key)
    if job is None or job.done():
        async def score() -> tuple[list[Any], int, bool]:
            try:
                async with _rank_turn(rank_key):
                    got = await asyncio.to_thread(ranked)
            finally:
                _rank_jobs.pop(rank_key, None)
            if len(_ranks) > 100:
                _ranks.clear()
            _ranks[rank_key] = (time.time(), *got)
            return got

        job = asyncio.get_running_loop().create_task(score())
        _rank_jobs[rank_key] = job
    return await asyncio.shield(job)  # the same answers scored once, however many presses and guesses wait


_rank_jobs: dict[str, asyncio.Task[tuple[list[Any], int, bool]]] = {}
_rank_gates: dict[int, asyncio.Lock] = {}
# The rankings somebody is waiting for right now, and by how many.
_pressed: dict[str, int] = {}
TURN_S = 0.02
TURN_MAX_S = 10.0


@contextmanager
def _pressing(rank_key: str) -> Iterator[None]:
    _pressed[rank_key] = _pressed.get(rank_key, 0) + 1
    try:
        yield
    finally:
        left = _pressed.pop(rank_key, 1) - 1
        if left > 0:
            _pressed[rank_key] = left


@asynccontextmanager
async def _rank_turn(rank_key: str) -> AsyncIterator[None]:
    """One ranking at a time: threads share one interpreter, so two side by side take twice as long and hold the
    hub's loop up (Dec 24 2026, /v1/ping/stalls). A guess waits while another ranking is still wanted by a press."""
    loop = asyncio.get_running_loop()
    lock = _rank_gates.get(id(loop))
    if lock is None:
        _rank_gates.clear()
        lock = _rank_gates[id(loop)] = asyncio.Lock()
    until = time.monotonic() + TURN_MAX_S

    def first() -> bool:
        return rank_key in _pressed or time.monotonic() > until or not any(k in _rank_jobs for k in _pressed)

    while True:
        while not first():  # noqa: ASYNC110  a press ending, its ranking ending and the time limit all end the wait
            await asyncio.sleep(TURN_S)
        async with lock:
            if first():  # a press may have come while this one stood in line
                yield
                return


_allowed_pools: dict[str, tuple[list[dict[str, Any]], float, list[dict[str, Any]]]] = {}


def _allowed_cards(cards: list[dict[str, Any]], allow: Callable[[dict[str, Any]], bool] | None,
                   allow_key: str) -> list[dict[str, Any]]:
    """The pool's titles a child's level allows, judged once per pool and level."""
    if allow is None:
        return cards
    hit = _allowed_pools.get(allow_key)
    if allow_key and hit and hit[0] is cards and time.time() - hit[1] < POOL_TTL_S:
        return hit[2]
    out = [c for c in cards if allow(c)]
    if len(_allowed_pools) > 10:
        _allowed_pools.clear()
    _allowed_pools[allow_key] = (cards, time.time(), out)  # the pool itself: an id is used again once it is gone
    return out


async def _plain_now(h: Any, answers: dict[str, str], *, kids: bool, viewer: str | None, who: str | None,
                     skip_set: set[str],
                     allow: Callable[[dict[str, Any]], bool] | None, allow_key: str,
                     build: bool = False) -> dict[str, Any]:
    """The plain picks for a press whose full answer is late (or asked `plain`). Not kept, so the next press gets
    the full answer. With `build`, a library not read yet is waited for rather than answered "still loading"."""
    news = _news(h)
    hit = _pools.get(kids)
    if hit and kids and time.time() - hit[0] >= POOL_TTL_S:
        hit = None  # what a child may see can have changed since
    if not hit and build:
        hit = (time.time(), await _pool_cached(h, kids))
    if not hit:
        return {"reply": "Still getting the library ready. Try again in a moment.", "items": [], "by": "rules",
                "sources": _sources(h, news), "news_at": None, "more": False}
    cards, fresh = hit[1]
    best, total, relaxed = await _ranked(h, cards, fresh, news, answers, kids=kids, allow=allow, allow_key=allow_key,
                                         viewer=viewer)
    scored = [row for row in best if key_of(row[0]) not in skip_set]
    scored = _untired(_keep_mood(scored, answers, kids=kids), who, answers)
    person = _viewers.get(viewer or "", (0.0, NOBODY))[1]
    picked = _both_kinds(_mixed(scored, _caps(answers, kids=kids, person=person), LIMIT), scored, answers, EACH_KIND,
                         kids=kids)
    reply = RELAXED_REPLY if relaxed and picked else _plain_reply(answers, picked)
    return {"reply": reply, "items": [_shown(c, why) for c, why, _s in picked],
            "by": "rules", "sources": _sources(h, news),
            "news_at": _iso(news.get("at")) if news.get("at") else None,
            "more": total - len(skip_set) > len(picked)}


CARDS_KEEP_S = 3600.0
_card_sets: dict[bool, tuple[Any, float, list[dict[str, Any]]]] = {}


def _library_cards(h: Any, kids: bool) -> list[dict[str, Any]]:
    """The library as cards ready to rank. Kept while the provider lists haven't changed, for up to an hour (Plex and
    recordings can add a title without them): walking the whole library takes seconds. A kids' library is always read
    again: a parent can take a category or a title away without the lists changing."""
    from .tvask import _cards
    from .tvpicks import genres_of

    catalog = getattr(h, "tv_catalog", None)
    doc = catalog.load() if catalog is not None else None
    hit = _card_sets.get(kids)
    if hit and doc is not None and hit[0] is doc and time.time() - hit[1] < CARDS_KEEP_S:
        return hit[2]
    cards = _cards(h, kids)
    for card in cards:  # once per library read, not once per answer: the slow parts of ranking
        card["_norm"] = norm(str(card.get("title") or ""))
        card["_g"] = _genre_text(card)
        card["_foreign"] = _other_shelf(card)
        card["_gs"] = genres_of(card.get("genres"))
        _facts(card)
    if not kids:
        _card_sets[kids] = (doc, time.time(), cards)
    return cards


def _pool(h: Any, kids: bool) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """The caller's playable library as cards, and the fresh signals from the Explore feed, by normalized title."""
    from .tvexplore import _cache

    cards = _library_cards(h, kids)
    fresh: dict[str, dict[str, Any]] = {}
    feed = _cache(h).get("kids" if kids else "adult") or {}
    for row in feed.get("rows") or []:
        rid = str(row.get("id") or "")
        if rid not in ("top10", "new", "popular", "acclaimed"):
            continue
        for place, card in enumerate(row.get("items") or []):
            if (card.get("availability") or "play") != "play" or not card.get("title"):
                continue
            key = norm(str(card["title"]))
            sig = fresh.setdefault(key, {})
            if rid == "acclaimed":
                sig["acclaimed"] = True
            elif "trending" not in sig:
                sig["trending"] = place + 1
                sig["row"] = rid
    return cards, fresh


def norm(title: str) -> str:
    from .tvexplore import _clean_name, _norm

    return _norm(_clean_name(title))


def _genre_text(card: dict[str, Any]) -> str:
    """The title's genres and its provider category ("EN | Comedy"). Most provider films carry no genre list, so
    without the category no film fitted a mood (QA, Dec 12: a good laugh came back as The Hunger Games), the same
    reading Ask uses (`tvask._genre_hits`)."""
    return " ".join([*(str(g) for g in card.get("genres") or []), str(card.get("_category") or "")]).casefold()


def _plain_name(card: dict[str, Any]) -> str:
    """The title as the pool normalized it. An empty one counts too: a title with nothing left (another alphabet) was
    cleaned again on every pass, and the hub stood still meanwhile (Dec 24 2026, /v1/ping/stalls)."""
    kept = card.get("_norm")
    return kept if kept is not None else norm(str(card.get("title") or ""))


def key_of(card: dict[str, Any]) -> str:
    for k in ("movie_id", "series_id", "plex_id", "recording_id"):
        if card.get(k):
            return f"{k}:{card[k]}"
    return f"title:{_plain_name(card)}"


# ---- what a title is, who is watching, and the mix ------------------------------------------------------------


_ANIME = re.compile(r"\b(anime|animes|crunchyroll|funimation)\b", re.I)


def _anime(card: dict[str, Any]) -> bool:
    """Japanese animation: the provider's shelf or genre says anime, or TMDB says animated and Japanese."""
    return bool(_ANIME.search(card.get("_g") or _genre_text(card))) or \
        (card.get("_lang") == "ja" and _cartoon(card))


def _cartoon(card: dict[str, Any]) -> bool:
    text = card.get("_g") or _genre_text(card)
    return "animation" in text or "cartoon" in text or bool(_ANIME.search(text))


def _known(card: dict[str, Any]) -> bool:
    """Well known on TMDB, or in Plex, where someone in the house chose it."""
    return float(card.get("_pop") or 0) >= KNOWN_POP or bool(card.get("plex_id"))


def _other_shelf(card: dict[str, Any]) -> bool:
    """On another language's shelf. The title's words are not judged: The Italian Job is an English film."""
    from .tvask import _AUDIO_TAG
    from .tvexplore import _foreign

    title = str(card.get("title") or "")
    return bool(_AUDIO_TAG.search(title)) or sum(1 for ch in title if ch.isalpha() and ord(ch) > 0x24F) >= 2 or \
        _foreign({"title": "", "category": card.get("_category") or ""})


@dataclass(frozen=True)
class Viewer:
    """What the hub knows of whoever is watching: genre weights from -1 to 1, the names they have seen, their own
    choices (hub/taste.py), and whether cartoons or anime are something they watch."""

    weights: dict[str, float] = field(default_factory=dict)
    seen: frozenset[str] = frozenset()
    recent: tuple[str, ...] = ()
    prefs: dict[str, Any] | None = None
    cartoons: bool = False
    anime: bool = False


NOBODY = Viewer()
_viewers: dict[str, tuple[float, Viewer]] = {}


def _viewer(h: Any, who: str | None, cards: list[dict[str, Any]]) -> Viewer:
    """Read in a worker thread with the ranking, and kept as long as it. Never raises: without it the picks are the
    same for everyone."""
    if not who:
        return NOBODY
    hit = _viewers.get(who)
    if hit and time.time() - hit[0] < POOL_TTL_S:
        return hit[1]
    try:
        from . import taste, together
        from .tvpicks import seen as history_of
        from .tvpicks import taste as weigh

        history = history_of(h, h.db.watch_bucket(who), cards)
        prefs = None
        if group := together.members(h, who):
            prefs = together.prefs(h, group)
        elif who.startswith("person:"):
            prefs = taste.prefs(h.db, who.split(":", 1)[1])
            history = taste.adjust(history, prefs)
        raw = weigh(history, time.time(), prefs)
        top = max([abs(w) for w in raw.values()] or [0.0])
        weights = {g: w / top for g, w in raw.items()} if top else {}
        names = {norm(str(item["title"])) for item in history}
        anime = sum(1 for c in cards if c.get("_norm") in names and _anime(c))
        got = Viewer(weights=weights, seen=frozenset(names), recent=tuple(str(i["title"]) for i in history[:8]),
                     prefs=prefs, cartoons=weights.get("animation", 0.0) >= 0.5, anime=anime >= 2)
    except Exception as exc:  # noqa: BLE001  taste is extra; the picks still come
        log.warning("find taste not read: %s", type(exc).__name__)
        return NOBODY
    if len(_viewers) > 50:
        _viewers.clear()
    _viewers[who] = (time.time(), got)
    return got


def _caps(answers: dict[str, str], *, kids: bool, person: Viewer) -> tuple[int, int]:
    """(cartoons, anime) allowed among LIMIT picks."""
    anime = ANIME_FAN if person.anime else ANIME
    if kids:
        return LIMIT, anime
    if person.cartoons or person.anime:
        return CARTOONS_FAN, anime
    if answers.get("mood") in NO_CARTOON_MOODS:
        return 0, 0
    return (CARTOONS_MOOD if answers.get("mood") in CARTOON_MOODS else CARTOONS), anime


def _mixed(rows: list[Any], caps: tuple[int, int], limit: int, chosen: list[Any] | None = None, *,
           strict: bool = False) -> list[Any]:
    """The best `limit` rows, in order, within the caps (counting what is `chosen` already). When nothing else is
    left, the ones held back fill the answer rather than leaving it short; not with `strict`."""
    cartoons = sum(1 for row in chosen or [] if _cartoon(row[0]))
    anime = sum(1 for row in chosen or [] if _anime(row[0]))
    out: list[Any] = []
    held: list[Any] = []
    for row in rows:
        if len(out) >= limit:
            break
        is_anime = _anime(row[0])
        is_cartoon = is_anime or _cartoon(row[0])
        if (is_cartoon and cartoons >= caps[0]) or (is_anime and anime >= caps[1]):
            if len(held) < limit:
                held.append(row)
            continue
        cartoons += is_cartoon
        anime += is_anime
        out.append(row)
    return out if strict else out + held[:max(0, limit - len(out))]


def _both_kinds(rows: list[Any], pool: list[Any], answers: dict[str, str], least: int, *, kids: bool) -> list[Any]:
    """`rows` with at least `least` films and as many series, when the question of which was left open: the next best
    of the missing kind from `pool` takes the place of the last ones. A length only one kind answers ("a whole film",
    "under 30 minutes") keeps what it has. No cartoon comes in this way for a grown-up."""
    if answers.get("kind") in ("movie", "series") or len(rows) < least * 2:
        return rows
    time_id = answers.get("time")
    out = list(rows)
    for kind, unasked in (("movie", ("short", "hour")), ("series", ("film",))):
        missing = least - sum(1 for row in out if row[0].get("kind") == kind)
        if time_id in unasked or missing <= 0:
            continue
        have = {key_of(row[0]) for row in out}
        for row in pool:
            if missing <= 0:
                break
            if row[0].get("kind") != kind or key_of(row[0]) in have or (not kids and _facts(row[0]).drawn):
                continue
            out.pop(max(i for i, r in enumerate(out) if r[0].get("kind") != kind))
            out.append(row)
            missing -= 1
    return out


def _spread(rows: list[Any], caps: tuple[int, int], keep: int) -> list[Any]:
    """The ranking's best `keep`, cartoons and anime held to their share of every LIMIT titles all the way down. Done
    on the whole ranking before it is cut: a cap on a list that is already all anime has nothing else to offer."""
    from collections import deque

    plain: deque[Any] = deque()
    cartoons: deque[Any] = deque()
    anime: deque[Any] = deque()
    for place, row in enumerate(rows):
        (plain, cartoons, anime)[_facts(row[0]).drawn].append((place, row))
    out: list[Any] = []
    while len(out) < keep and (plain or cartoons or anime):
        used = used_anime = 0
        for _ in range(LIMIT):
            open_ = [q for q, ok in ((plain, True), (cartoons, used < caps[0]),
                                     (anime, used < caps[0] and used_anime < caps[1])) if q and ok]
            if not open_:
                open_ = [q for q in (cartoons, anime) if q]  # nothing else is left
                if not open_:
                    break
            queue = min(open_, key=lambda q: q[0][0])
            out.append(queue.popleft()[1])
            used += queue is not plain
            used_anime += queue is anime
    return out[:keep]


_learning: set[asyncio.Task[Any]] = set()
LEARN_AT_ONCE = 4


def _learn(h: Any, rows: list[Any]) -> None:
    """Look up on TMDB, in the background, the best candidates whose popularity or language isn't known yet, so the
    next answer ranks them right. One run at a time; a title looked up once isn't looked up again for a while."""
    art = getattr(h, "artwork", None)
    if art is None or not hasattr(art, "facts") or _learning:
        return
    todo = []
    for card, _why, _sig in rows:
        ident = str(card.get("movie_id") or card.get("series_id") or "")
        if ident and ":plex:" not in ident and art.needs_facts(ident):
            todo.append((ident, card))
    if not todo:
        return

    async def run() -> None:
        from .tvask import _fame, _genre_names
        from .tvexplore import _clean_name
        from .tvpicks import genres_of

        gate = asyncio.Semaphore(LEARN_AT_ONCE)

        async def one(ident: str, card: dict[str, Any]) -> None:
            async with gate:
                try:
                    if not art.note(ident).get("title"):
                        art.remember(ident, title=_clean_name(str(card.get("title") or "")), year=card.get("year"),
                                     kind="movie" if card.get("kind") == "movie" else "tv")
                    note = await art.facts(ident)
                except Exception:  # noqa: BLE001  one title not learned; the rest go on
                    log.debug("find: looking a title up failed", exc_info=True)
                    return
            if not note.get("tmdb_genres") and not note.get("tmdb_pop"):
                return  # no answer: what was known of it stays
            names = _genre_names(note.get("tmdb_genres"))
            if names and not card.get("genres"):
                card["genres"] = names
                card["_g"], card["_gs"] = _genre_text(card), genres_of(names)
            card["_pop"], card["_lang"] = _fame(note, card.get("rating")), note.get("tmdb_lang")
            card.pop("_f", None)  # what the ranking kept of it is worked out again

        await asyncio.gather(*(one(ident, card) for ident, card in todo))
        # Rankings made before are kept no longer; an answer already on a screen stays what it was.
        _ranks.clear()

    try:
        task = asyncio.get_running_loop().create_task(run())
    except RuntimeError:
        return
    _learning.add(task)
    task.add_done_callback(_learning.discard)


class Facts(NamedTuple):
    """What the ranking needs of a title whoever asks, worked out once per pool: scoring reads these and makes
    nothing new per title, so 100,000 titles don't hold the hub up."""

    key: str
    name: str
    same: str  # one per title: copies from two providers share it
    kind: str
    year: int
    base: float  # the part of the score that is the same for every answer
    listed: float  # added when a trending or news list names it
    drawn: int  # 0 filmed, 1 a cartoon, 2 anime
    abroad: bool  # made in another language, by TMDB
    genres: tuple[str, ...]
    text: str


def _facts(card: dict[str, Any]) -> Facts:
    kept = card.get("_f")
    if kept is not None:
        return kept  # type: ignore[no-any-return]
    from .tvexplore import HOUSE_LANGUAGES
    from .tvpicks import genres_of

    this_year = datetime.now(timezone.utc).year
    key, name, kind = key_of(card), _plain_name(card), str(card.get("kind") or "")
    year = int(card.get("year") or 0)
    score = 0.0
    # Ties broke by name before (QA, Dec 12: a late answer read A Course Called Ireland, A Love Other Than Yours,
    # Alice And Steve). A known title with a picture and a good rating comes first among equals.
    if card.get("backdrop_url") or card.get("title_card_url"):
        score += 1.5
    elif card.get("poster_url"):
        score += 1.0
    if card.get("tmdb_id") or card.get("plex_id"):
        score += 1.0
    # How well known it is, up to 4: a title nobody has heard of is a poor answer however its few fans score it.
    pop = float(card.get("_pop") or 0)
    if pop > 1:
        score += min(math.log2(1 + pop), 7.0) * 4 / 7
    elif card.get("plex_id"):
        score += 2  # someone in the house chose it
    known = _known(card)
    try:
        stars = min(max(float(card.get("rating") or 0), 0.0), 10.0) / 10
    except (TypeError, ValueError):
        stars = 0.0
    score += stars * (2 if known else 0.5) - (0 if known else 2)
    abroad = not card.get("_foreign") and bool(card.get("_lang")) and card["_lang"] not in HOUSE_LANGUAGES
    if card.get("_foreign"):
        score -= 8
    elif abroad:
        score -= OTHER_LANGUAGE_STEP
    if year:
        score += max(0, year - (this_year - 30)) / 60
    # Equal scores in a day-stable shuffled order, not by name (QA, Dec 12: provider films with no picture or rating
    # tie, and the row read A Midsummer Night's Dream, Above The Line, Adulthood). Show me others stays stable.
    score += _tie(datetime.now(timezone.utc).strftime("%Y-%m-%d"), key)
    text = card.get("_g")
    got = Facts(key=key, name=name, same=f"{kind}|{name}", kind=kind, year=year, base=score,
                listed=0.0 if known else 2 + stars * 1.5, drawn=2 if _anime(card) else 1 if _cartoon(card) else 0,
                abroad=abroad, genres=tuple(card.get("_gs") or genres_of(card.get("genres"))),
                text=text if text is not None else _genre_text(card))
    card["_f"] = got
    return got


def rank(cards: list[dict[str, Any]], answers: dict[str, str], fresh: dict[str, dict[str, Any]],
         news: dict[str, dict[str, Any]], skip: set[str], by_time: bool = True,
         person: Viewer = NOBODY) -> list[tuple[dict[str, Any], str, dict[str, Any]]]:
    """Every card that fits the answers, best first, each with a plain why and its signals for the model. Without
    `by_time` titles of any length are kept (the time answer still scores)."""
    return _ranking(cards, answers, fresh, news, skip, by_time=by_time, person=person)[0]


def _ranking(cards: list[dict[str, Any]], answers: dict[str, str], fresh: dict[str, dict[str, Any]],
             news: dict[str, dict[str, Any]], skip: set[str], *, by_time: bool = True, by_mood: bool = False,
             person: Viewer = NOBODY, keep: int | None = None,
             ) -> tuple[list[tuple[dict[str, Any], str, dict[str, Any]]], int]:
    """(rows, how many titles fit). With `keep`, the best that many filmed titles, cartoons and anime each, so the mix
    (`_spread`) still has something of everything. With `by_mood`, only titles of the mood asked for."""
    this_year = datetime.now(timezone.utc).year
    kind = answers.get("kind") if answers.get("kind") in ("movie", "series") else None
    mood = answers.get("mood")
    genres = MOODS[mood][1] if mood in MOODS else ()
    time_id = answers.get("time")
    want = answers.get("fresh")
    from .taste import avoided

    off = OFF_MOOD.get(mood or "")
    # Someone who wants less of a genre in general but asks for that mood now gets it; "Not for me" always holds.
    hidden = {"hidden": (person.prefs or {}).get("hidden")}
    less = frozenset((person.prefs or {}).get("less") or ()) if mood not in MOODS else frozenset()
    weights = person.weights
    series_extra = {"evening": 2.0, "short": 1.0, "hour": 1.0}.get(time_id or "", 0.0)
    timed = by_time and time_id not in (None, "any")
    in_mood: dict[str, bool] = {}  # by genre text: thousands of titles share one
    liking: dict[tuple[str, ...], float] = {}
    scores: list[float] = []
    places: list[int] = []
    names: set[str] = set()
    for place, card in enumerate(cards):
        f = _facts(card)
        if kind and f.kind != kind:
            continue
        if skip and f.key in skip:
            continue
        if genres:
            hit = in_mood.get(f.text)
            if hit is None:
                hit = in_mood[f.text] = any(g in f.text for g in genres)
            if not hit and (by_mood or mood == "scary"):
                continue
        else:
            hit = False
        if timed and not fits_time(card, time_id):
            continue
        if f.name in person.seen and want != "classic":
            continue  # Continue watching has it; an old favorite may come back
        if less and not less.isdisjoint(f.genres):
            continue
        score = f.base
        sig = _signals(f, card, fresh, news) if f.name in fresh or f.name in news else None
        if genres:
            # A mystery-action-drama with a comedy tag last is not "a good laugh" (QA, Dec 12: Coven Academy): the
            # mood as the title's first genre counts in full, as its second less, further down only a little.
            score += -4 if not hit else LEAD_SCORES[_lead(card, f.genres, genres)]
        year = f.year
        if want == "new":
            score += 6 if year >= this_year - 1 else (2 if year >= this_year - 3 else -3)
        elif want == "trending":
            score += 8 if sig and (sig.get("trending") or sig.get("news")) else -2
        elif want == "classic":
            score += 5 if (sig and sig.get("acclaimed")) or (year and year <= this_year - 15) else -2
        if sig:
            score += f.listed
            if sig.get("trending"):
                score += 3 - min(int(sig["trending"]), 20) / 10
            if sig.get("news"):
                score += 3
            if sig.get("acclaimed"):
                score += 1
        if series_extra and f.kind == "series":
            score += series_extra
        if f.abroad and person.anime:
            score += OTHER_LANGUAGE_STEP
        if off and not off.isdisjoint(f.genres):
            score -= OFF_MOOD_STEP
        if weights and f.genres:
            like = liking.get(f.genres)
            if like is None:
                own = f.genres[:3]
                like = liking[f.genres] = 3 * sum(weights.get(g, 0.0) for g in own) / len(own)
            score += like
        scores.append(score)
        places.append(place)
        names.add(f.same)
    # Only the best are sorted and made into rows. Twice what is kept, so copies of one title leave enough.
    if keep is None:
        order = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)
    else:
        groups: tuple[list[int], list[int], list[int]] = ([], [], [])
        for i, place in enumerate(places):
            groups[_facts(cards[place]).drawn].append(i)
        order = sorted((i for group in groups for i in heapq.nlargest(keep * 2, group, key=scores.__getitem__)),
                       key=scores.__getitem__, reverse=True)
    # Two copies of one title (two providers, a Plex copy) show once, the better-scored one (QA, Dec 12: Tulsa King
    # twice in one answer).
    named: set[str] = set()
    kept = []
    for i in order:
        card = cards[places[i]]
        f = _facts(card)
        if f.same in named or (hidden["hidden"] and avoided(card, hidden)):
            continue
        named.add(f.same)
        sig = _signals(f, card, fresh, news) or {}
        lead = bool(genres) and any(g in f.text for g in genres) and _lead(card, f.genres, genres) < 2
        kept.append((card, _why(card, sig, lead, mood), sig))
    return kept, len(names)


def _signals(f: Facts, card: dict[str, Any], fresh: dict[str, dict[str, Any]],
             news: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """What this week's lists say of a title; None when none names it."""
    sig = dict(fresh.get(f.name) or {})
    heard = news.get(f.name)
    if heard and (not heard.get("year") or not card.get("year") or abs(int(heard["year"]) - int(card["year"])) <= 1):
        sig["news"] = heard.get("news") or "In the news this week"
    return sig or None


def _tie(day: str, key: str) -> float:
    """Under a millionth: it orders equals and nothing else."""
    return int.from_bytes(hashlib.blake2b(f"{day}|{key}".encode(), digest_size=4).digest(), "big") / 2**32 * 1e-6


def _keep_mood(scored: list[Any], answers: dict[str, str], *, kids: bool = False) -> list[Any]:
    """Only titles of the mood asked for, whenever any fit it, also when the length was widened (QA, Dec 12: a good
    laugh under 30 minutes came back as The Hunger Games). A shorter row beats one that ignores the answer. For
    grown-ups only the ones that are that mood through and through, when enough are."""
    fitting = [row for row in scored if _fits_mood(row[0], answers)]
    if fitting and not kids:
        true = [row for row in fitting if _is_the_mood(row[0], answers.get("mood") or "")]
        if len(true) >= KEEP_TRUE:
            return true
    return fitting or scored


def _is_the_mood(card: dict[str, Any], mood: str) -> bool:
    """The mood is among its first two genres and none of them says otherwise. A title with no genres passes."""
    if mood not in MOODS:
        return True
    own = _facts(card).genres
    if own and own[0] in NOT_FIRST.get(mood, ()):
        return False
    return NOT_THE_MOOD.get(mood, frozenset()).isdisjoint(own) and _lead(card, own, MOODS[mood][1]) < 2


def fits_time(card: dict[str, Any], time_id: str | None) -> bool:
    """A film within the time asked for. Series fit any time (an episode or two)."""
    max_s = TIMES[time_id][1] if time_id in TIMES else None
    if not max_s or card.get("kind") != "movie":
        return True
    duration = int(card.get("duration_s") or 0)
    if not duration:
        return time_id != "short"  # a film of unknown length is no answer to "under 30 minutes"
    return duration <= max_s


def _fits_mood(card: dict[str, Any], answers: dict[str, str]) -> bool:
    mood = answers.get("mood")
    if mood not in MOODS:
        return True
    text = card.get("_g")
    if text is None:
        text = _genre_text(card)
    return any(g in text for g in MOODS[mood][1])


# What the mood adds as a title's first genre, its second, or one further down.
LEAD_SCORES = (6.0, 4.0, 1.0)


def _lead(card: dict[str, Any], own: tuple[str, ...], genres: tuple[str, ...]) -> int:
    """Where the mood stands among the title's genres: 0 first, 1 second, 2 further down. `own` is the list split into
    single genres: a provider sends "Thriller, Drama, Comedy" as one text, and read whole its last word counted as
    the first (Dec 24 2026 live check: a thriller for "A good laugh")."""
    if not card.get("genres"):
        return 0  # no genre list (the provider's category matched): nothing to weigh
    for place, name in enumerate(own[:2]):
        if any(g in name for g in genres):
            return place
    return 2


def _why(card: dict[str, Any], sig: dict[str, Any], mood_hit: bool, mood: str | None) -> str:
    if sig.get("news"):
        return str(sig["news"])[:90]
    if sig.get("trending"):
        return f"#{sig['trending']} on this week's trending list" if sig.get("row") == "top10" else "Trending this week"
    if sig.get("acclaimed"):
        return "An acclaimed favorite"
    if mood_hit and mood in MOODS:
        return MOODS[mood][0]
    return "In your library"


def _shown(card: dict[str, Any], why: str) -> dict[str, Any]:
    out = {k: v for k, v in card.items() if k != "duration_s" and not k.startswith("_")}
    out["reason"] = why
    out["key"] = key_of(card)  # sent back in `skip` for "Show me others"
    return out


def _plain_reply(answers: dict[str, str], picked: list[Any]) -> str:
    if not picked:
        return "Nothing in the library fits all of that. Try Surprise me on one of the questions."
    mood = MOODS.get(answers.get("mood") or "", ("", ()))[0]
    leads = {"new": "New ones", "trending": "What everyone's watching", "classic": "Classics"}
    lead = leads.get(answers.get("fresh") or "")
    if lead and mood:
        return f"{lead} for {mood.casefold()}."
    if lead or mood:
        return f"{lead or mood}: {len(picked)} to choose from."
    return f"{len(picked)} picks from your library."


# ---- the model ---------------------------------------------------------------------------------------------


def _ready(h: Any) -> bool:
    brain = getattr(h, "brain", None)
    if brain is None:
        return False
    try:
        enabled = bool(getattr(h.config.brain, "find_enabled", True))
        return bool(enabled and brain.on and brain.has_key() and not brain.capped())
    except Exception:  # noqa: BLE001
        return False


def _brief(card: dict[str, Any], sig: dict[str, Any], n: int) -> dict[str, Any]:
    out: dict[str, Any] = {"n": n, "title": card.get("title"), "kind": card.get("kind")}
    for key in ("year", "rating"):
        if card.get(key):
            out[key] = card[key]
    if card.get("genres"):
        out["genres"] = list(card["genres"])[:4]
    if float(card.get("_pop") or 0) > 1:
        out["known"] = round(float(card["_pop"]))
    if _anime(card):
        out["anime"] = True
    if card.get("duration_s"):
        out["minutes"] = int(card["duration_s"]) // 60
    if card.get("overview"):
        out["about"] = str(card["overview"])[:160]
    if sig.get("trending"):
        out["trending"] = int(sig["trending"])
    if sig.get("news"):
        out["news"] = str(sig["news"])[:140]
    if sig.get("acclaimed"):
        out["acclaimed"] = True
    return out


def _answers_in_words(answers: dict[str, str]) -> dict[str, str]:
    words: dict[str, str] = {}
    for q in questions(kids=False, child=False) + [{"id": "mood", "options": [
            {"id": m, "label": MOODS[m][0]} for m in MOODS]}]:
        chosen = answers.get(q["id"])
        for o in q["options"]:
            if o["id"] == chosen and chosen != "any":
                words[q["id"]] = o["label"]
    return words


async def _ask_model(h: Any, answers: dict[str, str], pool: list[tuple[dict[str, Any], str, dict[str, Any]]], *,
                     who: str | None, budget: float = MODEL_TIMEOUT_S, person: Viewer = NOBODY,
                     caps: tuple[int, int] = (LIMIT, LIMIT)) -> dict[str, Any] | None:
    payload = {"answers": _answers_in_words(answers),
               "today": time.strftime("%A %d %B %Y, %H:%M", time.localtime(h.policy.now().timestamp())),
               "candidates": [_brief(c, sig, i) for i, (c, _why, sig) in enumerate(pool)]}
    if likes := [g for g, w in sorted(person.weights.items(), key=lambda gw: -gw[1])[:4] if w > 0]:
        payload["likes"] = likes
    if person.recent:
        payload["watched"] = list(person.recent)
    ends = time.monotonic() + budget
    got, why = await _one_try(h, payload, answers, pool, who=who, budget=budget, caps=caps)
    left = ends - time.monotonic()
    if got is None and left >= RETRY_LEFT_S and why not in ("capped", "off"):
        _tally["retried"] += 1
        got, why = await _one_try(h, payload, answers, pool, who=who, budget=left, caps=caps)
    return got


async def _one_try(h: Any, payload: dict[str, Any], answers: dict[str, str], pool: list[Any], *, who: str | None,
                   budget: float, caps: tuple[int, int]) -> tuple[dict[str, Any] | None, str]:
    """(the answer, "") or (None, why there is none), counted either way."""
    brain, t0 = h.brain, time.monotonic()

    def miss(why: str) -> tuple[None, str]:
        _count(why, round((time.monotonic() - t0) * 1000))
        return None, why

    tier = str(getattr(h.config.brain, "find_tier", "cheap") or "cheap")
    try:
        thought = await asyncio.wait_for(
            brain.router.think(system=SYSTEM, payload=payload, schema=SCHEMA, tier=tier, escalate=False,
                               feature="tv_find", record=False,
                               max_tokens=1600), budget)
    except Exception as exc:  # noqa: BLE001  timeouts and anything else: plain picks stand in
        return miss(type(exc).__name__)
    data = thought.data if isinstance(thought.data, dict) else {}
    chosen: list[Any] = []
    used: set[int] = set()
    for pick in data.get("picks") or []:
        if not isinstance(pick, dict):
            continue
        n = pick.get("n")
        if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n < len(pool) or n in used:
            continue
        used.add(n)
        card, plain, sig = pool[n]
        chosen.append((card, " ".join(str(pick.get("why") or "").split())[:90] or plain, sig))
    # The mix is kept to whatever the model answered: past the caps its picks give way to the next best (the fill).
    items = [_shown(card, why) for card, why, _sig in _mixed(chosen, caps, LIMIT, strict=True)]
    reply = " ".join(str(data.get("reply") or "").split())[:140]
    try:
        brain.log_run(job=JOB, trigger=f"find:{who or 'house'}", input_summary=str(payload["answers"])[:200],
                      input_hash=None, model=thought.model or "template", tier=thought.tier,
                      tokens_in=thought.tokens_in, tokens_out=thought.tokens_out, tokens_cached=thought.cached,
                      cost_usd=thought.cost_usd, latency_ms=thought.latency_ms,
                      decision={"picks": len(items), **({"fallback": thought.error} if thought.error else {})},
                      action="find", outcome="answered" if items else "fallback")
    except Exception:  # noqa: BLE001  the log is not worth the answer
        pass
    if not items:
        return miss(str(thought.error or ("no picks" if thought.data is not None else "no answer")))
    _count(None, round((time.monotonic() - t0) * 1000))
    # Good picks without a line of their own are still the model's picks.
    return {"reply": reply or _plain_reply(answers, items), "items": items, "by": "ai"}, ""


# ---- the week's news, from the web ----------------------------------------------------------------------------


def _news(h: Any) -> dict[str, Any]:
    raw = h.db.kv_get(NEWS_KV) or {}
    return raw if isinstance(raw, dict) else {}


def _news_index(news: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for item in news.get("items") or []:
        if isinstance(item, dict) and item.get("title"):
            out.setdefault(norm(str(item["title"])), item)
    return out


def _sources(h: Any, news: dict[str, Any]) -> list[str]:
    from .tvexplore import _cache

    out = []
    feed = _cache(h).get("adult") or {}
    if any(str(r.get("id")) in ("top10", "popular", "new") for r in feed.get("rows") or []):
        out.append("TMDB trending this week")
    if news.get("items"):
        out.append(f"Web news from {_day(news.get('at'))}")
    out.append("Your library")
    return out


def _day(at: Any) -> str:
    try:
        return time.strftime("%b %-d", time.localtime(float(at)))
    except (TypeError, ValueError):
        return "this week"


def _iso(at: Any) -> str | None:
    try:
        return datetime.fromtimestamp(float(at), timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        return None


def news_stale(h: Any, now: float | None = None) -> bool:
    hours = float(getattr(h.config.brain, "find_news_hours", 12) or 12)
    at = _news(h).get("tried") or _news(h).get("at") or 0
    return (now or time.time()) - float(at) > hours * 3600


def kick_news(h: Any) -> None:
    """Start a news refresh in the background when it is old; one at a time. Never waits for it."""
    global _news_task
    if not news_stale(h) or (_news_task is not None and not _news_task.done()):
        return
    try:
        _news_task = asyncio.get_running_loop().create_task(refresh_news(h))
    except RuntimeError:
        pass


def _clean_news(data: Any) -> list[dict[str, Any]]:
    out = []
    for item in (data or {}).get("items") or []:
        if not isinstance(item, dict):
            continue
        title = " ".join(str(item.get("title") or "").split())[:120]
        if not title:
            continue
        year = item.get("year")
        year = int(year) if isinstance(year, int) and not isinstance(year, bool) and 1900 < year < 2100 else None
        kind = "series" if str(item.get("kind") or "").startswith("s") else "movie"
        out.append({"title": title, "year": year, "kind": kind,
                    "news": " ".join(str(item.get("news") or "").split())[:140] or None})
        if len(out) >= 40:
            break
    return out


async def refresh_news(h: Any) -> bool:
    """Ask the model to search the web for this week's talked-about titles and keep them. A miss keeps the old list."""
    if not _ready(h):
        return False
    raw = _news(h)
    raw["tried"] = time.time()
    h.db.kv_set(NEWS_KV, raw)
    brain = h.brain
    today = time.strftime("%A %d %B %Y", time.localtime(h.policy.now().timestamp()))
    tier = str(getattr(h.config.brain, "find_news_tier", "cheap") or "cheap")
    try:
        thought = await asyncio.wait_for(
            brain.router.research(feature="tv_find", record=False,
                                  system=NEWS_SYSTEM,
                                  prompt=f"Today is {today}. What are people watching this week?",
                                  tier=tier, max_uses=4), NEWS_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001
        log.warning("find news refresh failed: %s", type(exc).__name__)
        return False
    items = _clean_news(thought.data)
    try:
        brain.log_run(job=NEWS_JOB, trigger="find:news", input_summary=today, input_hash=None,
                      model=thought.model or "template", tier=thought.tier, tokens_in=thought.tokens_in,
                      tokens_out=thought.tokens_out, tokens_cached=thought.cached, cost_usd=thought.cost_usd,
                      latency_ms=thought.latency_ms,
                      decision={"items": len(items), **({"fallback": thought.error} if thought.error else {})},
                      action="news", outcome="kept" if items else "fallback")
    except Exception:  # noqa: BLE001
        pass
    if not items:
        return False
    h.db.kv_set(NEWS_KV, {"at": time.time(), "tried": time.time(), "items": items})
    _answers.clear()
    log.info("find news: %d titles", len(items))
    return True


def forget_answers() -> None:
    _answers.clear()
    _warmed.clear()
    _pool_builds.clear()
    _inflight.clear()
    _pools.clear()
    _ranks.clear()
    _rank_jobs.clear()
    _viewers.clear()
    _offered.clear()
    _allowed_pools.clear()
    _pressed.clear()
    _card_sets.clear()
    _plain_shown.clear()


def _warm_art(h: Any, rows: list[Any]) -> None:
    """Fetch the hub-served pictures of the best candidates into the art cache in the background."""
    artwork = getattr(h, "artwork", None)
    if artwork is None or not rows:
        return
    wanted: list[tuple[str, str, str]] = []
    now = time.time()
    if len(_warmed) > 2000:
        _warmed.clear()
    for card, _why, _sig in rows:
        for part in ("poster_url", "backdrop_url"):
            got = _art_parts(card.get(part))
            # Guesses and pages share candidates: each picture is fetched once, not once per answer.
            if got and got not in wanted and now - _warmed.get(got, 0) > ART_AGAIN_S:
                wanted.append(got)
                _warmed[got] = now
    if not wanted:
        return

    async def warm() -> None:
        gate = _art_gate()

        async def one(kind: str, key: str, size: str) -> None:
            async with gate:
                try:
                    await artwork.file(kind, key, size)
                except Exception:  # noqa: BLE001  a missing picture shows initials, as before
                    pass

        await asyncio.gather(*(one(*w) for w in wanted))

    try:
        task = asyncio.get_running_loop().create_task(warm())
        _art_tasks.add(task)
        task.add_done_callback(_art_tasks.discard)
    except RuntimeError:
        pass


_art_tasks: set[asyncio.Task[Any]] = set()
# Pictures fetched lately, so the guesses don't fetch the same posters five times; and one gate for all warming,
# so a burst of guesses doesn't crowd out the pictures a screen is asking for right now.
_warmed: dict[tuple[str, str, str], float] = {}
ART_AGAIN_S = 600.0
_gates: dict[int, asyncio.Semaphore] = {}


def _art_gate() -> asyncio.Semaphore:
    loop = id(asyncio.get_running_loop())
    if loop not in _gates:
        _gates.clear()
        _gates[loop] = asyncio.Semaphore(3)
    return _gates[loop]


def _art_parts(url: object) -> tuple[str, str, str] | None:
    """("poster", key, size) from a hub art address like /v1/art/poster/<key>?size=m; None for anything else."""
    text = str(url or "")
    if not text.startswith("/v1/art/"):
        return None
    path, _, query = text[len("/v1/art/"):].partition("?")
    kind, _, key = path.partition("/")
    if not kind or not key:
        return None
    size = "m"
    for part in query.split("&"):
        name, _, value = part.partition("=")
        if name == "size" and value:
            size = value
    return kind, unquote(key), size


__all__ = ["questions", "page", "find", "rank", "refresh_news", "kick_news", "clean_answers", "kids_for", "STEPS"]
