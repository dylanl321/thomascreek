"""Family life from a photo, and a week of dinners from the family's own recipes.

Reading a photo: a school flyer, a handwritten list, a fridge note or a cookbook page becomes a draft of calendar
events, chores, shopping items or a recipe. Nothing is saved here. The phone shows the draft, the person fixes
and unticks what's wrong, and the phone saves what is left through the routes that already check who may change
the board, the list and the recipes (`/v1/family/items`, `/v1/shopping/...`, `/v1/meals/recipes`).

Only a picture the person took or picked is sent, once, and it is never kept or logged: the run log has the kind
of photo and what came out, not the picture or its words. The phone also reads the text on the device (Vision)
and sends it along, so with no Claude key, the brain paused or the month's cap reached, a plain reading of that
text still gives a draft (AGENTS.md rule 4).

Planning dinners: the model picks a dinner for each empty night from the Mealie library (not made lately,
favorites now and then, quick ones on busy evenings from the family calendar, no two alike in a row) and says why
in a few words. The plain fallback is the old Fill the week order. The person swaps nights and then saves, which
fills the plan and, if they ask, the shopping list.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import date, datetime, timedelta
from typing import Any

from .feasts import is_dinner, sections_of
from .kitchen import oven_plan, parse_recipe_text

log = logging.getLogger("hub.familyread")

JOB = "family_read"
PLAN_JOB = "meal_ideas"

# The hub's AI page (switch and month cost per feature, one monthly limit), where that module exists. The run log
# rows below carry these ids as their job, so the page counts them under the right name.
try:
    from . import aiusage  # type: ignore[attr-defined]
except ImportError:  # an older hub: the brain's own cap still applies
    aiusage = None  # type: ignore[assignment]
if aiusage is not None:
    aiusage.register(JOB, "Read a photo", "Turns a flyer, a list or a recipe page into events, chores, "
                     "shopping or a recipe to check.", area="family")
    aiusage.register(PLAN_JOB, "Plan our dinners", "Picks a week of dinners from the family's recipes.",
                     area="family")
MAX_IMAGE_BYTES = 5_000_000          # Claude's own limit for one picture; the phone sends ~1600 px JPEGs
MAX_TEXT = 12_000
READ_TIMEOUT_S = 40.0
PLAN_TIMEOUT_S = 25.0
READS_PER_HOUR = 30                  # per person: a photo costs a cent or two, a loop must not cost more
HINTS = ("auto", "board", "shopping", "recipe")
EVENT_KINDS = ("activity", "schedule", "alert")
REPEATS = ("once", "daily", "weekdays", "weekends", "weekly")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
LIMITS = {"events": 25, "chores": 20, "shopping": 60}

_reads: dict[str, list[float]] = {}


def allowed(who: str, now: float | None = None) -> bool:
    """At most READS_PER_HOUR photo readings an hour for one person (memory only; a restart forgets)."""
    now = time.time() if now is None else now
    recent = [t for t in _reads.get(who, []) if now - t < 3600]
    if len(recent) >= READS_PER_HOUR:
        _reads[who] = recent
        return False
    _reads[who] = recent + [now]
    return True


def ai_ready(h: Any, feature: str | None = None) -> str | None:
    """Why the model can't be asked right now, or None when it can."""
    if aiusage is not None and feature:
        why = aiusage.blocked(h, feature)
        if why == "off":
            return "This is switched off on the hub's AI page"
        if why == "capped":
            return "This month's AI budget is used up"
    brain = getattr(h, "brain", None)
    if brain is None or not brain.cfg.enabled:
        return "The house brain is off"
    if not brain.has_key():
        return "No Claude key on the hub"
    if brain.paused:
        return "The house brain is paused"
    if brain.capped():
        return "This month's AI budget is used up"
    return None


# ---- reading a photo -------------------------------------------------------------------------------------------

