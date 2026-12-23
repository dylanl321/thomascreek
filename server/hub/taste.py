"""Each person's taste: what the hub has learned they like to watch, and what they told it.

The learning is the person's own watch history (`watch_history`, bucket `person:<id>`), which every screen
already fills when someone is picked: a TV that names who is watching, a phone signed in as them. Nothing new is
recorded. On top of it each person keeps a few choices of their own (`hub_kv` key `taste:<person id>`):

  more / less    genres they want more or less of ("More comedy", "Less horror")
  hidden         titles they never want suggested ("Not for me")
  base           plays to leave out, per title: Forget one title, or Forget everything, sets these to the
                 play count at that moment, so only plays after it count again. Continue watching is untouched.
  paused_at      Pause learning: plays from then on are not learned. Resuming adds them to `base`.

`weights()` turns that into the genre weights tvpicks orders the personal rows and the hero by. `profile()` is the
page a person sees: their genres, films or series, when they watch, the titles it learned from (each with Forget),
and one plain sentence. With the house brain on, Claude (Haiku, brain.explore_tier) words that sentence at most
once a day per grown-up, in the background, from titles and genres only; a child's profile never goes to the model.

Privacy (plan of Nov 18 2026): a grown-up sees only their own; a parent (admin or adult) also sees and edits a
child's. A TV has no profile page. View as never shows another grown-up's.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from datetime import datetime
from typing import Any

log = logging.getLogger("hub.taste")

KV_PREFIX = "taste:"
AI_KV = "taste.ai"
JOB = "taste"
MIN_TITLES = 3          # distinct titles before the personal rows move up the page
MORE_FLOOR = 3.0        # a genre someone asked for counts at least this much
GENRE_LIMIT = 8
HIDDEN_LIMIT = 300
LIST_LIMIT = 20
AI_EVERY_S = 20 * 3600  # at most one summary per person in this long
AI_MAX_AGE_S = 7 * 86400

PARTS = {"weekend_morning": "weekend mornings", "morning": "mornings", "afternoon": "afternoons",
         "evening": "evenings", "night": "late at night"}


# -- the person's own choices -------------------------------------------------------------------------------------
def prefs(db: Any, person: str) -> dict[str, Any]:
    raw = db.kv_get(KV_PREFIX + person)
    raw = raw if isinstance(raw, dict) else {}
    return {
        "more": [str(g) for g in raw.get("more") or [] if g][:GENRE_LIMIT],
        "less": [str(g) for g in raw.get("less") or [] if g][:GENRE_LIMIT],
        "hidden": {str(k): str(v or "") for k, v in (raw.get("hidden") or {}).items()},
        "base": {str(k): int(v or 0) for k, v in (raw.get("base") or {}).items()},
        "paused_at": raw.get("paused_at"),
        "pause_base": {str(k): int(v or 0) for k, v in (raw.get("pause_base") or {}).items()},
    }


def _save(db: Any, person: str, p: dict[str, Any]) -> None:
    db.kv_set(KV_PREFIX + person, p)


def _counts(db: Any, person: str) -> dict[str, int]:
    """Play counts per title key ("movie id", "series id", "ch:<channel>") in the person's history."""
    bucket = db.watch_bucket(f"person:{person}"[:80])
    out: dict[str, int] = {}
    for kind in ("movies", "series"):
        for key, row in (bucket.get(kind) or {}).items():
            if isinstance(row, dict):
                out[str(key)] = int(row.get("n") or 1)
    for key, row in (bucket.get("channels") or {}).items():
        if isinstance(row, dict):
            out[f"ch:{key}"] = int(row.get("n") or 1)
    return out


def effective(n: int, key: str, p: dict[str, Any]) -> int:
    """Plays of one title that still count: not forgotten, not made while learning was paused."""
    if p.get("paused_at"):
        n = min(n, int(p["pause_base"].get(key, 0)))
    return max(0, n - int(p["base"].get(key, 0)))


def _norm_genres(values: list[Any]) -> list[str]:
    from .tvpicks import genres_of

    out: list[str] = []
    for g in genres_of([str(v) for v in values if v]):
        if g not in out:
            out.append(g)
    return out[:GENRE_LIMIT]


