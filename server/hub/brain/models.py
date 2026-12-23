"""Model routing for the house brain: cheap tier first, the smart tier only when the cheap one is unsure.

Every call asks for JSON that matches a schema (structured outputs), so a job never parses prose. The price
table turns token counts into dollars for the run log; prices are USD per million tokens.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

log = logging.getLogger("hub.brain")

# USD per million tokens: (input, output, cache read, cache write 5m). Haiku 5.5 doubles past 100k prompt tokens.
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
}
LONG_PROMPT = 100_000
LONG_PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-haiku-5-5": (0.50, 2.50, 0.05, 0.625),
}
UNKNOWN = PRICES["claude-sonnet-5-5"]  # an unlisted model is costed like Sonnet, so the log never under-reports


def price_of(model: str, prompt_tokens: int = 0) -> tuple[float, float, float, float]:
    base = re.sub(r"-\d{8}$", "", model or "")  # dated snapshots cost the same as their alias
    if prompt_tokens > LONG_PROMPT and base in LONG_PRICES:
        return LONG_PRICES[base]
    return PRICES.get(base, UNKNOWN)


def cost(model: str, tokens_in: int, tokens_out: int, cached: int = 0, cache_write: int = 0) -> float:
    """Dollars for one request. tokens_in is the uncached input; cached/cache_write are counted separately."""
    p_in, p_out, p_read, p_write = price_of(model, tokens_in + cached + cache_write)
    return round((tokens_in * p_in + tokens_out * p_out + cached * p_read + cache_write * p_write) / 1_000_000, 6)


@dataclass
class Completion:
    text: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    cached: int = 0
    cache_write: int = 0


class Provider(Protocol):
    async def complete(self, *, model: str, system: str, prompt: str, schema: dict[str, Any],
                       max_tokens: int, effort: str) -> Completion: ...


# The picture types Claude reads. A job that sends pictures passes them as (media type, bytes); the router hands
# them to the provider only then, so a provider without pictures (tests, another vendor) never sees the argument.
IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp", "image/gif")


def user_content(prompt: str, images: list[tuple[str, bytes]] | None) -> Any:
    """The user turn: plain text, or the pictures first and the text after them (what the model reads best)."""
    if not images:
        return prompt
    import base64

    blocks: list[dict[str, Any]] = [
        {"type": "image", "source": {"type": "base64", "media_type": mt, "data": base64.b64encode(data).decode()}}
        for mt, data in images]
    return blocks + [{"type": "text", "text": prompt}]


class NoKey(Exception):
    pass


class AnthropicProvider:
    """Claude through the same key as Ask Thomas Creek."""

    def __init__(self, hub: Any):
        self.hub = hub
        self._client: Any = None
        self._key: str | None = None

    def _anthropic(self) -> Any:
        key = self.hub.vault.get(self.hub.config.brain.key_secret)
        if not key:
            raise NoKey("no Claude API key on the hub")
        if self._client is None or self._key != str(key):
            import anthropic

            self._client = anthropic.AsyncAnthropic(api_key=str(key), max_retries=2, timeout=45)
            self._key = str(key)
        return self._client

    async def complete(self, *, model: str, system: str, prompt: str, schema: dict[str, Any],
                       max_tokens: int, effort: str, images: list[tuple[str, bytes]] | None = None) -> Completion:
        client = self._anthropic()
        resp = await client.messages.create(
            model=model, max_tokens=max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user_content(prompt, images)}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        )
        text = "".join(getattr(b, "text", "") or "" for b in resp.content if getattr(b, "type", "") == "text")
        u = getattr(resp, "usage", None)
        return Completion(
            text=text, model=getattr(resp, "model", None) or model,
            tokens_in=getattr(u, "input_tokens", 0) or 0, tokens_out=getattr(u, "output_tokens", 0) or 0,
            cached=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_write=getattr(u, "cache_creation_input_tokens", 0) or 0,
        )


WEB_SEARCH = "web_search_20260318"
WEB_SEARCH_USD = 0.01  # per search (USD 10 per 1,000)


class AnthropicResearch:
    """One answer the model writes after searching the web (the server-side web search tool): for jobs that must
    know what happened this week, not what the model learned in training. The answer is asked for as JSON in the
    text; structured outputs are left off because web search answers carry citations."""

    async def research(self, provider: "AnthropicProvider", *, model: str, system: str, prompt: str,
                       max_tokens: int, effort: str, max_uses: int) -> tuple[Completion, int]:
        client = provider._anthropic()
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        tools = [{"type": WEB_SEARCH, "name": "web_search", "max_uses": max_uses}]
        total = Completion(text="", model=model)
        searches = 0
        for _ in range(3):  # a long search can pause the turn; it carries on from where it stopped
            resp = await client.messages.create(
                model=model, max_tokens=max_tokens, system=system, messages=messages, tools=tools,
                output_config={"effort": effort},
            )
            u = getattr(resp, "usage", None)
            total.model = getattr(resp, "model", None) or model
            total.tokens_in += getattr(u, "input_tokens", 0) or 0
            total.tokens_out += getattr(u, "output_tokens", 0) or 0
            total.cached += getattr(u, "cache_read_input_tokens", 0) or 0
            total.cache_write += getattr(u, "cache_creation_input_tokens", 0) or 0
            stu = getattr(u, "server_tool_use", None)
            searches += int(getattr(stu, "web_search_requests", 0) or 0)
            total.text = "".join(getattr(b, "text", "") or "" for b in resp.content if getattr(b, "type", "") == "text")
            if getattr(resp, "stop_reason", None) != "pause_turn":
                break
            messages = messages + [{"role": "assistant", "content": resp.content}]
        return total, searches


@dataclass
class Thought:
    """What one job got back from the model(s), with everything the run log needs."""

    data: dict[str, Any] | None
    model: str | None = None
    tier: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    cached: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    escalated: bool = False
    error: str | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    def add(self, c: Completion, tier: str, ms: int) -> None:
        self.model, self.tier = c.model, tier
        self.tokens_in += c.tokens_in + c.cache_write
        self.tokens_out += c.tokens_out
        self.cached += c.cached
        dollars = cost(c.model, c.tokens_in, c.tokens_out, c.cached, c.cache_write)
        self.cost_usd = round(self.cost_usd + dollars, 6)
        self.latency_ms += ms
        self.calls.append({"model": c.model, "tier": tier, "in": c.tokens_in, "out": c.tokens_out,
                           "cached": c.cached, "cost_usd": dollars, "ms": ms})


def parse_json(text: str) -> dict[str, Any] | None:
    """The model's JSON. Structured outputs make this exact; the fallback copes with a stray code fence."""
    text = (text or "").strip()
    try:
        out = json.loads(text)
        return out if isinstance(out, dict) else None
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        out = json.loads(m.group(0))
        return out if isinstance(out, dict) else None
    except json.JSONDecodeError:
        return None


