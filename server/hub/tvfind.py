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
import logging
import math
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import unquote

log = logging.getLogger("hub.tvfind")

JOB = "tv_find"
NEWS_JOB = "tv_find_news"
NEWS_KV = "tv.find.news"
LIMIT = 8
CANDIDATES = 40
# The model answers in a few seconds; past this the plain picks answer so nobody waits on a slow model.
MODEL_TIMEOUT_S = 8.0
# A press is answered within this, whatever else the hub is doing: the screens give up a little after 8 s. The
# model gets what is left of it after the library and the ranking; past it the plain picks answer.
PRESS_DEADLINE_S = 6.0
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
    "laugh": frozenset({"horror", "war", "documentary"}),
}
OFF_MOOD_STEP = 5.0
# TMDB says the title was made in another language: it can still win on being a hit, but not over the house's own.
OTHER_LANGUAGE_STEP = 4.0
# A title offered lately steps back in the next answers, so asking again brings something else (Dec 24 2026 live
# check: three titles were in three of four answers).
OFFERED_S = 24 * 3600.0
OFFERED_STEP = 4.0
# TMDB popularity from which a title counts as known, so its score out of ten means something.
KNOWN_POP = 5.0
RELAXED_REPLY = "Nothing in the library is that short, so here are the closest fits."
POOL_TTL_S = 600.0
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
most one anime unless they watch anime.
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
            answer = await asyncio.wait_for(asyncio.shield(task), PRESS_DEADLINE_S + 0.5)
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
                                         viewer=viewer, who=who)
    person = _viewers.get(viewer or "", (0.0, NOBODY))[1]
    caps = _caps(answers, kids=kids, person=person)
    scored = [row for row in best if key_of(row[0]) not in skip_set] if skip_set else best
    # A mood asked for is kept to when enough titles fit it: a crime drama is no answer to "a good laugh".
    scored = _keep_mood(scored, answers)
    t2 = time.monotonic()
    timing["pool"], timing["rank"] = round((t1 - t0) * 1000), round((t2 - t1) * 1000)
    _warm_art(h, scored[:WARM_ART])
    answer: dict[str, Any] | None = None
    budget = min(MODEL_TIMEOUT_S, PRESS_DEADLINE_S - (time.monotonic() - t0))
    if scored and _ready(h) and not child and budget >= 1.5:
        answer = await _ask_model(h, answers, scored[:CANDIDATES], who=who, budget=budget, person=person, caps=caps)
        timing["model"] = round((time.monotonic() - t2) * 1000)
        if answer is not None and len(answer["items"]) < FILL_TO:
            have = {key_of(i) for i in answer["items"]}
            chosen = [row for row in scored if key_of(row[0]) in have]
            rest = [row for row in scored if key_of(row[0]) not in have]
            for card, why, _sig in _mixed(rest, caps, FILL_TO - len(chosen), chosen):
                answer["items"].append(_shown(card, why))
    if answer is None:
        picked = _mixed(scored, caps, LIMIT)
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
    """The pool for a couple of minutes: building it walks the whole library, the same for every answer. Callers
    that arrive while it builds wait for that one build."""
    hit = _pools.get(kids)
    if hit and time.time() - hit[0] < POOL_TTL_S:
        return hit[1]  # type: ignore[no-any-return]
    build = _pool_builds.get(kids)
    if build is None or build.done():
        async def make() -> Any:
            got = await asyncio.to_thread(_pool, h, kids)
            _pools[kids] = (time.time(), got)
            return got

        build = asyncio.get_running_loop().create_task(make())
        _pool_builds[kids] = build
    return await asyncio.shield(build)  # type: ignore[no-any-return]