def change(db: Any, person: str, *, paused: bool | None = None, more: list[str] | None = None,
           less: list[str] | None = None) -> dict[str, Any]:
    p = prefs(db, person)
    if more is not None:
        p["more"] = _norm_genres(more)
    if less is not None:
        p["less"] = _norm_genres(less)
    # One genre can't be both: the newest list wins.
    if more is not None and less is None:
        p["less"] = [g for g in p["less"] if g not in p["more"]]
    else:
        p["more"] = [g for g in p["more"] if g not in p["less"]]
    if paused is True and not p["paused_at"]:
        p["paused_at"] = time.time()
        p["pause_base"] = _counts(db, person)
    elif paused is False and p["paused_at"]:
        # What was watched while paused is left out for good.
        for key, n in _counts(db, person).items():
            during = n - int(p["pause_base"].get(key, 0))
            if during > 0:
                p["base"][key] = int(p["base"].get(key, 0)) + during
        p["paused_at"], p["pause_base"] = None, {}
    _save(db, person, p)
    return p


def forget(db: Any, person: str, key: str | None = None) -> dict[str, Any]:
    """Forget one title, or everything (key None). Only plays after this count again."""
    p = prefs(db, person)
    counts = _counts(db, person)
    for k, n in counts.items():
        if key is None or k == key:
            p["base"][k] = n
    if key is not None and key not in counts:
        p["base"].pop(key, None)
    if p["paused_at"]:
        p["pause_base"] = {k: max(v, p["base"].get(k, 0)) for k, v in p["pause_base"].items()}
    _save(db, person, p)
    return p


_KEY_PREFIXES = ("movie_id:", "series_id:", "tmdb_id:", "recording_id:")


def _plain_key(key: str) -> str:
    """A screen's key as the hub's ids: "movie_id:vod:x:1" (Find's keys) -> "vod:x:1"."""
    for prefix in _KEY_PREFIXES:
        if key.startswith(prefix):
            return key[len(prefix):]
    return key


def hide(db: Any, person: str, key: str, title: str | None, hidden: bool = True) -> dict[str, Any]:
    from .tvnames import polish

    p = prefs(db, person)
    key = _plain_key(key.strip())[:200]
    if hidden:
        # A TV may send the provider's name ("EN - Heat (1995)"); the hub's cards carry the clean one.
        name = polish(title)[0] if title else ""
        p["hidden"][key] = (name or title or "")[:200]
        if len(p["hidden"]) > HIDDEN_LIMIT:
            for old in list(p["hidden"])[:len(p["hidden"]) - HIDDEN_LIMIT]:
                p["hidden"].pop(old, None)
    else:
        p["hidden"].pop(key, None)
    _save(db, person, p)
    return p


# -- what tvpicks uses ------------------------------------------------------------------------------------------------
def adjust(watched: list[dict[str, Any]], p: dict[str, Any]) -> list[dict[str, Any]]:
    """The history tvpicks read, with forgotten and paused plays taken out and hidden titles dropped."""
    out = []
    for item in watched:
        if item["key"] in p["hidden"]:
            continue
        n = effective(int(item.get("n") or 1), item["key"], p)
        if n > 0:
            out.append({**item, "n": n})
    return out


def apply(weights: dict[str, float], p: dict[str, Any] | None) -> dict[str, float]:
    """Genre weights with the person's own More and Less on top: More counts at least half the strongest genre,
    Less counts against."""
    if not p:
        return weights
    out = dict(weights)
    top = max([w for w in out.values() if w > 0] or [0.0])
    for g in p.get("more") or []:
        out[g] = max(out.get(g, 0.0), 0.0) + max(MORE_FLOOR, top * 0.5)
    for g in p.get("less") or []:
        out[g] = -max(5.0, top * 1.5)
    return out


def avoided(card: dict[str, Any], p: dict[str, Any] | None) -> bool:
    """A title this person said "Not for me" to, or in a genre they want less of."""
    if not p:
        return False
    from .tvpicks import _name, genres_of, key_of

    hidden = p.get("hidden") or {}
    if hidden:
        ids = {key_of(card), str(card.get("movie_id") or ""), str(card.get("series_id") or ""),
               str(card.get("tmdb_id") or "")}
        if ids & set(hidden) or _name(card.get("title")) in {_name(t) for t in hidden.values() if t}:
            return True
    less = set(p.get("less") or [])
    return bool(less and less & set(genres_of(card.get("genres"))))