READ_SYSTEM = """You read one photo for a family's home app and turn it into a draft the family checks before \
anything is saved. The photo may be a school or club flyer, a party invitation, a sports schedule, a handwritten \
to-do or chore list, a shopping list, a fridge note, a receipt or a cookbook page.

Put each thing in the right list:
- events: things that happen at a time (a game, a field trip, picture day, a party, an appointment, a deadline \
like "forms due"). date is YYYY-MM-DD. Work out the year from today's date: a date without a year is the next \
one on or after today, unless the photo says otherwise. time is HH:MM 24-hour, or empty for all day. kind is \
"alert" for a deadline or reminder, "schedule" for something that repeats (practice every Tuesday), otherwise \
"activity". notes: one short line with the place, what to bring or wear, or the cost, only if the photo says.
- chores: jobs someone in the family does at home (empty the dishwasher, feed the cat). repeat is once, daily, \
weekdays, weekends or weekly; weekdays lists days for weekly. points only if the photo gives them.
- shopping: things to buy, one per item, quantity first if written ("2 gal milk"). From a recipe page, leave \
shopping empty: the recipe's ingredients already carry them.
- recipe: only for a recipe. Title, ingredients one per line as written, steps one per line, servings and \
times as written, a few tags (cuisine, main ingredient, quick).

people: only names from the family list, when the photo or its wording clearly means that person (a flyer for \
"2nd grade" is for the child in 2nd grade only if the family list says so; otherwise leave people empty). Never \
invent a person, a date, a time or an item that isn't in the photo. Leave out ads, logos, phone numbers and \
small print. When a word is hard to read, give your best reading and add it to unsure_words.

summary: one short sentence of what the photo is ("Lincoln Elementary December newsletter, 4 dates"). kind: \
board, shopping, recipe or mixed. If the photo has nothing to add, return empty lists and say so in summary."""

_STR = {"type": "string"}
_STRS = {"type": "array", "items": {"type": "string"}}

READ_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["board", "shopping", "recipe", "mixed"]},
        "summary": _STR,
        "events": {"type": "array", "items": {"type": "object", "properties": {
            "title": _STR, "date": _STR, "end_date": _STR, "time": _STR,
            "kind": {"type": "string", "enum": list(EVENT_KINDS)}, "people": _STRS, "notes": _STR},
            "required": ["title", "date", "time", "kind", "people", "notes"], "additionalProperties": False}},
        "chores": {"type": "array", "items": {"type": "object", "properties": {
            "title": _STR, "people": _STRS, "repeat": {"type": "string", "enum": list(REPEATS)},
            "weekdays": _STRS, "points": {"type": "integer"}, "notes": _STR},
            "required": ["title", "people", "repeat", "weekdays", "points", "notes"], "additionalProperties": False}},
        "shopping": _STRS,
        "recipe": {"anyOf": [{"type": "null"}, {"type": "object", "properties": {
            "title": _STR, "description": _STR, "servings": _STR, "prep_time": _STR, "cook_time": _STR,
            "total_time": _STR, "ingredients": _STRS, "steps": _STRS, "tags": _STRS},
            "required": ["title", "description", "servings", "prep_time", "cook_time", "total_time",
                         "ingredients", "steps", "tags"], "additionalProperties": False}]},
        "unsure_words": _STRS,
        "unsure": {"type": "boolean"},
    },
    "required": ["kind", "summary", "events", "chores", "shopping", "recipe", "unsure_words", "unsure"],
    "additionalProperties": False,
}


def _clean(v: Any, n: int) -> str:
    return " ".join(str(v or "").split())[:n]


def _day(v: Any, today: date) -> str | None:
    """A real date not long gone and not years away."""
    try:
        d = date.fromisoformat(str(v or "")[:10])
    except ValueError:
        return None
    if d < today - timedelta(days=7) or d > today + timedelta(days=400):
        return None
    return d.isoformat()


