"""Ask for something to watch in plain words, and "Pick for me": what the phone (and later the TVs) asks the hub.

Both answer from the caller's own library: a child or a kids' screen only ever gets the kids' library, so the
words can't widen what they see. Ask uses the house brain (cheap tier) to read the words and choose from candidates
the hub already narrowed; without the brain, or for a child, it falls back to plain matching on titles, genres,
years and length. Pick for me is the person's own hero and picks (tvpicks), stepping on with each press.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from typing import Any

log = logging.getLogger("hub.tvask")

JOB = "tv_ask"
LIMIT = 12
CANDIDATES = 60
# The cheap model answers in 2 to 4 s; past this the plain answer stands in, so Ask never keeps a phone waiting.
MODEL_TIMEOUT_S = 4.5
# Fewer than this from the model and the best plain matches fill the row.
FILL_TO = 6

# Plain words people use for a kind of film or show, mapped to the catalog's genres.
MOODS: dict[str, tuple[str, ...]] = {
    "funny": ("Comedy",), "comedy": ("Comedy",), "laugh": ("Comedy",), "silly": ("Comedy", "Family"),
    "scary": ("Horror", "Thriller"), "horror": ("Horror",), "spooky": ("Horror", "Family"),
    "action": ("Action", "Adventure"), "exciting": ("Action", "Adventure", "Thriller"),
    "adventure": ("Adventure",), "romantic": ("Romance",), "romance": ("Romance",), "love": ("Romance",),
    "cartoon": ("Animation",), "animated": ("Animation",), "anime": ("Animation",),
    "kids": ("Family", "Animation", "Kids"), "family": ("Family",), "children": ("Family", "Animation", "Kids"),
    "documentary": ("Documentary",), "true": ("Documentary", "History"), "history": ("History",),
    "crime": ("Crime",), "mystery": ("Mystery",), "thriller": ("Thriller",), "drama": ("Drama",),
    "sad": ("Drama",), "space": ("Science Fiction",), "sci-fi": ("Science Fiction",), "scifi": ("Science Fiction",),
    "fantasy": ("Fantasy",), "magic": ("Fantasy",), "western": ("Western",), "war": ("War",),
    "music": ("Music",), "musical": ("Music",), "christmas": ("Family",), "holiday": ("Family",),
}
STOP = {"a", "an", "the", "and", "or", "for", "with", "to", "of", "in", "on", "me", "us", "my", "our", "something",
        "anything", "some", "show", "shows", "movie", "movies", "film", "films", "watch", "want", "like", "good",
        "please", "find", "put", "play", "tonight", "now", "i", "we", "is", "it", "that", "this", "under", "about",
        "minutes", "mins", "min", "hour", "hours", "series", "episode", "episodes", "new", "old"}

SYSTEM = """You help one person in a family's house find something to watch from their own library.

You get what they asked in their own words, the time of day, and numbered candidates \
(every one is playable and allowed for them). Answer with:
- picks: up to 12 candidate numbers that fit what they asked, best fit first. Only real fits; fewer is fine.
- reply: one short, warm line (under 90 characters) saying what you found, or that nothing fits and \
what to try instead. No exclamation marks, no made-up facts.

