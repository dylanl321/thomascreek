"""Camera events in plain words: the line on an alert, the overnight summary, and search.

Everything here is built from Frigate's own event data: the camera, the label, the zones the object
entered, a face or plate Frigate knew (sub_label), and the times. No camera picture is sent to any model
from here. When Frigate's own local model already wrote a description (`data.description`, Frigate's
generative AI feature), that text is used as it is.

Models are called only through the brain router (hub/brain/models.py), text only, so every call is costed
in `ai_runs`. Every AI step has a plain fallback: the alert line never waits for a model at all, the summary
falls back to a sentence built here, and search falls back to the word rules.

A person only ever hears about the cameras they may see (`allowed_cameras`): the `cameras` capability and
any `camera.view` deny on that person, per camera.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from .policy import Subject, Target

try:  # the hub's AI page (switch + month cost per feature); older hubs log through brain.log_run below
    from . import aiusage  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover - until the AI settings change is on main
    aiusage = None

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.camerasense")

STORY_S = 120.0            # a sighting on another camera this soon before is the same visit
VISIT_GAP_S = 300.0        # sightings of one kind on one camera this close are one visit in a summary
NIGHT_FROM, NIGHT_TO = "22:00", "06:30"
SUMMARY_KV = "cameras.overnight"
SUMMARY_JOB, SEARCH_JOB, SEE_JOB = "camera_overnight", "camera_search", "camera_see"
SEEN_KV = "cameras.seen"   # event id -> the line Claude wrote from its picture (last SEEN_KEEP)
SEEN_KEEP = 500
SEE_PER_DAY = 150          # pictures sent to Claude a day, at most
SEE_TIMEOUT_S = 4.0        # the alert already went out; a slower answer is dropped
SEE_HEIGHT = 360           # a small snapshot: quick to send, enough for one sentence
MODEL_TIMEOUT_S = 8.0
MAX_LINE = 110
FEATURES: dict[str, Any] = {}
if aiusage is not None:  # pragma: no cover - depends on the AI settings change
    FEATURES = {
        SUMMARY_JOB: aiusage.register(SUMMARY_JOB, "Overnight camera note",
                                      "Two or three sentences each morning on what the cameras logged overnight "
                                      "(event list only, no pictures).", area="house"),
        SEE_JOB: aiusage.register(SEE_JOB, "Camera alert pictures",
                                  "When Frigate has no description, Claude looks at a small snapshot of an alert and "
                                  "writes one line, a few seconds after the alert.", area="house"),
        SEARCH_JOB: aiusage.register(SEARCH_JOB, "Camera search in plain words",
                                     "Reads a question like \"when did the package arrive\" when the word rules "
                                     "can't (question only, no pictures).", area="house"),
    }

ANIMALS = {"dog", "cat", "deer", "bear", "horse", "fox", "raccoon", "bird", "squirrel", "rabbit", "skunk"}
CARS = {"car", "motorcycle", "truck", "bus", "bicycle"}
NOUNS = {"person": "someone", "package": "a package", "car": "a car", "truck": "a truck", "bus": "a bus",
         "motorcycle": "a motorcycle", "bicycle": "a bike"}
PACKAGE_WORDS = r"\b(packages?|parcels?|deliver(y|ies|ed)|amazon|ups|fedex|usps|dhl|box)\b"
PERSON_WORDS = (r"\b(person|people|someone|somebody|anyone|anybody|visitors?|man|woman|kids?|guy|stranger|knock"
                r"|came by|came to)\b")
KIND_LABELS = {"person": ["person"], "car": sorted(CARS), "package": ["package"], "animal": sorted(ANIMALS)}
CLIP_MAX_S = 180           # one recording clip from the hub, at most
PLURALS = {"person": "people", "package": "packages", "car": "cars", "animal": "animals"}


def kind_of(label: str) -> str:
    if label in CARS:
        return "car"
    if label in ANIMALS:
        return "animal"
    return label or "thing"


def _noun(label: str) -> str:
    if label in NOUNS:
        return NOUNS[label]
    return ("an " if label[:1] in "aeiou" else "a ") + (label or "thing").replace("_", " ")


def _sub(e: dict[str, Any]) -> str | None:
    sub = e.get("sub_label")
    if isinstance(sub, list):
        sub = sub[0] if sub else None
    sub = str(sub).strip() if sub else ""
    return sub or None


def zone_words(z: str) -> str:
    words = [w for w in re.split(r"[_\-\s]+", str(z)) if w and not w.isdigit()]
    return " ".join(words).lower()


def _zones(e: dict[str, Any]) -> list[str]:
    z = e.get("zones") or e.get("entered_zones") or []
    return [zone_words(x) for x in z if isinstance(x, str) and zone_words(x)] if isinstance(z, list) else []


def frigate_description(e: dict[str, Any]) -> str | None:
    """What Frigate's own (local) model said about this event, when it has that feature on, or the line Claude
    wrote from its picture (`seen`, filled in by CameraSense.lines)."""
    d = (e.get("data") or {}).get("description") or e.get("description") or e.get("seen")
    if not isinstance(d, str):
        return None
    d = " ".join(d.split())
    if not d:
        return None
    first = re.split(r"(?<=[.!?])\s", d)[0]
    return first if len(first) <= MAX_LINE else first[: MAX_LINE - 1].rstrip() + "…"


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:] if s else s


def _the(place: str) -> str:
    return place if place.startswith(("the ", "a ")) else f"the {place}"


def sentence(e: dict[str, Any], cam_title: str, came_from: str | None = None) -> str:
    """A full plain sentence for one event, for summaries and search answers. Always says something."""
    label = str(e.get("label") or "")
    sub = _sub(e)
    zones = _zones(e)
    cam = cam_title.lower()
    place = zones[-1] if zones else cam
    k = kind_of(label)
    if k == "person":
        who = sub or "someone"
        if came_from:
            text = f"{who} walked from the {came_from} to {_the(place)}"
        elif zones and zones[-1] not in cam:
            text = f"{who} came up to {_the(place)} by the {cam}"
        else:
            text = f"{who} at the {cam}"
    elif k == "package":
        text = f"a package was left at {_the(place)}" + (f" by the {cam}" if zones and place not in cam else "")
    elif k == "car":
        what = f"{sub}'s {label}" if sub and not re.search(r"\d", sub) else _noun(label)
        drive = next((z for z in zones if "drive" in z), None) or ("driveway" if "drive" in cam else None)
        text = f"{what} pulled into the {drive}" if drive else f"{what} at {_the(place)}"
    elif k == "animal":
        text = f"{_noun(label)} at {_the(place)}"
    else:
        text = f"{_noun(label)} at the {cam}"
    return _cap(text)


@dataclass
class Sighting:
    ts: float
    camera: str
    kind: str
    sub: str | None


@dataclass
class Filter:
    labels: list[str] = field(default_factory=list)
    cameras: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    after: float | None = None
    before: float | None = None
    when: str = ""              # "today", "last night", ... for the answer
    oldest_first: bool = False
    count: bool = False

    @property
    def understood(self) -> bool:
        return bool(self.labels or self.cameras or self.names)


class CameraSense:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self._recent: deque[Sighting] = deque(maxlen=60)
        self._summary_day: str | None = None
        self._seeing: set[str] = set()   # event ids whose picture Claude is reading now

    # -- who may hear about which camera ----------------------------------
    def cameras(self) -> list[str]:
        info = self.hub.frigate._info or {}
        return [c for c, i in info.items() if i.get("enabled", True)]

    def allowed_cameras(self, s: Subject) -> set[str]:
        """The cameras this person may see: the cameras capability, then any camera.view deny per camera."""
        if s.tv or not self.hub.policy.has(s, "cameras"):
            return set()
        out = set()
        for cam in self.cameras():
            eid = f"camera.{cam}"
            d = self.hub.policy.decide(s, "camera.view", Target(entity_id=eid, area=self.hub.home.entity_area.get(eid)))
            if d.allowed:
                out.add(cam)
        return out

    def person_may_see(self, person: dict[str, Any], cam: str) -> bool:
        return cam in self.allowed_cameras(self.hub.subject_for_person(person))

    # -- the alert line ----------------------------------------------------
    def note(self, e: dict[str, Any], now: float | None = None) -> str | None:
        """Remember a new event, and return the camera it most likely came from (the same visit)."""
        now = now or float(e.get("start_time") or time.time())
        cam, k, sub = str(e.get("camera") or ""), kind_of(str(e.get("label") or "")), _sub(e)
        came = None
        for s in reversed(self._recent):
            if now - s.ts > STORY_S:
                break
            if s.kind == k and s.camera != cam and (not sub or not s.sub or s.sub == sub):
                came = s.camera
                break
        self._recent.append(Sighting(now, cam, k, sub))
        return came

    def describe(self, e: dict[str, Any], cam_title: str, *, came_from: str | None = None,
                 nobody_home: bool = False) -> str | None:
        """The line under an alert's title, only when it adds something the title doesn't say: where they went,
        where they came from, who Frigate recognised, or that nobody is home. None means keep the plain body."""
        from .routes.cameras import camera_name

        told = frigate_description(e)
        if told:
            return told
        sub = _sub(e)
        zones = _zones(e)
        from_title = camera_name(self.hub, came_from).lower() if came_from else None
        informative = bool(sub or from_title or (zones and zones[-1] not in cam_title.lower()))
        if not informative and not nobody_home:
            return None
        line = sentence(e, cam_title, from_title) if informative else f"At the {cam_title.lower()}"
        if nobody_home:
            line += " while nobody's home"
        return line if len(line) <= MAX_LINE else line[: MAX_LINE - 1].rstrip() + "…"

    # -- the picture, when Frigate has no words for it ---------------------
    SEE_SYSTEM = (
        "You write the second line of a home security camera alert from one snapshot. In at most 12 words, say "
        "what is happening (who or what, doing what, where), plainly, like \"Delivery driver leaving a box on the "
        "porch\". Describe only what you can see; never guess a name, age, race or intent. If the picture shows "
        "nothing clear, return an empty line. Return JSON.")
    SEE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["line"],
                  "properties": {"line": {"type": "string"}}}

    def seen(self) -> dict[str, str]:
        return dict(self.hub.db.kv_get(SEEN_KV) or {})

    def lines(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Put the lines Claude already wrote for these events on them (`seen`)."""
        got = self.seen()
        for e in rows:
            if e.get("id") in got and not e.get("seen"):
                e["seen"] = got[e["id"]]
        return rows

    def _see_budget(self) -> bool:
        day = self.hub.policy.now().strftime("%Y-%m-%d")
        n = self.hub.db.kv_get("cameras.see_today") or {}
        if n.get("day") != day:
            n = {"day": day, "n": 0}
        if n["n"] >= SEE_PER_DAY:
            return False
        n["n"] += 1
        self.hub.db.kv_set("cameras.see_today", n)
        return True

    def see_soon(self, e: dict[str, Any], cam_title: str) -> None:
        """After an alert went out: when Frigate wrote nothing, have Claude look at the picture, then replace the
        alert's second line. Runs in the background; the alert never waits for it."""
        if frigate_description(e) or not e.get("id") or not self._ai_ready():
            return
        feature = FEATURES.get(SEE_JOB)
        if feature is not None and aiusage.blocked(self.hub, feature.id):
            return
        try:
            asyncio.get_running_loop().create_task(self._see(e, cam_title))
        except RuntimeError:
            return

    async def _see(self, e: dict[str, Any], cam_title: str) -> str | None:
        eid = str(e["id"])
        if eid in self._seeing or eid in self.seen():  # one picture per event, ever
            return None
        self._seeing.add(eid)
        try:
            line = await asyncio.wait_for(self.see(e, cam_title), SEE_TIMEOUT_S + 3)
        except asyncio.TimeoutError:
            return None
        except Exception as exc:  # noqa: BLE001  the alert keeps Frigate's words
            log.info("camera picture line: %s", type(exc).__name__)
            return None
        finally:
            self._seeing.discard(eid)
        if line:
            try:
                await self.hub.alerts.retell_frigate(eid, line)
            except Exception as exc:  # noqa: BLE001
                log.info("camera picture line update: %s", exc)
        return line

    async def see(self, e: dict[str, Any], cam_title: str) -> str | None:
        """One line from the event's snapshot (small, with the box drawn), or None."""
        import base64

        from .brain.models import cost

        if not self._see_budget():
            return None
        jpg = b""
        for wait in (0.0, 0.8, 1.5):  # the snapshot is often a moment behind the first message
            if wait:
                await asyncio.sleep(wait)
            try:
                jpg = await self.hub.frigate.event_snapshot(str(e["id"]), height=SEE_HEIGHT)
            except Exception:  # noqa: BLE001
                jpg = b""
            if jpg[:2] == b"\xff\xd8":
                break
        if jpg[:2] != b"\xff\xd8":
            return None
        brain = self.hub.brain
        model = brain.cfg.cheap_model
        client = brain.router.provider._anthropic() if hasattr(brain.router.provider, "_anthropic") else None
        if client is None:
            return None
        hint = f"Camera: {cam_title}. Detector said: {e.get('label') or 'something'}."
        t0 = time.monotonic()
        resp = await asyncio.wait_for(client.messages.create(
            model=model, max_tokens=80,
            system=[{"type": "text", "text": self.SEE_SYSTEM, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                             "data": base64.b64encode(jpg).decode()}},
                {"type": "text", "text": hint}]}],
            output_config={"format": {"type": "json_schema", "schema": self.SEE_SCHEMA}},
        ), SEE_TIMEOUT_S)
        ms = int((time.monotonic() - t0) * 1000)
        text = "".join(getattr(b, "text", "") or "" for b in resp.content if getattr(b, "type", "") == "text")
        from .brain.models import parse_json

        line = " ".join(str((parse_json(text) or {}).get("line") or "").split()).strip(" .")
        line = line[:MAX_LINE]
        u = getattr(resp, "usage", None)
        tin, tout = getattr(u, "input_tokens", 0) or 0, getattr(u, "output_tokens", 0) or 0
        cached, cw = getattr(u, "cache_read_input_tokens", 0) or 0, getattr(u, "cache_creation_input_tokens", 0) or 0
        feature = FEATURES.get(SEE_JOB)
        if feature is not None:
            aiusage.record(self.hub, feature.id, model=getattr(resp, "model", None) or model, usage=u, trigger="event")
        else:
            brain.log_run(job=SEE_JOB, trigger=f"event:{e.get('camera')}", input_summary=hint,
                          model=getattr(resp, "model", None) or model, tier="cheap", tokens_in=tin + cw,
                          tokens_out=tout, tokens_cached=cached, cost_usd=cost(model, tin, tout, cached, cw),
                          latency_ms=ms, decision={"line": line}, action="see",
                          outcome="answered" if line else "nothing")
        if not line:
            return None
        line = _cap(line)
        seen = self.seen()
        seen[str(e["id"])] = line
        if len(seen) > SEEN_KEEP:
            seen = dict(list(seen.items())[-SEEN_KEEP:])
        self.hub.db.kv_set(SEEN_KV, seen)
        return line

    # -- reading Frigate ---------------------------------------------------
    async def events_between(self, after: float, before: float | None, cams: set[str], *,
                             labels: list[str] | None = None, names: list[str] | None = None,
                             limit: int = 300) -> list[dict[str, Any]]:
        """Frigate's events in a window, only on `cams`, real detections only, newest first."""
        if not cams:
            return []
        every = set(self.cameras())
        cam_arg = None if cams >= every else ",".join(sorted(cams))
        rows: list[dict[str, Any]] = []
        cursor = before
        while len(rows) < limit:
            page = await self.hub.frigate.events(cam_arg, min(100, limit - len(rows)), before=cursor, after=after,
                                                 label=",".join(labels) if labels else None,
                                                 sub_label=",".join(names) if names else None)
            if not page:
                break
            rows += page
            last = page[-1].get("start_time")
            if len(page) < min(100, limit) or not isinstance(last, (int, float)) or (cursor and last >= cursor):
                break
            cursor = float(last)
        return self.lines([e for e in rows if e.get("camera") in cams and not e.get("false_positive")
                           and (e.get("start_time") or 0) >= after])

    # -- history by day and by camera ------------------------------------
    async def days(self, s: Subject, camera: str | None = None) -> list[dict[str, Any]]:
        """Every day Frigate still has events for, newest first, with counts by kind and camera (this person's
        cameras only)."""
        cams = self.allowed_cameras(s)
        if camera:
            cams &= {camera}
        if not cams:
            return []
        rows = await self.hub.frigate.events_summary(str(self.hub.policy.tz))
        out: dict[str, dict[str, Any]] = {}
        for r in rows if isinstance(rows, list) else []:
            cam, day = r.get("camera"), str(r.get("day") or "")
            if cam not in cams or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                continue
            n = int(r.get("count") or 0)
            if n <= 0:
                continue
            d = out.setdefault(day, {"day": day, "count": 0, "kinds": {}, "cameras": {}})
            k = kind_of(str(r.get("label") or ""))
            d["count"] += n
            d["kinds"][k] = d["kinds"].get(k, 0) + n
            d["cameras"][cam] = d["cameras"].get(cam, 0) + n
        return [out[k] for k in sorted(out, reverse=True)]

    async def recordings(self, cam: str) -> list[dict[str, Any]]:
        """Days and hours Frigate keeps recordings for on one camera, newest first: [{day, hours: [{hour,
        minutes, events}]}]."""
        rows = await self.hub.frigate.recordings_summary(cam, str(self.hub.policy.tz))
        out: list[dict[str, Any]] = []
        for r in rows if isinstance(rows, list) else []:
            day = str(r.get("day") or "")
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                continue
            hours: list[dict[str, int]] = []
            for h in r.get("hours") or []:
                try:
                    hour = int(str(h.get("hour")).split(":")[0])
                except (TypeError, ValueError):
                    continue
                mins = round(float(h.get("duration") or 0) / 60)
                if 0 <= hour < 24 and mins > 0:
                    hours.append({"hour": hour, "minutes": min(60, mins), "events": int(h.get("events") or 0)})
            if hours:
                out.append({"day": day, "hours": sorted(hours, key=lambda x: int(x["hour"]))})
        return sorted(out, key=lambda d: d["day"], reverse=True)

    # -- the overnight summary --------------------------------------------
    def night(self, day: datetime | None = None) -> tuple[float, float, str]:
        """(from, to, day) of the night that ended on the morning of `day` (local)."""
        tz = self.hub.policy.tz
        d = (day or self.hub.policy.now()).astimezone(tz)
        th, tm = (int(x) for x in NIGHT_TO.split(":"))
        fh, fm = (int(x) for x in NIGHT_FROM.split(":"))
        end = d.replace(hour=th, minute=tm, second=0, microsecond=0)
        start = (end - timedelta(days=1)).replace(hour=fh, minute=fm)
        return start.timestamp(), end.timestamp(), end.strftime("%Y-%m-%d")

    def _clock(self, ts: float) -> str:
        t = datetime.fromtimestamp(ts, self.hub.policy.tz)
        return t.strftime("%I:%M %p").lstrip("0")

    def visits(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Fold repeat sightings (a car parked all night, a person pacing) into visits, oldest first."""
        from .routes.cameras import camera_name

        out: list[dict[str, Any]] = []
        last: dict[tuple[str, str, str | None], dict[str, Any]] = {}
        prev: dict[str, Sighting] = {}
        for e in sorted(rows, key=lambda r: r.get("start_time") or 0):
            ts = float(e.get("start_time") or 0)
            cam, k, sub = str(e.get("camera") or ""), kind_of(str(e.get("label") or "")), _sub(e)
            key = (cam, k, sub)
            v = last.get(key)
            if v and ts - v["last"] <= VISIT_GAP_S:
                v["last"], v["n"] = max(v["last"], float(e.get("end_time") or ts)), v["n"] + 1
                continue
            p = prev.get(k)
            came = camera_name(self.hub, p.camera).lower() if p and p.camera != cam and ts - p.ts <= STORY_S else None
            prev[k] = Sighting(ts, cam, k, sub)
            v = {"ts": ts, "last": float(e.get("end_time") or ts), "n": 1, "camera": cam, "kind": k, "sub": sub,
                 "event_id": e.get("id"), "label": e.get("label"),
                 "text": frigate_description(e) or sentence(e, camera_name(self.hub, cam), came)}
            last[key] = v
            out.append(v)
        return out

    def plain_summary(self, visits: list[dict[str, Any]], *, night_words: str = "overnight") -> str:
        if not visits:
            a, b = self._clock_str(NIGHT_FROM), self._clock_str(NIGHT_TO)
            return f"A quiet night: nothing on the cameras between {a} and {b}."
        counts: dict[str, int] = {}
        for v in visits:
            counts[v["kind"]] = counts.get(v["kind"], 0) + 1
        parts = []
        for k in ("person", "package", "car", "animal"):
            n = counts.get(k)
            if n:
                parts.append(f"{n} {PLURALS[k] if n > 1 else ('person' if k == 'person' else k)}")
        notable = [v for v in visits if v["kind"] in ("person", "package")][:3]
        head = _cap(night_words) + ": " + (_join(parts) if parts else f"{len(visits)} sightings") + "."
        tail = " ".join(f"{v['text']} at {self._clock(v['ts'])}." for v in notable)
        return (head + " " + tail).strip()

    @staticmethod
    def _clock_str(hhmm: str) -> str:
        h, m = (int(x) for x in hhmm.split(":"))
        ap = "AM" if h < 12 else "PM"
        h12 = h % 12 or 12
        return f"{h12} {ap}" if m == 0 else f"{h12}:{m:02d} {ap}"

    async def _think(self, job: str, *, system: str, payload: Any, schema: dict[str, Any], max_tokens: int,
                     trigger: str, summary: str, decision: dict[str, Any], ok: Any) -> Any:
        """One text-only call through the brain router, costed in ai_runs under `job`. Returns the Thought."""
        brain = self.hub.brain
        feature = FEATURES.get(job)
        kw: dict[str, Any] = {"feature": feature.id} if feature is not None else {}
        t = await asyncio.wait_for(brain.router.think(system=system, payload=payload, schema=schema, tier="cheap",
                                                      escalate=False, max_tokens=max_tokens, **kw), MODEL_TIMEOUT_S)
        if feature is None:  # the router logs it itself when the feature is registered
            good = bool(ok(t))
            brain.log_run(job=job, trigger=trigger, input_summary=summary[:300], model=t.model or "template",
                          tier=t.tier, tokens_in=t.tokens_in, tokens_out=t.tokens_out, tokens_cached=t.cached,
                          cost_usd=t.cost_usd, latency_ms=t.latency_ms,
                          decision={**decision, **({"fallback": t.error} if t.error else {})},
                          action=job.split("_")[-1], outcome="answered" if good else "fallback")
        return t

    def _ai_ready(self) -> bool:
        brain = getattr(self.hub, "brain", None)
        try:
            return bool(brain is not None and brain.on and brain.has_key() and not brain.capped())
        except Exception:  # noqa: BLE001
            return False

    async def overnight(self, s: Subject, *, day: datetime | None = None, use_ai: bool = True) -> dict[str, Any]:
        """The night's camera events for this person in two or three sentences, plus the visits behind them."""
        cams = self.allowed_cameras(s)
        start, end, day_s = self.night(day)
        now = time.time()
        if not cams:
            return {"day": day_s, "summary": None, "visits": [], "by": "none", "ready": True}
        if now < end:  # the night isn't over: say so rather than summarise half of it
            end = now
        key = hashlib.sha1((day_s + "|" + ",".join(sorted(cams))).encode()).hexdigest()[:16]
        cached = (self.hub.db.kv_get(SUMMARY_KV) or {}).get(key)
        if cached and cached.get("final"):
            return cached["body"]  # type: ignore[no-any-return]
        rows = await self.events_between(start, end, cams)
        visits = self.visits(rows)
        plain = self.plain_summary(visits)
        text, by = plain, "rules"
        if use_ai and visits and self._ai_ready():
            text, by = await self._ai_summary(visits, plain, day_s, s)
        body = {"day": day_s, "from": _iso(start), "to": _iso(end), "summary": text, "by": by,
                "counts": _counts(visits), "ready": now >= self.night(day)[1],
                "visits": [{"time": _iso(v["ts"]), "camera": v["camera"], "kind": v["kind"], "text": v["text"],
                            "times": v["n"], "event_id": v["event_id"],
                            "thumb_url": f"/v1/cameras/events/{v['event_id']}/thumb.jpg" if v.get("event_id") else None}
                           for v in visits]}
        if body["ready"]:
            store = self.hub.db.kv_get(SUMMARY_KV) or {}
            store[key] = {"final": True, "at": now, "body": body}
            for k in sorted(store, key=lambda k: store[k].get("at", 0))[:-30]:
                store.pop(k, None)
            self.hub.db.kv_set(SUMMARY_KV, store)
        return body

    SUMMARY_SYSTEM = (
        "You write the morning note about a family home's security cameras overnight. You get a list of what the "
        "cameras' own detector logged (no pictures). Write two or three short, calm sentences a parent can read "
        "at a glance: lead with anything worth a look (an unknown person at a door in the small hours, a package), "
        "then the rest in a few words. Use the times as given. Never invent a detail that isn't in the list, never "
        "guess who an unknown person was, and don't call routine things suspicious. Return JSON.")
    SUMMARY_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["summary"],
                      "properties": {"summary": {"type": "string"}}}

    async def _ai_summary(self, visits: list[dict[str, Any]], plain: str, day_s: str, s: Subject) -> tuple[str, str]:
        payload = {"night": f"{self._clock_str(NIGHT_FROM)} to {self._clock_str(NIGHT_TO)}, morning of {day_s}",
                   "logged": [{"time": self._clock(v["ts"]), "what": v["text"], "times": v["n"],
                               "known": bool(v["sub"])} for v in visits[:60]],
                   "plain": plain}
        try:
            t = await self._think(SUMMARY_JOB, system=self.SUMMARY_SYSTEM, payload=payload, schema=self.SUMMARY_SCHEMA,
                                  max_tokens=300, trigger=f"overnight:{s.person_id or '-'}", summary=plain,
                                  decision={"visits": len(visits)}, ok=lambda t: (t.data or {}).get("summary"))
        except asyncio.TimeoutError:
            return plain, "rules"
        except Exception as exc:  # noqa: BLE001
            log.info("overnight summary model: %s", type(exc).__name__)
            return plain, "rules"
        text = " ".join(str((t.data or {}).get("summary") or "").split())[:400]
        return (text, "ai") if text else (plain, "rules")

    async def morning(self, now: float | None = None) -> int:
        """Once a morning, after the night ends: the summary into each grown-up's alert history, and a quiet push
        to those who have camera alerts and the overnight note on, when the night had anyone or anything in it."""
        now = now or time.time()
        start, end, day_s = self.night(datetime.fromtimestamp(now, self.hub.policy.tz))
        if now < end or now > end + 3 * 3600 or self._summary_day == day_s:
            return 0
        done = self.hub.db.kv_get("cameras.overnight_sent") == day_s
        self._summary_day = day_s
        if done or not self.cameras():
            return 0
        self.hub.db.kv_set("cameras.overnight_sent", day_s)
        from .alerts import ALERT_ROLES

        sent = 0
        groups: dict[str, list[dict[str, Any]]] = {}
        subjects: dict[str, Subject] = {}
        for p in self.hub.alerts._people(ALERT_ROLES):
            sub = self.hub.subject_for_person(p)
            cams = self.allowed_cameras(sub)
            if not cams:
                continue
            k = ",".join(sorted(cams))
            groups.setdefault(k, []).append(p)
            subjects.setdefault(k, sub)
        for k, people in groups.items():
            body = await self.overnight(subjects[k], day=datetime.fromtimestamp(now, self.hub.policy.tz))
            if body.get("summary") is None:
                continue
            busy = any(v["kind"] in ("person", "package", "car") for v in body["visits"])
            self.hub.alerts.record("summary", "Overnight on the cameras", body["summary"], people,
                                   ref="thomascreek://cameras", payload={"day": day_s, "counts": body["counts"]})
            if not busy:
                continue
            who = [(p, pr) for p in people
                   if (pr := self.hub.alerts.prefs(p["id"]))["on"] and pr.get("overnight", True)]
            for p, _pr in who:
                await self.hub.notify.send(title="Overnight on the cameras", body=body["summary"], cat="cameras",
                                           level="fyi", person_ids=[p["id"]], ref="thomascreek://cameras",
                                           group_key="cam:overnight", silent=True, interruption="passive",
                                           sort=False)
                sent += 1
        return sent

    # -- search in plain words --------------------------------------------
    TIME_WORDS = ("today", "yesterday", "last night", "tonight", "this morning", "this afternoon", "this evening",
                  "this week", "last week")
    WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

    def parse(self, q: str, cams: set[str], now: datetime | None = None) -> Filter:
        """Words to a Frigate filter, with no model: what, where, who and when."""
        from .routes.cameras import camera_name

        now = now or self.hub.policy.now()
        text = " " + re.sub(r"[^a-z0-9' ]+", " ", q.lower()) + " "
        f = Filter()
        if re.search(PACKAGE_WORDS, text):
            f.labels.append("package")
        if re.search(PERSON_WORDS, text):
            f.labels.append("person")
        if re.search(r"\b(car|cars|vehicle|vehicles|truck|trucks|van|pulled in|drove|parked)\b", text):
            f.labels += ["car", "truck", "motorcycle", "bus"]
        animals = [a for a in sorted(ANIMALS) if re.search(rf"\b{a}s?\b", text)]
        if animals:
            f.labels += animals
        elif re.search(r"\b(animal|animals|critter|wildlife)\b", text):
            f.labels += sorted(ANIMALS)
        for cam in sorted(cams):
            name = camera_name(self.hub, cam).lower()
            words = [w for w in re.split(r"\W+", name) if w and w not in ("camera", "cam", "the")]
            if words and all(re.search(rf"\b{re.escape(w)}\b", text) for w in words):
                f.cameras.append(cam)
        for p in self.hub.db.all("SELECT name FROM people", []):
            n = str(p.get("name") or "").strip()
            if n and re.search(rf"\b{re.escape(n.lower())}\b", text):
                f.names.append(n)
        f.count = bool(re.search(r"\bhow many\b|\bhow often\b|\bcount\b", text))
        f.oldest_first = bool(re.search(r"\bfirst\b|\bearliest\b", text))
        self._when(f, text, now)
        return f

    def _when(self, f: Filter, text: str, now: datetime) -> None:
        day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)

        def span(a: datetime, b: datetime | None, words: str) -> None:
            f.after, f.before, f.when = a.timestamp(), (b.timestamp() if b else None), words

        if " last night " in text or " overnight " in text or " tonight " in text:
            start, end, _ = self.night(now)
            if " tonight " in text and now.strftime("%H:%M") >= NIGHT_FROM:
                start, end = self.night(now + timedelta(days=1))[0], now.timestamp()
            f.after, f.before = start, end
            f.when = "tonight" if " tonight " in text else "last night"
        elif " this morning " in text:
            span(day0, day0.replace(hour=12), "this morning")
        elif " this afternoon " in text:
            span(day0.replace(hour=12), day0.replace(hour=17), "this afternoon")
        elif " this evening " in text:
            span(day0.replace(hour=17), None, "this evening")
        elif " yesterday " in text:
            span(day0 - timedelta(days=1), day0, "yesterday")
        elif " today " in text:
            span(day0, None, "today")
        elif " last week " in text:
            wk = day0 - timedelta(days=day0.weekday() + 7)
            span(wk, wk + timedelta(days=7), "last week")
        elif " this week " in text:
            span(day0 - timedelta(days=day0.weekday()), None, "this week")
        else:
            m = re.search(r"\b(?:last|past) (\d{1,2}) (hour|hours|day|days)\b", text) or \
                re.search(r"\b(?:last|past) (hour|day)\b", text)
            if m and len(m.groups()) == 2:
                n, unit = int(m.group(1)), m.group(2)
                delta = timedelta(hours=n) if unit.startswith("hour") else timedelta(days=n)
                span(now - delta, None, f"in the last {n} {unit}")
                return
            if m:
                unit = m.group(1)
                span(now - (timedelta(hours=1) if unit == "hour" else timedelta(days=1)), None, f"in the last {unit}")
                return
            for i, wd in enumerate(self.WEEKDAYS):
                if f" {wd} " in text or f" on {wd} " in text:
                    back = (day0.weekday() - i) % 7 or 7
                    d = day0 - timedelta(days=back)
                    span(d, d + timedelta(days=1), f"on {wd.capitalize()}")
                    return
            span(now - timedelta(days=7), None, "in the last week")

    SEARCH_SYSTEM = (
        "Turn a family member's question about their home security cameras into a search filter. Use only the "
        "camera ids, labels and names given. Times are hours before now (after_hours_ago is the far end, "
        "before_hours_ago the near end, 0 = now). If the question isn't about camera events, return empty lists. "
        "Return JSON.")
    SEARCH_SCHEMA = {
        "type": "object", "additionalProperties": False,
        "required": ["labels", "cameras", "names", "after_hours_ago", "before_hours_ago", "oldest_first", "count"],
        "properties": {
            "labels": {"type": "array", "items": {"type": "string"}},
            "cameras": {"type": "array", "items": {"type": "string"}},
            "names": {"type": "array", "items": {"type": "string"}},
            "after_hours_ago": {"type": "number"}, "before_hours_ago": {"type": "number"},
            "oldest_first": {"type": "boolean"}, "count": {"type": "boolean"}}}

    async def _ai_parse(self, q: str, cams: set[str], f: Filter, s: Subject) -> Filter | None:
        from .routes.cameras import camera_name

        names = [str(p.get("name")) for p in self.hub.db.all("SELECT name FROM people", []) if p.get("name")]
        labels = ["person", "package", "car", "truck", "motorcycle", "bus", "bicycle", *sorted(ANIMALS)]
        payload = {"question": q[:200], "now": self.hub.policy.now().strftime("%A %Y-%m-%d %H:%M"),
                   "cameras": [{"id": c, "name": camera_name(self.hub, c)} for c in sorted(cams)],
                   "labels": labels, "names": names}
        try:
            t = await self._think(SEARCH_JOB, system=self.SEARCH_SYSTEM, payload=payload, schema=self.SEARCH_SCHEMA,
                                  max_tokens=250, trigger=f"search:{s.person_id or '-'}", summary=q,
                                  decision={}, ok=lambda t: (t.data or {}).get("labels")
                                  or (t.data or {}).get("cameras"))
        except Exception as exc:  # noqa: BLE001  the word rules stand
            log.info("camera search model: %s", type(exc).__name__)
            return None
        d = t.data or {}
        out = Filter(labels=[x for x in d.get("labels") or [] if x in labels],
                     cameras=[x for x in d.get("cameras") or [] if x in cams],
                     names=[x for x in d.get("names") or [] if x in names],
                     oldest_first=bool(d.get("oldest_first")), count=bool(d.get("count")))
        now = time.time()
        a, b = d.get("after_hours_ago"), d.get("before_hours_ago")
        if isinstance(a, (int, float)) and 0 < a <= 24 * 31:
            out.after = now - float(a) * 3600
            out.before = now - float(b) * 3600 if isinstance(b, (int, float)) and 0 < b < a else None
            out.when = ""
        else:
            out.after, out.before, out.when = f.after, f.before, f.when
        return out if out.understood else None

    async def search(self, q: str, s: Subject, *, limit: int = 20, use_ai: bool = True) -> dict[str, Any]:
        """A question in plain words to the matching camera events and a one-sentence answer."""
        from .routes.cameras import camera_name, event_item

        q = " ".join(str(q or "").split())[:200]
        cams = self.allowed_cameras(s)
        if not cams:
            return {"answer": "You don't have the cameras.", "items": [], "by": "none", "filter": None}
        f = self.parse(q, cams)
        by = "rules"
        if not f.understood and use_ai and self._ai_ready():
            got = await self._ai_parse(q, cams, f, s)
            if got:
                f, by = got, "ai"
        want = set(f.cameras) or cams
        rows = await self.events_between(f.after or time.time() - 7 * 86400, f.before, want,
                                         labels=f.labels or None, names=f.names or None, limit=200)
        rows.sort(key=lambda r: r.get("start_time") or 0, reverse=not f.oldest_first)
        items = []
        for e in rows[:max(1, min(limit, 50))]:
            it = event_item(self.hub, e)
            it["line"] = frigate_description(e) or sentence(e, camera_name(self.hub, str(e.get("camera") or "")))
            items.append(it)
        return {"answer": self._answer(f, rows), "items": items, "by": by, "count": len(rows),
                "filter": {"labels": f.labels, "cameras": f.cameras, "names": f.names,
                           "after": _iso(f.after) if f.after else None, "before": _iso(f.before) if f.before else None}}

    def _answer(self, f: Filter, rows: list[dict[str, Any]]) -> str:
        from .routes.cameras import camera_name

        when = f.when or "in that time"
        if not rows:
            kinds = dict.fromkeys(kind_of(x) for x in f.labels)
            what = _join([PLURALS.get(k, k) for k in kinds]) or "nothing"
            return f"No {what} on the cameras {when}." if f.labels else f"Nothing on the cameras {when}."
        first, last = rows[-1] if not f.oldest_first else rows[0], rows[0] if not f.oldest_first else rows[-1]
        if f.count:
            n = len(rows)
            return (f"{n} time{'s' if n != 1 else ''} {when}: first at {self._when_str(first)}, "
                    f"last at {self._when_str(last)}.") if n > 1 else f"Once {when}, at {self._when_str(first)}."
        top = rows[0]
        text = frigate_description(top) or sentence(top, camera_name(self.hub, str(top.get("camera") or "")))
        more = f" ({len(rows) - 1} more)" if len(rows) > 1 else ""
        return f"{text.rstrip('.')} at {self._when_str(top)}.{more}"

    def _when_str(self, e: dict[str, Any]) -> str:
        ts = float(e.get("start_time") or 0)
        d = datetime.fromtimestamp(ts, self.hub.policy.tz)
        today = self.hub.policy.now().date()
        if d.date() == today:
            day = "today"
        elif d.date() == today - timedelta(days=1):
            day = "yesterday"
        elif (today - d.date()).days < 7:
            day = d.strftime("%A")
        else:
            day = d.strftime("%b %-d")
        return f"{self._clock(ts)} {day}"


def _join(parts: list[str]) -> str:
    parts = [p for p in parts if p]
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _counts(visits: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in visits:
        out[v["kind"]] = out.get(v["kind"], 0) + 1
    return out


def _iso(ts: float | None) -> str | None:
    from .home import iso

    return iso(ts) if ts else None


__all__ = ["CameraSense", "Filter", "sentence", "frigate_description"]