def _clock(v: Any) -> str | None:
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(v or ""))
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def _people(names: Any, family: dict[str, str]) -> list[str]:
    """Only people the hub knows, by their hub name; anything else is dropped rather than guessed."""
    out: list[str] = []
    for n in names or []:
        key = str(n or "").strip().lower()
        hit = family.get(key) or family.get(key.split(" ")[0] if key else "")
        if hit and hit not in out:
            out.append(hit)
    return out


def _family(h: Any) -> dict[str, str]:
    """lower-case full and first name -> the hub's name for that person."""
    out: dict[str, str] = {}
    for p in h.db.people():
        name = str(p.get("name") or "").strip()
        if not name or p.get("role") == "guest":
            continue
        out.setdefault(name.lower(), name)
        out.setdefault(name.split(" ")[0].lower(), name)
    return out


def shape_draft(data: dict[str, Any], *, today: date, family: dict[str, str]) -> dict[str, Any]:
    """The model's answer, checked: real dates and times, known people, sane lengths. Lines that fail are dropped."""
    events = []
    for e in data.get("events") or []:
        if not isinstance(e, dict):
            continue
        title, day = _clean(e.get("title"), 120), _day(e.get("date"), today)
        if not title or not day:
            continue
        ev: dict[str, Any] = {"title": title, "date": day, "kind": e.get("kind") if e.get("kind") in EVENT_KINDS
                              else "activity", "people": _people(e.get("people"), family)}
        end = _day(e.get("end_date"), today)
        if end and end > day:
            ev["end_date"] = end
        if t := _clock(e.get("time")):
            ev["time"] = t
        if notes := _clean(e.get("notes"), 300):
            ev["notes"] = notes
        events.append(ev)
    chores = []
    for c in data.get("chores") or []:
        if not isinstance(c, dict) or not (title := _clean(c.get("title"), 120)):
            continue
        repeat = c.get("repeat") if c.get("repeat") in REPEATS else "once"
        ch: dict[str, Any] = {"title": title, "repeat": repeat, "people": _people(c.get("people"), family)}
        days = [d for d in (str(x).lower() for x in c.get("weekdays") or []) if d in WEEKDAYS]
        if repeat == "weekly" and days:
            ch["weekdays"] = days
        pts = c.get("points")
        if isinstance(pts, int) and not isinstance(pts, bool) and 0 < pts <= 100:
            ch["points"] = pts
        if notes := _clean(c.get("notes"), 300):
            ch["notes"] = notes
        chores.append(ch)
    shopping: list[str] = []
    for s in data.get("shopping") or []:
        item = _clean(s, 120)
        if item and item.lower() not in {x.lower() for x in shopping}:
            shopping.append(item)
    recipe: dict[str, Any] | None = None
    r = data.get("recipe")
    if isinstance(r, dict) and _clean(r.get("title"), 200):
        steps = [x for x in (_clean(s, 1000) for s in r.get("steps") or []) if x][:80]
        rec: dict[str, Any] = {
            "title": _clean(r.get("title"), 200),
            "ingredients": [x for x in (_clean(i, 200) for i in r.get("ingredients") or []) if x][:150],
            "steps": steps, "tags": [x for x in (_clean(t, 40) for t in r.get("tags") or []) if x][:8]}
        for k, n in (("description", 600), ("servings", 40), ("prep_time", 40), ("cook_time", 40),
                     ("total_time", 40)):
            if v := _clean(r.get(k), n):
                rec[k] = v
        rec["oven"] = oven_plan(steps, rec.get("cook_time"), rec["title"])
        recipe = rec
    return {"summary": _clean(data.get("summary"), 160), "events": events[:LIMITS["events"]],
            "chores": chores[:LIMITS["chores"]], "shopping": shopping[:LIMITS["shopping"]], "recipe": recipe,
            "unsure_words": [x for x in (_clean(w, 40) for w in data.get("unsure_words") or []) if x][:12]}