async def _ranked(h: Any, cards: list[dict[str, Any]], fresh: dict[str, dict[str, Any]], news: dict[str, Any],
                  answers: dict[str, str], *, kids: bool, allow: Callable[[dict[str, Any]], bool] | None,
                  allow_key: str, viewer: str | None = None, who: str | None = None) -> tuple[list[Any], int, bool]:
    """The ranking for one answer set (its best RANK_KEEP, the total, and whether the time answer was dropped),
    kept so Show me others and the guesses reuse it. Scored off the event loop: on the NAS a big library takes a
    moment, so only RANK_AT_ONCE score at a time (five guesses scoring side by side slowed every one of them).

    One pass serves both the answer and its fallback: when no title is that short (a film under 30 minutes), the
    closest titles of any length (QA, Dec 12: that answer came back empty after 7 s)."""
    rank_key = f"{who}|{viewer}|{kids}|{allow_key}|{sorted(answers.items())}|{news.get('at')}"
    kept = _ranks.get(rank_key)
    if kept and time.time() - kept[0] < POOL_TTL_S:
        return kept[1], kept[2], kept[3]

    def ranked() -> tuple[list[Any], int, bool]:
        pool = [c for c in cards if allow(c)] if allow is not None else cards
        time_id = answers.get("time")
        person = _viewer(h, viewer, cards)
        caps = _caps(answers, kids=kids, person=person)
        loose = rank(pool, answers, fresh, _news_index(news), set(), by_time=False, person=person,
                     tired=_tired(who, answers))
        strict = [row for row in loose if fits_time(row[0], time_id)]
        if strict or time_id in (None, "any"):
            return _spread(strict, caps, RANK_KEEP), len(strict), False
        return _spread(loose, caps, RANK_KEEP), len(loose), bool(loose)

    job = _rank_jobs.get(rank_key)
    if job is None or job.done():
        async def score() -> tuple[list[Any], int, bool]:
            try:
                async with _rank_gate():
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


RANK_AT_ONCE = 2
_rank_jobs: dict[str, asyncio.Task[tuple[list[Any], int, bool]]] = {}
_rank_gates: dict[int, asyncio.Semaphore] = {}


def _rank_gate() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    gate = _rank_gates.get(id(loop))
    if gate is None:
        _rank_gates.clear()
        gate = _rank_gates[id(loop)] = asyncio.Semaphore(RANK_AT_ONCE)
    return gate


async def _plain_now(h: Any, answers: dict[str, str], *, kids: bool, viewer: str | None, who: str | None,
                     skip_set: set[str],
                     allow: Callable[[dict[str, Any]], bool] | None, allow_key: str,
                     build: bool = False) -> dict[str, Any]:
    """The plain picks for a press whose full answer is late (or asked `plain`). Not kept, so the next press gets
    the full answer. With `build`, a library not read yet is waited for rather than answered "still loading"."""
    news = _news(h)
    hit = _pools.get(kids)
    if not hit and build:
        hit = (time.time(), await _pool_cached(h, kids))
    if not hit:
        return {"reply": "Still getting the library ready. Try again in a moment.", "items": [], "by": "rules",
                "sources": _sources(h, news), "news_at": None, "more": False}
    cards, fresh = hit[1]
    best, total, relaxed = await _ranked(h, cards, fresh, news, answers, kids=kids, allow=allow, allow_key=allow_key,
                                         viewer=viewer, who=who)
    scored = [row for row in best if key_of(row[0]) not in skip_set]
    scored = _keep_mood(scored, answers)
    person = _viewers.get(viewer or "", (0.0, NOBODY))[1]
    picked = _mixed(scored, _caps(answers, kids=kids, person=person), LIMIT)
    reply = RELAXED_REPLY if relaxed and picked else _plain_reply(answers, picked)
    return {"reply": reply, "items": [_shown(c, why) for c, why, _s in picked],
            "by": "rules", "sources": _sources(h, news),
            "news_at": _iso(news.get("at")) if news.get("at") else None,
            "more": total - len(skip_set) > len(picked)}


def _pool(h: Any, kids: bool) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """The caller's playable library as cards, and the fresh signals from the Explore feed, by normalized title."""
    from .tvask import _cards
    from .tvexplore import _cache
    from .tvpicks import genres_of

    cards = _cards(h, kids)
    for card in cards:  # once per pool, not once per answer: the slow parts of ranking
        card["_norm"] = norm(str(card.get("title") or ""))
        card["_g"] = _genre_text(card)
        card["_foreign"] = _other_shelf(card)
        card["_gs"] = genres_of(card.get("genres"))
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


