""""Why is this broken?" for anything on the admin's "Needs you" list: a service, a TV, the camera feeds, a key,
downloads that stopped.

1. Gather what the hub already knows about it (`facts`): the item, its service row or TV state, key checks that
   cover it, stuck downloads and their reasons, and recent hub warnings that mention it. Every line is cleaned:
   saved key values are blanked and addresses and host names removed, so nothing secret reaches a model.
2. Offer only fixes the hub already knows how to do safely (`fixes_for`, the actions in hub/selffix.py): check the
   services again, start a stopped NAS app, test a key again, restart Frigate, ask Radarr and Sonarr to look at their
   downloads again. Nothing here deletes anything.
3. Ask the cheap model to explain it in plain words and pick at most one of those fixes (feature "why_broken" on
   the AI page). With no key, the feature off or the month's limit reached, plain rules explain it instead.
4. Here the fix runs only when an admin presses it (`apply`) and lands in the shared fix log. The hub runs the same
   safe fixes by itself before telling anyone (hub/selffix.py).

Answers are kept CACHE_S per item and its facts, so opening the same item twice costs nothing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import aiusage
from .downloadwatch import clean

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.why")

FEATURE = aiusage.FEATURES["why_broken"]
CACHE_S = 600.0
MAX_LOG_LINES = 8


@dataclass(frozen=True)
class Fix:
    id: str
    label: str
    detail: str


def _fixes() -> dict[str, Fix]:
    """The house's fix actions (hub/selffix.py), as this page shows them."""
    from . import selffix

    return {a.id: Fix(a.id, a.label, a.detail) for a in selffix.ACTIONS.values() if a.area == "house"}


class _FixesMap(Mapping[str, Fix]):
    def __getitem__(self, key: str) -> Fix:
        return _fixes()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(_fixes())

    def __len__(self) -> int:
        return len(_fixes())


FIXES: Mapping[str, Fix] = _FixesMap()

SYSTEM = """You help the admin of a family's home server understand why something is broken.
You get facts the server gathered (its own checks, error messages, recent warnings) and a list of fixes it can do.
Explain the most likely cause in plain words for a non-expert, using only the facts. Never invent a cause the facts
don't support; if unclear, say what is known and what to look at. Give at most three short steps a person can do by
hand. Choose a fix only if it addresses the cause; otherwise choose "none". A full disk or storage quota on a remote
seedbox is fixed by freeing space there, not by restarting or searching again.
Answer in JSON: headline (under 90 characters), cause (one to three sentences), by_hand (list of short steps),
fix (one of the offered ids or "none"), unsure (true if the facts don't point to one cause)."""


def _schema(fix_ids: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "headline": {"type": "string"}, "cause": {"type": "string"},
            "by_hand": {"type": "array", "items": {"type": "string"}},
            "fix": {"type": "string", "enum": fix_ids + ["none"]},
            "unsure": {"type": "boolean"},
        },
        "required": ["headline", "cause", "by_hand", "fix", "unsure"], "additionalProperties": False,
    }


# -- facts -----------------------------------------------------------------------------------------------------------
def _secrets(h: "Hub") -> list[str]:
    out: list[str] = []
    for n in h.vault.names():
        try:
            v = h.vault.get(n)
        except Exception:  # noqa: BLE001
            continue
        if v:
            out.extend(x.strip() for x in str(v).splitlines() if len(x.strip()) >= 6)
    return out


def scrub(h: "Hub", text: Any, limit: int = 240, secrets: list[str] | None = None) -> str:
    """Saved values blanked, then addresses and host names removed."""
    t = str(text or "")
    for v in secrets if secrets is not None else _secrets(h):
        if v and v in t:
            t = t.replace(v, "[hidden]")
    return clean(t, limit)


def find_item(h: "Hub", key: str) -> dict[str, Any] | None:
    """The "Needs you" item with this key, worked out now (not the cached list) so a fixed thing drops off."""
    from . import needsyou

    try:
        for i in needsyou.items(h):
            if i["key"] == key:
                return i
    except Exception as exc:  # noqa: BLE001
        log.info("why: needs-you list failed: %s", type(exc).__name__)
    return None