# The plain reading, for when the model can't be asked: the phone's own text, split by the hint.
_BULLET = re.compile(r"^\s*(?:[•\-\*·▢□☐✓✔]|\[\s?[xX ]?\s?\]|\d{1,2}[\.\)])\s*")
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                        "dec"), 1)}
_MONTH_DAY = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b",
                        re.I)
_SLASH_DAY = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b")
_TIME = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)", re.I)


def _next(today: date, month: int, day: int, year: int | None = None) -> date | None:
    try:
        if year:
            return date(year if year > 99 else 2000 + year, month, day)
        d = date(today.year, month, day)
        return d if d >= today - timedelta(days=7) else date(today.year + 1, month, day)
    except ValueError:
        return None


def _find_date(line: str, today: date) -> tuple[date | None, str]:
    m = _MONTH_DAY.search(line)
    if m:
        return _next(today, _MONTHS[m.group(1).lower()[:3]], int(m.group(2))), line[:m.start()] + line[m.end():]
    m = _SLASH_DAY.search(line)
    if m and int(m.group(1)) <= 12:
        y = int(m.group(3)) if m.group(3) else None
        return _next(today, int(m.group(1)), int(m.group(2)), y), line[:m.start()] + line[m.end():]
    return None, line


def plain_draft(text: str, hint: str, today: date) -> dict[str, Any]:
    """Lines into a draft without the model: a recipe, shopping lines, or dated lines as events and the rest as
    chores. It reads less than the model, so the phone says it's a plain reading."""
    text = (text or "")[:MAX_TEXT]
    empty: dict[str, Any] = {"summary": "", "events": [], "chores": [], "shopping": [], "recipe": None,
                             "unsure_words": []}
    if hint == "recipe":
        r = parse_recipe_text(text)
        return {**empty, "summary": "Read on the phone", "recipe": r if (r["ingredients"] or r["steps"]) else None}
    lines = [_BULLET.sub("", ln).strip(" :-") for ln in text.replace("\r", "").split("\n")]
    lines = [ln for ln in lines if 1 < len(ln) <= 120]
    if hint == "shopping":
        return {**empty, "summary": "Read on the phone", "shopping": list(dict.fromkeys(lines))[:LIMITS["shopping"]]}
    events, chores = [], []
    for ln in lines:
        d, rest = _find_date(ln, today)
        if d and today - timedelta(days=7) <= d <= today + timedelta(days=400):
            ev: dict[str, Any] = {"title": _clean(_TIME.sub("", rest).strip(" ,:-–—"), 120) or "Event",
                                  "date": d.isoformat(), "kind": "activity", "people": []}
            if t := _TIME.search(ln):
                hour = int(t.group(1)) % 12 + (12 if t.group(3).lower().startswith("p") else 0)
                ev["time"] = f"{hour:02d}:{t.group(2) or '00'}"
            events.append(ev)
        elif len(ln.split()) <= 8:
            chores.append({"title": ln, "repeat": "once", "people": []})
    return {**empty, "summary": "Read on the phone", "events": events[:LIMITS["events"]],
            "chores": chores[:LIMITS["chores"]]}