# -- the page a person sees -------------------------------------------------------------------------------------------
def profile(h: Any, person: dict[str, Any]) -> dict[str, Any]:
    from .tvexplore import pool
    from .tvpicks import moment_of, seen, taste

    pid = person["id"]
    kids = person.get("role") == "child"
    p = prefs(h.db, pid)
    bucket = h.db.watch_bucket(f"person:{pid}"[:80])
    watched = adjust(seen(h, bucket, pool(h, "kids" if kids else "adult")), p)
    now = time.time()
    weights = apply(taste(watched, now), p)
    learned = {g: w for g, w in taste(watched, now).items() if w > 0 and g not in ("kids", "family")}
    total = sum(learned.values()) or 1.0
    genres = []
    for g, w in sorted(learned.items(), key=lambda kv: -kv[1])[:GENRE_LIMIT]:
        genres.append({"genre": g, "label": g.title(), "share": round(100 * w / total), "from": "watching"})
    films = sum(i["n"] for i in watched if i["kind"] == "movie")
    series = sum(i["n"] for i in watched if i["kind"] == "series")
    channels: list[dict[str, Any]] = []
    for key, row in (bucket.get("channels") or {}).items():
        if not isinstance(row, dict):
            continue
        n = effective(int(row.get("n") or 1), f"ch:{key}", p)
        if n > 0:
            channels.append({"key": f"ch:{key}", "title": row.get("title") or str(key), "plays": n})
    channels.sort(key=lambda c: -c["plays"])
    parts: dict[str, int] = {}
    tz = getattr(h.policy, "tz", None)
    for item in watched:
        if item.get("last"):
            part = moment_of(datetime.fromtimestamp(item["last"], tz))
            parts[part] = parts.get(part, 0) + item["n"]
    when = max(parts.items(), key=lambda kv: kv[1])[0] if parts else None
    body: dict[str, Any] = {
        "person": {"id": pid, "name": person.get("name"), "role": person.get("role")},
        "paused": bool(p["paused_at"]),
        "learning": len(watched) >= MIN_TITLES,
        "genres": genres,
        "more": [{"genre": g, "label": g.title()} for g in p["more"]],
        "less": [{"genre": g, "label": g.title()} for g in p["less"]],
        "films_share": round(100 * films / (films + series)) if films + series else None,
        "when": when, "when_label": PARTS.get(when or ""),
        "channels": channels[:5],
        "titles": [{"key": i["key"], "kind": i["kind"], "title": i["title"], "plays": i["n"],
                    "genres": [g.title() for g in i["genres"][:3]]} for i in watched[:LIST_LIMIT]],
        "hidden": [{"key": k, "title": v} for k, v in list(p["hidden"].items())[-LIST_LIMIT:]][::-1],
        "choices": sorted({g for g in weights} | set(_COMMON)),
    }
    summary, source = plain_summary(body), "rules"
    got = _stored_summary(h, pid)
    if got and not kids:
        summary, source = got, "ai"
    elif not kids and body["learning"]:
        _maybe_ask(h, pid, body)
    body["summary"] = summary
    body["curated_by"] = source
    return body


_COMMON = ("action", "adventure", "animation", "comedy", "crime", "documentary", "drama", "family", "fantasy",
           "history", "horror", "music", "mystery", "romance", "science fiction", "sport", "thriller", "western")


def plain_summary(body: dict[str, Any]) -> str:
    if body.get("paused"):
        lead = "Learning is paused. "
    else:
        lead = ""
    if not body.get("learning"):
        return lead + "Watch a few more things while picked as yourself and your rows will start to fit you."
    names = [g["genre"] for g in body["genres"][:2]]
    words = names[0] if len(names) == 1 else f"{names[0]} and {names[1]}" if names else "a bit of everything"
    bits = [f"You watch a lot of {words}"]
    share = body.get("films_share")
    if share is not None:
        bits.append("mostly films" if share >= 65 else "mostly series" if share <= 35 else "films and series alike")
    if body.get("when_label"):
        bits.append(f"usually {body['when_label']}")
    return lead + ", ".join(bits) + "."


# -- the one sentence, by the model -----------------------------------------------------------------------------------
SYSTEM = """You describe what one person in a family likes to watch, for their own profile page.

You get the titles they watched lately (with plays and genres), their top genres, whether they lean to films or
series, when they usually watch, and genres they asked for more or less of. Write one or two short, warm, plain
sentences (under 180 characters in all), speaking to them ("You..."). Notice a pattern a person would recognise (a
favourite kind of story, comfort rewatches, a mood). No names of people, no exclamation marks, nothing you weren't
given. Set unsure to true if there is too little to say."""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"summary": {"type": "string"}, "unsure": {"type": "boolean"}},
    "required": ["summary", "unsure"], "additionalProperties": False,
}


