"""Where an episode's recap, intro and credits are, for the player's Skip button.

The hub asks TheIntroDB once per episode (by the series' TMDB id, season and episode number) and keeps the
answer, so no screen calls an outside service (rule 2) and every screen shows the same button. Nothing known, no
TMDB id or the service down all give an empty list: the player just shows no button.

Only plausible sections are kept (the same rules the Android TV used on its own): a recap or intro needs an end,
lasts 5 seconds to 3 or 4 minutes and sits early in the episode; credits start in its last quarter.

An episode nobody marked the credits of gets a guessed one (`with_credits_guess`): the players offer the next
episode when the credits start, and without a mark they could only do so in the last 20 seconds.

Plex marks intros and credits itself when it analyses a file (`plex_segments`). Those marks belong to the very
file a Plex copy plays, so they win over TheIntroDB for a Plex title, and for a provider copy of the same film or
episode when its length matches the Plex file's (`plex_twin`). TheIntroDB still fills what Plex has no mark for,
such as a recap (`merged`)."""

from __future__ import annotations

import time
from typing import Any

import httpx

API = "https://api.theintrodb.org/v3/media"
KV = "player.segments"
KEEP_FOUND_S = 30 * 86400
KEEP_EMPTY_S = 86400          # ask again tomorrow: new episodes get their times within days
KEEP_FAILED_S = 600
MAX_KEPT = 3000
KINDS = ("recap", "intro", "credits")


def clean(kind: str, start_ms: object, end_ms: object, duration_ms: int) -> tuple[int, int] | None:
    """One section in whole milliseconds, or None when it can't be right."""
    def ms(value: object) -> int | None:
        return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None

    start, end = ms(start_ms), ms(end_ms)
    limit = duration_ms if duration_ms > 0 else 10**12
    if kind in ("intro", "recap"):
        if end is None:
            return None
        start = start or 0
        length = end - start
        if length < 5_000 or length > (180_000 if kind == "intro" else 240_000) or end > limit + 5_000:
            return None
        if duration_ms > 0 and start > duration_ms * (0.5 if kind == "intro" else 0.35):
            return None
        return start, min(end, limit)
    if kind == "credits":
        if start is None:
            return None
        end = limit if end is None else end
        if end - start < 5_000 or (duration_ms > 0 and (start < duration_ms * 0.75 or start >= duration_ms)):
            return None
        if duration_ms <= 0 and end >= 10**12:
            return None   # credits without an end need the length to mean anything
        return start, min(end, limit)
    return None


GUESS_MIN_EPISODE_S = 600     # shorter than ten minutes: a clip or a short, nothing to guess
GUESS_SHARE = 0.015           # credits run about 1.5 % of an episode: 40 s of 45 minutes


def with_credits_guess(segments: list[dict[str, Any]], duration_s: int | None) -> list[dict[str, Any]]:
    """`segments`, with a guessed credits section at the end of an episode of `duration_s` when none is known.
    The guess is 30 to 60 seconds long, marked `"guess": true`, and never stored: a real mark replaces it."""
    if not duration_s or duration_s < GUESS_MIN_EPISODE_S or any(s.get("kind") == "credits" for s in segments):
        return segments
    length = min(60.0, max(30.0, duration_s * GUESS_SHARE))
    return [*segments, {"kind": "credits", "start_s": round(duration_s - length, 1), "end_s": float(duration_s),
                        "guess": True}]


def parse(body: object, duration_ms: int) -> list[dict[str, Any]]:
    """TheIntroDB's `{"intro":[{"start_ms","end_ms"}],"recap":[…],"credits":[…]}` as our sections, in play order."""
    out: list[dict[str, Any]] = []
    if not isinstance(body, dict):
        return out
    for kind in KINDS:
        rows = body.get(kind)
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            kept = clean(kind, row.get("start_ms"), row.get("end_ms"), duration_ms)
            if kept:
                out.append({"kind": kind, "start_s": round(kept[0] / 1000, 1), "end_s": round(kept[1] / 1000, 1)})
    out.sort(key=lambda s: s["start_s"])
    return out[:6]


