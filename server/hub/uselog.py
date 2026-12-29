"""What each person actually uses: one small log of taps, kept per person on the hub, so screens learn from use.

Every screen tells the hub what it showed and what got pressed, against one key per thing, `kind:id`:

  device:<entity id>   a light, plug, lock, thermostat, TV tile in the house app
  room:<area id>       a room opened
  camera:<camera>      a camera opened
  scene:<id>           a scene or routine run
  card:<id>            a Home card (smart rules, brain, Needs you, digest); the editor's `use_key`
  tv_row:<row id>      a TV Home row (because, picks, new_movies, genre_comedy, ...)
  notify:<category>    a notice category (doors, weather, sport, ...): shown when it reaches the person's inbox,
                       pressed when they open it or use one of its buttons. Recorded by the hub, no app sends it.

The apps send `use` events in the batch they already send to `POST /v1/metrics` ({kind: "use", name: "<kind:id>",
attrs: {ev: shown|press|dismiss, screen?, label?, person?}}), so no app needed a second sender. `shown` is meant
once per screen visit, not per frame.

Whose log: the signed-in person; a TV logs for the person picked on it (`attrs.person`, the /explore rule) and,
with nobody picked, for itself (`tv:<id>`), like watch history. While an admin uses View as, nothing is logged.

What comes out (all plain rules, no model; cheap enough to call on every page build):
  weight(owner, kind, id)   0..1, presses with a two-week half-life, against the owner's most used of that kind
  top(owner, kind, n)       the most used ids: automatic favorites (hand stars always win, in the caller)
  order(owner, kind, ids)   learned order, hand pins first
  ignored(owner, kind)      shown on 4+ days in two weeks and never pressed, or waved away 3+ times: sink these
  offers(owner)             "You never open X. Quiet it?" for notice categories and Home cards; the person says
                            yes (notices: that category switched off for them; cards: held by the editor's learn
                            step) or not now (asked again after 30 days at the earliest)

Privacy: the log never leaves the hub and is never sent to a model. A grown-up sees only their own (`/v1/me/use`);
a parent also sees and changes a child's (`/v1/people/{id}/use`). Forget one thing, forget everything, or pause.
What a person picks by hand (stars, pins, hides) is not here and always wins.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Iterable

log = logging.getLogger("hub.uselog")

KV_PREFIX = "use:"
KINDS = ("device", "room", "camera", "scene", "card", "tv_row", "notify", "app")
EVENTS = ("shown", "press", "dismiss")
HALF_LIFE_S = 14 * 86400.0
LEARNED_MIN = 1.5            # decayed presses before something counts as "used"
PRESS_KEEP = 40              # press times kept per thing (older ones barely count after the half-life)
DISMISS_KEEP = 10
SHOWN_DAYS = 21              # days of "shown" counts kept per thing
WINDOW_DAYS = 14             # the ignore window
IGNORED_DAYS = 4             # shown on at least this many days in the window ...
IGNORED_SHOWN = 6            # ... and at least this many times, never pressed
DISMISS_IGNORED = 3
ITEM_CAP = 400               # things kept per owner; the least recently touched go first
OFFER_KINDS = ("notify", "card")
OFFER_MAX = 3
NOT_NOW_S = 30 * 86400.0
FLUSH_EVERY_S = 30.0
MAX_LABEL = 60

_ID = re.compile(r"^[A-Za-z0-9_.:/ -]{1,80}$")
_SCREEN = re.compile(r"^[a-z0-9_.-]{1,40}$")


def split(use_key: str) -> tuple[str, str] | None:
    """("tv_row", "because") from "tv_row:because"; None for a key this log doesn't keep."""
    kind, _, ident = str(use_key or "").partition(":")
    if kind not in KINDS or not ident or not _ID.match(ident):
        return None
    return kind, ident


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def _decayed(times: Iterable[float], now: float) -> float:
    return sum(0.5 ** (max(0.0, now - t) / HALF_LIFE_S) for t in times)


