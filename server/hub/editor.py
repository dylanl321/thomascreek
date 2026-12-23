"""One editor for every screen: what each person sees, where, and what waits.

Many parts of the hub make things to show: the Right-now rules (smart.py), the house brain, Needs you, the digest,
alerts and notices (notify.py) and the TV Home rows (tvpicks/tvhome). Each used to add its own cards with nobody
deciding between them, so Home repeated the same Flood Watch three ways and the TV Home ran to 20-odd rows. Every
one of them now hands the editor *items*, and the editor runs one fixed list of steps over them:

    expire -> fix -> devices -> merge -> mode -> learn -> place

`expire`, `merge`, `mode` and `place` are here. `fix` (selffix.py, problems the hub fixes before showing them),
`devices` (dead devices and tidy names) and `learn` (uselog.py, what each person uses) are added by their own
modules with `add_step`. A step that raises is skipped; the page always builds.

An item is a plain dict (the shape is shared with those modules; /mnt/project-files/api/screen-editor-contract.md):

    id, source, subject, use_key, urgency, why, until, score, where, held, merged, payload

`urgency` is one of URGENCY, most urgent first. **Safety never waits**: an item that starts as `safety` (smoke,
leak, doorbell, oven left on, a door unlocked while away, a weather *warning*) cannot be held, dropped, merged
away or lowered by any step; the editor puts it back after each step and logs the step that tried.

Nothing here calls the network or a model: it runs inside every /v1/home and /v1/tv/explore.
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Callable, Iterable

if TYPE_CHECKING:
    from .policy import Subject

log = logging.getLogger("hub.editor")

URGENCY = ("safety", "act", "soon", "fyi", "ambient")
RANK = {u: i for i, u in enumerate(URGENCY)}
SLOTS = ("expire", "fix", "devices", "merge", "mode", "learn", "place")
SCREENS = ("home", "inbox", "push", "lock", "tv_home", "tv_banner")

# Home: the plan says how many cards lead (cards_shown); "Show more" opens the rest. Past HOME_MAX the rest wait.
HOME_MAX = 6
# The TV Home: about 8 to 10 blocks under the hero. The quick tiles are not a row and don't count.
TV_MAX = 10
TV_MIN = 8
# A row whose titles are mostly in rows above it says nothing new.
TV_OVERLAP = 0.5
# Rows a TV must keep: what the person was in the middle of, and the rows they made themselves.
TV_KEEP = {"tiles", "continue", "together", "mylist"}  # together: the group on the sofa; mylist: their own list
# Kept rows that also lead the page (My list keeps its place lower down).
TV_LEAD = {"tiles", "continue", "together"}
# The busy rows a calm page (wind-down, bedtime, a kids' calm mode) leaves out.
TV_BUSY = {"top10", "popular", "acclaimed", "top_movies", "top_series", "new", "library", "anniversary"}

Step = Callable[[list[dict[str, Any]], "EditCtx"], list[dict[str, Any]]]


@dataclass
class EditCtx:
    hub: Any
    who: "Subject | None"
    owner: str | None          # "person:<id>", or "tv:<id>" when nobody is picked on a TV
    screen: str
    now: datetime
    mode: str | None = None    # the house mode id (housemode.py), when that module is there
    effects: dict[str, Any] = field(default_factory=dict)
    kids: bool = False


def item(id: str, source: str, *, subject: str | None = None, use_key: str | None = None, urgency: str = "fyi",
         why: str = "", until: float | None = None, score: float = 0.5, where: Iterable[str] = (),
         payload: dict[str, Any] | None = None) -> dict[str, Any]:
    assert urgency in RANK, urgency
    return {"id": id, "source": source, "subject": subject or f"{source}:{id}", "use_key": use_key or f"{source}:{id}",
            "urgency": urgency, "why": why, "until": until, "score": max(0.0, min(1.0, float(score))),
            "where": list(where), "held": None, "merged": [], "payload": payload or {}}


def is_safety(it: dict[str, Any]) -> bool:
    return it.get("urgency") == "safety"


def hold(it: dict[str, Any], by: str, reason: str) -> dict[str, Any]:
    """Keep an item off every screen, with the step and a plain reason (shown on the admin "why hidden" list)."""
    it["held"] = {"by": by, "reason": reason}
    return it


def _order_key(it: dict[str, Any]) -> tuple[int, float]:
    return (RANK.get(it.get("urgency") or "fyi", 3), -float(it.get("score") or 0))


# ---------------------------------------------------------------------------------------------------------------
# Sources: how a Right-now card, a TV row or a notice becomes an item.

SAFETY_CARD_RULES = {"oven_on", "away_unlocked", "garage_open"}


def card_subject(card: dict[str, Any]) -> str:
    """What a Right-now card is about, so two cards about one thing become one: the device it names, the weather,
    else the screen it opens, else its rule."""
    if card.get("subject"):
        return str(card["subject"])
    ref = str(card.get("ref") or "")
    if ref.startswith("thomascreek://device/"):
        return "device:" + ref.removeprefix("thomascreek://device/")
    if ref.startswith("thomascreek://weather"):
        return "weather"
    rule = str(card.get("rule") or "")
    if rule.startswith("brain_"):
        # A brain note names its subject in its id (brain:<job>:<subject>) when it has one.
        parts = str(card.get("id") or "").split(":")
        if len(parts) >= 3 and "." in parts[2]:
            return "device:" + parts[2]
    if ref:
        return ref
    return "rule:" + rule


def card_urgency(card: dict[str, Any]) -> str:
    rule = str(card.get("rule") or "")
    prio = int(card.get("priority") or 0)
    tint = card.get("tint")
    if rule in SAFETY_CARD_RULES or (rule == "wx_alert" and tint == "bad"):
        return "safety"
    if prio >= 85 or tint == "bad":
        return "act"
    if prio >= 60:
        return "soon"
    if prio >= 45:
        return "fyi"
    return "ambient"


def from_card(card: dict[str, Any], source: str = "smart") -> dict[str, Any]:
    rule = str(card.get("rule") or "")
    if rule.startswith("brain_"):
        source = "brain"
    elif rule == "needs_you":
        source = "needs_you"
    elif rule == "digest":
        source = "digest"
    until = card.get("until")
    return item(str(card.get("id")), source, subject=card_subject(card), use_key=f"card:{rule or card.get('id')}",
                urgency=card_urgency(card), why=str(card.get("why") or ""),
                until=float(until) if isinstance(until, (int, float)) else None,
                score=int(card.get("priority") or 0) / 100, where=["home"], payload=card)


# The TV page's base order (tvhome.LAYOUT) gives each row its starting score: higher rows score higher.
def from_row(row_id: str, position: int, total: int, row: dict[str, Any] | None) -> dict[str, Any]:
    mine = bool(row and row.get("mine"))
    base = 1.0 - position / max(total, 1) * 0.8
    if mine:
        base = max(base, 0.95)  # a row the person asked for themselves
    return item(row_id, "tv_row", subject=f"row:{row_id}", use_key=f"tv_row:{row_id}",
                urgency="soon" if row_id in TV_LEAD or mine else "ambient",
                why=str((row or {}).get("reason") or ""), score=base, where=["tv_home"], payload=row or {"id": row_id})


# Notices (notify.send). Safety: the doorbell, doors, house hazards (leak, smoke, freezer), the kitchen and weather
# when act_now, and anything time-sensitive or critical. These are pushed whatever any step says.
SAFETY_NOTICE_CATS = {"doors", "house", "kitchen", "weather"}


def notice_urgency(cat: str, level: str, interruption: str | None, group_key: str | None, title: str = "") -> str:
    text = f"{group_key or ''} {title}".lower()
    if "doorbell" in text or interruption == "critical":
        return "safety"
    if level == "act_now" and (cat in SAFETY_NOTICE_CATS or interruption == "time-sensitive"):
        return "safety"
    if level == "act_now":
        return "act"
    if level == "decision":
        return "soon"
    if level == "fyi":
        return "fyi"
    return "ambient"  # maintenance


def from_notice(*, inbox_id: str, cat: str, level: str, title: str, body: str | None, group_key: str | None,
                interruption: str | None = None, ref: str | None = None) -> dict[str, Any]:
    urgency = notice_urgency(cat, level, interruption, group_key, title)
    return item(inbox_id, "notice", subject=f"group:{group_key}" if group_key else f"notice:{cat}:{title[:60]}",
                use_key=f"notify:{cat}", urgency=urgency, why=body or "", where=["inbox", "push"],
                payload={"title": title, "body": body, "cat": cat, "level": level, "ref": ref,
                         "group_key": group_key})


# A repeat of the same subject inside this window buzzes once (the inbox still gets each one).
PUSH_REPEAT_S = 30 * 60

# ---------------------------------------------------------------------------------------------------------------


class Editor:
    def __init__(self, hub: Any):
        self.hub = hub
        self.steps: dict[str, list[tuple[str, Step]]] = {slot: [] for slot in SLOTS}
        self.add_step("expire", self._expire, name="editor.expire")
        self.add_step("merge", self._merge, name="editor.merge")
        self.add_step("mode", self._mode, name="editor.mode")
        self.add_step("place", self._place, name="editor.place")
        # The last edit per (owner, screen), for the admin "why is this hidden" view. Small and in memory.
        self._last: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
        # (owner, subject) -> when it last buzzed a phone, for repeats (PUSH_REPEAT_S).
        self._pushed: dict[tuple[str, str], float] = {}

    def add_step(self, slot: str, fn: Step, name: str | None = None) -> None:
        """Add a step at its slot. Steps in one slot run in the order they were added."""
        if slot not in self.steps:
            raise ValueError(f"unknown slot {slot}")
        label = str(name or getattr(fn, "__qualname__", slot))
        self.steps[slot] = [(n, f) for n, f in self.steps[slot] if n != label] + [(label, fn)]

    # -- context ------------------------------------------------------------------------------------------------
    def ctx(self, who: "Subject | None", screen: str, *, owner: str | None = None, now: datetime | None = None,
            kids: bool = False) -> EditCtx:
        mode, effects = None, {}
        hm = getattr(self.hub, "housemode", None)
        if hm is not None:
            try:
                cur = hm.current() or {}
                mode, effects = cur.get("id"), dict(cur.get("effects") or {})
            except Exception as exc:  # noqa: BLE001
                log.info("house mode unavailable: %s", exc)
        if owner is None and who is not None:
            if getattr(who, "person_id", None):
                owner = f"person:{who.person_id}"
            elif getattr(who, "tv_id", None):
                owner = f"tv:{who.tv_id}"
        return EditCtx(hub=self.hub, who=who, owner=owner, screen=screen, now=now or self.hub.policy.now(),
                       mode=mode, effects=effects, kids=kids)

    # -- the run ------------------------------------------------------------------------------------------------
    def run(self, items: list[dict[str, Any]], ctx: EditCtx) -> list[dict[str, Any]]:
        """Every item, edited: shown ones in order (held None), then held ones. Never raises."""
        work = [dict(i) for i in items]
        held: list[dict[str, Any]] = []
        safety: dict[str, dict[str, Any]] = {}
        for slot in SLOTS:
            for name, fn in self.steps[slot]:
                if slot != "expire":
                    safety.update({i["id"]: dict(i) for i in work if is_safety(i) and not i.get("held")})
                try:
                    out = fn(work, ctx)
                    work = out if isinstance(out, list) else work
                except Exception as exc:  # noqa: BLE001
                    log.warning("editor step %s failed: %s", name, exc)
                    continue
                if safety:
                    work = self._guard(work, safety, name)
                held.extend(i for i in work if i.get("held"))
                work = [i for i in work if not i.get("held")]
        self._remember(ctx, work, held)
        return work + held

    def edit(self, items: list[dict[str, Any]], ctx: EditCtx) -> list[dict[str, Any]]:
        """Only what is shown, in order (held items left out)."""
        return [i for i in self.run(items, ctx) if not i.get("held")]

    @staticmethod
    def _guard(work: list[dict[str, Any]], safety: dict[str, dict[str, Any]], step: str) -> list[dict[str, Any]]:
        """Undo anything a step did to a safety item: back in, not held, still safety, still pushed."""
        present = {i["id"]: i for i in work}
        folded = {m for i in work if not i.get("held") for m in i.get("merged") or []}
        out = list(work)
        for sid, orig in safety.items():
            cur = present.get(sid)
            if cur is None:
                if sid in folded:
                    continue  # merged into a shown item about the same thing
                log.warning("editor: step %s dropped safety item %s; put back", step, sid)
                out.append(dict(orig))
                continue
            if cur.get("held") or cur.get("urgency") != "safety":
                log.warning("editor: step %s held or lowered safety item %s; undone", step, sid)
                cur["held"] = None
                cur["urgency"] = "safety"
            for w in orig.get("where") or []:
                if w not in cur.setdefault("where", []):
                    cur["where"].append(w)
        return out

    def _remember(self, ctx: EditCtx, shown: list[dict[str, Any]], held: list[dict[str, Any]]) -> None:
        key = (ctx.owner or "-", ctx.screen)

        def brief(i: dict[str, Any]) -> dict[str, Any]:
            p = i.get("payload") or {}
            return {"id": i["id"], "source": i.get("source"), "subject": i.get("subject"), "urgency": i.get("urgency"),
                    "score": round(float(i.get("score") or 0), 3), "title": p.get("title"), "why": i.get("why"),
                    "where": i.get("where"), "merged": i.get("merged") or [], "held": i.get("held")}

        self._last[key] = {"at": time.time(), "mode": ctx.mode, "shown": [brief(i) for i in shown],
                           "held": [brief(i) for i in held]}
        self._last.move_to_end(key)
        while len(self._last) > 64:
            self._last.popitem(last=False)

    def explain(self, owner: str | None = None, screen: str | None = None) -> list[dict[str, Any]]:
        out = []
        for (o, s), v in reversed(self._last.items()):
            if (owner is None or o == owner) and (screen is None or s == screen):
                out.append({"owner": o, "screen": s, **v})
        return out

    # -- built-in steps -------------------------------------------------------------------------------------------
    @staticmethod
    def _expire(items: list[dict[str, Any]], ctx: EditCtx) -> list[dict[str, Any]]:
        ts = ctx.now.timestamp()
        out = []
        for i in items:
            until = i.get("until")
            if isinstance(until, (int, float)) and until <= ts:
                hold(i, "expire", "Its moment has passed")
            out.append(i)
        return out

    @staticmethod
    def _merge(items: list[dict[str, Any]], ctx: EditCtx) -> list[dict[str, Any]]:
        """One item per subject: the most urgent (then the highest score) stays, the others fold into it."""
        best: dict[str, dict[str, Any]] = {}
        for i in sorted(items, key=_order_key):
            subj = i.get("subject") or i["id"]
            keep = best.get(subj)
            if keep is None:
                best[subj] = i
                continue
            keep.setdefault("merged", []).append(i["id"])
            keep["merged"].extend(i.get("merged") or [])
            for w in i.get("where") or []:
                if w not in keep["where"]:
                    keep["where"].append(w)
            hold(i, "merge", f"Same subject as {keep['id']}")
        return items

    @staticmethod
    def _mode(items: list[dict[str, Any]], ctx: EditCtx) -> list[dict[str, Any]]:
        """The house mode's effects (housemode.py) on this screen. Safety is put back by the guard anyway."""
        fx = ctx.effects or {}
        if not fx:
            return items
        name = ctx.mode or "this mode"
        if ctx.screen == "tv_home":
            tv = fx.get("tv") or {}
            hide = set(tv.get("rows_hide") or [])
            if tv.get("calm") or (ctx.kids and tv.get("kids_calm")):
                hide |= TV_BUSY
            first = list(tv.get("rows_first") or [])
            for i in items:
                rid = i["id"]
                if rid in hide and rid not in TV_KEEP and not (i.get("payload") or {}).get("mine"):
                    hold(i, "mode", f"Not shown during {name}")
                elif rid in first:
                    i["score"] = min(1.0, 0.9 + 0.01 * (len(first) - first.index(rid)))
        elif ctx.screen == "tv_banner" and (fx.get("tv") or {}).get("calm"):
            for i in items:
                if not is_safety(i):
                    hold(i, "mode", f"No TV pop-ups during {name}")
        elif ctx.screen == "push" and fx.get("push") == "quiet":
            for i in items:
                if not is_safety(i) and i.get("urgency") != "act" and "push" in (i.get("where") or []):
                    i["where"] = [w for w in i["where"] if w != "push"]
                    i["why"] = (i.get("why") or "") or f"Quiet during {name}"
        elif ctx.screen == "home" and fx.get("push") == "away":
            for i in items:
                if str(i.get("subject") or "").startswith(("device:lock.", "device:cover.", "thomascreek://doors")):
                    i["score"] = min(1.0, float(i.get("score") or 0) + 0.2)
        return items

    def _place(self, items: list[dict[str, Any]], ctx: EditCtx) -> list[dict[str, Any]]:
        items.sort(key=_order_key)
        if ctx.screen == "home":
            return self._place_home(items)
        if ctx.screen == "tv_home":
            return self._place_tv(items)
        if ctx.screen == "push":
            return self._place_push(items, ctx)
        if ctx.screen == "lock":
            # One Live Activity per person: the most urgent; a safety item always wins.
            for i in items[1:]:
                hold(i, "place", "The Lock Screen shows one thing at a time")
        return items

    def _place_push(self, items: list[dict[str, Any]], ctx: EditCtx) -> list[dict[str, Any]]:
        """A push buzzes for safety, for something to act on, and for the first of a repeat of anything calmer; the
        rest go to the inbox only (the digest's roll-up still mentions them). Nothing is ever dropped from the inbox
        here."""
        ts = ctx.now.timestamp()
        owner = ctx.owner or "-"
        if len(self._pushed) > 2000:
            self._pushed = {k: t for k, t in self._pushed.items() if ts - t < PUSH_REPEAT_S}
        for i in items:
            if "push" not in (i.get("where") or []):
                continue
            # The same words about the same thing: an update with new words ("Still there") still buzzes.
            p = i.get("payload") or {}
            key = (owner, f"{i.get('subject')}|{p.get('title') or ''}|{p.get('body') or ''}")
            last = self._pushed.get(key)
            if i.get("urgency") in ("soon", "fyi", "ambient") and last is not None and ts - last < PUSH_REPEAT_S:
                i["where"] = [w for w in i["where"] if w != "push"]
                i["why"] = i.get("why") or "Already sent a moment ago"
                continue
            self._pushed[key] = ts
        return items

    @staticmethod
    def _place_home(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        red = False
        shown = 0
        for i in items:
            card = i.get("payload") or {}
            if is_safety(i):
                shown += 1
                continue
            if card.get("tint") == "bad" or i.get("urgency") == "act":
                if red:
                    # One red card at a time on Home: the next one is still there, in amber.
                    if card.get("tint") == "bad":
                        card["tint"] = "warn"
                    i["urgency"] = "soon"
                red = True
            if shown >= HOME_MAX:
                hold(i, "place", "Home shows the most important few")
                continue
            shown += 1
        items.sort(key=_order_key)
        return items

    @staticmethod
    def _place_tv(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Drop rows that repeat the rows above them, then keep the best TV_MAX blocks in score order, never fewer
        than TV_MIN when that many have something new to show."""
        seen: set[str] = set()
        for i in sorted(items, key=lambda x: -float(x.get("score") or 0)):
            row = i.get("payload") or {}
            keys = [k for c in row.get("items") or [] if (k := _title_key(c))]
            if keys and i["id"] not in TV_KEEP and not row.get("mine"):
                repeat = sum(1 for k in keys if k in seen) / len(keys)
                if repeat > TV_OVERLAP:
                    hold(i, "place", f"Repeats rows above it ({round(repeat * 100)}%)")
                    continue
            seen.update(keys)
        live = [i for i in items if not i.get("held")]
        live.sort(key=lambda x: -float(x.get("score") or 0))
        counted = 0
        for i in live:
            if i["id"] == "tiles":
                continue
            if counted >= TV_MAX and i["id"] not in TV_KEEP:
                hold(i, "place", "The TV Home keeps its best rows")
                continue
            counted += 1
        return items


def _title_key(card: dict[str, Any]) -> str | None:
    for k in ("tmdb_id", "key", "movie_id", "series_id", "plex_id", "title"):
        v = card.get(k)
        if v:
            return f"{k}:{str(v).casefold()}"
    return None
