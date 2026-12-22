"""One costed model call for a feature outside the brain's jobs (digests, notice roll-ups, routine suggestions).

It goes through the brain's router (cheap model first, the smart one if it says it's unsure) and lands in
`ai_runs` like every other model call, so the month's spend stays in one place. Returns None, never raises,
when the brain is off or paused, the key is missing, the month's cap is reached or the model fails: every
caller has a plain template to fall back on.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from . import Brain

log = logging.getLogger("hub.brain")

try:  # the hub's AI page (one switch and one monthly limit per feature); older hubs don't have it yet
    from .. import aiusage  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover
    aiusage = None


def register(fid: str, title: str, about: str, area: str = "house") -> str:
    """Show the feature on the AI page when the hub has one. Returns the id used as the ai_runs job."""
    if aiusage is not None:
        try:
            return str(aiusage.register(fid, title, about, area=area).id)
        except Exception:  # noqa: BLE001
            pass
    return fid


async def word(brain: "Brain", *, job: str, trigger: str, system: str, payload: dict[str, Any],
               schema: dict[str, Any], tier: str = "cheap", max_tokens: int = 700) -> dict[str, Any] | None:
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:16]
    summary = json.dumps(payload, default=str, ensure_ascii=False)[:600]
    why = None
    if not brain.on:
        why = "off"
    elif not brain.has_key():
        why = "no_key"
    elif brain.capped():
        why = "capped"
    if why:
        brain.log_run(job=job, trigger=trigger, input_summary=summary, input_hash=digest, model="template",
                      decision={"fallback": why}, action="suggest", outcome="template")
        return None
    try:
        extra: dict[str, Any] = {"feature": job, "record": False} if aiusage is not None else {}
        thought = await brain.router.think(system=system, payload=payload, schema=schema, tier=tier,
                                           max_tokens=max_tokens, **extra)
    except Exception as exc:  # noqa: BLE001
        log.info("%s wording failed: %s", job, type(exc).__name__)
        return None
    data = thought.data if isinstance(thought.data, dict) else None
    if data is None and thought.error in ("off", "capped") and not thought.model:
        brain.log_run(job=job, trigger=trigger, input_summary=summary, input_hash=digest, model="template",
                      decision={"fallback": thought.error}, action="suggest", outcome="template")
        return None
    brain.log_run(job=job, trigger=trigger, input_summary=summary, input_hash=digest,
                  model=thought.model or "template", tier=thought.tier, tokens_in=thought.tokens_in,
                  tokens_out=thought.tokens_out, tokens_cached=thought.cached, cost_usd=thought.cost_usd,
                  latency_ms=thought.latency_ms,
                  decision={"words": data, **({"fallback": thought.error} if thought.error else {})},
                  action="suggest", outcome="worded" if data else "template")
    return data
