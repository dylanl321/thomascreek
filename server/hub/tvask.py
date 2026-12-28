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
from functools import partial
from typing import Any

log = logging.getLogger("hub.tvask")

JOB = "tv_ask"
LIMIT = 12
CANDIDATES = 60
# The cheap model answers in 2 to 7 s (Dec 23 2026 live: 3.7 to 7.0 s for sixty candidates); past this the plain
# answer stands in. Screens show the plain answer at once and swap in this one, so waiting longer costs nothing seen.
MODEL_TIMEOUT_S = 7.5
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
        "minutes", "mins", "min", "hour", "hours", "series", "episode", "episodes", "new", "old",
        "from", "before", "after", "since", "until", "through", "than", "less", "shorter", "max", "pre", "post",
        "tv", "sitcom", "sitcoms", "twenties", "thirties", "forties", "fifties", "sixties", "seventies", "eighties",
        "nineties", "noughties", "aughts", "hrs", "hr"}

SYSTEM = """You help one person in a family's house find something to watch from their own library.

You get what they asked in their own words, the time of day, and numbered candidates \
(every one is playable and allowed for them). Answer with:
- picks: up to 12 candidate numbers that fit what they asked, best fit first. Only real fits; fewer is fine.
- named: up to 8 real film or series titles you know fit what they asked, even if they are not among the \
candidates (they may be describing one: "the one where the guy ages backwards" is The Curious Case of Benjamin \
Button). Exact, well-known titles only; the house looks them up in its own library. Empty when nothing comes to mind.
- reply: one short, warm line (under 90 characters) saying what you found, or that nothing fits and \
what to try instead. No exclamation marks, no made-up facts.
- title: a short name for a row of these titles on a TV's home screen, under 32 characters, in sentence case \
("Cozy Christmas films", "Funny and short").

Keep to what they ruled out: a film or a series, the years or decade, a length. A title outside those is no fit, \
however well known.

Use only numbers you were given."""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"picks": {"type": "array", "items": {"type": "integer"}},
                   "named": {"type": "array", "items": {"type": "string"}},
                   "reply": {"type": "string"}, "title": {"type": "string"}},
    "required": ["picks", "reply"], "additionalProperties": False,
}

NAMED_LIMIT = 8
# The model's answer to the same words, kept a while: asking again, a second screen asking the same, and a saved
# row (askrows) answer at once. Keyed by kids/grown-up and the words; holds card keys, not cards.
MEMO_TTL_S = 1800.0
MEMO_MAX = 200


CARDS_TTL_S = 600.0  # the library as cards, kept between asks: building it takes seconds on the house's library
_building: dict[Any, threading.Thread] = {}
_build_lock = threading.Lock()


# How long an ask waits for a first build of the cards it has none of. A small library is built in that time; the
# house's takes a minute or two right after a start (Dec 23 2026 live: 53 to 122 s), and the ask says the library is
# still loading instead of keeping a screen waiting past its 31 s timeout.
BUILD_WAIT_S = 0.8


def _cards_cached(h: Any, kids: bool, *, cold: bool = False,
                  wait_s: float | None = None) -> list[dict[str, Any]] | None:
    """The cards, built once and kept, or None while the first build runs. One build at a time per audience, in a
    worker thread that every concurrent ask shares (Dec 23 2026 live: a plain and a full ask after a restart each
    built the library on its own, 53 and 122 s). When the kept cards are old or the catalog changed, the ask answers
    from them while the worker builds the new set.

    `cold`: the snapshot isn't parsed yet after a start; the build reads catalog.db's rows instead, without the
    folded catalog's clean names, and the first ask after the parse builds the full set behind it. `wait_s`: how
    long to wait for a first build (BUILD_WAIT_S; `warm` waits for it whole)."""
    from .tvexplore import _allowed

    key = (kids, frozenset(_allowed(h)) if kids else None)
    memo = h.__dict__.setdefault("_tvask_cards", {})
    hit = memo.get(key)
    if cold:
        if hit:
            return hit[2]
        doc = None
    else:
        catalog = getattr(h, "tv_catalog", None)
        doc = catalog.load() if catalog is not None else None
        if hit and hit[0] is doc and time.monotonic() - hit[1] < CARDS_TTL_S:
            return hit[2]
    worker = _start_build(h, key, kids, doc, cold)
    if hit:
        return hit[2]
    worker.join(BUILD_WAIT_S if wait_s is None else wait_s)
    found = memo.get(key)
    return found[2] if found else None