class UseLog:
    """The use log of every person and TV. Kept in memory, written to hub_kv (`use:<owner>`) at most every
    FLUSH_EVERY_S so a burst of taps never waits on the database's writer."""

    def __init__(self, hub: Any):
        self.hub = hub
        self._docs: dict[str, dict[str, Any]] = {}
        self._dirty: set[str] = set()
        self._lock = threading.RLock()
        self._task: asyncio.Task | None = None

    # -- storage -----------------------------------------------------------------------------------------------
    def _doc(self, owner: str) -> dict[str, Any]:
        with self._lock:
            doc = self._docs.get(owner)
            if doc is None:
                raw = self.hub.db.kv_get(KV_PREFIX + owner)
                doc = raw if isinstance(raw, dict) else {}
                doc.setdefault("items", {})
                doc.setdefault("quiet", {})
                doc.setdefault("paused_at", None)
                self._docs[owner] = doc
            return doc

    def _touch(self, owner: str) -> None:
        self._dirty.add(owner)

    def flush(self) -> int:
        with self._lock:
            owners = list(self._dirty)
            self._dirty.clear()
            docs = {o: self._docs[o] for o in owners if o in self._docs}
        for owner, doc in docs.items():
            try:
                self.hub.db.kv_set(KV_PREFIX + owner, doc)
            except Exception as exc:  # noqa: BLE001 - keep it for the next flush
                log.warning("use log not saved: %s", type(exc).__name__)
                self._dirty.add(owner)
        return len(docs)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(FLUSH_EVERY_S)
            await asyncio.to_thread(self.flush)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
        await asyncio.to_thread(self.flush)

    # -- recording ---------------------------------------------------------------------------------------------
    def record(self, owner: str | None, use_key: str, ev: str, *, now: float | None = None,
               screen: str | None = None, label: str | None = None) -> bool:
        """One event. False when it isn't kept (no owner, unknown key or event, learning paused)."""
        got = split(use_key)
        if not owner or got is None or ev not in EVENTS:
            return False
        now = time.time() if now is None else now
        with self._lock:
            doc = self._doc(owner)
            if doc.get("paused_at"):
                return False
            key = f"{got[0]}:{got[1]}"
            items = doc["items"]
            item = items.setdefault(key, {})
            if ev == "press":
                item["p"] = (list(item.get("p") or []) + [round(now)])[-PRESS_KEEP:]
            elif ev == "dismiss":
                item["x"] = (list(item.get("x") or []) + [round(now)])[-DISMISS_KEEP:]
            else:
                days = dict(item.get("d") or {})
                day = _day(now)
                days[day] = int(days.get(day) or 0) + 1
                item["d"] = dict(sorted(days.items())[-SHOWN_DAYS:])
            item["t"] = round(now)
            if label:
                item["l"] = str(label).strip()[:MAX_LABEL]
            if screen and _SCREEN.match(screen):
                item["s"] = screen
            if len(items) > ITEM_CAP:
                for old in sorted(items, key=lambda k: items[k].get("t") or 0)[: len(items) - ITEM_CAP]:
                    items.pop(old, None)
            self._touch(owner)
        return True

    def record_many(self, owner: str | None, events: Iterable[dict[str, Any]], *, now: float | None = None) -> int:
        kept = 0
        for e in events:
            if not isinstance(e, dict):
                continue
            t = e.get("t")
            when = float(t) / 1000.0 if isinstance(t, (int, float)) and t > 1e11 else None
            if when is not None and now is not None and not (now - 7 * 86400 <= when <= now + 300):
                when = None  # a clock far off: use the hub's time
            kept += self.record(owner, str(e.get("key") or ""), str(e.get("ev") or ""), now=when or now,
                                screen=e.get("screen"), label=e.get("label"))
        return kept

    # -- reading -----------------------------------------------------------------------------------------------
    def _items(self, owner: str | None, kind: str | None = None) -> dict[str, dict[str, Any]]:
        if not owner:
            return {}
        with self._lock:
            items = self._doc(owner)["items"]
            return {k: dict(v) for k, v in items.items() if kind is None or k.startswith(kind + ":")}

    def raw(self, owner: str | None, kind: str, ident: str, now: float | None = None) -> float:
        now = time.time() if now is None else now
        item = self._items(owner, kind).get(f"{kind}:{ident}") or {}
        return _decayed(item.get("p") or [], now)

    def weight(self, owner: str | None, kind: str, ident: str, now: float | None = None) -> float:
        """0..1: how much this owner uses it, against their most used of the same kind. 0 below LEARNED_MIN."""
        now = time.time() if now is None else now
        items = self._items(owner, kind)
        scores = {k: _decayed(v.get("p") or [], now) for k, v in items.items()}
        mine = scores.get(f"{kind}:{ident}", 0.0)
        top = max(scores.values(), default=0.0)
        if mine < LEARNED_MIN or top <= 0:
            return 0.0
        return round(min(1.0, mine / top), 3)

    def top(self, owner: str | None, kind: str, n: int = 6, now: float | None = None) -> list[str]:
        """The ids this owner uses most, most used first; only what counts as used (LEARNED_MIN)."""
        now = time.time() if now is None else now
        scored = [(k.split(":", 1)[1], _decayed(v.get("p") or [], now)) for k, v in self._items(owner, kind).items()]
        quiet = self._quiet_yes(owner)
        scored = [(i, s) for i, s in scored if s >= LEARNED_MIN and (owner, f"{kind}:{i}") not in quiet]
        scored.sort(key=lambda p: (-p[1], p[0]))
        return [i for i, _ in scored[: max(0, n)]]

    def order(self, owner: str | None, kind: str, ids: Iterable[str], pins: Iterable[str] = (),
              now: float | None = None) -> list[str]:
        """`ids` in learned order: hand pins first (their own order), then the most used, then the rest as given."""
        now = time.time() if now is None else now
        ids = list(dict.fromkeys(str(i) for i in ids))
        pinned = [p for p in dict.fromkeys(str(p) for p in pins) if p in ids]
        rest = [i for i in ids if i not in pinned]
        items = self._items(owner, kind)
        score = {i: _decayed((items.get(f"{kind}:{i}") or {}).get("p") or [], now) for i in rest}
        place = {i: n for n, i in enumerate(rest)}
        rest.sort(key=lambda i: (-(score[i] if score[i] >= LEARNED_MIN else 0.0), place[i]))
        return pinned + rest

    def ignored(self, owner: str | None, kind: str, now: float | None = None) -> dict[str, str]:
        """{id: plain reason} for things shown again and again and never pressed, or waved away."""
        now = time.time() if now is None else now
        since = now - WINDOW_DAYS * 86400
        first = _day(since)
        out: dict[str, str] = {}
        for key, item in self._items(owner, kind).items():
            ident = key.split(":", 1)[1]
            pressed = [t for t in item.get("p") or [] if t >= since]
            waved = [t for t in item.get("x") or [] if t >= since]
            if len(waved) >= DISMISS_IGNORED and not pressed:
                out[ident] = f"Waved away {len(waved)} times in two weeks"
                continue
            days = {d: n for d, n in (item.get("d") or {}).items() if d >= first}
            if pressed or len(days) < IGNORED_DAYS or sum(days.values()) < IGNORED_SHOWN:
                continue
            out[ident] = f"Shown on {len(days)} days in two weeks, never opened"
        return out

    # -- quiet offers ------------------------------------------------------------------------------------------
    def _quiet_yes(self, owner: str | None) -> set[tuple[str | None, str]]:
        if not owner:
            return set()
        with self._lock:
            quiet = self._doc(owner)["quiet"]
            return {(owner, k) for k, v in quiet.items() if isinstance(v, dict) and v.get("answer") == "yes"}

    def quieted(self, owner: str | None, use_key: str) -> bool:
        return (owner, use_key) in self._quiet_yes(owner)

    def offers(self, owner: str | None, now: float | None = None,
               still_on: Any = None) -> list[dict[str, Any]]:
        """At most OFFER_MAX "Quiet it?" offers. `still_on(use_key)` says whether the thing is still on for the
        person (a notice category already off is not offered)."""
        if not owner:
            return []
        now = time.time() if now is None else now
        with self._lock:
            quiet = dict(self._doc(owner)["quiet"])
        out = []
        for kind in OFFER_KINDS:
            items = self._items(owner, kind)
            for ident, reason in sorted(self.ignored(owner, kind, now).items()):
                key = f"{kind}:{ident}"
                answer = quiet.get(key) or {}
                if answer.get("answer") == "yes":
                    continue
                if answer.get("answer") == "no" and now - float(answer.get("at") or 0) < NOT_NOW_S:
                    continue
                if still_on is not None and not still_on(key):
                    continue
                label = (items.get(key) or {}).get("l") or ident.replace("_", " ").capitalize()
                verb = "Stop these notices" if kind == "notify" else "Stop showing this card"
                out.append({"use_key": key, "kind": kind, "id": ident, "label": label, "why": reason,
                            "ask": f"You never open \u201c{label}\u201d. {verb}?"})
        return out[:OFFER_MAX]

    def answer(self, owner: str, use_key: str, quiet: bool, now: float | None = None) -> None:
        """The person's answer to an offer (or a later change of mind: quiet=False after a yes brings it back)."""
        if split(use_key) is None:
            return
        now = time.time() if now is None else now
        with self._lock:
            doc = self._doc(owner)
            doc["quiet"][use_key] = {"answer": "yes" if quiet else "no", "at": round(now)}
            if quiet is False:
                # Brought back: forget what it learned about it, so it isn't offered again tomorrow.
                doc["items"].pop(use_key, None)
            self._touch(owner)

    # -- the person's own controls -----------------------------------------------------------------------------
    def forget(self, owner: str, use_key: str | None = None) -> None:
        with self._lock:
            doc = self._doc(owner)
            if use_key is None:
                doc["items"] = {}
            else:
                doc["items"].pop(use_key, None)
            self._touch(owner)

    def pause(self, owner: str, paused: bool, now: float | None = None) -> None:
        with self._lock:
            doc = self._doc(owner)
            doc["paused_at"] = round(time.time() if now is None else now) if paused else None
            self._touch(owner)

    def page(self, owner: str, now: float | None = None, still_on: Any = None) -> dict[str, Any]:
        """What the person sees: what it learned (most used first, per kind), what sinks, and the offers."""
        now = time.time() if now is None else now
        with self._lock:
            doc = self._doc(owner)
            paused = doc.get("paused_at")
            quiet = dict(doc["quiet"])
        learned = []
        sinking = []
        for kind in KINDS:
            items = self._items(owner, kind)
            for ident in self.top(owner, kind, 12, now):
                item = items.get(f"{kind}:{ident}") or {}
                learned.append({"use_key": f"{kind}:{ident}", "kind": kind, "id": ident,
                                "label": item.get("l") or ident, "weight": self.weight(owner, kind, ident, now),
                                "last_used": max(item.get("p") or [0]) or None})
            for ident, why in sorted(self.ignored(owner, kind, now).items()):
                item = items.get(f"{kind}:{ident}") or {}
                sinking.append({"use_key": f"{kind}:{ident}", "kind": kind, "id": ident,
                                "label": item.get("l") or ident, "why": why})
        quieted = [{"use_key": k, "at": v.get("at")} for k, v in sorted(quiet.items())
                   if isinstance(v, dict) and v.get("answer") == "yes"]
        return {"paused": bool(paused), "learned": learned, "sinking": sinking, "quieted": quieted,
                "offers": self.offers(owner, now, still_on)}


