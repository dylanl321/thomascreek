"""Live TV cleaned by the hub: a few categories that fit the person watching, without dead, duplicate or
foreign-language copies, and where the guide should start (Dylan's pick 8, Dec 23 2026).

The provider lists about 17,000 channels: every city's copy, SD/HD/4K/East/West/backup copies, the same network
in five languages, and channels that stopped working weeks ago. The TVs used to sort them into genres with
regexes of their own (Android `LiveGenre`, Apple TV `LiveGenre` in Live.swift). That is decided here now, once,
for every screen (AGENTS.md rule 1):

  - `genre_of(row)` gives each channel a genre from its category and name. Channels the rules can't place are
    labelled by Claude (Haiku) in the background, once per name, and kept (`GENRE_KV`). Without a key the rules'
    answer stands.
  - `clean(channels, ...)` folds copies of one channel (same cleaned name) into the best copy: the house's
    language first, then not dead, with a guide, healthier, HD/East over SD/West/backup, lower number. A channel
    only offered in another language is left out of the categories (it stays under All channels and by country).
    A channel whose every play lately failed (channelhealth) is left out too.
  - `plan(...)` picks up to six categories for the person watching: "Your channels" (what they watch and star)
    first, then genres ordered by what they watch at this hour, the time of day and who they are (a child's
    starts with Kids). `start` names the category and channel the guide opens on: what this person usually
    watches at this hour, else what they watch most.

Nothing here calls the network except the optional labelling task, which only sends channel names.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, Iterable

from . import aiusage, tvgroups, tvnames

log = logging.getLogger("hub.tvlive")

VERSION = 1
GENRE_KV = "tv.live_genres"  # {folded name: genre}, labelled by the model
GENRES = ("sports", "news", "kids", "movies", "documentary", "entertainment", "music", "locals")
LABELS = {"yours": "Your channels", "sports": "Sports", "news": "News", "kids": "Kids", "movies": "Movies",
          "documentary": "Documentaries", "entertainment": "Entertainment", "music": "Music", "locals": "Locals"}
HOME_COUNTRIES = {"US", "UK", "CA", "AU", "IE", "NZ"}  # English-speaking: the house's language
MAX_CATEGORIES = 6
PER_CATEGORY = 150
YOURS_MIN = 3
RECENT_S = 60 * 86400

FEATURE = aiusage.register("live_genres", "Live TV channel genres",
                           "Sorts channels the rules can't place into Sports, News, Kids and so on, once per channel.",
                           area="watching")
LABEL_EVERY_S = 6 * 3600
LABEL_BATCH = 80
LABEL_MAX = 400  # names per run

# Genre rules on the channel's own name, for channels in a mixed category ("US| ENTERTAINMENT" holds ESPN copies
# on some providers). The category decides when the name says nothing.
_NAME_RULES: list[tuple[str, str]] = [
    ("sports", r"\bsports?\b|\bespn|\bfs[12]\b|\bnfl\b|\bnba\b|\bmlb\b|\bnhl\b|golf|tennis|\bdazn\b|\bbein\b|"
               r"sky sports|tnt sports|nascar|\bf1\b|formula|\bufc\b|\bwwe\b|racing|big ten|\bsec network|acc network"),
    ("news", r"\bnews\b|\bcnn\b|\bhln\b|msnbc|\bcnbc\b|bloomberg|c-?span|weather|newsnation|\bnewsmax\b|al jazeera"),
    ("kids", r"\bkids?\b|cartoon|disney|\bnick|nicktoons|boomerang|baby ?tv|\bpbs kids|universal kids|toon"),
    ("movies", r"\bmovies?\b|cinema|\bhbo\b|cinemax|showtime|starz|\bmgm\b|\btcm\b|\bfxm\b|\bfilm"),
    ("documentary", r"discovery|history|nat ?geo|national geographic|science|smithsonian|animal planet|documentar"),
    ("music", r"\bmusic\b|\bmtv\b|\bvh1\b|\bcmt\b|vevo|\bradio\b"),
]
_NAME_RX = [(genre, re.compile(pattern, re.I)) for genre, pattern in _NAME_RULES]
_KIND_TO_GENRE = {k: k for k in GENRES}
_COPY_WORDS = re.compile(r"\b(f?hd|uhd|sd|4k|8k|hevc|h\.?26[45]|east|west|pacific|backup|alt|raw|low|lq|vip|"
                         r"\d{2,3}\s?fps|\+\s?1|plus ?1)\b", re.I)
_WORSE = re.compile(r"\b(sd|west|pacific|mountain|\+\s?1|backup|alt|raw|low|lq)\b", re.I)
_BETTER = re.compile(r"\b(hd|fhd|east)\b", re.I)

# What people tend to watch by hour (house time): morning news, afternoon kids and sport, evening sport and films.
_BAND_PRIOR: dict[str, dict[str, float]] = {
    "morning": {"news": 3, "kids": 2.5, "sports": 1, "entertainment": 0.5},
    "afternoon": {"sports": 2.5, "kids": 2, "movies": 1, "news": 1, "entertainment": 1},
    "evening": {"sports": 3, "movies": 2, "entertainment": 2, "news": 1.5, "documentary": 0.5},
    "night": {"movies": 3, "entertainment": 2, "sports": 1.5, "news": 1, "music": 0.5},
}
_KIDS_PRIOR = {"kids": 10, "movies": 1, "music": 0.5, "documentary": 0.5}
_WHY = {
    "yours": "The channels you watch and star",
    "sports": "Live games and sport news", "news": "News now", "kids": "Shows for kids",
    "movies": "Films on now", "documentary": "Nature, history and science",
    "entertainment": "Shows and reality TV", "music": "Music channels", "locals": "Your local stations",
}


def band(hour: int) -> str:
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 23:
        return "evening"
    return "night"


def fold_name(name: object) -> str:
    """One name for every copy of a channel: "US| ESPN FHD", "ESPN HD East" and "ESPN (Backup)" are all "espn"."""
    text = tvnames.channel_name(name).casefold()
    text = re.sub(r"[\[\](){}|]", " ", text)
    text = _COPY_WORDS.sub(" ", text)
    text = re.sub(r"[^\w&+!]+", " ", text)
    return " ".join(text.split())


def genre_of(row: dict[str, Any], learned: dict[str, str] | None = None) -> str | None:
    """sports, news, kids, movies, documentary, entertainment, music, locals, or None when nothing says."""
    name = str(row.get("display_name") or row.get("name") or "")
    label = str(row.get("group_label") or (tvnames.category(row.get("group")) if row.get("group") else ""))
    kind = tvgroups.kind_of(f"{label} {row.get('group') or ''}") if label or row.get("group") else "other"
    if kind == "locals":
        return "locals"
    for genre, rx in _NAME_RX:
        if rx.search(name):
            return genre
    if kind in _KIND_TO_GENRE:
        return kind
    if learned:
        found = learned.get(fold_name(name))
        if found in GENRES:
            return found
    return None


def foreign(row: dict[str, Any]) -> bool:
    """Whether the channel is offered for another country (and so, nearly always, another language)."""
    code = row.get("group_country")
    if code is None and row.get("group"):
        place = tvgroups.country_of(row.get("group"))
        code = place[0] if place else None
    if code is None:
        place = tvgroups.country_of(row.get("name"))
        code = place[0] if place else None
    return bool(code) and code not in HOME_COUNTRIES


def dead(row: dict[str, Any]) -> bool:
    """Every source the hub has scored failed its last plays (channelhealth: no source is the default)."""
    sources = row.get("sources")
    if not isinstance(sources, list) or not sources:
        return False
    return not any(isinstance(s, dict) and s.get("default") for s in sources)


def _quality(row: dict[str, Any]) -> tuple[Any, ...]:
    raw = str(row.get("name") or "")
    health = (row.get("health") or {}).get("score")
    number = row.get("number")
    return (
        foreign(row),
        dead(row),
        0 if row.get("guide") else 1,
        -(float(health) if isinstance(health, (int, float)) else 0.5),
        1 if _WORSE.search(raw) else 0,
        0 if _BETTER.search(raw) else 1,
        number is None, number or 0,
        str(row.get("key")),
    )


def clean(channels: Iterable[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The best copy of each channel worth showing, and what was left out: {copies, foreign, dead}.

    Each kept row gains `copies` (how many other copies were folded into it) when there were any."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in channels:
        name = fold_name(row.get("display_name") or row.get("name"))
        if not name:
            continue
        groups.setdefault(name, []).append(row)
    kept: list[dict[str, Any]] = []
    stats = {"copies": 0, "foreign": 0, "dead": 0}
    for rows in groups.values():
        rows.sort(key=_quality)
        best = rows[0]
        if foreign(best):
            stats["foreign"] += len(rows)
            continue
        if dead(best):
            stats["dead"] += len(rows)
            continue
        others = sum(1 for r in rows[1:] if foreign(r))
        stats["foreign"] += others  # the same channel in another language, folded under the house's copy
        stats["copies"] += len(rows) - 1 - others
        kept.append({**best, "copies": len(rows) - 1} if len(rows) > 1 else best)
    return kept, stats


def _watch(history: dict[str, Any], now: float) -> dict[str, dict[str, float]]:
    """{channel key: {n, here}}: plays in the last 60 days, and how many of them were at about this hour."""
    out: dict[str, dict[str, float]] = {}
    hour = time.gmtime(now).tm_hour
    near = {str((hour + d) % 24) for d in (-1, 0, 1)}
    for key, row in (history.get("channels") or {}).items():
        if not isinstance(row, dict) or now - float(row.get("last") or 0) > RECENT_S:
            continue
        raw = row.get("hrs")
        hours: dict[str, Any] = raw if isinstance(raw, dict) else {}
        here = sum(int(v) for k, v in hours.items() if k in near)
        out[str(key)] = {"n": float(row.get("n") or 1), "here": float(here)}
    return out


def base(channels: list[dict[str, Any]], learned: dict[str, str] | None = None) -> dict[str, Any]:
    """The part of the page that is the same for everyone with this lineup: kept rows, what was left out and each
    kept channel's genre. The route keeps it per lineup, health and labels (17k rows take a few hundred ms)."""
    kept, stats = clean(channels)
    return {"kept": kept, "stats": stats, "genre": {str(row["key"]): genre_of(row, learned) for row in kept},
            "by_key": {str(row["key"]): row for row in channels}, "total": len(channels),
            "fold": {fold_name(row.get("display_name") or row.get("name")): row for row in kept}}