async def read_photo(h: Any, *, image: bytes | None, media_type: str, text: str, hint: str, who: str | None,
                     today: date) -> dict[str, Any]:
    """The draft for one photo: the model's reading when it can be asked, else the plain reading of the text."""
    hint = hint if hint in HINTS else "auto"
    family = _family(h)
    why_not = ai_ready(h, JOB) if image else "No picture"
    if why_not is None and image:
        payload = {"today": f"{today.isoformat()} ({today.strftime('%A')})",
                   "family": [{"name": name, "role": next((p.get("role") for p in h.db.people()
                                                          if p.get("name") == name), None)}
                              for name in dict.fromkeys(family.values())],
                   "the person expects": {"auto": "anything", "board": "calendar events or chores",
                                          "shopping": "a shopping list", "recipe": "a recipe"}[hint]}
        if text:
            payload["text the phone read (may have mistakes)"] = text[:MAX_TEXT]
        thought = None
        try:
            thought = await asyncio.wait_for(h.brain.router.think(
                system=READ_SYSTEM, payload=payload, schema=READ_SCHEMA, tier="cheap", escalate=True,
                max_tokens=4000, images=[(media_type, image)]), READ_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001  timeouts and anything else: the plain reading stands in
            log.warning("photo read failed: %s", type(exc).__name__)
            why_not = "The reading took too long"
        if thought is not None:
            data = thought.data if isinstance(thought.data, dict) else None
            draft = shape_draft(data, today=today, family=family) if data else None
            _log(h, JOB, f"photo:{hint}:{who or '-'}", thought, outcome="drafted" if draft else "fallback",
                 decision=_counts(draft) if draft else {"fallback": thought.error})
            if draft is not None:
                return {"by": "ai", "kind": _kind(draft), **draft}
            why_not = "The reading didn't work this time"
    draft = plain_draft(text, hint if hint != "auto" else "board", today)
    return {"by": "plain", "kind": _kind(draft), "note": f"{why_not}, so this is the phone's plain reading.",
            **draft}


def _kind(d: dict[str, Any]) -> str:
    have = [k for k in ("events", "chores", "shopping") if d.get(k)] + (["recipe"] if d.get("recipe") else [])
    if not have:
        return "empty"
    if have == ["recipe"]:
        return "recipe"
    if have == ["shopping"]:
        return "shopping"
    return "board" if "shopping" not in have and "recipe" not in have else "mixed"


def _counts(d: dict[str, Any]) -> dict[str, int]:
    return {"events": len(d["events"]), "chores": len(d["chores"]), "shopping": len(d["shopping"]),
            "recipe": int(bool(d["recipe"]))}


def trim_for(d: dict[str, Any], may: dict[str, bool]) -> dict[str, Any]:
    """Only what this person may save: events and recipes need family.edit, chores chores.manage, shopping
    shopping.add. A child photographing a list gets the shopping part."""
    out = dict(d)
    if not may.get("events"):
        out["events"] = []
    if not may.get("chores"):
        out["chores"] = []
    if not may.get("shopping"):
        out["shopping"] = []
    if not may.get("recipe"):
        out["recipe"] = None
    out["kind"] = _kind(out) if out.get("kind") != "empty" else "empty"
    out["may"] = may
    return out


def _log(h: Any, job: str, trigger: str, thought: Any, *, outcome: str, decision: Any) -> None:
    try:
        h.brain.log_run(job=job, trigger=trigger, input_summary=trigger, input_hash=None,
                        model=thought.model or "template", tier=thought.tier, tokens_in=thought.tokens_in,
                        tokens_out=thought.tokens_out, tokens_cached=thought.cached, cost_usd=thought.cost_usd,
                        latency_ms=thought.latency_ms, decision=decision, action="draft", outcome=outcome)
        if aiusage is not None and thought.cost_usd:
            aiusage.after_spend(h)
    except Exception:  # noqa: BLE001  the log is not worth the answer
        pass


# ---- a week of dinners -----------------------------------------------------------------------------------------

PLAN_SYSTEM = """You plan a family's dinners from their own recipe box. For each night in "nights", pick one \
recipe by its number n from "recipes". Rules, in order:
1. Never pick the same recipe twice, and don't serve the same main ingredient or cuisine two nights running.
2. A night marked busy (practice, a game, a late meeting) gets a quick recipe: total time 40 minutes or less, or \
one marked quick or slow cooker. If none fit, pick the shortest.
3. Prefer recipes not made for a long time and ones never made; put a favorite in about twice a week.
4. Weekends can take longer recipes. Follow the family's note if there is one ("no fish", "something new").
5. This is a family with young children: lean towards things kids eat.
why: at most 8 words, plain and specific to that night ("Quick before soccer", "Not made since October", "A \
favorite for Friday"). Return every night once."""

PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"picks": {"type": "array", "items": {"type": "object", "properties": {
        "date": _STR, "n": {"type": "integer"}, "why": _STR}, "required": ["date", "n", "why"],
        "additionalProperties": False}}, "unsure": {"type": "boolean"}},
    "required": ["picks", "unsure"], "additionalProperties": False,
}