class Router:
    """cheap -> (unsure) -> smart. A provider swap is all a test needs."""

    def __init__(self, hub: Any, provider: Provider | None = None):
        self.hub = hub
        self.provider: Provider = provider or AnthropicProvider(hub)

    @property
    def cfg(self) -> Any:
        return self.hub.config.brain

    def model_for(self, tier: str) -> str:
        return self.cfg.smart_model if tier == "smart" else self.cfg.cheap_model

    async def think(self, *, system: str, payload: Any, schema: dict[str, Any], tier: str = "cheap",
                    escalate: bool = True, max_tokens: int = 1200,
                    images: list[tuple[str, bytes]] | None = None) -> Thought:
        """`images` are pictures the person chose to send (a flyer, a recipe page), read along with the payload."""
        prompt = payload if isinstance(payload, str) else json.dumps(payload, default=str, ensure_ascii=False)
        extra: dict[str, Any] = {"images": images} if images else {}
        t = Thought(data=None)
        tiers = [tier] + (["smart"] if escalate and tier == "cheap" else [])
        for i, tr in enumerate(tiers):
            start = time.monotonic()
            try:
                c = await self.provider.complete(model=self.model_for(tr), system=system, prompt=prompt,
                                                 schema=schema, max_tokens=max_tokens, effort=self.cfg.effort,
                                                 **extra)
            except NoKey as exc:
                t.error = str(exc)
                return t
            except Exception as exc:  # anthropic errors, network
                log.info("brain model call failed (%s): %s", tr, type(exc).__name__)
                t.error = f"{type(exc).__name__}"
                return t
            t.add(c, tr, int((time.monotonic() - start) * 1000))
            data = parse_json(c.text)
            if data is None:
                t.error = "model gave no JSON"
                continue
            t.data, t.error = data, None
            if not data.get("unsure") or i == len(tiers) - 1:
                break
            t.escalated = True
        return t

    async def research(self, *, system: str, prompt: str, tier: str = "cheap", max_uses: int = 4,
                       max_tokens: int = 4000) -> Thought:
        """Search the web, then answer as JSON. A provider without web search (tests, another vendor) answers
        with an error, and the job keeps what it had."""
        t = Thought(data=None)
        provider: Any = self.provider
        start = time.monotonic()
        try:
            if isinstance(provider, AnthropicProvider):
                c, searches = await AnthropicResearch().research(
                    provider, model=self.model_for(tier), system=system, prompt=prompt, max_tokens=max_tokens,
                    effort=self.cfg.effort, max_uses=max_uses)
            elif hasattr(provider, "research"):
                c, searches = await provider.research(model=self.model_for(tier), system=system, prompt=prompt,
                                                      max_tokens=max_tokens, effort=self.cfg.effort,
                                                      max_uses=max_uses)
            else:
                t.error = "no web search"
                return t
        except NoKey as exc:
            t.error = str(exc)
            return t
        except Exception as exc:  # noqa: BLE001  anthropic errors, network
            log.info("brain web search failed (%s): %s", tier, type(exc).__name__)
            t.error = type(exc).__name__
            return t
        t.add(c, tier, int((time.monotonic() - start) * 1000))
        t.cost_usd = round(t.cost_usd + searches * WEB_SEARCH_USD, 6)
        t.data = parse_json(c.text)
        if t.data is None:
            t.error = "model gave no JSON"
        return t