def plan(channels: list[dict[str, Any]], *, history: dict[str, Any], favorites: list[str], kids: bool,
         hour: int, now: float | None = None, learned: dict[str, str] | None = None,
         prepared: dict[str, Any] | None = None) -> dict[str, Any]:
    """The Live TV page for one person: {version, categories, start, hidden}. Pure: the route gathers the inputs.

    `channels` are lineup rows (with health from channelhealth), `history` the person's or TV's watch bucket,
    `hour` the house's local hour, `favorites` the person's starred channel keys."""
    now = time.time() if now is None else now
    ready = prepared or base(channels, learned)
    kept, stats, by_key = ready["kept"], ready["stats"], ready["by_key"]
    kept_keys = {str(row["key"]) for row in kept}
    # A copy the person actually watches stands for its channel, even if another copy would rank higher.
    watched = _watch(history, now)
    fold = ready["fold"]
    mine: dict[str, float] = {}
    for key, w in watched.items():
        row = by_key.get(key)
        if row is None or dead(row):
            continue
        name = fold_name(row.get("display_name") or row.get("name"))
        if key not in kept_keys and name in fold:
            if foreign(row) or not foreign(fold[name]):
                key = str(fold[name]["key"])  # the house-language copy of a channel they watched in another
        mine[key] = mine.get(key, 0) + w["n"] + 2 * w["here"]
    for key in favorites:
        if key in by_key and not dead(by_key[key]):
            mine[key] = mine.get(key, 0) + 3
    genre = dict(ready["genre"])
    for key in mine:
        if key not in genre and key in by_key:
            genre[key] = genre_of(by_key[key], learned)

    score: dict[str, float] = dict(_KIDS_PRIOR if kids else _BAND_PRIOR[band(hour)])
    for key, w in watched.items():
        g = genre.get(key) or (genre_of(by_key[key], learned) if key in by_key else None)
        if g:
            score[g] = score.get(g, 0) + w["n"] + 2 * w["here"]
    members: dict[str, list[dict[str, Any]]] = {}
    for row in kept:
        g = genre[str(row["key"])]
        if g:
            members.setdefault(g, []).append(row)

    def order(rows: list[dict[str, Any]]) -> list[str]:
        rows = sorted(rows, key=lambda r: (-mine.get(str(r["key"]), 0), 0 if r.get("guide") else 1,
                                           r.get("number") is None, r.get("number") or 0,
                                           str(r.get("display_name") or r.get("name") or "").casefold()))
        return [str(r["key"]) for r in rows[:PER_CATEGORY]]

    categories: list[dict[str, Any]] = []
    if len(mine) >= YOURS_MIN or (mine and favorites):
        keys = sorted(mine, key=lambda k: -mine[k])[:PER_CATEGORY]
        categories.append({"id": "yours", "label": LABELS["yours"], "why": _WHY["yours"], "keys": keys})
    ranked = sorted((g for g in members if g != "locals" or not kids),
                    key=lambda g: (-score.get(g, 0), GENRES.index(g)))
    for g in ranked:
        if len(categories) >= MAX_CATEGORIES:
            break
        if len(members[g]) < 2:
            continue
        categories.append({"id": g, "label": LABELS[g], "why": _why(g, watched, genre), "keys": order(members[g])})

    start = _start(categories, watched, mine)
    return {"version": VERSION, "categories": categories, "start": start, "hidden": stats,
            "shown": len(kept), "total": ready["total"]}