QUICK_TAGS = ("quick", "easy", "weeknight", "slow cooker", "crockpot", "instant pot", "30 minute", "sheet pan")


def minutes(v: Any) -> int | None:
    """Mealie's time text ("1 hour 15 minutes", "45 min", "PT30M") in minutes."""
    s = str(v or "").lower()
    if not s:
        return None
    m = re.match(r"^pt(?:(\d+)h)?(?:(\d+)m)?", s)
    if m and (m.group(1) or m.group(2)):
        return int(m.group(1) or 0) * 60 + int(m.group(2) or 0)
    h = re.search(r"(\d+(?:\.\d+)?)\s*(?:h|hour|hr)", s)
    mins = re.search(r"(\d+)\s*(?:m|min)", s)
    total = (float(h.group(1)) * 60 if h else 0) + (int(mins.group(1)) if mins else 0)
    if not total and (bare := re.match(r"^\s*(\d+)\s*$", s)):
        total = int(bare.group(1))
    return int(total) or None


def _age_days(last: Any, now: datetime) -> int | None:
    if not last:
        return None
    try:
        return max(0, (now - datetime.fromisoformat(str(last)[:19])).days)
    except ValueError:
        return None


def busy_evenings(cal: Any, days: list[str]) -> dict[str, list[str]]:
    """Per night, what's on the family calendar from 3 pm on (titles only): those nights want a quick dinner."""
    out: dict[str, list[str]] = {}
    events = cal.get("events") if isinstance(cal, dict) else None
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        start = str(ev.get("start") or ev.get("date") or "")
        day = start[:10]
        if day not in days:
            continue
        hm = start[11:16] if len(start) >= 16 else str(ev.get("time") or "")
        if not hm or ev.get("all_day"):
            continue
        try:
            if int(hm[:2]) < 15:
                continue
        except ValueError:
            continue
        title = _clean(ev.get("title") or ev.get("summary"), 50)
        if title:
            out.setdefault(day, []).append(f"{hm} {title}")
    return out


def plain_picks(pool: list[dict[str, Any]], nights: list[str], busy: dict[str, list[str]],
                now: datetime) -> list[dict[str, Any]]:
    """The fallback: longest since made first, favorites nudged up, the quickest ones kept for busy nights."""
    def score(r: dict[str, Any]) -> float:
        age = _age_days(r.get("last_made"), now)
        return min(age if age is not None else 60, 90) + (20 if r.get("favorite") else 0)

    ranked = sorted(pool, key=score, reverse=True)
    out: list[dict[str, Any]] = []
    used: set[str] = set()
    for night in nights:
        left = [r for r in ranked if r["slug"] not in used]
        if not left:
            break
        pick = left[0]
        why = "A favorite" if pick.get("favorite") else "Not made in a while"
        if busy.get(night):
            quick = [r for r in left if (minutes(r.get("total_time")) or 999) <= 40 or _is_quick(r)]
            if quick:
                pick, why = quick[0], "Quick on a busy night"
        used.add(pick["slug"])
        out.append({"date": night, "recipe": pick, "why": why})
    return out


def _is_quick(r: dict[str, Any]) -> bool:
    tags = " ".join(str(t).lower() for t in r.get("tags") or [])
    return any(q in tags for q in QUICK_TAGS)


