"""Ask Thomas Creek: the chat and voice assistant.

The model never gets more power than the person asking. Every tool runs as a
real request to this hub with the caller's own token, so the same role checks,
Face ID tiers and logging apply as when they tap a button:

- `house` lists the rooms and devices this person can see (from the snapshot).
- `act` posts to /v1/actions.
- `hub_get` / `hub_change` call an allow-listed set of the hub's own endpoints.

A 428 (Face ID needed) or any delete is not carried out: it comes back to the
app as a confirm card, and the app sends the same request itself after the
person confirms. A 403 comes back as "not allowed" (with ask_parent for kids).
"""

from __future__ import annotations

import base64
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from .askscreens import Screens
from .policy import Subject

log = logging.getLogger("hub.assistant")

CONV_IDLE_S = 20 * 60
MAX_TURNS = 24  # user turns kept in one conversation before it starts fresh
RESULT_CHARS = 20000
MAX_IMAGE_BYTES = 3_500_000
NO_PICTURE = "You did not see this camera: don't describe what might be there, just say you couldn't get a picture."  # the API takes up to 5 MB per image
RATE_WINDOW_S = 600
RATE_MAX = 40

# Never reachable from the assistant: sign-in, keys, raw media/camera bytes, device plumbing.
DENY = re.compile(
    r"^/v1/(admin|auth|enroll|hello|ping|events|assistant|vpn|push|devices/(push|prefs|activity)|app/)"
    r"|/(stream|hls|file|mjpeg|webrtc|player|pass)(/|$)|\.(jpg|png|mp4)$|/(art|image|assets|player-art|picture)(/|$)"
)
# Changes to shared family records wait for a tap on Confirm, like deletes: chores and calendar
# events, trip plans (reads of TREK's tools excepted), people and phones.
ASK_FIRST = re.compile(r"^/v1/(family/items|trip-tools/(?!(list|get|search)_)|people|devices/[^/]+/(assign|revoke))")

# binary_sensor device classes the assistant can read, and how to say on / off.
SENSOR_WORDS: dict[str, tuple[str, str]] = {
    "door": ("open", "closed"), "window": ("open", "closed"), "opening": ("open", "closed"),
    "garage_door": ("open", "closed"), "motion": ("motion", "clear"), "occupancy": ("occupied", "clear"),
    "presence": ("present", "away"), "moisture": ("wet", "dry"), "smoke": ("smoke", "clear"),
    "gas": ("gas", "clear"), "carbon_monoxide": ("CO detected", "clear"), "safety": ("unsafe", "safe"),
    "problem": ("problem", "ok"), "vibration": ("vibration", "still"), "sound": ("sound", "quiet"),
}

# Catalog sections hidden from people without the matching capability (the endpoints refuse anyway).
TAG_CAPS: dict[str, tuple[str, ...]] = {
    "cameras": ("cameras",), "network": ("network.manage", "network.ask"),
    "network activity": ("network.manage",), "people": ("people",),
    "trips": ("trips.view",), "recipes": ("family.view", "shopping.add"), "kitchen": ("appliances",),
    "holiday lights": ("holiday.full", "holiday.looks", "holiday.pick"),
}

MD_LINK = re.compile(r"\[([^\]]{1,80})\]\((thomascreek://[^)\s]+)\)")
MAX_LINKS = 6

SYSTEM = """You are Thomas Creek, the assistant inside the family's home app. People talk to you by voice or quick chat to control and check on the house and to change things in the app: lights, climate, doors, TVs and speakers, cameras, chores and rewards, calendar, meals and recipes, shopping lists, media requests, trips, the kids' internet time, alerts and settings.

How to work:
- You act as the person asking. Each tool call goes through the house's own permission checks, so try what they ask; if the hub says no, tell them plainly in one short sentence. Never look for a way around a refusal.
- For a child, a refused ask can usually become a request to a parent (POST /v1/requests). Offer that, or just do it when they clearly want it ("can I have more iPad time").
- When the hub says Face ID is needed, the app will show a confirm card. Say in a few words what will happen once they confirm, and never say it is done.
- Deletes, and adding or changing chores, calendar events, trips, people or phones, wait for the person to tap Confirm. Same rule: say what will happen once they confirm, never that it is done.
- Find exact ids with `house` (devices, rooms, scenes, modes) or a search endpoint before acting. Do several independent things in parallel.
- Replies are often read aloud: one or two short sentences, plain words, no lists or markdown unless they asked for detail. Use the room and device names people use. Times in the house's time zone.
- If something is ambiguous and getting it wrong matters (which door, which kid), ask one short question. Otherwise pick the obvious reading and do it.
- Chores, routines and family calendar events live on the family board: list, add, change or remove them with /v1/family/items. To change a trip, read GET /v1/trip-tools for TREK's planning tools and their inputs, then POST /v1/trip-tools/{name} with {"arguments": {...}} (removals use DELETE).
- Use `look` to see a camera when the question is about what is there right now. Describe only what a picture you actually received shows. If `look` gives an error, or you didn't call it, say you couldn't see that camera: never guess or invent what a camera shows.
- "This", "that" and "here" usually mean what is on the person's screen (given with who is asking). \
Use the ids given there.
- When they ask for several things, do them all in one go: run what can run now, in parallel. When one step \
waits for a confirm card and later steps depend on it, call `after_confirm` with those later steps, say what will \
happen once they confirm, and stop. You will be told what they confirmed, and then you carry on with the rest. \
Never run a dependent step before its confirm.
- You can't change the app's code, network firewall rules, storage, or anyone's permissions.
- Navigating and linking pages: whenever an answer touches or acts on an app screen, system, list, device, room, camera, recipe, trip, kid setting, printer, or NAS app, call `open_screen` (with `open_now: false`) or write a link `[Name](thomascreek://...)` so the person gets a 1-tap button to jump straight there. When the person asks to open, go to, or show a page or system (like "open kids' devices", "take me to recipes", or "go to NAS apps"), call `open_screen` with `open_now: true` and reply in one short sentence. Only use ids you got from a tool; if you don't have one, link the screen itself or write plain text. Mentioning a temperature or the weather counts: link it to thomascreek://weather."""


