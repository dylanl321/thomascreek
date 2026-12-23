"""Rows people make by asking: "cozy Christmas movies for the kids" becomes a row on their Home, on every screen.

A row is kept for whoever made it (a person, or a TV nobody picked a person on), with the words they used. Its
titles come from Ask (tvask) over that viewer's own library, so a child's row only ever holds kids' titles and a
grown-up's never holds the provider's adult section. A row keeps itself fresh: when it is older than
REFRESH_S, or the house's catalog changed, the next Home that shows it asks again in the background and the
new titles show on the Home after that; the kept titles stand in meanwhile, so a Home never waits for the model.

Stored in hub_kv `askrows:<who>` (who = the history bucket, `person:<id>` or `tv:<id>`):
  [{id, text, title, kids, made_at, refreshed_at, by, keys: [card keys], items: [cards]}]

Rows reach the screens inside `/v1/tv/explore` as ordinary rows (`id` "ask:<id>", `asked` = the words), placed
high in `layout`, so a TV or phone that draws hub rows shows them without knowing this file. A screen that knows
them can offer "Remove row" (DELETE /v1/tv/rows/<id>).
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from typing import Any

from . import adultcontent, tvask

log = logging.getLogger("hub.askrows")

KV = "askrows:"
MAX_ROWS = 8
ROW_MIN = 1
REFRESH_S = 12 * 3600.0
# A catalog refresh (every few hours) makes a row due too, but not more often than this: one cheap model call per
# row per few hours at most.
CATALOG_REFRESH_S = 3 * 3600.0
# A row refreshing in the background may wait longer for the model than a person at a screen.
REFRESH_TIMEOUT_S = 20.0
PREFIX = "ask:"

_refreshing: set[tuple[str, str]] = set()


def _key(who: str) -> str:
    return (KV + who)[:120]


def load(h: Any, who: str | None) -> list[dict[str, Any]]:
    if not who:
        return []
    raw = h.db.kv_get(_key(who))
    return [r for r in raw if isinstance(r, dict) and r.get("id")] if isinstance(raw, list) else []


def _save(h: Any, who: str, rows: list[dict[str, Any]]) -> None:
    h.db.kv_set(_key(who), rows[:MAX_ROWS])


def _clean(items: list[dict[str, Any]], kids: bool) -> list[dict[str, Any]]:
    """What a row may hold: playable cards, never the provider's adult section (Ask's library already leaves it
    out; this holds even for a row kept from before a rule changed)."""
    out = []
    for card in items:
        if not isinstance(card, dict) or not card.get("title"):
            continue
        if adultcontent.row(card):
            continue
        if kids and card.get("kids") is False:
            continue
        out.append(card)
    return out


async def make(h: Any, who: str, text: str, *, kids: bool) -> dict[str, Any]:
    """Ask once and keep the answer as a row. Raises ValueError with a sentence a screen can show."""
    text = " ".join(str(text or "").split())[:200]
    if len(text) < 2:
        raise ValueError("Say what the row should hold, like “cozy Christmas films”.")
    rows = load(h, who)
    if len(rows) >= MAX_ROWS:
        raise ValueError(f"You have {MAX_ROWS} rows already. Remove one to make another.")
    answer = await tvask.ask(h, text, kids=kids, who=who, timeout_s=REFRESH_TIMEOUT_S)
    items = _clean(answer.get("items") or [], kids)
    if len(items) < ROW_MIN:
        raise ValueError(answer.get("reply") or "Nothing in the library fits that yet. Try other words.")
    now = time.time()
    row = {"id": secrets.token_hex(4), "text": text, "title": answer.get("title") or tvask.row_title(text),
           "reply": answer.get("reply"), "kids": kids, "made_at": now, "refreshed_at": now,
           "by": answer.get("by") or "rules", "keys": [tvask.card_key(c) for c in items], "items": items,
           "catalog": _catalog_stamp(h)}
    rows = [r for r in load(h, who) if r.get("text", "").casefold() != text.casefold()]
    rows.insert(0, row)
    _save(h, who, rows)
    return row


def remove(h: Any, who: str, row_id: str) -> bool:
    rows = load(h, who)
    kept = [r for r in rows if r.get("id") != row_id]
    if len(kept) == len(rows):
        return False
    _save(h, who, kept)
    return True


def rename(h: Any, who: str, row_id: str, title: str) -> dict[str, Any] | None:
    rows = load(h, who)
    for r in rows:
        if r.get("id") == row_id:
            r["title"] = " ".join(title.split())[:40] or r.get("title")
            _save(h, who, rows)
            return r
    return None


def _catalog_stamp(h: Any) -> str | None:
    catalog = getattr(h, "tv_catalog", None)
    try:
        doc = catalog.load() if catalog is not None else None
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(doc, dict):
        return None
    return str(doc.get("built_at") or doc.get("fetched_at") or doc.get("at") or "") or None


def stale(h: Any, row: dict[str, Any], now: float | None = None) -> bool:
    now = time.time() if now is None else now
    age = now - float(row.get("refreshed_at") or 0)
    if age > REFRESH_S:
        return True
    if age < CATALOG_REFRESH_S:
        return False
    stamp = _catalog_stamp(h)
    return bool(stamp and row.get("catalog") and stamp != row.get("catalog"))


async def refresh(h: Any, who: str, row_id: str) -> dict[str, Any] | None:
    """Ask the row's words again and keep the new titles. The old ones stay when the new answer is empty."""
    flight = (who, row_id)
    if flight in _refreshing:
        return None
    _refreshing.add(flight)
    try:
        row = next((r for r in load(h, who) if r.get("id") == row_id), None)
        if row is None:
            return None
        answer = await tvask.ask(h, str(row.get("text") or ""), kids=bool(row.get("kids")), who=who,
                                 timeout_s=REFRESH_TIMEOUT_S)
        if answer.get("loading"):
            return None  # the library is still loading after a start: try again on a later Home, keep the titles
        items = _clean(answer.get("items") or [], bool(row.get("kids")))
        rows = load(h, who)  # read again: the row may have been renamed or removed while the model thought
        for r in rows:
            if r.get("id") != row_id:
                continue
            r["refreshed_at"] = time.time()
            r["catalog"] = _catalog_stamp(h)
            if items:
                r["items"] = items
                r["keys"] = [tvask.card_key(c) for c in items]
                r["by"] = answer.get("by") or r.get("by")
            _save(h, who, rows)
            return r
        return None
    except Exception as exc:  # noqa: BLE001  the kept titles stand; the next Home tries again
        log.warning("ask row refresh failed: %s", type(exc).__name__)
        return None
    finally:
        _refreshing.discard(flight)