def _why(g: str, watched: dict[str, dict[str, float]], genre: dict[str, str | None]) -> str:
    here = sum(w["here"] for k, w in watched.items() if genre.get(k) == g)
    if here >= 2:
        return f"What you usually watch about now: {LABELS[g].lower()}"
    return _WHY[g]


def _start(categories: list[dict[str, Any]], watched: dict[str, dict[str, float]],
           mine: dict[str, float]) -> dict[str, Any] | None:
    if not categories:
        return None
    usual = max((k for k, w in watched.items() if w["here"] >= 2), key=lambda k: watched[k]["here"], default=None)
    for reason, key in (("hour", usual), ("most", max(mine, key=lambda k: mine[k], default=None))):
        if key is None:
            continue
        for cat in categories:
            if key in cat["keys"]:
                why = "What you usually watch about now" if reason == "hour" else "What you watch most"
                return {"category": cat["id"], "key": key, "why": why}
    first = categories[0]
    return {"category": first["id"], "key": first["keys"][0] if first["keys"] else None, "why": first["why"]}


# The labelling task: channel names the rules can't place, sent to the model a batch at a time, answers kept.

SYSTEM = ("You sort TV channel names into genres for a family's TV guide. For each name, answer one of: sports, "
          "news, kids, movies, documentary, entertainment, music, locals, other. 'locals' is a US local broadcast "
          "station. Use 'other' when you don't recognise the channel. Answer only with the JSON asked for.")