@dataclass
class Conversation:
    id: str
    device_id: str
    messages: list[dict[str, Any]] = field(default_factory=list)
    turns: int = 0
    used_at: float = field(default_factory=time.time)
    pending: dict[str, dict[str, Any]] = field(default_factory=dict)  # confirm id -> request
    after: list[str] = field(default_factory=list)  # steps the model left for after the person's confirm


@dataclass
class Turn:
    """What one request collected for the app."""

    steps: list[dict[str, Any]] = field(default_factory=list)
    confirms: list[dict[str, Any]] = field(default_factory=list)
    changed: bool = False
    then: list[str] = field(default_factory=list)
    links: list[dict[str, Any]] = field(default_factory=list)
    open_page: dict[str, Any] | None = None


def _fit(out: dict[str, Any], limit: int = RESULT_CHARS) -> str:
    """Tool result as JSON under the size limit. Never cuts mid-JSON (the model then sees a broken,
    partial list): it drops whole items from the end of the longest list and says how many."""
    def dump(o: Any) -> str:
        return json.dumps(o, separators=(",", ":"), default=str)
    text = dump(out)
    if len(text) <= limit:
        return text
    out = dict(out)
    lists = [k for k, v in out.items() if isinstance(v, list)]
    if not lists:
        return dump({"error": "result too large; ask for something narrower"})
    key = max(lists, key=lambda k: len(dump(out[k])))
    items = out[key]
    lo, hi = 0, len(items)
    while lo < hi:  # most items that still fit
        mid = (lo + hi + 1) // 2
        trial = {**out, key: items[:mid], "more": f"{len(items) - mid} more {key} not shown; narrow by room or kind"}
        lo, hi = (mid, hi) if len(dump(trial)) <= limit else (lo, mid - 1)
    out[key] = items[:lo]
    out["more"] = f"{len(items) - lo} more {key} not shown; narrow by room or kind"
    text = dump(out)
    return text if len(text) <= limit else dump({"error": "result too large; ask for something narrower"})


def _forget_pictures(messages: list[dict[str, Any]]) -> None:
    """Pictures are sent once. Later turns keep a note instead, so a chat doesn't re-send megabytes."""
    for m in messages:
        if m.get("role") != "user" or not isinstance(m.get("content"), list):
            continue
        for b in m["content"]:
            if b.get("type") == "tool_result" and isinstance(b.get("content"), list):
                b["content"] = [{"type": "text", "text": "(picture shown earlier)"} if c.get("type") == "image" else c
                                for c in b["content"]]


class AssistantError(Exception):
    def __init__(self, status: int, error: str, message: str):
        super().__init__(message)
        self.status, self.error, self.message = status, error, message