Use only numbers you were given."""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"picks": {"type": "array", "items": {"type": "integer"}}, "reply": {"type": "string"}},
    "required": ["picks", "reply"], "additionalProperties": False,
}


CARDS_TTL_S = 600.0  # the library as cards, kept between asks: building it takes seconds on the house's library
_building: set[Any] = set()
_build_lock = threading.Lock()


def _cards_cached(h: Any, kids: bool) -> list[dict[str, Any]]:
    """The cards, built once and kept. When they are old or the catalog changed, this ask still answers from the kept
    ones and a worker builds the new set behind it (Dec 12 2026: a cold build took 4.6 s of an 8.2 s ask)."""
    from .tvexplore import _allowed

    catalog = getattr(h, "tv_catalog", None)
    doc = catalog.load() if catalog is not None else None
    key = (kids, frozenset(_allowed(h)) if kids else None)
    memo = h.__dict__.setdefault("_tvask_cards", {})
    hit = memo.get(key)
    if hit and hit[0] is doc and time.monotonic() - hit[1] < CARDS_TTL_S:
        return hit[2]
    if hit:
        with _build_lock:
            if (id(h), key) in _building:
                return hit[2]
            _building.add((id(h), key))
        threading.Thread(target=_build, args=(h, key, kids, doc), daemon=True, name="tvask-cards").start()
        return hit[2]
    cards = _cards(h, kids)
    memo[key] = (doc, time.monotonic(), cards)
    return cards


def _build(h: Any, key: Any, kids: bool, doc: Any) -> None:
    try:
        h.__dict__.setdefault("_tvask_cards", {})[key] = (doc, time.monotonic(), _cards(h, kids))
    except Exception:  # noqa: BLE001  the kept cards stay; the next ask tries again
        log.exception("tv ask: building the cards failed")
    finally:
        with _build_lock:
            _building.discard((id(h), key))


def warm(h: Any) -> None:
    """Build the grown-ups' cards before anyone asks (after a start and after a catalog refresh)."""
    _cards_cached(h, False)


def _cards(h: Any, kids: bool) -> list[dict[str, Any]]:
    from .tvexplore import _library, _view

    out, keys = [], set()
    for row in _library(h, kids):
        if row.get("match_only") or (row.get("availability") or "play") != "play" or not row.get("title"):
            continue
        card = _view(row, reason="library", badges=[])
        card.pop("reason", None)
        if row.get("category"):
            card["_category"] = str(row["category"])  # for genre matching only; taken off before it is sent
        card["_title"] = str(card.get("title") or "").casefold()
        card["_genre"] = " ".join([*(str(g) for g in card.get("genres") or []), card.get("_category") or ""]).casefold()
        if row.get("duration_s"):
            card["duration_s"] = row["duration_s"]
        key = (card["kind"], str(card["title"]).casefold(), card.get("year"))
        if key in keys:
            continue
        keys.add(key)
        out.append(card)
    return out