# -- the editor's learn step (hub/editor.py, "Build one hub step for every screen") ------------------------------
SINK = 0.25          # an ignored item keeps a quarter of its score
LIFT = 0.4           # how much a used item's weight lifts its score


def learn_step(items: list[dict[str, Any]], ctx: Any) -> list[dict[str, Any]]:
    """Adjust each item's `score` from the owner's use: used things rise, ignored things sink, things the person
    asked to quiet are held. The editor itself undoes any change to a safety item."""
    hub = getattr(ctx, "hub", None)
    use: UseLog | None = getattr(hub, "uselog", None)
    owner = getattr(ctx, "owner", None)
    if use is None or not owner:
        return items
    now_dt = getattr(ctx, "now", None)
    now = now_dt.timestamp() if isinstance(now_dt, datetime) else time.time()
    ignored: dict[str, dict[str, str]] = {}
    for item in items:
        got = split(str(item.get("use_key") or ""))
        if got is None:
            continue
        kind, ident = got
        key = f"{kind}:{ident}"
        if use.quieted(owner, key):
            item["held"] = {"by": "learn", "reason": "You asked to stop showing this"}
            continue
        if kind not in ignored:
            ignored[kind] = use.ignored(owner, kind, now)
        score = float(item.get("score") or 0.0)
        if ident in ignored[kind]:
            item["score"] = round(score * SINK, 4)
            item.setdefault("learn", ignored[kind][ident])
            continue
        weight = use.weight(owner, kind, ident, now)
        if weight > 0:
            item["score"] = round(min(1.0, score + (1.0 - score) * LIFT * weight), 4)
    return items


def register(hub: Any) -> None:
    """Hook the learn step into the screen editor when the hub has one."""
    editor = getattr(hub, "editor", None)
    add = getattr(editor, "add_step", None)
    if callable(add):
        add("learn", learn_step)