def _facts(body: dict[str, Any]) -> dict[str, Any]:
    return {
        "watched": [{"title": t["title"], "plays": t["plays"], "genres": t["genres"]} for t in body["titles"][:12]],
        "top_genres": [g["genre"] for g in body["genres"][:5]],
        "films_share": body.get("films_share"), "when": body.get("when"),
        "more": [g["genre"] for g in body["more"]], "less": [g["genre"] for g in body["less"]],
    }


def _summary_key(body: dict[str, Any]) -> str:
    keyed = {"titles": [t["title"] for t in body["titles"][:12]], "genres": [g["genre"] for g in body["genres"][:5]],
             "more": [g["genre"] for g in body["more"]], "less": [g["genre"] for g in body["less"]]}
    return hashlib.sha256(json.dumps(keyed, sort_keys=True).encode()).hexdigest()[:16]


def _stored_summary(h: Any, pid: str) -> str | None:
    stored = (h.db.kv_get(AI_KV) or {}).get(pid)
    if not isinstance(stored, dict) or time.time() - float(stored.get("at") or 0) > AI_MAX_AGE_S:
        return None
    # A slightly older sentence is still true enough (a new one is asked for once a day); a changed More or
    # Less makes it stale at once.
    if stored.get("prefs") != _prefs_key(h, pid):
        return None
    return str(stored.get("summary") or "") or None


def _prefs_key(h: Any, pid: str) -> str:
    p = prefs(h.db, pid)
    return json.dumps([p["more"], p["less"]])


def _ready(h: Any) -> bool:
    brain = getattr(h, "brain", None)
    cfg = getattr(getattr(h, "config", None), "brain", None)
    if brain is None or not getattr(cfg, "taste_enabled", True):
        return False
    try:
        return bool(brain.on and brain.has_key() and not brain.capped())
    except Exception:  # noqa: BLE001
        return False


_INFLIGHT: set[str] = set()


def _maybe_ask(h: Any, pid: str, body: dict[str, Any]) -> None:
    if pid in _INFLIGHT or not _ready(h):
        return
    stored = (h.db.kv_get(AI_KV) or {}).get(pid)
    if isinstance(stored, dict) and time.time() - float(stored.get("at") or 0) < AI_EVERY_S \
            and stored.get("prefs") == _prefs_key(h, pid):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _INFLIGHT.add(pid)
    loop.create_task(ask(h, pid, body))


async def ask(h: Any, pid: str, body: dict[str, Any]) -> str | None:
    brain = h.brain
    facts = _facts(body)
    key = _summary_key(body)
    try:
        tier = "smart" if getattr(h.config.brain, "explore_tier", "cheap") == "smart" else "cheap"
        thought = await brain.router.think(system=SYSTEM, payload=facts, schema=SCHEMA, tier=tier, escalate=False,
                                           max_tokens=200)
        data = thought.data if isinstance(thought.data, dict) else {}
        line = " ".join(str(data.get("summary") or "").split())[:220]
        if data.get("unsure"):
            line = ""
        brain.log_run(job=JOB, trigger=f"taste:{pid}", input_summary=json.dumps(facts, default=str)[:600],
                      input_hash=key, model=thought.model or "template", tier=thought.tier,
                      tokens_in=thought.tokens_in, tokens_out=thought.tokens_out, tokens_cached=thought.cached,
                      cost_usd=thought.cost_usd, latency_ms=thought.latency_ms,
                      decision={"summary": line, **({"fallback": thought.error} if thought.error else {})},
                      action="taste", outcome="worded" if line else "fallback")
        raw = h.db.kv_get(AI_KV) or {}
        raw = raw if isinstance(raw, dict) else {}
        raw[pid] = {"key": key, "at": time.time(), "summary": line, "prefs": _prefs_key(h, pid)}
        h.db.kv_set(AI_KV, raw)
        return line or None
    except Exception as exc:  # noqa: BLE001 - the plain sentence stays
        log.warning("taste summary failed: %s", type(exc).__name__)
        return None
    finally:
        _INFLIGHT.discard(pid)


def forget_summary(h: Any, pid: str) -> None:
    raw = h.db.kv_get(AI_KV) or {}
    if isinstance(raw, dict) and raw.pop(pid, None) is not None:
        h.db.kv_set(AI_KV, raw)