def _service_for(h: "Hub", item: dict[str, Any]) -> dict[str, Any] | None:
    from .routes import admin_health

    sid = item["key"].split(":", 1)[1] if item["kind"] == "service" else None
    for s in admin_health.service_rows(h):
        if sid and (s.get("id") == sid or s.get("title") == sid):
            return s
        if not sid and s.get("title") and s["title"] in (item.get("title") or ""):
            return s
    return None


def facts(h: "Hub", item: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    """Everything the explanation may use, cleaned. Never a key, token, password or address."""
    from .recentlog import RECENT

    now = time.time() if now is None else now
    secrets = _secrets(h)

    def s(v: Any, n: int = 240) -> str:
        return scrub(h, v, n, secrets)

    out: dict[str, Any] = {"problem": {"kind": item["kind"], "title": s(item.get("title")), "why": s(item.get("why")),
                                       "level": item.get("level")}}
    first = h.needs_you.first_seen.get(item["key"]) if hasattr(h, "needs_you") else None
    if first:
        out["problem"]["noticed_minutes_ago"] = int((now - first) / 60)
    words = set()
    svc = _service_for(h, item) if item["kind"] in ("service", "key_check", "key_missing") else None
    if svc:
        out["service"] = {"name": svc["title"], "answering": bool(svc.get("ok")), "error": s(svc.get("error")),
                          "down_minutes": int((now - svc["down_since"]) / 60) if svc.get("down_since") else None,
                          "last_ok_minutes_ago": int((now - svc["last_ok"]) / 60) if svc.get("last_ok") else None,
                          "answer_ms": svc.get("ms"), "note": s(svc.get("note"))}
        words.update({str(svc.get("id") or ""), str(svc["title"]).lower()})
        a = next((x for x in h.adapters if x.name == svc.get("id")), None)
        names = [n for n in (getattr(getattr(a, "cfg", None), "token_secret", None),
                             getattr(getattr(a, "cfg", None), "password_secret", None)) if n]
        checks = []
        for n in names:
            out.setdefault("service", {})["key_saved"] = h.vault.has(n)
            for c, r in h.keychecks.for_secret(n):
                if r:
                    checks.append({"check": c.title, "state": r.get("state"), "detail": s(r.get("detail")),
                                   "tested_minutes_ago": int((now - r["at"]) / 60) if r.get("at") else None})
        if checks:
            out["key_checks"] = checks
    if item["kind"] == "key_check":
        cid = item["key"].split(":")[1]
        r = h.keychecks.results.get(cid) or {}
        out["key_check"] = {"state": r.get("state"), "detail": s(r.get("detail")), "expires": r.get("expires")}
        words.add(cid.split(".")[0])
    if item["kind"] == "tv":
        from . import tvstate

        tv_id = item["key"].split(":")[1]
        r = tvstate.one(h, tv_id, now) or {}
        out["tv"] = {"name": s(r.get("name")), "platform": r.get("platform"), "state": r.get("label"),
                     "why": s(r.get("why")), "last_seen": r.get("last_text"), "version": r.get("version"),
                     "builds_behind": r.get("behind"),
                     "signals": {k: s(v.get("text")) for k, v in (r.get("signals") or {}).items()}}
        words.add(str(r.get("name") or "").lower())
    if item["kind"] == "downloads" or (svc and svc.get("id") in ("radarr", "sonarr")):
        dw = getattr(h, "download_watch", None)
        d = dw.latest if dw is not None else None
        if d:
            out["downloads"] = {"in_queue": d["total"], "stuck": d["stuck"],
                                "checked_minutes_ago": int((now - d["at"]) / 60),
                                "reasons": [{"reason": s(g["reason"]), "count": g["count"], "apps": g["apps"],
                                             "examples": g["titles"]} for g in d["reasons"]],
                                "app_health": [{"app": p["app"], "level": p["level"], "message": s(p["message"])}
                                               for p in d["health"]],
                                "client_unreachable": d["client_down"],
                                "chain": "Radarr and Sonarr send torrents to a remote seedbox; a sync app copies "
                                         "finished files home, then they are imported into Plex."}
        words.update({"radarr", "sonarr", "download"})
    if item["kind"] == "iptv_provider":
        words.add("iptv")
    words.discard("")
    lines = []
    for r in RECENT.latest(60):
        text = f"{r['name']} {r['msg']}".lower()
        if words and any(w and w in text for w in words):
            lines.append({"minutes_ago": int((now - r["ts"]) / 60), "level": r["level"], "from": r["name"],
                          "message": s(r["msg"], 200)})
        if len(lines) >= MAX_LOG_LINES:
            break
    if lines:
        out["recent_warnings"] = lines
    return out


def fixes_for(h: "Hub", item: dict[str, Any], f: dict[str, Any]) -> list[Fix]:
    from . import selffix

    out: list[Fix] = [Fix(a.id, a.label, a.detail) for a in selffix.offered(h, item)]
    k = item["kind"]
    if k in ("service",):
        out.append(FIXES["recheck"])
    if k in ("key_check",) or (f.get("service") or {}).get("key_saved"):
        out.append(FIXES["key_retest"])
    svc = (f.get("service") or {}).get("name", "")
    # A "camera" item is one dark camera while Frigate is fine: restarting Frigate wouldn't help.
    if k != "camera" and getattr(getattr(h, "frigate_watch", None), "enabled", False) and (
            svc in ("Camera feeds", "Frigate") or "camera" in (item.get("title") or "").lower()):
        out.append(FIXES["frigate_restart"])
    if k == "downloads" or svc == "Downloads":
        out.append(FIXES["downloads_recheck"])
    return list({x.id: x for x in out}.values())


# -- plain rules (no AI) ---------------------------------------------------------------------------------------------
RULES: list[tuple[re.Pattern[str], str, str, list[str], str | None]] = [
    (re.compile(r"quota|disk full|no space|not enough space|insufficient space", re.I),
     "The download box is out of space",
     "Downloads stopped because the seedbox (or a disk) has no room left. Nothing new can download until space "
     "is freed.",
     ["Delete finished torrents that are already home and in Plex", "Turn on automatic removal after copying home",
      "Then let the stuck downloads start again"], None),
    (re.compile(r"\b401\b|\b403\b|unauthori[sz]ed|forbidden|invalid (api )?key|bad credentials|login failed", re.I),
     "The saved key or login was refused",
     "The service answered but turned down the hub's key or login. It was probably changed or revoked.",
     ["Make a new key in the service's settings", "Paste it on the hub's Connections page"], "key_retest"),
    (re.compile(r"expire", re.I), "A key or sign-in has expired",
     "The key or sign-in the hub uses has run out and needs renewing.",
     ["Sign in again or make a new key", "Save it on the hub's Connections page"], "key_retest"),
    (re.compile(r"frozen|no picture|0 of \d+ live|fps", re.I), "The cameras stopped sending pictures",
     "The camera recorder is up but its feeds stopped. A restart usually brings them back.",
     ["Restart Frigate", "If one camera stays dark, power-cycle that camera"], "frigate_restart"),
    (re.compile(r"timeout|timed out|took too long|connect|refused|unreachable|can't reach|no route|name or service|"
                r"dns|not responding", re.I),
     "The hub can't reach it",
     "The hub gets no answer. The app may be stopped or restarting, or its address changed.",
     ["Check the app is running on the NAS", "Check its address on the hub's Connections page"], "recheck"),
    (re.compile(r"\b5\d\d\b|server error|internal error", re.I), "It's answering with errors",
     "The service is up but failing inside. A restart of that app often clears it.",
     ["Restart the app on the NAS", "Look at its own logs if it keeps happening"], "recheck"),
    (re.compile(r"behind|update", re.I), "An update is waiting", "This device runs an older build than the hub has.",
     ["Roll out the newest build from the TVs page"], None),
    (re.compile(r"off or asleep|nothing from this tv|never checked in", re.I), "The TV is off or asleep",
     "The TV hasn't checked in. It is probably off, asleep or off the network.",
     ["Turn the TV on and open Thomas Creek TV once", "If it stays quiet, check its Wi-Fi"], None),
]


def by_rules(item: dict[str, Any], f: dict[str, Any], offered: list[Fix]) -> dict[str, Any]:
    text = json.dumps(f, default=str)
    ids = {x.id for x in offered}
    for pat, head, cause, steps, fix in RULES:
        if pat.search(text):
            return {"headline": head, "cause": cause, "by_hand": steps, "fix": fix if fix in ids else None}
    return {"headline": item.get("title") or "Something needs a look",
            "cause": (item.get("why") or "The hub's checks flagged this, but its messages don't name a cause."),
            "by_hand": ["Open its page for details"], "fix": offered[0].id if len(offered) == 1 else None}


# -- the answer ------------------------------------------------------------------------------------------------------
_cache: dict[str, tuple[float, str, dict[str, Any]]] = {}


async def explain(h: "Hub", key: str, fresh: bool = False, now: float | None = None) -> dict[str, Any] | None:
    item = find_item(h, key)
    if item is None:
        _cache.pop(key, None)
        return None
    now = time.time() if now is None else now
    f = facts(h, item, now)
    digest = hashlib.sha1(json.dumps({k: v for k, v in f.items() if k != "recent_warnings"}, sort_keys=True,
                                     default=str).encode()).hexdigest()
    hit = _cache.get(key)
    if hit and not fresh and hit[1] == digest and now - hit[0] < CACHE_S:
        return hit[2]
    offered = fixes_for(h, item, f)
    answer: dict[str, Any] | None = None
    by = "rules"
    note = None
    brain = getattr(h, "brain", None)
    if brain is not None:
        payload = {"facts": f, "fixes": [{"id": x.id, "does": x.detail} for x in offered]}
        t = await brain.router.think(system=SYSTEM, payload=payload, schema=_schema([x.id for x in offered]),
                                     tier="cheap", escalate=False, max_tokens=700, feature=FEATURE.id,
                                     trigger=item["kind"])
        if t.data and t.data.get("headline"):
            d = t.data
            answer = {"headline": str(d["headline"])[:120], "cause": str(d.get("cause") or "")[:600],
                      "by_hand": [str(x)[:160] for x in (d.get("by_hand") or [])][:3],
                      "fix": d.get("fix") if d.get("fix") in {x.id for x in offered} else None,
                      "unsure": bool(d.get("unsure"))}
            by = "ai"
        else:
            note = {"capped": "AI is at this month's limit, so plain rules explain this.",
                    "off": "Why is this broken? is switched off on the AI page, so plain rules explain this."
                    }.get(t.error or "")
    if answer is None:
        answer = by_rules(item, f, offered)
    fix = FIXES.get(answer.get("fix") or "")
    out = {"key": key, "kind": item["kind"], "level": item["level"], "title": item.get("title"),
           "headline": answer["headline"], "cause": answer["cause"], "by_hand": answer["by_hand"],
           "unsure": bool(answer.get("unsure")), "by": by, "note": note,
           "fix": {"id": fix.id, "label": fix.label, "detail": fix.detail} if fix else None,
           "other_fixes": [{"id": x.id, "label": x.label, "detail": x.detail} for x in offered
                           if not fix or x.id != fix.id],
           "facts": f, "link": item.get("link"), "at": now}
    _cache[key] = (now, digest, out)
    return out


async def apply(h: "Hub", key: str, fix_id: str, by: str = "admin") -> tuple[bool, str]:
    """Run one offered fix and write it to the shared fix log. Returns (worked, what to tell the admin)."""
    item = find_item(h, key)
    if item is None:
        return True, "That isn't on the list any more: it looks fixed."
    f = facts(h, item)
    if fix_id not in {x.id for x in fixes_for(h, item, f)}:
        return False, "That fix isn't offered for this problem."
    _cache.pop(key, None)
    from . import selffix

    return await selffix.run_action(h, item, fix_id, by=by)