SCHEMA = {"type": "object", "properties": {"genres": {"type": "object", "additionalProperties": {"type": "string"}}},
          "required": ["genres"]}
_RUN_KV = "tv.live_genres_run"
_INFLIGHT: set[str] = set()


def learned(db: Any) -> dict[str, str]:
    raw = db.kv_get(GENRE_KV) or {}
    return raw if isinstance(raw, dict) else {}


def unknown(channels: Iterable[dict[str, Any]], have: dict[str, str]) -> list[str]:
    """Folded names of house-language channels the rules don't place and the model hasn't seen, most-copied first."""
    seen: dict[str, int] = {}
    for row in channels:
        if foreign(row) or genre_of(row) is not None:
            continue
        name = fold_name(row.get("display_name") or row.get("name"))
        if name and name not in have and len(name) <= 60:
            seen[name] = seen.get(name, 0) + 1
    return sorted(seen, key=lambda n: (-seen[n], n))[:LABEL_MAX]


def maybe_label(h: Any, channels: list[dict[str, Any]]) -> None:
    """Start the background labelling when it hasn't run in six hours and the brain may be used."""
    if "run" in _INFLIGHT:
        return
    brain = getattr(h, "brain", None)
    try:
        if brain is None or not (brain.on and brain.has_key() and not brain.capped()):
            return
    except Exception:  # noqa: BLE001
        return
    last = h.db.kv_get(_RUN_KV) or {}
    if isinstance(last, dict) and time.time() - float(last.get("at") or 0) < LABEL_EVERY_S:
        return
    names = unknown(channels, learned(h.db))
    if not names:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _INFLIGHT.add("run")
    loop.create_task(label(h, names))


async def label(h: Any, names: list[str]) -> int:
    """Ask the model for the genres of `names`; keep every answer, 'other' included, so a name is asked once."""
    done = 0
    try:
        h.db.kv_set(_RUN_KV, {"at": time.time()})
        for i in range(0, len(names), LABEL_BATCH):
            batch = names[i:i + LABEL_BATCH]
            thought = await h.brain.router.think(system=SYSTEM, payload={"names": batch}, schema=SCHEMA,
                                                 tier="cheap", escalate=False, max_tokens=1500, feature=FEATURE.id)
            data = thought.data if isinstance(thought.data, dict) else {}
            answers = data.get("genres") if isinstance(data.get("genres"), dict) else {}
            if thought.error or not answers:
                break
            have = learned(h.db)
            for name in batch:
                value = str(answers.get(name) or "other").strip().casefold()
                have[name] = value if value in GENRES else "other"
            h.db.kv_set(GENRE_KV, have)
            done += len(batch)
            try:
                h.brain.log_run(job=FEATURE.id, trigger="live_genres", input_summary=json.dumps(batch)[:600],
                                input_hash=str(hash(tuple(batch))), model=thought.model or "template",
                                tier=thought.tier, tokens_in=thought.tokens_in, tokens_out=thought.tokens_out,
                                tokens_cached=thought.cached, cost_usd=thought.cost_usd,
                                latency_ms=thought.latency_ms, decision={"labelled": len(batch)},
                                action="label", outcome="labelled")
            except Exception:  # noqa: BLE001 - the cost row is best effort; the answers are kept
                pass
    except Exception as exc:  # noqa: BLE001 - the rules' genres stand
        log.warning("live genre labelling stopped: %s", type(exc).__name__)
    finally:
        _INFLIGHT.discard("run")
    return done


def annotate(channels: list[dict[str, Any]], have: dict[str, str]) -> None:
    """Add `genre` to lineup rows that have one (optional field; screens fall back to their own rules)."""
    for row in channels:
        g = genre_of(row, have)
        if g:
            row["genre"] = g