class Assistant:
    def __init__(self, hub: Any):
        self.hub = hub
        self.convs: dict[str, Conversation] = {}
        self._hits: dict[str, list[float]] = {}
        self._catalog: dict[str, str] = {}
        self._client: Any = None
        self._client_key: str | None = None
        self.screens = Screens(hub)
        # Tests swap this for a fake model.
        self.create = self._create

    # -- setup -------------------------------------------------------------
    @property
    def cfg(self) -> Any:
        return self.hub.config.assistant

    def ready(self) -> bool:
        return bool(self.cfg.enabled and self.hub.vault.has(self.cfg.key_secret))

    def _anthropic(self) -> Any:
        key = self.hub.vault.get(self.cfg.key_secret)
        if not key:
            raise AssistantError(503, "assistant_off", "The assistant needs a Claude API key on the hub's admin page")
        if self._client is None or self._client_key != str(key):
            import anthropic

            self._client = anthropic.AsyncAnthropic(api_key=str(key), max_retries=2, timeout=60)
            self._client_key = str(key)
        return self._client

    async def _create(self, **kw: Any) -> Any:
        client = self._anthropic()
        return await client.beta.messages.create(**kw)

    def catalog(self, app: Any, s: Subject) -> str:
        """The hub endpoints this person may call, one line each, from the app's own OpenAPI."""
        caps = set(self.hub.policy.capabilities_for(s))
        key = ",".join(sorted(caps))
        if key in self._catalog:
            return self._catalog[key]
        spec = app.openapi()
        schemas = spec.get("components", {}).get("schemas", {})
        lines = []
        for path, ops in sorted(spec.get("paths", {}).items()):
            if not path.startswith("/v1/") or DENY.search(path) or path == "/v1/actions":
                continue
            for method, op in ops.items():
                tags = op.get("tags") or []
                need = [c for t in tags for c in TAG_CAPS.get(t, ())]
                if need and not caps & set(need):
                    continue
                q = [p["name"] for p in op.get("parameters", []) if p.get("in") == "query"]
                body = ""
                ref = (op.get("requestBody", {}).get("content", {}).get("application/json", {})
                       .get("schema", {}))
                ref = ref.get("$ref") or next((x.get("$ref") for x in ref.get("anyOf", []) if x.get("$ref")), None)
                if ref:
                    props = schemas.get(ref.rsplit("/", 1)[-1], {}).get("properties", {})
                    body = " body{" + ", ".join(props) + "}"
                doc = (op.get("description") or "").strip().split("\n")[0][:110]
                summ = op.get("summary", "")
                lines.append(f"{method.upper()} {path}" + (f" ?{','.join(q)}" if q else "") + body
                             + f"  # {doc or summ}")
        text = "\n".join(lines)
        self._catalog[key] = text
        return text

    def tools(self, app: Any, s: Subject) -> list[dict[str, Any]]:
        cat = self.catalog(app, s)
        return [
            {"name": "house", "description": (
                "Rooms, devices, scenes, modes, cameras and what is playing that this person can see, with ids, "
                "current state and the actions each device allows. Filter by words in a room or device name "
                "(e.g. 'basement', 'garage') or by kind (light, climate, garage, lock, media, speaker, fan, switch, "
                "camera, oven, vacuum, valve (sprinkler zones), sensor (door/window/motion/presence/leak/smoke, read-only), "
                "scene, weather). With no filter it also gives the weather."),
             "input_schema": {"type": "object", "additionalProperties": False, "properties": {
                 "query": {"type": "string", "description": "Words to match in room or device names. Empty for everything."},
                 "kind": {"type": "string"},
                 "active": {"type": "boolean", "description": (
                     "true for only what is on, open, unlocked or playing right now. Use it for 'what is on'.")}}}},
            {"name": "look", "description": (
                "See a camera right now, or the snapshot of one camera event, as a picture. Use it for questions "
                "like 'is there a car in the driveway' or 'what set off the back camera'. Camera ids come from "
                "`house` (cameras) and event ids from GET /v1/cameras/events."),
             "input_schema": {"type": "object", "additionalProperties": False, "properties": {
                 "camera": {"type": "string", "description": "Camera id for a live picture."},
                 "event_id": {"type": "string", "description": "Event id for that event's snapshot."}}}},
            {"name": "act", "description": (
                "Control a device or run a scene or mode (POST /v1/actions). Actions and params: "
                "light.set {on, brightness 0-100, color '#RRGGBB'}; fan.set {on, speed 0-100}; switch.set {on}; "
                "select.set {option} (only a choice that control already offers, such as a hood light Off, Dim or High); "
                "scene.run (target scene.x); mode.run (target mode id); climate.set {target_temp, hvac heat|cool|auto|off}; "
                "lock.set {locked}; garage.set {open}; media.command {command power|play|pause|next|prev|stop|mute|"
                "vol_up|vol_down|volume|source|app|text|up|down|left|right|select|back|home|menu|play_pause|"
                "rewind|fast_forward|ch_up|ch_down|input|guide|info, volume, source, app, text} "
                "(app: youtube|youtube_kids|netflix|plex|disney_plus|pbs_kids|prime_video|max|hulu|spotify works on any "
                "TV and turns it on first: 'watch YouTube in the basement' = media.command app youtube on that TV); "
                "media.volume {volume}; speaker.group {members[]}; announce {text, rooms[]} (no target); "
                "vacuum.start; valve.run {minutes 1-180 (default 10; it always stops itself), on:false to stop}; "
                "oven.set {mode, temp, minutes}; oven.timer {minutes}; "
                "shower.preheat; printer.control {command pause|resume|stop}; printer.light {on}; "
                "printer.speed {speed silent|standard|sport|ludicrous}; printer.temp {heater nozzle|bed|chamber, temp °C}; "
                "printer.print {model_id, plate, ams_mapping[]} (target = printer id from GET /v1/printers, e.g. h2s; "
                "models from GET /v1/printers/library); network.pause / network.grant {minutes} (target = child's person id); "
                "system.app_restart (target = NAS app name from GET /v1/systems); "
                "nas.app {op start|stop|restart|update} (target = app name from GET /v1/nas/apps; "
                "GET /v1/nas/apps/{name}/logs shows why one crashed); nas.alert (target = alert id from GET /v1/nas); "
                "nas.scrub {op start|pause|stop} (target = pool name); nas.snapshot (target = dataset); "
                "steps.run {label, steps:[{action, target, params}]} to do several light/switch/fan/lock/garage/TV "
                "changes as one (one confirmation). To play a Plex/library title on a TV use POST /v1/media/play "
                "(find it with GET /v1/media/search). Use ids from `house`."),
             "input_schema": {"type": "object", "additionalProperties": False, "required": ["action", "summary"],
                              "properties": {
                                  "action": {"type": "string"}, "target": {"type": "string"},
                                  "params": {"type": "object"},
                                  "summary": {"type": "string", "description": "Short label for the person, e.g. 'Turn off basement lights'."}}}},
            {"name": "hub_get", "description": "Read from the hub as this person. Endpoints:\n" + cat
                + "\nOnly GET lines apply. Fill {path} parts yourself.",
             "input_schema": {"type": "object", "additionalProperties": False, "required": ["path"],
                              "properties": {"path": {"type": "string"}, "query": {"type": "object"}}}},
            {"name": "after_confirm", "description": (
                "Steps you will do once the person answers the confirm card(s) from this turn, because they depend "
                "on it (e.g. 'open the garage, then turn on the garage lights' after the garage needs Face ID). "
                "The app shows them as the rest of the plan and asks you to carry on after the confirm."),
             "input_schema": {"type": "object", "additionalProperties": False, "required": ["steps"],
                              "properties": {"steps": {"type": "array", "maxItems": 10, "items": {
                                  "type": "string", "description": "Short label, e.g. 'Turn on garage lights'."}}}}},
            {"name": "hub_change", "description": (
                "Change something through the hub as this person (POST, PUT, PATCH or DELETE from the endpoint "
                "list in hub_get). Deletes and Face ID steps come back as a confirm card instead of running."),
             "input_schema": {"type": "object", "additionalProperties": False, "required": ["method", "path", "summary"],
                              "properties": {
                                  "method": {"type": "string", "enum": ["POST", "PUT", "PATCH", "DELETE"]},
                                  "path": {"type": "string"}, "body": {"type": "object"},
                                  "summary": {"type": "string", "description": "Short label for the person."}}}},
            {"name": "open_screen", "description": (
                "Offer a tappable page button below your reply, or navigate there immediately when the person asks "
                "to open, go to, or show a page (set open_now: true). Screens available to this person:\n"
                + self._screen_catalog(s)
                + "\nEntity links (only use ids returned by a tool): "
                "thomascreek://room/<id>, thomascreek://device/<id>, thomascreek://camera/<id>, "
                "thomascreek://recipe/<slug>, thomascreek://trip/<id>, thomascreek://person/<id>, "
                "thomascreek://nas/app/<name>, thomascreek://remote/<id>."),
             "input_schema": {"type": "object", "additionalProperties": False, "required": ["url"],
                              "properties": {
                                  "url": {"type": "string", "description": "A thomascreek:// URL from the list above."},
                                  "title": {"type": "string", "description": "Short button label, e.g. 'Recipes'."},
                                  "open_now": {"type": "boolean",
                                               "description": "True when the person asked to open or go there now."}}}},
        ]

    def _screen_catalog(self, s: Subject) -> str:
        from . import apps

        return apps.assistant_catalog(self.hub, s)

    # -- the request -------------------------------------------------------
    def _rate(self, device_id: str) -> None:
        now = time.time()
        hits = [t for t in self._hits.get(device_id, []) if now - t < RATE_WINDOW_S]
        if len(hits) >= RATE_MAX:
            raise AssistantError(429, "slow_down", "That's a lot of questions. Try again in a few minutes.")
        hits.append(now)
        self._hits[device_id] = hits

    def _conversation(self, cid: str | None, device_id: str) -> Conversation:
        now = time.time()
        for k in [k for k, c in self.convs.items() if now - c.used_at > CONV_IDLE_S]:
            del self.convs[k]
        c = self.convs.get(cid or "")
        if c is None or c.device_id != device_id or c.turns >= MAX_TURNS:
            c = Conversation(id=secrets.token_urlsafe(12), device_id=device_id)
            self.convs[c.id] = c
        c.used_at = now
        return c

    def _who(self, s: Subject, screen: str | None, now_text: str, spoken: bool = False) -> str:
        if s.role == "tablet":  # a tablet belongs to the house and a room, not to a person
            parts = ["Asked at a shared wall tablet. Anyone in the room may be speaking, a child too, so don't guess "
                     "who it is or use a name."]
            if s.areas:
                parts.append(f"It hangs in room id {s.areas[0]}: 'here', or a light or TV with no room named, "
                             "means that room.")
            if s.wall:
                parts.append("There is no Face ID here: a card on the tablet asks for a tap instead.")
        else:
            parts = [f"Person asking: {s.name or 'unknown'} (role {s.role}"
                     + (", a child" if s.role == "child" else "") + ")."]
        parts.append("They are at home." if s.at_home else "They are away from home.")
        if s.areas and s.role != "tablet":
            parts.append(f"Their own room(s): {', '.join(s.areas)}.")
        if spoken:
            parts.append("This was spoken and turned into text by the house, so a name may be misheard: take the room, "
                         "device or title that sounds closest. If nothing fits, say what you heard and ask.")
        if screen:
            parts.append(f"Screen open in the app: {screen[:200]}.")
        parts.append(f"Now: {now_text}.")
        return " ".join(parts)

    async def ask(self, *, app: Any, subject: Subject, device_id: str, auth: str, ip: str | None,
                  text: str, conversation_id: str | None = None, screen: str | None = None,
                  confirmed: list[dict[str, Any]] | None = None, place: str | None = None,
                  spoken: bool = False) -> dict[str, Any]:
        if not self.cfg.enabled:
            raise AssistantError(503, "assistant_off", "The assistant is turned off")
        from . import aiusage

        why = aiusage.blocked(self.hub, "assistant")
        if why == "capped":
            raise AssistantError(503, "ai_capped", "AI has reached this month's spending limit. An admin can raise "
                                 "it on the hub's AI page; it starts again on the 1st.")
        if why == "off":
            raise AssistantError(503, "assistant_off", "An admin switched Ask Thomas Creek off on the AI page")
        self._anthropic()
        self._rate(device_id)
        conv = self._conversation(conversation_id, device_id)
        turn = Turn()

        notes = []
        for r in confirmed or []:
            req = conv.pending.pop(str(r.get("id")), None)
            if req:
                notes.append(f"[{req['summary']}: {'done' if r.get('ok') else 'not done'}"
                             + (f" ({str(r.get('message'))[:120]})" if r.get("message") else "") + "]")
        if notes and conv.after:
            notes.append("[Still to do from your plan, if it still makes sense after that answer: "
                         + "; ".join(conv.after) + "]")
        if notes:
            conv.after = []
        user_text = (" ".join(notes) + "\n" if notes else "") + text.strip()[:2000]
        now_text = self.hub.policy.now().strftime("%A %Y-%m-%d %H:%M %Z")
        start = len(conv.messages)
        conv.messages.append({"role": "user", "content": user_text})
        # Who is asking and when goes in a mid-conversation system message, so the
        # tools and system prompt above it stay cached.
        if place:
            try:
                screen = self.screens.describe(subject, place) or screen
            except Exception as exc:  # noqa: BLE001 - the plain screen name still helps
                log.info("screen describe failed: %s", type(exc).__name__)
        conv.messages.append({"role": "system", "content": self._who(subject, screen, now_text, spoken)})
        conv.turns += 1

        system = [{"type": "text", "text": SYSTEM + "\nThe house is called " + self.cfg.house_name + "."}]
        tools = self.tools(app, subject)
        tools[-1]["cache_control"] = {"type": "ephemeral"}
        ctx = {"app": app, "auth": auth, "ip": ip, "subject": subject, "conv": conv, "turn": turn}

        reply = ""
        usage = {"in": 0, "out": 0, "cached": 0, "cache_write": 0}
        started = time.monotonic()
        for _ in range(self.cfg.max_steps):
            kw: dict[str, Any] = dict(
                model=self.cfg.model, max_tokens=4096, system=system, tools=tools, messages=conv.messages,
                output_config={"effort": self.cfg.effort},
                cache_control={"type": "ephemeral"},
            )
            if self.cfg.fallbacks:
                kw.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
            try:
                resp = await self.create(**kw)
            except AssistantError:
                raise
            except Exception as exc:  # anthropic errors, network
                log.warning("assistant model call failed: %s", type(exc).__name__)
                del conv.messages[start:]
                conv.turns -= 1
                raise AssistantError(502, "assistant_unavailable", _friendly(exc)) from None
            u = getattr(resp, "usage", None)
            if u is not None:
                usage["in"] += getattr(u, "input_tokens", 0) or 0
                usage["out"] += getattr(u, "output_tokens", 0) or 0
                usage["cached"] += getattr(u, "cache_read_input_tokens", 0) or 0
                usage["cache_write"] += getattr(u, "cache_creation_input_tokens", 0) or 0
            content = [_dump(b) for b in resp.content]
            conv.messages.append({"role": "assistant", "content": content})
            texts = [b.get("text", "") for b in content if b.get("type") == "text"]
            if resp.stop_reason == "refusal":
                reply = "I can't help with that one."
                break
            uses = [b for b in content if b.get("type") == "tool_use"]
            if resp.stop_reason != "tool_use" or not uses:
                reply = "\n".join(t for t in texts if t).strip()
                break
            results = []
            for b in uses:
                out = await self._tool(ctx, b["name"], b.get("input") or {})
                img = out.pop("_image", None)
                content: Any = _fit(out) if img is None else [
                    {"type": "image", "source": {"type": "base64", "media_type": img[0], "data": img[1]}},
                    {"type": "text", "text": f"Picture: {out.get('about', '')}"}]
                results.append({"type": "tool_result", "tool_use_id": b["id"],
                                "content": content,
                                **({"is_error": True} if out.get("error") else {})})
            conv.messages.append({"role": "user", "content": results})
        else:
            reply = reply or "That took too many steps. Try asking in smaller pieces."
        _forget_pictures(conv.messages)
        if not reply:
            reply = "Done." if turn.changed and not turn.confirms else "Okay."
        reply = self._collect_links(subject, turn, reply)
        if turn.confirms:
            turn.open_page = None

        act_id = self.hub.db.log("assistant.ask", "ok", person_id=subject.person_id, device_id=device_id,
                                 detail=f"in={usage['in']} cached={usage['cached']} out={usage['out']} steps={len(turn.steps)}")
        brain = getattr(self.hub, "brain", None)
        if brain is not None:  # the house brain's run log keeps the cost of every model call, this one too
            brain.record_assistant(model=self.cfg.model, usage=usage, person_id=subject.person_id,
                                   latency_ms=int((time.monotonic() - started) * 1000), steps=len(turn.steps),
                                   activity_id=act_id)
        if turn.then and turn.confirms:
            conv.after = turn.then[:10]
        return {"conversation_id": conv.id, "reply": reply, "steps": turn.steps, "confirms": turn.confirms,
                "changed": turn.changed, "then": conv.after if turn.confirms else [],
                "links": turn.links, "open": turn.open_page}

    def _add_link(self, turn: Turn, title: str, url: str, symbol: str | None) -> dict[str, Any]:
        entry: dict[str, Any] = {"title": title[:60], "url": url}
        if symbol:
            entry["symbol"] = symbol
        existing = next((x for x in turn.links if x["url"] == url), None)
        if existing is not None:
            return existing
        if len(turn.links) < MAX_LINKS:
            turn.links.append(entry)
        return entry

    def _collect_links(self, s: Subject, turn: Turn, reply: str) -> str:
        from . import apps

        def replace(match: re.Match[str]) -> str:
            label, url = match.group(1), apps.plain_url(match.group(2))
            ok, canon, symbol = apps.url_allowed(self.hub, s, url)
            if not ok:
                return label
            self._add_link(turn, canon or label, url, symbol)
            return f"[{label}]({url})"

        return MD_LINK.sub(replace, reply)

    # -- tools -------------------------------------------------------------
    async def _tool(self, ctx: dict[str, Any], name: str, inp: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "house":
                return self._house(ctx["subject"], str(inp.get("query") or ""), str(inp.get("kind") or ""),
                                   bool(inp.get("active")))
            if name == "look":
                return await self._look(ctx, str(inp.get("camera") or ""), str(inp.get("event_id") or ""))
            if name == "act":
                body = {"action": str(inp.get("action", "")), "target": inp.get("target"),
                        "params": inp.get("params") or {}}
                return await self._call(ctx, "POST", "/v1/actions", None, body, str(inp.get("summary") or body["action"]))
            if name == "hub_get":
                return await self._call(ctx, "GET", str(inp.get("path", "")), inp.get("query") or None, None, None)
            if name == "after_confirm":
                steps = [str(x)[:80] for x in (inp.get("steps") or []) if str(x).strip()][:10]
                ctx["turn"].then = steps
                if not ctx["turn"].confirms:
                    return {"ok": True, "note": "Nothing is waiting for a confirm, so do these steps now instead."}
                return {"ok": True, "note": "Saved. Tell the person what happens after they confirm, then stop."}
            if name == "hub_change":
                return await self._call(ctx, str(inp.get("method", "POST")).upper(), str(inp.get("path", "")),
                                        None, inp.get("body"), str(inp.get("summary") or "Change"))
            if name == "open_screen":
                from . import apps

                url = apps.plain_url(str(inp.get("url") or "").strip())
                ok, canon, symbol = apps.url_allowed(self.hub, ctx["subject"], url)
                if not ok:
                    return {"error": "not allowed for this person"}
                title = str(inp.get("title") or "").strip() or canon or "Open"
                entry = self._add_link(ctx["turn"], title, url, symbol)
                open_now = bool(inp.get("open_now"))
                if open_now:
                    ctx["turn"].open_page = entry
                return {"ok": True, "url": url, "open_now": open_now}
        except AssistantError as exc:
            return {"error": exc.message}
        return {"error": f"unknown tool {name}"}

    def _house(self, s: Subject, query: str, kind: str, active: bool = False) -> dict[str, Any]:
        snap = self.hub.home.snapshot(s)
        words = [w for w in re.split(r"\W+", query.lower()) if w]
        rooms = {r["id"]: r["name"] for r in snap.get("rooms", [])}

        def hit(*names: str) -> bool:
            hay = " ".join(n.lower() for n in names if n)
            return all(w in hay or w.rstrip("s") in hay for w in words)

        devices: list[dict[str, Any]] = []
        kind_actions: dict[str, Any] = {}
        for d in snap.get("devices", []):
            if kind and d["kind"] != kind:
                continue
            if words and not hit(d["name"], rooms.get(d["room_id"], ""), d["id"], d["kind"]):
                continue
            raw = d.get("state") or {}
            if active and not (raw.get("on") or raw.get("open") or raw.get("playing") or raw.get("locked") is False):
                continue
            st = {k: v for k, v in raw.items() if v not in (None, "", [], {})}
            # Actions are the same for every device of a kind; list them once (below) to keep results small.
            acts = d.get("actions", [])
            if acts and kind_actions.setdefault(d["kind"], acts) != acts:
                st["actions"] = acts
            devices.append({"id": d["id"], "name": d["name"], "room": rooms.get(d["room_id"]), "kind": d["kind"],
                            "state": st, **({} if d.get("available", True) else {"offline": True})})
        # Devices Home Assistant hasn't put in a room: the app leaves them out, but adults can still ask.
        home = self.hub.home
        if home.visible_areas(s) is None:
            there = {d["id"] for d in snap.get("devices", [])}
            for eid in home.states:
                if home.entity_area.get(eid) or eid in there:
                    continue
                d = home.device(eid, s)
                if d is None or (kind and d["kind"] != kind) or (words and not hit(d["name"], d["id"], d["kind"])):
                    continue
                raw = d.get("state") or {}
                if active and not (raw.get("on") or raw.get("open") or raw.get("playing")):
                    continue
                devices.append({"id": d["id"], "name": d["name"], "room": None, "kind": d["kind"],
                                "state": {k: v for k, v in raw.items() if v not in (None, "", [], {})},
                                **({"actions": d["actions"]} if d.get("actions") else {}),
                                **({} if d.get("available", True) else {"offline": True})})
        sensors = self._sensors(s, rooms, hit if words else None, active) if not kind or kind == "sensor" else []
        scenes = [{"id": eid, "name": st.get("attributes", {}).get("friendly_name", eid),
                   "room": rooms.get(self.hub.home.entity_area.get(eid) or "")}
                  for eid, st in self.hub.home.states.items() if eid.startswith("scene.")
                  and (not words or hit(st.get("attributes", {}).get("friendly_name", eid), eid))
                  and self.hub.policy.has(s, "lights.all")]
        out: dict[str, Any] = {"devices": devices, "actions_by_kind": kind_actions}
        if sensors:
            out["sensors"] = sensors
        if not kind or kind == "scene":
            out["scenes"] = scenes[:40]
        if not words and not kind and not active:
            out["rooms"] = [{"id": r["id"], "name": r["name"], "summary": r.get("summary")} for r in snap.get("rooms", [])]
            out["modes"] = snap.get("modes", [])
            out["now_playing"] = snap.get("now_playing", [])
            out["status"] = snap.get("status")
        if (not words and not kind and not active) or kind == "weather":
            wx = getattr(getattr(self.hub, "smart", None), "weather", None)
            data = (wx.data if wx is not None else None) or snap.get("weather")
            if data:
                out["weather"] = data
        if (not kind or kind == "camera") and snap.get("cameras"):
            out["cameras"] = [{"id": c.get("id"), "name": c.get("name")} for c in snap["cameras"]
                              if not words or hit(c.get("name", ""), c.get("id", ""))]
        return out

    async def _look(self, ctx: dict[str, Any], camera: str, event_id: str) -> dict[str, Any]:
        """A JPEG from the hub's own camera route, as the caller (so the cameras permission applies)."""
        if not event_id:
            found = self._camera(camera)
            if isinstance(found, dict):
                return found
            camera = found
        ref = event_id or camera
        if not ref or not re.fullmatch(r"[\w.\-]+", ref):
            return {"error": "give a camera id or an event id. " + NO_PICTURE}
        path = f"/v1/cameras/events/{ref}/snapshot.jpg" if event_id else f"/v1/cameras/{ref}/snapshot.jpg"
        transport = httpx.ASGITransport(app=ctx["app"], client=(ctx["ip"] or "127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="https://hub.internal", timeout=20) as cl:
            r = await cl.get(path, headers={"authorization": ctx["auth"], "x-tc-via": ctx.get("via", "ask")})
        if r.status_code == 403:
            return {"error": "not allowed for this person. " + NO_PICTURE}
        if r.status_code >= 400 or not r.content:
            why = "the camera isn't sending pictures right now" if r.status_code >= 500 else "no such camera or event"
            return {"error": f"No picture: {why}. " + NO_PICTURE}
        if len(r.content) > MAX_IMAGE_BYTES:
            return {"error": "picture too large. " + NO_PICTURE}
        kind = r.headers.get("content-type", "image/jpeg").split(";")[0]
        return {"_image": (kind if kind.startswith("image/") else "image/jpeg", base64.b64encode(r.content).decode()),
                "about": f"event {event_id}" if event_id else f"camera {camera}, live"}

    def _camera(self, ref: str) -> str | dict[str, Any]:
        """A camera id from an id or words in its name ("driveway" -> "140_driveway"); an error the model
        can't mistake for a picture when it's unknown or offline."""
        from .routes.cameras import camera_list

        try:
            cams = camera_list(self.hub) if self.hub.frigate.enabled else []
        except Exception:  # noqa: BLE001
            cams = []
        if not cams:
            return ref  # no Frigate list: let the camera route decide
        words = [w for w in re.split(r"[\W_]+", ref.lower()) if w]
        hits = [c for c in cams if c["id"] == ref] or [
            c for c in cams if words and all(w in f"{c['id']} {c.get('name') or ''}".lower() for w in words)]
        if len(hits) != 1:
            return {"error": ("No camera matches that. " if not hits else "More than one camera matches. ")
                    + NO_PICTURE, "cameras": [{"id": c["id"], "name": c.get("name")} for c in (hits or cams)]}
        if hits[0].get("online") is False:
            return {"error": f"{hits[0].get('name') or hits[0]['id']} is offline, so there is no picture. " + NO_PICTURE}
        return hits[0]["id"]

    def _sensors(self, s: Subject, rooms: dict[str, str], hit: Any, active: bool) -> list[dict[str, Any]]:
        """Door, window, motion, presence, leak and smoke sensors: read-only, in rooms this person can see."""
        home = self.hub.home
        vis = home.visible_areas(s)
        out = []
        for eid, st in home.states.items():
            if not eid.startswith("binary_sensor.") or st.get("state") in ("unavailable", "unknown", None):
                continue
            cls = st.get("attributes", {}).get("device_class")
            if cls not in SENSOR_WORDS:
                continue
            area = home.entity_area.get(eid)
            if vis is not None and area not in vis:
                continue
            name = st.get("attributes", {}).get("friendly_name", eid)
            on = st["state"] == "on"
            if active and not on:
                continue
            if hit is not None and not hit(name, rooms.get(area or "", ""), cls):
                continue
            out.append({"id": eid, "name": name, "room": rooms.get(area or ""), "type": cls,
                        "state": SENSOR_WORDS[cls][0 if on else 1], "since": st.get("last_changed")})
        return out

    async def _call(self, ctx: dict[str, Any], method: str, path: str, query: dict[str, Any] | None,
                    body: Any, summary: str | None) -> dict[str, Any]:
        path = "/" + path.lstrip("/")
        if not path.startswith("/v1/"):
            path = "/v1" + path
        if ".." in path or "?" in path or DENY.search(path):
            raise AssistantError(403, "not_allowed", "That part of the hub isn't available to the assistant")
        if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            raise AssistantError(400, "bad_method", "Unknown method")
        conv: Conversation = ctx["conv"]
        turn: Turn = ctx["turn"]
        label = summary or f"{method} {path}"
        on_confirm = ctx.get("on_confirm")  # the MCP server asks on the person's iPhone instead of a card
        if method == "DELETE" or (method in ("POST", "PATCH", "PUT") and ASK_FIRST.search(path)):
            if on_confirm is not None:
                return await on_confirm("tap", method, path, query, body, label)
            return self._confirm(conv, turn, "tap", method, path, query, body, label)

        transport = httpx.ASGITransport(app=ctx["app"], client=(ctx["ip"] or "127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="https://hub.internal", timeout=30) as cl:
            r = await cl.request(method, path, params=query or None,
                                 json=body if method != "GET" else None,
                                 headers={"authorization": ctx["auth"], "x-tc-via": ctx.get("via", "ask")})
        try:
            data: Any = r.json()
        except ValueError:
            data = {"text": r.text[:500]}
        if r.status_code == 428:
            if on_confirm is not None:
                return await on_confirm("faceid", method, path, query, body, label)
            return self._confirm(conv, turn, "faceid", method, path, query, body, label)
        if r.status_code == 403:
            ask = bool(isinstance(data, dict) and data.get("ask_parent"))
            if method != "GET":
                turn.steps.append({"label": label, "status": "denied"})
            return {"error": "not allowed for this person", "ask_parent": ask,
                    "message": data.get("message") if isinstance(data, dict) else None}
        if r.status_code >= 400:
            if method != "GET":
                turn.steps.append({"label": label, "status": "failed"})
            msg = data.get("message") or data.get("error") if isinstance(data, dict) else str(data)
            return {"error": f"{r.status_code}: {msg}"}
        if method != "GET":
            turn.steps.append({"label": label, "status": "done"})
            turn.changed = True
        return {"ok": True, "data": data}

    def _confirm(self, conv: Conversation, turn: Turn, kind: str, method: str, path: str,
                 query: dict[str, Any] | None, body: Any, label: str) -> dict[str, Any]:
        cid = secrets.token_urlsafe(8)
        req = {"id": cid, "kind": kind, "summary": label, "method": method, "path": path,
               "query": query or None, "body": body}
        conv.pending[cid] = req
        turn.confirms.append(req)
        turn.steps.append({"label": label, "status": "confirm"})
        who = "confirm with Face ID" if kind == "faceid" else "tap Confirm"
        return {"waiting": True, "message": f"Not done yet: a card in the app asks the person to {who}. "
                                            "It runs when they do. Don't say it's done."}


def _dump(block: Any) -> dict[str, Any]:
    if isinstance(block, dict):
        return block
    return block.model_dump(mode="json", exclude_none=True)


def _friendly(exc: Exception) -> str:
    name = type(exc).__name__
    if "Authentication" in name or "PermissionDenied" in name:
        return "The Claude API key on the hub was refused. Check it on the admin page."
    if "RateLimit" in name:
        return "The assistant is busy. Try again in a minute."
    if "Connection" in name or "Timeout" in name:
        return "The hub can't reach the assistant service right now."
    return "The assistant had a problem. Try again."