def _spread(rows: list[Any], caps: tuple[int, int], keep: int) -> list[Any]:
    """The ranking's best `keep`, cartoons and anime held to their share of every LIMIT titles all the way down. Done
    on the whole ranking before it is cut: a cap on a list that is already all anime has nothing else to offer."""
    from collections import deque

    plain: deque[Any] = deque()
    cartoons: deque[Any] = deque()
    anime: deque[Any] = deque()
    for place, row in enumerate(rows):
        (anime if _anime(row[0]) else cartoons if _cartoon(row[0]) else plain).append((place, row))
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

        await asyncio.gather(*(one(ident, card) for ident, card in todo))
        # Rankings made before are kept no longer; an answer already on a screen stays what it was.
        _ranks.clear()

    try:
        task = asyncio.get_running_loop().create_task(run())
    except RuntimeError:
        return
    _learning.add(task)
    task.add_done_callback(_learning.discard)


def rank(cards: list[dict[str, Any]], answers: dict[str, str], fresh: dict[str, dict[str, Any]],
         news: dict[str, dict[str, Any]], skip: set[str],
         by_time: bool = True, person: Viewer = NOBODY,
         tired: set[str] | None = None) -> list[tuple[dict[str, Any], str, dict[str, Any]]]:
    """Cards that fit the answers, best first, each with a plain why and its signals for the model. Without
    `by_time` titles of any length are kept (the time answer still scores); `fits_time` filters them after."""
    this_year = datetime.now(timezone.utc).year
    kind = answers.get("kind")
    mood = answers.get("mood")
    genres = MOODS[mood][1] if mood in MOODS else ()
    time_id = answers.get("time")
    want = answers.get("fresh")
    from .taste import avoided
    from .tvexplore import HOUSE_LANGUAGES
    from .tvpicks import genres_of

    # Someone who wants less of a genre in general but asks for that mood now gets it; "Not for me" always holds.
    prefs = person.prefs if mood not in MOODS else {"hidden": (person.prefs or {}).get("hidden")}
    off = OFF_MOOD.get(mood or "")
    picky = bool(prefs and (prefs.get("hidden") or prefs.get("less")))
    out = []
    seen: set[str] = set()
    for card in cards:
        if kind in ("movie", "series") and card.get("kind") != kind:
            continue
        key = key_of(card)
        if key in skip or key in seen:
            continue
        seen.add(key)
        if by_time and not fits_time(card, time_id):
            continue
        name = _plain_name(card)
        if name in person.seen and want != "classic":
            continue  # Continue watching has it; an old favorite may come back
        if picky and avoided(card, prefs):
            continue
        sig = dict(fresh.get(name) or {})
        heard = news.get(name)
        near = not heard or not heard.get("year") or not card.get("year") or \
            abs(int(heard["year"]) - int(card["year"])) <= 1
        if heard and near:
            sig["news"] = heard.get("news") or "In the news this week"
        year = int(card.get("year") or 0)
        text = card.get("_g")
        if text is None:
            text = _genre_text(card)
        mood_hit = bool(genres) and any(g in text for g in genres)
        # A mystery-action-drama with a comedy tag last is not "a good laugh" (QA, Dec 12: Coven Academy): the mood
        # in the title's first two genres counts in full, further down only a little, and only that earns the why.
        lead = mood_hit and _lead_hit(card, genres)
        if mood == "scary" and not mood_hit:
            continue
        score = 0.0
        if genres:
            score += 6 if lead else (1 if mood_hit else -4)
        if want == "new":
            score += 6 if year >= this_year - 1 else (2 if year >= this_year - 3 else -3)
        elif want == "trending":
            score += 8 if (sig.get("trending") or sig.get("news")) else -2
        elif want == "classic":
            score += 5 if (sig.get("acclaimed") or (year and year <= this_year - 15)) else -2
        if sig.get("trending"):
            score += 3 - min(int(sig["trending"]), 20) / 10
        if sig.get("news"):
            score += 3
        if sig.get("acclaimed"):
            score += 1
        if time_id == "evening" and card.get("kind") == "series":
            score += 2
        if time_id in ("short", "hour") and card.get("kind") == "series":
            score += 1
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
        try:
            stars = min(max(float(card.get("rating") or 0), 0.0), 10.0) / 10
            score += stars * (2 if sig or _known(card) else 0.5)
        except (TypeError, ValueError):
            pass
        if not sig and not _known(card):
            score -= 2
        if card.get("_foreign"):
            score -= 8
        elif card.get("_lang") and card["_lang"] not in HOUSE_LANGUAGES and not person.anime:
            score -= OTHER_LANGUAGE_STEP
        own = card.get("_gs")
        if own is None:
            own = genres_of(card.get("genres"))
        if off and not off.isdisjoint(own):
            score -= OFF_MOOD_STEP
        if tired and name in tired:
            score -= OFFERED_STEP
        if person.weights and own:
            score += 3 * sum(person.weights.get(g, 0.0) for g in own[:3]) / len(own[:3])
        if year:
            score += max(0, year - (this_year - 30)) / 60
        out.append((score, card, _why(card, sig, lead, mood), sig))
    # Equal scores in a day-stable shuffled order, not by name (QA, Dec 12: provider films with no picture or rating
    # tie, and the row read A Midsummer Night's Dream, Above The Line, Adulthood). Show me others stays stable.
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out.sort(key=lambda row: (-row[0], _tie(day, row[1])))
    # Two copies of one title (two providers, a Plex copy) show once, the better-scored one (QA, Dec 12: Tulsa King
    # twice in one answer).
    named: set[str] = set()
    kept = []
    for _s, card, why, sig in out:
        same = f"{card.get('kind')}|{_plain_name(card)}"
        if same in named:
            continue
        named.add(same)
        kept.append((card, why, sig))
    return kept