def merged(first: list[dict[str, Any]], rest: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`first`'s sections, plus those of `rest` of a kind `first` has none of, in play order."""
    kinds = {s.get("kind") for s in first}
    return sorted([*first, *(s for s in rest if s.get("kind") not in kinds)], key=lambda s: s["start_s"])[:6]


def from_plex(raw: object, duration_ms: int) -> list[dict[str, Any]]:
    """Plex's `Marker` list (`{"type":"intro"|"credits","startTimeOffset","endTimeOffset"}`, milliseconds) as our
    sections. Commercial marks (recordings) and anything implausible are left out."""
    out: list[dict[str, Any]] = []
    for row in raw if isinstance(raw, list) else []:
        if not isinstance(row, dict) or row.get("type") not in ("intro", "credits"):
            continue
        kept = clean(str(row["type"]), row.get("startTimeOffset"), row.get("endTimeOffset"), duration_ms)
        if kept:
            out.append({"kind": row["type"], "start_s": round(kept[0] / 1000, 1), "end_s": round(kept[1] / 1000, 1),
                        "source": "plex"})
    out.sort(key=lambda s: s["start_s"])
    return out[:6]


PLEX_KEEP_FOUND_S = 7 * 86400
PLEX_KEEP_EMPTY_S = 6 * 3600   # Plex marks a new file within hours of adding it
TWIN_SLACK_S = 45             # a provider copy this close to the Plex file's length is the same cut


async def plex_item(h: Any, plex_id: str, now: float | None = None) -> dict[str, Any] | None:
    """`{"duration_s","segments","rating","kind","show_id","season","number","title","show"}` of one Plex film or
    episode, kept for the house. None when Plex doesn't know it or didn't answer (then nothing is kept for long)."""
    import asyncio

    if not plex_id.isdigit() or len(plex_id) > 12:
        return None
    key = f"plex:{plex_id}"
    now = time.time() if now is None else now
    doc = await asyncio.to_thread(h.db.kv_get, KV)
    row = doc.get(key) if isinstance(doc, dict) else None
    if isinstance(row, dict) and isinstance(row.get("item"), dict) and float(row.get("until") or 0) > now:
        had: dict[str, Any] = row["item"]
        # An episode kept before Dec 26 2026 has no name yet: read once more
        if had.get("kind") != "episode" or "title" in had:
            return had
    try:
        raw = await h.plex.marked(plex_id)
    except Exception:  # noqa: BLE001  Plex down: no marks this time, the player shows no button
        return None
    if not isinstance(raw, dict) or raw.get("type") not in ("movie", "episode"):
        return None
    duration_ms = int(raw["duration"]) if str(raw.get("duration") or "").isdigit() else 0
    item = {
        "kind": raw["type"], "rating": raw.get("contentRating"),
        "duration_s": duration_ms // 1000 or None,
        "segments": from_plex(raw.get("Marker"), duration_ms),
        "show_id": str(raw["grandparentRatingKey"]) if raw.get("grandparentRatingKey") else None,
        "season": raw.get("parentIndex") if isinstance(raw.get("parentIndex"), int) else None,
        "number": raw.get("index") if isinstance(raw.get("index"), int) else None,
        "title": str(raw.get("title") or "")[:200] or None,
        "show": str(raw.get("grandparentTitle") or "")[:200] or None,
    }

    def keep() -> None:
        kept = h.db.kv_get(KV)
        kept = kept if isinstance(kept, dict) else {}
        kept[key] = {"item": item, "until": now + (PLEX_KEEP_FOUND_S if item["segments"] else PLEX_KEEP_EMPTY_S)}
        h.db.kv_set(KV, kept)
    await asyncio.to_thread(keep)
    return item


async def plex_twin(h: Any, *, tmdb: str | None, season: int | None, number: int | None,
                    duration_s: int | None) -> list[dict[str, Any]]:
    """Plex's marks for the Plex copy of a provider film or episode, when the house has one of the same length.
    Empty otherwise. Never raises."""
    if not tmdb or not getattr(getattr(h, "plex", None), "enabled", False) or not duration_s:
        return []
    import asyncio

    episode = bool(season and number)
    # The answer is kept like TheIntroDB's, so a house without a Plex copy doesn't read Plex's episode list each time
    key = f"twin:{'tv' if episode else 'movie'}:{tmdb}:{season or 0}:{number or 0}:{duration_s // 60}"
    now = time.time()
    cached = await asyncio.to_thread(_cached, h, key, now)
    if cached is not None:
        return cached
    found = await _twin(h, str(tmdb), season, number, duration_s, episode)
    if found is not None:
        await asyncio.to_thread(_keep, h, key, found, PLEX_KEEP_FOUND_S if found else PLEX_KEEP_EMPTY_S, now)
    return found or []


async def _twin(h: Any, tmdb: str, season: int | None, number: int | None, duration_s: int,
                episode: bool) -> list[dict[str, Any]] | None:
    """None when Plex didn't answer (nothing is kept then)."""
    try:
        doc = await h.plex_library.load()
    except Exception:  # noqa: BLE001
        return None
    match = next((r for r in doc.get("shows" if episode else "movies") or [] if str(r.get("tmdb") or "") == tmdb), None)
    if match is None:
        return []
    plex_id = str(match.get("id") or "")
    if episode:
        try:
            leaves = await h.plex.episodes(plex_id)
        except Exception:  # noqa: BLE001
            return None
        plex_id = next((str(e["id"]) for e in leaves
                        if e.get("kind") == "episode" and e.get("season") == season and e.get("episode") == number), "")
    item = await plex_item(h, plex_id) if plex_id else None
    if not item or not item.get("duration_s") or abs(int(item["duration_s"]) - duration_s) > TWIN_SLACK_S:
        return []
    return list(item["segments"])


def _cached(h: Any, key: str, now: float) -> list[dict[str, Any]] | None:
    doc = h.db.kv_get(KV)
    row = doc.get(key) if isinstance(doc, dict) else None
    if not isinstance(row, dict) or not isinstance(row.get("segments"), list):
        return None
    return row["segments"] if float(row.get("until") or 0) > now else None


def _keep(h: Any, key: str, segments: list[dict[str, Any]], keep_s: int, now: float) -> None:
    doc = h.db.kv_get(KV)
    doc = doc if isinstance(doc, dict) else {}
    doc[key] = {"segments": segments, "until": now + keep_s}
    if len(doc) > MAX_KEPT:
        for old in sorted(doc, key=lambda k: float((doc[k] or {}).get("until") or 0))[:len(doc) - MAX_KEPT]:
            doc.pop(old, None)
    h.db.kv_set(KV, doc)


async def segments(h: Any, *, tmdb: str | None, season: int | None, number: int | None, duration_s: int | None,
                   client: httpx.AsyncClient, now: float | None = None) -> list[dict[str, Any]]:
    """The sections of one episode (or of a film, when `season` and `number` are None). Never raises."""
    import asyncio

    if not tmdb or not str(tmdb).isdigit():
        return []
    episode = bool(season and number and season > 0 and number > 0)
    duration_ms = int(duration_s * 1000) if duration_s and duration_s > 0 else 0
    # The length is part of the key in minutes: two cuts of an episode have their sections in different places.
    key = f"{'tv' if episode else 'movie'}:{tmdb}:{season or 0}:{number or 0}:{duration_ms // 60000}"
    now = time.time() if now is None else now
    cached = await asyncio.to_thread(_cached, h, key, now)
    if cached is not None:
        return cached
    params: dict[str, Any] = {"tmdb_id": tmdb}
    if episode:
        params.update(season=season, episode=number)
    if duration_ms:
        params["duration_ms"] = duration_ms
    found: list[dict[str, Any]] = []
    keep = KEEP_FAILED_S
    try:
        answer = await client.get(API, params=params, timeout=4)
        if answer.status_code == 200:
            found = parse(answer.json(), duration_ms)
            keep = KEEP_FOUND_S if found else KEEP_EMPTY_S
        elif answer.status_code == 404:
            keep = KEEP_EMPTY_S
    except (httpx.HTTPError, ValueError):
        pass
    await asyncio.to_thread(_keep, h, key, found, keep, now)
    return found