def _start_build(h: Any, key: Any, kids: bool, doc: Any, cold: bool) -> threading.Thread:
    """The running build for this audience, or a new one."""
    flight = (id(h), key)
    with _build_lock:
        running = _building.get(flight)
        if running is not None and running.is_alive():
            return running
        worker = threading.Thread(target=_build, args=(h, key, kids, doc, cold), daemon=True, name="tvask-cards")
        _building[flight] = worker
        worker.start()
        return worker


def index_ready(h: Any) -> bool:
    """catalog.db matches the snapshot, so a cold ask can answer from it."""
    catalog = getattr(h, "tv_catalog", None)
    try:
        return bool(catalog is not None and hasattr(catalog, "index") and catalog.index_ready())
    except Exception:  # noqa: BLE001
        return False


def _index_doc(h: Any) -> dict[str, Any] | None:
    index = getattr(getattr(h, "tv_catalog", None), "index", None)
    try:
        return {"movies": index.rows("movies"), "series": index.rows("series")}  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001  (sqlite3.Error, no index): the caller says the library is still loading
        log.info("tv ask: catalog.db rows not readable for a cold ask", exc_info=True)
        return None


def _build(h: Any, key: Any, kids: bool, doc: Any, cold: bool = False) -> None:
    started = time.monotonic()
    try:
        if cold:
            rows = _index_doc(h)
            if rows is None:
                return
            # No snapshot to compare with: the next warm ask builds the full set behind these.
            h.__dict__.setdefault("_tvask_cards", {})[key] = (None, time.monotonic(),
                                                              _cards(h, kids, doc=rows, canonical=False))
        else:
            h.__dict__.setdefault("_tvask_cards", {})[key] = (doc, time.monotonic(), _cards(h, kids))
        log.info("tv ask: %s cards built in %.1f s%s", "kids'" if kids else "grown-ups'",
                 time.monotonic() - started, " from catalog.db" if cold else "")
    except Exception:  # noqa: BLE001  the kept cards stay; the next ask tries again
        log.exception("tv ask: building the cards failed")
    finally:
        with _build_lock:
            if _building.get((id(h), key)) is threading.current_thread():
                _building.pop((id(h), key), None)


def start_warm(h: Any) -> None:
    """Start building the grown-ups' cards without waiting for them."""
    _cards_cached(h, False, wait_s=0.0)


def warm(h: Any) -> None:
    """Build the grown-ups' cards before anyone asks (after a start and after a catalog refresh), sharing the build
    an ask may have started."""
    _cards_cached(h, False, wait_s=600.0)


# A provider files podcasts and soundtracks among its films; they are no answer to "something to watch" (Dec 23 2026
# walk: "Only Murders in the Building Official Podcast" came back as a 2025 film).
_NOT_WATCHING = re.compile(r"\b(podcast|soundtrack|audiobook)\b", re.I)


def _cards(h: Any, kids: bool, *, doc: dict[str, Any] | None = None,
           canonical: bool = True) -> list[dict[str, Any]]:
    from .tvexplore import _has_art, _library, _view

    art_notes = getattr(h, "artwork", None)
    rows = [row for row in _library(h, kids, doc=doc, canonical=canonical)
            if not row.get("match_only") and (row.get("availability") or "play") == "play" and row.get("title")
            and not _NOT_WATCHING.search(str(row["title"]))]
    # Of two copies of one title the one with a known picture is kept, and a copy with none borrows the picture of
    # another copy of the same name (Dec 23 2026 walk: Shrek and Paddington 2 came back as blank cards).
    rows.sort(key=lambda row: not _has_art(row))
    art: dict[tuple[str, str, Any], dict[str, Any]] = {}
    for row in rows:
        if _has_art(row) and row.get("poster_url"):
            name = (str(row.get("kind")), norm_title(str(row["title"])))
            art.setdefault((*name, row.get("year")), row)
            art.setdefault((*name, None), row)  # for a copy that has no year to compare
    out, keys = [], set()
    for row in rows:
        card = _view(row, reason="library", badges=[])
        card.pop("reason", None)
        card["_art"] = _has_art(row)
        if not card["_art"]:
            # Same name and year (a remake has its own poster); a copy without a year takes any of that name.
            twin = art.get((card["kind"], norm_title(str(card["title"])), card.get("year")))
            if twin is not None:
                for field in ("poster_url", "backdrop_url"):
                    if twin.get(field):
                        card[field] = twin[field]
                card["_art"] = True
        if not card.get("poster_url"):
            _picture(h, card)
        if row.get("category"):
            card["_category"] = str(row["category"])  # for genre matching only; taken off before it is sent
        _known(art_notes, card, row)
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