def _tie(day: str, card: dict[str, Any]) -> str:
    return hashlib.blake2b(f"{day}|{key_of(card)}".encode(), digest_size=8).hexdigest()


def _keep_mood(scored: list[Any], answers: dict[str, str]) -> list[Any]:
    """Only titles of the mood asked for, whenever any fit it, also when the length was widened (QA, Dec 12: a good
    laugh under 30 minutes came back as The Hunger Games). A shorter row beats one that ignores the answer."""
    fitting = [row for row in scored if _fits_mood(row[0], answers)]
    return fitting or scored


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


def _lead_hit(card: dict[str, Any], genres: tuple[str, ...]) -> bool:
    lead = " ".join(str(g) for g in list(card.get("genres") or [])[:2]).casefold()
    if not lead:
        return True  # no genre list (the provider's category matched): nothing to weigh
    return any(g in lead for g in genres)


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
    brain = h.brain
    payload = {"answers": _answers_in_words(answers),
               "today": time.strftime("%A %d %B %Y, %H:%M", time.localtime(h.policy.now().timestamp())),
               "candidates": [_brief(c, sig, i) for i, (c, _why, sig) in enumerate(pool)]}
    if likes := [g for g, w in sorted(person.weights.items(), key=lambda gw: -gw[1])[:4] if w > 0]:
        payload["likes"] = likes
    if person.recent:
        payload["watched"] = list(person.recent)
    tier = str(getattr(h.config.brain, "find_tier", "cheap") or "cheap")
    try:
        thought = await asyncio.wait_for(
            brain.router.think(system=SYSTEM, payload=payload, schema=SCHEMA, tier=tier, escalate=False,
                               feature="tv_find", record=False,
                               max_tokens=900), budget)
    except Exception as exc:  # noqa: BLE001  timeouts and anything else: plain picks stand in
        log.warning("find model run failed: %s", type(exc).__name__)
        return None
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
    if not items or not reply:
        return None
    return {"reply": reply, "items": items, "by": "ai"}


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