def _brief(r: dict[str, Any], n: int, now: datetime) -> dict[str, Any]:
    out: dict[str, Any] = {"n": n, "title": r.get("title")}
    if tags := [str(t) for t in r.get("tags") or [] if str(t).lower() != "favorite"][:5]:
        out["tags"] = tags
    if (m := minutes(r.get("total_time"))) is not None:
        out["minutes"] = m
    age = _age_days(r.get("last_made"), now)
    out["last_made"] = f"{age} days ago" if age is not None else "never"
    if r.get("favorite"):
        out["favorite"] = True
    return out


def night_out(d: str, r: dict[str, Any], why: str) -> dict[str, Any]:
    return {"date": d, "slug": r.get("slug"), "title": r.get("title"), "image_url": r.get("image_url"),
            "total_time": r.get("total_time"), "why": why}


async def week_ideas(h: Any, *, library: list[dict[str, Any]], nights: list[str], planned: set[str],
                     cal: Any, note: str, who: str | None, now: datetime) -> dict[str, Any]:
    """A dinner for each night in `nights`, from the library's dinners not already planned this week."""
    pool = [r for r in library if r.get("slug") and r["slug"] not in planned
            and is_dinner(r.get("sections") or sections_of([], r.get("tags") or []))]
    busy = busy_evenings(cal, nights)
    if not nights or not pool:
        return {"by": "plain", "nights": [], "note": "Add a few dinner recipes first" if not pool else None}
    why_not = ai_ready(h, PLAN_JOB)
    if why_not is None:
        # The freshest-feeling 80 go to the model (enough to vary, small enough to stay cheap and quick).
        cand = sorted(pool, key=lambda r: (-(_age_days(r.get("last_made"), now) or 120), r.get("title") or ""))[:80]
        payload: dict[str, Any] = {
            "today": now.strftime("%A %d %B %Y"),
            "nights": [{"date": d, "day": date.fromisoformat(d).strftime("%A"),
                        **({"busy": busy[d]} if busy.get(d) else {})} for d in nights],
            "recipes": [_brief(r, i, now) for i, r in enumerate(cand)]}
        if note:
            payload["family's note"] = note[:200]
        thought = None
        try:
            thought = await asyncio.wait_for(h.brain.router.think(
                system=PLAN_SYSTEM, payload=payload, schema=PLAN_SCHEMA, tier="cheap", escalate=False,
                max_tokens=1200), PLAN_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001
            log.warning("meal ideas failed: %s", type(exc).__name__)
            why_not = "The planner took too long"
        if thought is not None:
            picks: dict[str, dict[str, Any]] = {}
            used: set[int] = set()
            for p in (thought.data or {}).get("picks") or []:
                n, d = p.get("n") if isinstance(p, dict) else None, p.get("date") if isinstance(p, dict) else None
                if (not isinstance(n, int) or isinstance(n, bool) or not 0 <= n < len(cand) or n in used
                        or d not in nights or d in picks):
                    continue
                used.add(n)
                picks[d] = night_out(d, cand[n], _clean(p.get("why"), 60) or "From your recipes")
            # A night the model skipped gets the plain pick, so the week is always whole.
            if len(picks) < len(nights):
                rest = [r for i, r in enumerate(cand) if i not in used] + [r for r in pool if r not in cand]
                for f in plain_picks(rest, [d for d in nights if d not in picks], busy, now):
                    picks[f["date"]] = night_out(f["date"], f["recipe"], f["why"])
            _log(h, PLAN_JOB, f"plan:{who or '-'}", thought, outcome="suggested" if used else "fallback",
                 decision={"nights": len(nights), "ai": len(used), **({"fallback": thought.error}
                                                                     if thought.error else {})})
            if used:
                return {"by": "ai", "nights": [picks[d] for d in nights if d in picks], "busy": busy}
            why_not = "The planner didn't answer this time"
    out = [night_out(f["date"], f["recipe"], f["why"]) for f in plain_picks(pool, nights, busy, now)]
    return {"by": "plain", "nights": out, "busy": busy, "note": f"{why_not}, so these are plain picks."}