def words_of(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9][a-z0-9'-]*", text.casefold()) if w not in STOP]


def plain_match(cards: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """The deterministic answer: title words first, then mood words as genres, a year or decade, a length limit."""
    low = text.casefold()
    words = words_of(text)
    genres = {g for w in words for g in MOODS.get(w, ())}
    kind = "series" if re.search(r"\b(show|shows|series|episodes?)\b", low) else (
        "movie" if re.search(r"\b(movie|movies|film|films)\b", low) else None)
    decade = re.search(r"\b(19|20)?([0-9])0s\b", low)
    years = None
    if decade:
        century = decade.group(1) or ("19" if decade.group(2) >= "3" else "20")
        start = int(f"{century}{decade.group(2)}0")
        years = (start, start + 9)
    limit = re.search(r"under (\d+) ?(min|minutes|hour|hours|h)\b", low)
    max_s = None
    if limit:
        n = int(limit.group(1))
        max_s = n * 3600 if limit.group(2).startswith("h") else n * 60
    title_words = [w for w in words if not re.fullmatch(r"\d+s?", w)]
    # A mood word is a genre, not a title word: "a funny film" wants comedies, not Funny Bones and Funny People. The
    # genre is read from the title's genre and its provider category ("EN | Comedy"). Only when nothing in the library
    # carries that genre is the word looked for in titles (Dec 12 2026 QA: most provider titles have no genre field,
    # and matching them on the word filled the answer with "Funny" in the name).
    plain_words = [w for w in title_words if w not in MOODS]
    mood_words = [w for w in title_words if w in MOODS]
    if genres and any(_genre_hits(genres, card) for card in cards):
        mood_words = []
    title_words = plain_words

    scored = []
    for card in cards:
        if kind and card["kind"] != kind:
            continue
        if years and not (card.get("year") and years[0] <= int(card["year"]) <= years[1]):
            continue
        if max_s and card.get("duration_s") and int(card["duration_s"]) > max_s:
            continue
        title = card.get("_title") or str(card.get("title") or "").casefold()
        hits = sum(1 for w in title_words if w in title)
        mood = _genre_hits(genres, card) + sum(1 for w in mood_words if w in title)
        if not hits and not mood and (plain_words or genres):
            continue
        if not title_words and not years and not kind and not genres:
            continue
        scored.append((-(hits * 10 + mood * 3), not card.get("backdrop_url"), -(card.get("year") or 0),
                       str(card.get("title")).casefold(), card))
    scored.sort(key=lambda row: row[:4])
    return [row[4] for row in scored[:LIMIT]]


PRIVATE = ("_category", "_title", "_genre")


def _sent(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in c.items() if k not in PRIVATE} for c in cards]


def _genre_hits(genres: set[str], card: dict[str, Any]) -> int:
    """How many of the asked genres a card has. A provider genre is free text ("Comedy, Romance", "Action/Comedy"),
    so a genre counts when its name is in it."""
    if not genres:
        return 0
    have = card.get("_genre")
    if have is None:
        have = " ".join([*(str(g) for g in card.get("genres") or []), str(card.get("_category") or "")]).casefold()
    return sum(1 for g in genres if g.casefold() in have) if have else 0


def _plain_reply(text: str, found: list[dict[str, Any]]) -> str:
    if not found:
        return "Nothing in the library fits that. Try a title, a mood like funny or scary, or a decade."
    return f"{len(found)} {'title fits' if len(found) == 1 else 'titles fit'} “{text.strip()[:60]}”."


def _candidates(cards: list[dict[str, Any]], first: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the model may choose from: the plain matches first, then a spread of the library for loose asks."""
    keys = {id(c) for c in first}
    rest = sorted((c for c in cards if id(c) not in keys),
                  key=lambda c: (not c.get("backdrop_url"), -(c.get("year") or 0)))
    by_genre: dict[str, int] = {}
    spread = []
    for card in rest:
        g = (card.get("genres") or ["?"])[0]
        if by_genre.get(g, 0) >= 8:
            continue
        by_genre[g] = by_genre.get(g, 0) + 1
        spread.append(card)
    return (first + spread)[:CANDIDATES]


async def ask(h: Any, text: str, *, kids: bool, who: str | None,
              timing: dict[str, int] | None = None) -> dict[str, Any]:
    """{reply, items, by: ai|rules}. Never raises for a model problem; the plain answer stands in. `timing`
    (optional) gets the milliseconds of each part (cards, match, model), for the route's Server-Timing."""
    timing = timing if timing is not None else {}
    text = " ".join(text.split())[:300]
    t0 = time.monotonic()
    cards = await asyncio.to_thread(_cards_cached, h, kids)
    timing["cards"] = round((time.monotonic() - t0) * 1000)
    t0 = time.monotonic()
    found = await asyncio.to_thread(plain_match, cards, text)
    timing["match"] = round((time.monotonic() - t0) * 1000)
    brain = getattr(h, "brain", None)
    ready = False
    if brain is not None and not kids:
        try:
            ready = bool(brain.on and brain.has_key() and not brain.capped())
        except Exception:  # noqa: BLE001
            ready = False
    if ready and cards and brain is not None:
        pool = _candidates(cards, found)
        payload = {"asked": text, "time": time.strftime("%A %H:%M", time.localtime(h.policy.now().timestamp())),
                   "candidates": [_brief(c, i) for i, c in enumerate(pool)]}
        t0 = time.monotonic()
        try:
            thought = await asyncio.wait_for(
                brain.router.think(system=SYSTEM, payload=payload, schema=SCHEMA, tier="cheap",
                                   feature=JOB, record=False,
                                   escalate=False, max_tokens=400), MODEL_TIMEOUT_S)
            timing["model"] = round((time.monotonic() - t0) * 1000)
            data = thought.data if isinstance(thought.data, dict) else {}
            picks = []
            for n in data.get("picks") or []:
                if isinstance(n, int) and not isinstance(n, bool) and 0 <= n < len(pool) and pool[n] not in picks:
                    picks.append(pool[n])
            reply = str(data.get("reply") or "").strip()[:140]
            brain.log_run(job=JOB, trigger=f"ask:{who or 'house'}", input_summary=text[:200],
                          input_hash=None, model=thought.model or "template", tier=thought.tier,
                          tokens_in=thought.tokens_in, tokens_out=thought.tokens_out, tokens_cached=thought.cached,
                          cost_usd=thought.cost_usd, latency_ms=thought.latency_ms,
                          decision={"picks": len(picks), **({"fallback": thought.error} if thought.error else {})},
                          action="ask", outcome="answered" if reply else "fallback")
            if reply and picks:
                if len(picks) < FILL_TO:
                    picks += [c for c in found if c not in picks][:FILL_TO - len(picks)]
                return {"reply": reply, "items": _sent(picks[:LIMIT]), "by": "ai"}
            if reply and not found:
                return {"reply": reply, "items": [], "by": "ai"}
        except asyncio.TimeoutError:
            timing["model"] = round((time.monotonic() - t0) * 1000)
            log.info("tv ask: the model took over %.1f s, plain answer", MODEL_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001  the plain answer stands in
            log.warning("tv ask model run failed: %s", type(exc).__name__)
    return {"reply": _plain_reply(text, found), "items": _sent(found), "by": "rules"}


def _brief(card: dict[str, Any], n: int) -> dict[str, Any]:
    out: dict[str, Any] = {"n": n, "title": card.get("title"), "kind": card.get("kind")}
    for key in ("year", "rating"):
        if card.get(key):
            out[key] = card[key]
    if card.get("genres"):
        out["genres"] = list(card["genres"])[:4]
    elif card.get("_category"):
        out["category"] = str(card["_category"])[:60]  # the provider's shelf, often the only hint of a genre
    if card.get("duration_s"):
        out["minutes"] = int(card["duration_s"]) // 60
    if card.get("overview"):
        out["about"] = str(card["overview"])[:140]
    return out


def pick(h: Any, *, kids: bool, who: str | None, skip: list[str]) -> dict[str, Any]:
    """One title for right now, with its reason. `skip` holds keys already shown, so "Another" steps on."""
    from .tvpicks import key_of, personal_feed

    feed = personal_feed(h, "kids" if kids else "adult", who)
    order: list[dict[str, Any]] = []
    for card in feed.get("heroes") or ([feed["hero"]] if feed.get("hero") else []):
        order.append(card)
    rows = {str(r.get("id")): r for r in feed.get("rows") or []}
    for row_id in ("picks", "because", "moment", "season", "anniversary", "rewatch", "new", "popular", "acclaimed"):
        row = rows.get(row_id) or {}
        for card in row.get("items") or []:
            order.append({**card, "reason": card.get("reason") or row.get("reason") or row.get("title")})
    seen: set[str] = set()
    skipped = set(skip)
    choices = []
    for card in order:
        if (card.get("availability") or "play") != "play":
            continue
        k = key_of(card)
        if k in seen:
            continue
        seen.add(k)
        choices.append((k, card))
    fresh = [c for c in choices if c[0] not in skipped]
    if not fresh and choices:
        fresh = choices  # went round once: start again
    if not fresh:
        return {"item": None, "reason": "Nothing to pick yet. The library is still loading.", "more": False}
    key, card = fresh[0]
    return {"item": {**card, "key": key}, "key": key, "reason": card.get("reason") or "Picked for you",
            "more": len(fresh) > 1, "curated_by": feed.get("curated_by") or "rules"}

