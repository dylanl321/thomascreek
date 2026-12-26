"""Which subtitles somebody picked, so the next screen and the next episode start the same way.

Kept per person (or per TV with nobody picked): the file for a title, "off", or on for a series, whose next episode
then gets its best file by itself. How far a file is shifted belongs to the title and the file, for the whole house:
a file that runs two seconds late does so for everybody."""

from __future__ import annotations

import time
from typing import Any

KV = "player.subtitle_choice"
MAX_OWNER = 300
MAX_OWNERS = 60
MAX_SHIFTS = 2000
MAX_SHIFT_S = 120.0


def _doc(h: Any) -> dict[str, Any]:
    doc = h.db.kv_get(KV)
    doc = doc if isinstance(doc, dict) else {}
    for part in ("who", "shift"):
        if not isinstance(doc.get(part), dict):
            doc[part] = {}
    return doc


def _trim(rows: dict[str, Any], most: int) -> None:
    for old in sorted(rows, key=lambda k: float((rows[k] or {}).get("at") or 0))[:max(0, len(rows) - most)]:
        rows.pop(old, None)


def remember(h: Any, owner: str, title: str, series: str | None, *, what: str, file_id: str | None = None,
             lang: str | None = None, offset_s: float | None = None, now: float | None = None) -> None:
    """`what`: "found" (a file of ours, `file_id`), "own" (one of the title's own tracks) or "off"."""
    now = time.time() if now is None else now
    doc = _doc(h)
    mine = doc["who"].setdefault(owner, {})
    row: dict[str, Any] = {"what": what, "at": now}
    if what == "found":
        row.update(id=file_id, lang=lang)
    mine[f"t:{title}"] = row
    if series:
        mine[f"s:{series}"] = {"what": what, "lang": lang, "at": now}
    _trim(mine, MAX_OWNER)
    if len(doc["who"]) > MAX_OWNERS:
        newest = {k: max((float(r.get("at") or 0) for r in v.values()), default=0) for k, v in doc["who"].items()}
        for old in sorted(newest, key=lambda k: newest[k])[:len(newest) - MAX_OWNERS]:
            doc["who"].pop(old, None)
    if what == "found" and file_id and offset_s is not None:
        shift = round(max(-MAX_SHIFT_S, min(MAX_SHIFT_S, offset_s)), 1)
        doc["shift"][f"{title}|{file_id}"] = {"s": shift, "at": now}
        _trim(doc["shift"], MAX_SHIFTS)
    h.db.kv_set(KV, doc)


def shifts(h: Any, title: str) -> dict[str, float]:
    """Seconds each file of this title is shifted by, for the files that are."""
    start = f"{title}|"
    return {k[len(start):]: float(v["s"]) for k, v in _doc(h)["shift"].items()
            if k.startswith(start) and isinstance(v, dict) and v.get("s")}


def wish(h: Any, owner: str, title: str, series: str | None, setting: str | None,
         own: bool = False) -> dict[str, Any] | None:
    """What should come up by itself: `{"id"?, "lang"?}`, or None for nothing. The title's own answer goes before the
    series', and both before the `player.subtitles` setting (a language code there means always on). With a track of
    its `own` in the language, only a file picked for this very title comes up."""
    mine = _doc(h)["who"].get(owner) or {}
    if own:
        series = setting = None
    row = mine.get(f"t:{title}") or (mine.get(f"s:{series}") if series else None)
    if isinstance(row, dict):
        if row.get("what") != "found":
            return None
        return {k: row[k] for k in ("id", "lang") if row.get(k)}
    if setting and setting not in ("off", "auto"):
        return {"lang": setting}
    return None