def _known(art: Any, card: dict[str, Any], row: dict[str, Any]) -> None:
    """What TMDB says of the title, kept by the art service when it found the title's picture or by `learn`: its
    genres when the provider gave none, and how well known it is (`_pop`), which orders stand-ins (Dec 23 2026 live
    ask: "funny 90s films" came back alphabetical, digits first, with a football documentary)."""
    ident = card.get("movie_id") or card.get("series_id")
    note = art.note(str(ident)) if art is not None and ident and hasattr(art, "note") else {}
    if not card.get("genres") and note.get("tmdb_genres"):
        card["genres"] = _genre_names(note["tmdb_genres"])
    card["_pop"] = _fame(note, row.get("rating"))
    card["_lang"] = note.get("tmdb_lang")


def _genre_names(ids: Any) -> list[str]:
    from .tvpicks import TMDB_GENRES

    names = [TMDB_GENRES[i] for i in ids or [] if isinstance(i, int) and i in TMDB_GENRES]
    return list(dict.fromkeys(names))[:3]


def _fame(note: dict[str, Any], rating: Any) -> float:
    """TMDB's popularity when known (1 to thousands), else the provider's score out of 10 as a fraction under 1."""
    from .catalogdb import score

    pop = note.get("tmdb_pop")
    if isinstance(pop, (int, float)) and pop > 0:
        return float(pop) + float(note.get("tmdb_vote") or 0) / 10
    return score(rating) / 10


def _picture(h: Any, card: dict[str, Any]) -> None:
    """A hub picture address for a title that came with none: a folded title another provider carries has no poster
    (Dec 23 2026 live ask: every 1990s comedy came back blank). The hub's art service looks it up on TMDB by the
    name and year noted here, as it does for the main provider's titles."""
    art = getattr(h, "artwork", None)
    ident = card.get("movie_id") or card.get("series_id")
    if art is None or not ident or not card.get("title"):
        return
    key = str(ident)
    poster = art.public_url("poster", key)
    if not poster:
        return
    try:
        from .tvnames import polish

        name, year = polish(str(card["title"]))
        if not art.note(key).get("title"):
            art.remember(key, title=name, year=card.get("year") or year,
                         kind="movie" if card.get("kind") == "movie" else "tv")
    except Exception:  # noqa: BLE001  without the note the card shows its title, as before
        log.debug("tv ask: noting a picture failed", exc_info=True)
        return
    card["poster_url"] = poster
    card["backdrop_url"] = card.get("backdrop_url") or art.public_url("backdrop", key)


