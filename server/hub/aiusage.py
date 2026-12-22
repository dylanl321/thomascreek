"""Every AI feature on the hub, what each has cost this month, a switch for each, and one monthly limit.

A feature is anything that sends a request to a model. It registers once, at import time:

    from . import aiusage
    FEATURE = aiusage.register("taste", "Taste profile", "Learns what each person likes, once a night.",
                               area="watching")

Then every model call names it. Through the brain router (preferred) that is one argument; the router refuses the
call when the feature is switched off or the month's limit is reached (the feature takes its plain fallback), and
writes the cost to `ai_runs` under the feature's id:

    thought = await hub.brain.router.think(system=..., payload=..., schema=..., feature=FEATURE.id)

A feature that calls the Anthropic SDK itself asks first and records after:

    if aiusage.blocked(hub, FEATURE.id):
        return fallback()
    response = await client.messages.create(...)
    aiusage.record(hub, FEATURE.id, model=response.model, usage=response.usage, trigger="nightly")

The monthly limit counts every row in `ai_runs`, registered or not, the assistant included. Once spend reaches it,
every model call on the hub is refused until the 1st; admins are told at 80 % and at the limit, once each a month.
A cost that lands under a job name nobody registered still counts and shows on the AI page as its own line.

Nothing here sees a key or a prompt: it reads and writes counts and dollars only.
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.aiusage")

KV = "ai.settings"            # {"cap_usd": float | None, "off": [ids], "on": [ids]}
TOLD_KV = "ai.cap_told"       # {"80": "2026-12", "100": "2026-12"}
SPEND_CACHE_S = 20.0
WARN_AT = 0.8
AREAS = {"house": "House", "watching": "Watching", "family": "Family", "admin": "Admin", "brain": "House brain"}


@dataclass(frozen=True)
class Feature:
    id: str
    title: str
    about: str
    area: str = "house"
    jobs: tuple[str, ...] = ()        # ai_runs job names counted under this feature; () means just (id,)
    default_on: bool = True
    brain_job: bool = False           # a house-brain job: its switch is the brain's own job switch
    extra: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)

    @property
    def job_names(self) -> tuple[str, ...]:
        return self.jobs or (self.id,)


FEATURES: dict[str, Feature] = {}


def register(id: str, title: str, about: str, *, area: str = "house", jobs: tuple[str, ...] | list[str] = (),
             default_on: bool = True, brain_job: bool = False) -> Feature:
    """Add (or replace) a feature. Safe to call more than once with the same id."""
    f = Feature(id=id, title=title, about=about, area=area if area in AREAS else "house", jobs=tuple(jobs),
                default_on=default_on, brain_job=brain_job)
    FEATURES[id] = f
    return f


def feature_for_job(job: str) -> Feature | None:
    for f in FEATURES.values():
        if job in f.job_names:
            return f
    return None


# -- the features already on the hub (Dec 22 2026) ---------------------------------------------------------------------
register("assistant", "Ask Thomas Creek", "Answers questions and works the house by chat and voice.", area="house")
register("layout", "Home plan", "Orders each person's Home screen cards for the time of day.", area="house")
register("explore", "TV picks", "Personal rows and the hero on the TVs' Home.", area="watching")
register("tv_ask", "Ask on the TV", "Turns a spoken or typed TV search into titles.", area="watching")
register("tv_find", "Find something to watch", "Picks titles from a few answers.", area="watching",
         jobs=("tv_find", "tv_find_news"))
register("ambient", "Ambiance shelves", "Chooses the season's ambiance scenes on the TVs.", area="watching")
register("notify_sort", "Notification sorter", "Sorts new kinds of alerts into the right category.", area="house")
register("catalog_match", "Same-title matching", "Decides whether two provider copies are the same film or show.",
         area="watching")
register("rewatch", "Rewatch list", "Builds the list of shows families rewatch.", area="watching")
register("metrics_digest", "Weekly app digest", "Writes the plain summary of a week of app errors and use.",
         area="admin")
register("why_broken", "Why is this broken?", "Explains a broken service, TV, camera or download and offers a fix.",
         area="admin")


# -- settings ------------------------------------------------------------------------------------------------------
def _settings(h: "Hub") -> dict[str, Any]:
    raw = h.db.kv_get(KV)
    return raw if isinstance(raw, dict) else {}


def _save(h: "Hub", s: dict[str, Any]) -> None:
    h.db.kv_set(KV, s)
    _CACHE.pop(id(h), None)


def cap(h: "Hub") -> float | None:
    """The monthly limit in dollars: set on the AI page, else brain.monthly_cap_usd in the config, else none."""
    s = _settings(h)
    v = s["cap_usd"] if "cap_usd" in s else getattr(h.config.brain, "monthly_cap_usd", None)
    try:
        v = float(v) if v is not None else None
    except (TypeError, ValueError):
        return None
    return v if v and v > 0 else None


def set_cap(h: "Hub", usd: float | None) -> None:
    s = _settings(h)
    s["cap_usd"] = round(float(usd), 2) if usd and usd > 0 else None
    _save(h, s)
    told = h.db.kv_get(TOLD_KV)
    if isinstance(told, dict):   # a new limit may be told again
        h.db.kv_set(TOLD_KV, {})


def is_on(h: "Hub", fid: str) -> bool:
    f = FEATURES.get(fid)
    if f is not None and f.brain_job:
        brain = getattr(h, "brain", None)
        job = brain.jobs.get(fid) if brain is not None else None
        return bool(job and brain.settings(job).enabled)
    s = _settings(h)
    if fid in (s.get("off") or []):
        return False
    if fid in (s.get("on") or []):
        return True
    return f.default_on if f is not None else True


def set_on(h: "Hub", fid: str, on: bool) -> None:
    f = FEATURES.get(fid)
    if f is not None and f.brain_job:
        h.brain.set_job(fid, enabled=on)
        return
    s = _settings(h)
    off = [x for x in (s.get("off") or []) if x != fid]
    on_list = [x for x in (s.get("on") or []) if x != fid]
    (on_list if on else off).append(fid)
    s["off"], s["on"] = off, on_list
    _save(h, s)


# -- spend ---------------------------------------------------------------------------------------------------------
_CACHE: dict[int, tuple[float, float]] = {}


def month_start(h: "Hub", now: datetime | None = None) -> float:
    n = now or datetime.now()
    return n.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()


def month_spend(h: "Hub", fresh: bool = False) -> float:
    """Everything this month, every job. Cached a few seconds: it is asked before every model call."""
    now = time.time()
    hit = _CACHE.get(id(h))
    if hit and not fresh and now - hit[0] < SPEND_CACHE_S:
        return hit[1]
    row = h.db.one("SELECT COALESCE(SUM(cost_usd),0) AS c FROM ai_runs WHERE ts>=?", [month_start(h)])
    v = float((row or {}).get("c") or 0.0)
    _CACHE[id(h)] = (now, v)
    return v


def capped(h: "Hub") -> bool:
    c = cap(h)
    return bool(c) and month_spend(h) >= float(c)  # type: ignore[arg-type]


def blocked(h: "Hub", fid: str | None) -> str | None:
    """Why a model call may not go out now: "capped" (the month's limit is reached), "off" (switched off on the AI
    page), or None. Unregistered ids are on, but the limit still applies to them."""
    try:
        if capped(h):
            return "capped"
        if fid and not is_on(h, fid):
            return "off"
    except Exception as exc:  # noqa: BLE001  a broken settings row never takes AI down silently
        log.warning("ai gate check failed: %s", type(exc).__name__)
    return None


def _usage(usage: Any) -> dict[str, int]:
    if isinstance(usage, dict):
        g = usage.get
        return {"in": int(g("in", g("input_tokens", 0)) or 0), "out": int(g("out", g("output_tokens", 0)) or 0),
                "cached": int(g("cached", g("cache_read_input_tokens", 0)) or 0),
                "cache_write": int(g("cache_write", g("cache_creation_input_tokens", 0)) or 0)}
    return {"in": int(getattr(usage, "input_tokens", 0) or 0), "out": int(getattr(usage, "output_tokens", 0) or 0),
            "cached": int(getattr(usage, "cache_read_input_tokens", 0) or 0),
            "cache_write": int(getattr(usage, "cache_creation_input_tokens", 0) or 0)}


def record(h: "Hub", fid: str, *, model: str, usage: Any = None, cost_usd: float | None = None,
           trigger: str | None = None, latency_ms: int | None = None, outcome: str = "answered",
           extra_usd: float = 0.0) -> str | None:
    """Write one model call's cost to ai_runs under the feature. `usage` is the SDK's usage object or a dict."""
    from .brain.models import cost

    try:
        u = _usage(usage)
        model = str(model or "unknown")
        dollars = cost_usd if cost_usd is not None else cost(model, u["in"], u["out"], u["cached"], u["cache_write"])
        rid = h.brain.log_run(job=fid, trigger=trigger, model=model, tier="feature",
                              tokens_in=u["in"] + u["cache_write"], tokens_out=u["out"], tokens_cached=u["cached"],
                              cost_usd=float(dollars) + extra_usd, latency_ms=latency_ms, action="ai", outcome=outcome)
    except Exception as exc:  # noqa: BLE001
        log.info("ai cost log failed for %s: %s", fid, type(exc).__name__)
        return None
    after_spend(h)
    return rid


def after_spend(h: "Hub") -> None:
    """Called after a cost lands: refresh the cached total and tell admins at 80 % and at the limit."""
    _CACHE.pop(id(h), None)
    c = cap(h)
    if not c:
        return
    spent = month_spend(h, fresh=True)
    level = "100" if spent >= c else "80" if spent >= c * WARN_AT else None
    if level is None:
        return
    month = datetime.now().strftime("%Y-%m")
    told = h.db.kv_get(TOLD_KV)
    told = told if isinstance(told, dict) else {}
    if told.get(level) == month:
        return
    told[level] = month
    if level == "100":
        told["80"] = month
    h.db.kv_set(TOLD_KV, told)
    title = "AI stopped for the month" if level == "100" else "AI is at 80% of its monthly limit"
    body = (f"${spent:.2f} of ${c:.2f}. Every AI feature uses its plain fallback until the 1st. "
            "Raise the limit on the AI page to turn it back on." if level == "100" else
            f"${spent:.2f} of ${c:.2f} so far this month. At the limit every AI feature stops until the 1st.")
    notify = getattr(h, "notify", None)
    if notify is None:
        return
    import asyncio

    async def tell() -> None:
        try:
            await notify.send(title=title, body=body, cat="systems", level="fyi", roles=["admin"],
                              ref="thomascreek://hubweb?next=/admin/ai", group_key="ai.cap")
        except Exception as exc:  # noqa: BLE001
            log.info("ai cap notice failed: %s", type(exc).__name__)

    try:
        asyncio.get_running_loop().create_task(tell())
    except RuntimeError:
        pass


# -- the page ------------------------------------------------------------------------------------------------------
def suggest_cap(h: "Hub", now: datetime | None = None) -> dict[str, Any]:
    """A limit drawn from real use: 1.5 times the busiest of the last 30 days, last full month and this month's pace,
    rounded up to $5 (never under $5)."""
    n = now or datetime.now()
    start = month_start(h, n)
    t = n.timestamp()
    one = h.db.one
    last30 = float((one("SELECT COALESCE(SUM(cost_usd),0) AS c FROM ai_runs WHERE ts>=?", [t - 30 * 86400]) or {})
                   .get("c") or 0)
    prev_start = (n.replace(day=1) - _days(1)).replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
    last_month = float((one("SELECT COALESCE(SUM(cost_usd),0) AS c FROM ai_runs WHERE ts>=? AND ts<?",
                            [prev_start, start]) or {}).get("c") or 0)
    this_month = float((one("SELECT COALESCE(SUM(cost_usd),0) AS c FROM ai_runs WHERE ts>=?", [start]) or {})
                       .get("c") or 0)
    first = (one("SELECT MIN(ts) AS t FROM ai_runs") or {}).get("t")
    days_in = max((t - start) / 86400, 1.0)
    dim = _days_in_month(n)
    pace = this_month / days_in * dim
    busiest = max(last30, last_month, pace)
    usd = max(5.0, math.ceil(busiest * 1.5 / 5) * 5)
    days_seen = int((t - float(first)) / 86400) if first else 0
    why = (f"Last 30 days cost ${last30:.2f}; last month ${last_month:.2f}; this month is on pace for ${pace:.2f}. "
           f"${usd:.0f} leaves room for a busy month and still stops a runaway.")
    if days_seen < 7:
        why = "Under a week of AI use is on record, so this is a starting point. " + why
    return {"usd": usd, "last_30_days_usd": round(last30, 2), "last_month_usd": round(last_month, 2),
            "this_month_usd": round(this_month, 2), "pace_usd": round(pace, 2), "days_on_record": days_seen,
            "why": why}


def _days(n: int) -> Any:
    from datetime import timedelta

    return timedelta(days=n)


def _days_in_month(n: datetime) -> int:
    nxt = (n.replace(day=28) + _days(4)).replace(day=1)
    return (nxt - _days(1)).day


def register_brain_jobs(h: "Hub") -> None:
    """The house brain's jobs show on the AI page like any feature; their switch is the brain's job switch."""
    brain = getattr(h, "brain", None)
    for j in (brain.jobs.values() if brain is not None else []):
        if j.id not in FEATURES:
            register(j.id, j.title, j.about, area="brain", brain_job=True)


def summary(h: "Hub", now: datetime | None = None) -> dict[str, Any]:
    """The AI page: limit, month spend, and every feature with its switch and cost. Unregistered spend shows too."""
    register_brain_jobs(h)
    n = now or datetime.now()
    rows = h.db.all("SELECT job, COUNT(*) AS runs, COALESCE(SUM(cost_usd),0) AS cost, MAX(ts) AS last "
                    "FROM ai_runs WHERE ts>=? GROUP BY job", [month_start(h, n)])
    by_job = {r["job"]: r for r in rows}
    seen: set[str] = set()
    items = []
    for f in FEATURES.values():
        cost = runs = 0.0
        last = None
        for j in f.job_names:
            r = by_job.get(j)
            if r:
                seen.add(j)
                cost += float(r["cost"] or 0)
                runs += int(r["runs"] or 0)
                last = max(last or 0, float(r["last"] or 0)) or None
        items.append({"id": f.id, "title": f.title, "about": f.about, "area": f.area, "area_title": AREAS[f.area],
                      "on": is_on(h, f.id), "cost_usd": round(cost, 4), "runs": int(runs), "last_run": last,
                      "brain_job": f.brain_job})
    for j, r in by_job.items():
        if j not in seen:
            items.append({"id": j, "title": j.replace("_", " ").capitalize(), "about": "Not registered on the AI page "
                          "yet; its spend still counts toward the limit.", "area": "house", "area_title": "Other",
                          "on": True, "cost_usd": round(float(r["cost"] or 0), 4), "runs": int(r["runs"] or 0),
                          "last_run": r["last"], "brain_job": False, "unregistered": True})
    items.sort(key=lambda x: (-x["cost_usd"], x["title"]))
    spent = month_spend(h, fresh=True)
    c = cap(h)
    status = ("capped" if c and spent >= c else "warn" if c and spent >= c * WARN_AT else "on" if c else "no_cap")
    return {"month": n.strftime("%Y-%m"), "spend_usd": round(spent, 4), "cap_usd": c,
            "left_usd": round(max(c - spent, 0.0), 4) if c else None, "status": status,
            "ready": bool(h.vault.get(h.config.brain.key_secret)) if h.vault.has(h.config.brain.key_secret) else False,
            "suggested": suggest_cap(h, n), "features": items}