def refresh_later(h: Any, who: str, rows: list[dict[str, Any]]) -> None:
    """Start refreshing these rows in the background, on the running loop. Never waits, never raises."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    for row in rows:
        if (who, str(row.get("id"))) in _refreshing:
            continue
        task = loop.create_task(refresh(h, who, str(row["id"])))
        h.__dict__.setdefault("_askrow_tasks", set()).add(task)
        task.add_done_callback(lambda t: h.__dict__.get("_askrow_tasks", set()).discard(t))


def shown(row: dict[str, Any]) -> dict[str, Any]:
    """A kept row as a Home row (the shape Explore's rows have). `asked` and `mine` are optional extras."""
    return {"id": PREFIX + str(row["id"]), "title": row.get("title") or tvask.row_title(str(row.get("text") or "")),
            "reason": f"You asked for “{row.get('text')}”", "items": list(row.get("items") or []),
            "asked": row.get("text"), "mine": True, "curated_by": row.get("by") or "rules"}


def attach(h: Any, body: dict[str, Any], who: str | None, *, kids: bool) -> dict[str, Any]:
    """This viewer's rows added to an Explore body and placed high in its layout (after Continue watching and
    Top 10). A kids' screen shows only rows made as a child; a grown-up's row never reaches a kids' page. Stale
    rows start refreshing behind this answer. Never raises: a row must not cost the Home."""
    try:
        rows = [r for r in load(h, who) if bool(r.get("kids")) == kids]
        if not rows:
            return body
        due = [r for r in rows if stale(h, r)]
        if due and who:
            refresh_later(h, who, due)
        add = []
        for r in rows:
            row = shown(r)
            row["items"] = _clean(row["items"], kids)
            if row["items"]:
                add.append(row)
        if not add:
            return body
        out = dict(body)
        out["rows"] = list(body.get("rows") or []) + add
        layout = list(body.get("layout") or [])
        if layout:
            at = 0
            for anchor in ("top10", "continue", "tiles"):
                if anchor in layout:
                    at = layout.index(anchor) + 1
                    break
            out["layout"] = layout[:at] + [row["id"] for row in add] + layout[at:]
        return out
    except Exception as exc:  # noqa: BLE001
        log.warning("ask rows not added: %s", type(exc).__name__)
        return body