def words_of(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9][a-z0-9'-]*", text.casefold()) if w not in STOP]


_WORD_DECADES = {"twenties": 1920, "thirties": 1930, "forties": 1940, "fifties": 1950, "sixties": 1960,
                 "seventies": 1970, "eighties": 1980, "nineties": 1990, "noughties": 2000, "aughts": 2000}
_YEAR = r"((?:19|20)\d\d)"


def limits(text: str) -> dict[str, Any]:
    """What the words rule out, whoever answers: movie or series, a range of years, a length. The model's picks are
    held to these too (Dec 23 2026 walk: "funny movies from the 90s" came back with a 2026 series and Shrek)."""
    low = text.casefold().replace("\u2019", "'")
    out: dict[str, Any] = {}
    movie = re.search(r"\b(movie|movies|film|films)\b", low)
    series = re.search(r"\b(show|shows|series|episodes?|sitcoms?|tv)\b", low)
    if movie and not series:
        out["kind"] = "movie"
    elif series and not movie:
        out["kind"] = "series"
    years: tuple[int, int] | None = None
    span = re.search(_YEAR + r"\s*(?:-|\u2013|to|and|through|until)\s*" + _YEAR, low)
    decade = re.search(r"(?<![0-9])'?((?:19|20)?)([0-9])0'?s\b", low)
    if span:
        a, b = sorted((int(span.group(1)), int(span.group(2))))
        years = (a, b)
    elif decade:
        century = decade.group(1) or ("19" if decade.group(2) >= "3" else "20")
        start = int(f"{century}{decade.group(2)}0")
        years = (start, start + 9)
    else:
        word = next((v for k, v in _WORD_DECADES.items() if re.search(rf"\b{k}\b", low)), None)
        if word:
            years = (word, word + 9)
        elif m := re.search(r"\b(?:before|older than|pre)[- ]" + _YEAR, low):
            years = (1900, int(m.group(1)) - 1)
        elif m := re.search(r"\b(?:after|since|newer than|post)[- ]" + _YEAR, low):
            years = (int(m.group(1)) + (1 if "after" in m.group(0) or "post" in m.group(0) else 0), 2100)
        elif m := re.search(r"\b(?:from|in|of)\s+" + _YEAR + r"\b", low):
            years = (int(m.group(1)), int(m.group(1)))
    if years:
        out["years"] = years
    limit = re.search(r"(?:under|less than|shorter than|max(?:imum)?) (\d+) ?(min|minutes|mins|hour|hours|hrs?|h)\b",
                      low)
    if limit:
        n = int(limit.group(1))
        out["max_s"] = n * 3600 if limit.group(2).startswith("h") else n * 60
    return out


def fits(card: dict[str, Any], rule: dict[str, Any]) -> bool:
    """Whether a card keeps to the words' limits. A title with no year can't show it is from the asked years."""
    if rule.get("kind") and card.get("kind") != rule["kind"]:
        return False
    years = rule.get("years")
    if years:
        try:
            year = int(card.get("year") or 0)
        except (TypeError, ValueError):
            year = 0
        if not (years[0] <= year <= years[1]):
            return False
    if rule.get("max_s") and card.get("duration_s") and int(card["duration_s"]) > rule["max_s"]:
        return False
    return True


def plain_match(cards: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """The deterministic answer: title words first, then mood words as genres, a year or decade, a length limit."""
    words = words_of(text)
    genres = {g for w in words for g in MOODS.get(w, ())}
    rule = limits(text)
    kind, years, max_s = rule.get("kind"), rule.get("years"), rule.get("max_s")
    title_words = [w for w in words if not re.fullmatch(r"[\d'-]+s?", w)]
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
        if not fits(card, rule):
            continue
        title = card.get("_title") or str(card.get("title") or "").casefold()
        hits = sum(1 for w in title_words if w in title)
        mood = _genre_hits(genres, card) + sum(1 for w in mood_words if w in title)
        # A description ("the guy who ages backwards"): two or more of its words in the title's own summary count
        # as a weak hit, under any title hit. Whole words only, so "age" doesn't find "page".
        about = 0
        if not hits and len(plain_words) >= 2 and card.get("overview"):
            have = set(re.findall(r"[a-z0-9']+", str(card["overview"]).casefold()))
            about = sum(1 for w in plain_words if w in have or _stem(w) in have)
            if about < 2:
                about = 0
        if not hits and not mood and not about and (plain_words or genres):
            continue
        if not title_words and not years and not kind and not genres and not max_s:
            continue
        scored.append((-(hits * 10 + mood * 3 + about), not card.get("_art", True), -(card.get("year") or 0),
                       str(card.get("title")).casefold(), card))
    scored.sort(key=lambda row: row[:4])
    return [row[4] for row in scored[:LIMIT]]


def loose_match(cards: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """When the plain match found nothing for a mood with limits: most provider titles carry no genre, so "funny
    films from the 90s" found nothing although the library has Groundhog Day (Dec 23 2026 live ask). The titles that
    keep to the limits and say nothing of their genre stand in, known pictures and newer first; the model, when on,
    picks the comedies among them. Empty when the words name no mood, carry title words or set no years or length
    ("funny movies" alone would be the whole film list)."""
    words = words_of(text)
    rule = limits(text)
    plain_words = [w for w in words if w not in MOODS and not re.fullmatch(r"[\d'-]+s?", w)]
    if not (rule.get("years") or rule.get("max_s")) or plain_words or not any(w in MOODS for w in words):
        return []
    loose = [card for card in cards if fits(card, rule) and not (card.get("_genre") or "").strip()]
    # The house's language, a known picture, then the best known first (TMDB popularity, else the provider's score),
    # never the alphabet; at most three a year, so a decade isn't all 1999 (Dec 23 2026 live asks).
    loose.sort(key=_stand_in_order)
    spread: list[dict[str, Any]] = []
    per_year: dict[Any, int] = {}
    for card in loose:
        if per_year.get(card.get("year"), 0) >= PER_YEAR:
            continue
        per_year[card.get("year")] = per_year.get(card.get("year"), 0) + 1
        spread.append(card)
        if len(spread) >= LIMIT * 2:
            break
    return _tidy(spread)[:LIMIT]


PER_YEAR = 3


def _stand_in_order(card: dict[str, Any]) -> tuple[Any, ...]:
    return (other_language(card), not card.get("_art", True), -float(card.get("_pop") or 0),
            str(card.get("title")).casefold())


_AUDIO_TAG = re.compile(r"[\(\[]\s*[A-Za-z]{2,3}\s+(?:audio|dub|dubbed|sub|subs)\s*[\)\]]", re.I)


def other_language(card: dict[str, Any]) -> bool:
    """A copy in another language: an audio tag ("(GR AUDIO)"), a name in another script beside the English one
    ("A Bug's Life حياة حشرة"), a second name in brackets that isn't English, or the provider's language shelf."""
    from .tvexplore import _foreign

    title = str(card.get("title") or "")
    if _AUDIO_TAG.search(title) or sum(1 for ch in title if ch.isalpha() and ord(ch) > 0x24F) >= 2:
        return True
    return _foreign({"title": title, "category": card.get("_category") or ""})


def _same_title(card: dict[str, Any]) -> tuple[str, int | None]:
    """One key for copies of one title, and its year: brackets, other scripts and articles don't count, nor does a
    provider's prefix. The answer is sent with clean names (`tvnames.polish`), so copies that differ only in it read
    the same on the screen ("Ted Lasso" twice, Dec 28 2026)."""
    from .tvnames import polish

    raw = str(card.get("title") or "")
    name, named_year = polish(raw)
    title = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", name or raw)
    title = "".join(ch for ch in title if not (ch.isalpha() and ord(ch) > 0x24F))
    year = str(card.get("year") or named_year or "")[:4]
    return f"{card.get('kind')}|{norm_title(title)}", int(year) if year.isdigit() else None


def _tidy(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One card per title (same name, years at most one apart: a remake stays), the house's language preferred;
    other-language copies after the rest (Dec 23 2026 live probe: "A Bug's Life (GR AUDIO)" beside
    "A Bug's Life حياة حشرة", "A Close Shave" twice)."""
    out: list[dict[str, Any]] = []
    named: list[tuple[str, int | None]] = []  # beside `out`
    for card in items:
        key, year = _same_title(card)
        twin = next((i for i, (k, y) in enumerate(named) if k == key
                     and (not year or not y or abs(year - y) <= 1)), None)
        if twin is None:
            out.append(card)
            named.append((key, year))
        elif other_language(out[twin]) and not other_language(card):
            out[twin] = card
    return [c for c in out if not other_language(c)] + [c for c in out if other_language(c)]


PRIVATE = ("_category", "_title", "_genre", "_art", "_pop", "_lang")


def _stem(word: str) -> str:
    """A plain English stem for summary matching: "backwards" finds "backward", "ages" finds "age"."""
    for end in ("ing", "es", "s"):
        if len(word) > len(end) + 2 and word.endswith(end):
            return word[: -len(end)]
    return word


_ARTICLE = re.compile(r"^(the|a|an)\s+")


def norm_title(text: str) -> str:
    """A title reduced for matching a name the model gave: case, accents of punctuation, "&", a leading article,
    a year in brackets and spacing don't count."""
    low = str(text or "").casefold().replace("&", " and ")
    low = re.sub(r"[\(\[]\s*(19|20)\d\d\s*[\)\]]", " ", low)
    low = re.sub(r"[^a-z0-9]+", " ", low).strip()
    return _ARTICLE.sub("", low)


_NORM_INDEX: dict[str, Any] = {}


def _norm_index(cards: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The cards by reduced title, kept for the last set of cards (a regex per title over the whole library took
    seconds per ask under start-up load)."""
    held = _NORM_INDEX.get("held")
    if held is not None and held[0] is cards:
        return held[1]  # type: ignore[no-any-return]
    by_norm: dict[str, list[dict[str, Any]]] = {}
    for card in cards:
        by_norm.setdefault(norm_title(str(card.get("title") or "")), []).append(card)
    _NORM_INDEX["held"] = (cards, by_norm)
    return by_norm


def named_matches(cards: list[dict[str, Any]], names: list[str]) -> list[dict[str, Any]]:
    """The library's cards for titles the model named, in its order. A name matches a title that is the same once
    reduced, or one that starts with it as whole words ("Home Alone" finds "Home Alone 2" only when nothing is
    exactly "Home Alone"); a one-word name must match exactly."""
    by_norm = _norm_index(cards)
    out: list[dict[str, Any]] = []
    for name in names[:NAMED_LIMIT]:
        want = norm_title(name)
        if len(want) < 2:
            continue
        found = by_norm.get(want)
        if not found and " " in want:  # a one-word name only ever matches exactly ("Home" is not "Home Alone 2")
            found = [c for key, group in by_norm.items() if key.startswith(want + " ") for c in group][:1]
        for card in found or []:
            if card not in out:
                out.append(card)
    return out


def card_key(card: dict[str, Any]) -> str:
    for key in ("tmdb_id", "movie_id", "series_id", "plex_id", "recording_id"):
        if card.get(key) not in (None, ""):
            return f"{key}:{card[key]}"
    return f"title:{card.get('kind')}:{str(card.get('title') or '').casefold()}:{card.get('year') or ''}"


def _memo(h: Any) -> dict[Any, Any]:
    return h.__dict__.setdefault("_tvask_memo", {})


def _remember(h: Any, key: Any, value: dict[str, Any]) -> None:
    memo = _memo(h)
    if len(memo) >= MEMO_MAX:
        for old in sorted(memo, key=lambda k: memo[k][0])[: MEMO_MAX // 4]:
            memo.pop(old, None)
    memo[key] = (time.monotonic(), value)


def _recall(h: Any, key: Any, cards: list[dict[str, Any]],
            rule: dict[str, Any] | None = None) -> dict[str, Any] | None:
    hit = _memo(h).get(key)
    if not hit or time.monotonic() - hit[0] > MEMO_TTL_S:
        return None
    kept = hit[1]
    by_key = {card_key(c): c for c in cards}
    items = [by_key[k] for k in kept["keys"] if k in by_key and fits(by_key[k], rule or {})]
    if not items and kept["keys"]:
        return None
    return {"reply": kept["reply"], "items": items, "title": kept.get("title")}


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


def _plain_reply(text: str, found: list[dict[str, Any]], *, pending: bool = False, loose: bool = False) -> str:
    if not found and pending:
        return "Looking through the library for that…"  # the model's answer follows; "nothing fits" would be wrong
    if not found:
        return "Nothing in the library fits that. Try a title, a mood like funny or scary, or a decade."
    if loose:
        return "Nothing here is marked that way, so these keep to the rest of what you asked."
    return f"{len(found)} {'title fits' if len(found) == 1 else 'titles fit'} “{text.strip()[:60]}”."


def _pool(cards: list[dict[str, Any]], found: list[dict[str, Any]], rule: dict[str, Any]) -> list[dict[str, Any]]:
    """What the model is offered. With limits (a decade, films only) the titles inside them, not a spread by genre,
    which kept only eight of the house's many genre-less titles (Dec 23 2026 live ask)."""
    if not rule:
        return _candidates(cards, found)
    have = {id(c) for c in found}
    inside = [c for c in cards if id(c) not in have and fits(c, rule)]
    inside.sort(key=_stand_in_order)
    return (found + inside)[:CANDIDATES]


def _candidates(cards: list[dict[str, Any]], first: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the model may choose from: the plain matches first, then a spread of the library for loose asks."""
    keys = {id(c) for c in first}
    rest = sorted((c for c in cards if id(c) not in keys),
                  key=lambda c: (not c.get("_art", True), -(c.get("year") or 0)))
    by_genre: dict[str, int] = {}
    spread = []
    for card in rest:
        g = (card.get("genres") or ["?"])[0]
        if by_genre.get(g, 0) >= 8:
            continue
        by_genre[g] = by_genre.get(g, 0) + 1
        spread.append(card)
    return (first + spread)[:CANDIDATES]


def row_title(text: str) -> str:
    """A row's name from the words alone, when the model gave none: the words, trimmed, first letter up."""
    words = " ".join(text.split())
    words = re.sub(r"^(?:show me|find me|find|give me|i want|we want|put on|play)\s+", "", words, flags=re.I)
    words = words[:40].rstrip(" ,.;:!?")
    return (words[:1].upper() + words[1:]) or "Your row"


def _brain_ready(h: Any, kids: bool) -> bool:
    brain = getattr(h, "brain", None)
    if brain is None or kids:
        return False
    try:
        return bool(brain.on and brain.has_key() and not brain.capped())
    except Exception:  # noqa: BLE001
        return False


async def ask(h: Any, text: str, *, kids: bool, who: str | None,
              timing: dict[str, int] | None = None, plain: bool = False,
              timeout_s: float | None = None, cold: bool = False) -> dict[str, Any]:
    """`cold`: the snapshot isn't parsed yet after a start; answer from catalog.db (see `_cards_cached`)."""
    answer = await _ask(h, text, kids=kids, who=who, timing=timing, plain=plain, timeout_s=timeout_s, cold=cold)
    if not cold:  # fetching a picture reads the snapshot; after a start that would wait for its parse
        _warm(h, answer.get("items") or [])
    return answer


LOADING_REPLY = "The library is still loading after a restart. Ask again in a minute."


def loading(text: str) -> dict[str, Any]:
    """The answer while neither the snapshot nor catalog.db is ready after a start: said, not waited for."""
    return {"reply": LOADING_REPLY, "items": [], "by": "rules", "title": row_title(text), "pending": False,
            "loading": True}


LEARN_EACH = 48  # titles looked up on TMDB after one ask that found no genres
LEARN_AT_ONCE = 4


def learn(h: Any, cards: list[dict[str, Any]], rule: dict[str, Any]) -> None:
    """Look up on TMDB, in the background, the genres of the best-known titles inside the limits that carry none,
    so the next "funny 90s films" finds comedies by genre instead of standing in genre-less titles. One run at a
    time; a title looked up once (found or not) isn't looked up again for a week (the art service keeps it)."""
    art = getattr(h, "artwork", None)
    if art is None or not hasattr(art, "facts") or h.__dict__.get("_tvask_learning"):
        return
    todo = []
    for card in sorted((c for c in cards if fits(c, rule) and not (c.get("_genre") or "").strip()),
                       key=_stand_in_order):
        ident = card.get("movie_id") or card.get("series_id")
        if not ident or ":plex:" in str(ident) or art.note(str(ident)).get("tmdb_at"):
            continue
        todo.append((str(ident), card))
        if len(todo) >= LEARN_EACH:
            break
    if not todo:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    h.__dict__["_tvask_learning"] = loop.create_task(_learn(h, art, todo))


async def _learn(h: Any, art: Any, todo: list[tuple[str, dict[str, Any]]]) -> None:
    from .tvnames import polish

    gate = asyncio.Semaphore(LEARN_AT_ONCE)

    async def one(key: str, card: dict[str, Any]) -> None:
        async with gate:
            try:
                if not art.note(key).get("title"):
                    name, year = polish(str(card.get("title") or ""))
                    art.remember(key, title=name, year=card.get("year") or year,
                                 kind="movie" if card.get("kind") == "movie" else "tv")
                note = await art.facts(key)
            except Exception:  # noqa: BLE001  one title not learned; the rest go on
                log.debug("tv ask: learning a title's genres failed", exc_info=True)
                return
            names = _genre_names(note.get("tmdb_genres"))
            if names and not card.get("genres"):
                # The kept card itself, so the next ask matches it by genre before the cards are built again.
                card["genres"] = names
                card["_genre"] = " ".join([*names, card.get("_category") or ""]).casefold()
            card["_pop"] = _fame(note, card.get("rating"))

    try:
        await asyncio.gather(*(one(key, card) for key, card in todo))
        log.info("tv ask: looked up %d titles' genres", len(todo))
    finally:
        h.__dict__.pop("_tvask_learning", None)


def _warm(h: Any, items: list[dict[str, Any]]) -> None:
    """Fetch the answer's pictures into the hub's art cache while the screen draws, as Find does, so a poster the
    hub had never fetched isn't a blank card on a phone that gave up waiting for it."""
    try:
        from .tvfind import _warm_art

        _warm_art(h, [(card, "", {}) for card in items[:LIMIT]])
    except Exception:  # noqa: BLE001  a picture not warmed shows the title, as before
        log.debug("tv ask: warming pictures failed", exc_info=True)


async def _ask(h: Any, text: str, *, kids: bool, who: str | None,
               timing: dict[str, int] | None = None, plain: bool = False,
               timeout_s: float | None = None, cold: bool = False) -> dict[str, Any]:
    """{reply, items, by: ai|rules, title, pending}. Never raises for a model problem; the plain answer stands in.

    `plain` answers from the rules alone, at once (a screen shows these while it asks again without `plain`);
    `pending` then says whether asking again could bring the model's answer. `timing` (optional) gets the
    milliseconds of each part (cards, match, model), for the route's Server-Timing. `timeout_s` overrides how long
    the model may take (a saved row refreshing in the background may wait longer than a person)."""
    timing = timing if timing is not None else {}
    text = " ".join(text.split())[:300]
    t0 = time.monotonic()
    build = partial(_cards_cached, h, kids, cold=True) if cold else partial(_cards_cached, h, kids)
    cards = await asyncio.to_thread(build)
    if cards is None or (not cards and cold):
        return loading(text)  # the first build runs on behind this answer; the apps say the library is loading
    timing["cards"] = round((time.monotonic() - t0) * 1000)
    t0 = time.monotonic()
    found = await asyncio.to_thread(plain_match, cards, text)
    loose = False
    if not found:
        found = await asyncio.to_thread(loose_match, cards, text)
        loose = bool(found)
        if loose:
            learn(h, cards, limits(text))
    timing["match"] = round((time.monotonic() - t0) * 1000)
    ready = _brain_ready(h, kids) and bool(cards)
    rule = limits(text)
    memo_key = (kids, text.casefold())
    if ready:
        kept = _recall(h, memo_key, cards, rule)
        if kept is not None:
            timing["memo"] = 1
            items = _tidy(_fill(kept["items"], [] if loose else found))
            return {"reply": kept["reply"], "items": _sent(items), "by": "ai",
                    "title": kept.get("title") or row_title(text), "pending": False}
    if ready and not plain:
        brain = h.brain
        # In a worker: a walk of the whole library on the loop held sign-in and ping behind it (Dec 23 2026 stalls).
        pool = await asyncio.to_thread(_pool, cards, found, rule)
        payload = {"asked": text, "time": time.strftime("%A %H:%M", time.localtime(h.policy.now().timestamp())),
                   "candidates": [_brief(c, i) for i, c in enumerate(pool)]}
        t0 = time.monotonic()
        try:
            thought = await asyncio.wait_for(
                brain.router.think(system=SYSTEM, payload=payload, schema=SCHEMA, tier="cheap",
                                   feature=JOB, record=False,
                                   escalate=False, max_tokens=500), timeout_s or MODEL_TIMEOUT_S)
            timing["model"] = round((time.monotonic() - t0) * 1000)
            data = thought.data if isinstance(thought.data, dict) else {}
            picks: list[dict[str, Any]] = []
            names = [str(n) for n in data.get("named") or [] if isinstance(n, str)]
            # A title the model named that the house has comes first: it is what they described.
            for card in await asyncio.to_thread(named_matches, cards, names):
                if card not in picks and fits(card, rule):
                    picks.append(card)
            for n in data.get("picks") or []:
                if isinstance(n, int) and not isinstance(n, bool) and 0 <= n < len(pool) and pool[n] not in picks \
                        and fits(pool[n], rule):
                    picks.append(pool[n])
            reply = str(data.get("reply") or "").strip()[:140]
            title = " ".join(str(data.get("title") or "").split())[:40] or row_title(text)
            brain.log_run(job=JOB, trigger=f"ask:{who or 'house'}", input_summary=text[:200],
                          input_hash=None, model=thought.model or "template", tier=thought.tier,
                          tokens_in=thought.tokens_in, tokens_out=thought.tokens_out, tokens_cached=thought.cached,
                          cost_usd=thought.cost_usd, latency_ms=thought.latency_ms,
                          decision={"picks": len(picks), "named": len(names),
                                    **({"fallback": thought.error} if thought.error else {})},
                          action="ask", outcome="answered" if reply else "fallback")
            if reply and (picks or not found):
                _remember(h, memo_key, {"reply": reply, "keys": [card_key(c) for c in picks[:LIMIT]],
                                        "title": title})
                return {"reply": reply, "items": _sent(_tidy(_fill(picks, [] if loose else found))), "by": "ai",
                        "title": title,
                        "pending": False}
        except asyncio.TimeoutError:
            timing["model"] = round((time.monotonic() - t0) * 1000)
            log.info("tv ask: the model took over %.1f s, plain answer", timeout_s or MODEL_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001  the plain answer stands in
            log.warning("tv ask model run failed: %s", type(exc).__name__)
    pending = bool(plain and ready)
    return {"reply": _plain_reply(text, found, pending=pending, loose=loose), "items": _sent(_tidy(found)),
            "by": "rules",
            "title": row_title(text), "pending": pending}


def _fill(picks: list[dict[str, Any]], found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The model's picks, topped up with the best plain matches when it chose only a few."""
    out = list(picks)
    if out and len(out) < FILL_TO:
        out += [c for c in found if c not in out][:FILL_TO - len(out)]
    return out[:LIMIT]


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


def choices(feed: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """What "Pick for me" goes through, best first, each once: the hero titles, then the rows chosen for this viewer."""
    from .tvpicks import key_of

    order: list[dict[str, Any]] = []
    for card in feed.get("heroes") or ([feed["hero"]] if feed.get("hero") else []):
        order.append(card)
    rows = {str(r.get("id")): r for r in feed.get("rows") or []}
    for row_id in ("picks", "because", "moment", "season", "anniversary", "rewatch", "new", "popular", "acclaimed"):
        row = rows.get(row_id) or {}
        for card in row.get("items") or []:
            order.append({**card, "reason": card.get("reason") or row.get("reason") or row.get("title")})
    seen: set[str] = set()
    out = []
    for card in order:
        if (card.get("availability") or "play") != "play":
            continue
        k = key_of(card)
        if k in seen:
            continue
        seen.add(k)
        out.append((k, card))
    return out


def pick(h: Any, *, kids: bool, who: str | None, skip: list[str]) -> dict[str, Any]:
    """One title for right now, with its reason. `skip` holds keys already shown, so "Another" steps on."""
    from .tvpicks import personal_feed

    feed = personal_feed(h, "kids" if kids else "adult", who)
    every = choices(feed)
    fresh = [c for c in every if c[0] not in set(skip)] or every  # went round once: start again
    if not fresh:
        return {"item": None, "reason": "Nothing to pick yet. The library is still loading.", "more": False}
    key, card = fresh[0]
    return {"item": {**card, "key": key}, "key": key, "reason": card.get("reason") or "Picked for you",
            "more": len(fresh) > 1, "curated_by": feed.get("curated_by") or "rules"}

