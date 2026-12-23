"""The admin's "Needs you" list, off the web page: a push to admins and a Home card on the iPhone.

The list is the admin Overview's (`tvstate.attention` for TVs, `admin_health.attention_items` for keys,
services and phones waiting). Every CHECK_S the hub works it out once for the house. The Home card
(`smart.r_needs_you`) shows that copy, so opening Home costs nothing.

The push tells each problem once:

- An item has to last before it is told: BAD_FOR_S for a broken thing, WARN_FOR_S for a warning. A TV that
  blinks through a restart or a service that drops for one check doesn't buzz anyone.
- A told item is remembered while it lasts and for FORGET_S after it last showed, so a TV that sleeps every
  night and shows the same warning every morning isn't told again. Something new is.
- Kinds another part of the hub already pushes for are left to it, so nobody gets two: keys that stopped
  working or expire soon (`keycheck`), services that don't answer (the house brain's health watch), phones
  waiting to be approved (`routes/auth`), and push itself being off (it can't be pushed).
- New items found in one pass go out as one push, and every push replaces the last one on the Lock Screen.

Fix first, tell after (Dec 23 2026, hub/selffix.py): each pass the hub first tries its own safe fix for anything
broken and looks again. What it fixed is never pushed and never on the Home card (it goes in the fix log); what it is
still fixing is held; what it tried in vain is pushed at once with what was tried. Warnings are chores: they leave
the Home card and the push for the House upkeep list under Systems, with one reminder on Sunday.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.needsyou")

KV = "needs_you.told"
LEGACY_GROUP = "needs_you"  # each push's group is "needs_you:<hash of its items>"
CHECK_S = 120.0
STARTUP_GRACE_S = 10 * 60.0   # after a restart TVs and services are still checking in
BAD_FOR_S = 5 * 60.0
WARN_FOR_S = 30 * 60.0
FORGET_S = 7 * 86400.0
# feature_setup is a to-do from setting up, not a problem, and tv_test is a TV an agent login let in for its own
# testing (hub/routes/agentpair.py): card only.
TOLD_ELSEWHERE = {"key_check", "service", "devices", "push_off", "feature_setup", "tv_test"}

# Where each kind opens in the iPhone app. TVs open their own page; the rest the hub web page or Systems.
APP_REFS = {
    "key_check": "thomascreek://hubweb?next=/admin/connections%23keys",
    "key_missing": "thomascreek://hubweb?next=/admin/connections%23keys",
    "ai_key": "thomascreek://hubweb?next=/admin/connections%23keys",
    "push_off": "thomascreek://hubweb?next=/admin/connections%23keys",
    "service": "thomascreek://systems",
    "iptv_provider": "thomascreek://hubweb?next=/admin/watching",
    "devices": "thomascreek://people",
    "app_crash": "thomascreek://hubweb?next=/admin/metrics",
}
# To-dos rather than breakages: no "Why is this broken?" for these (hub/whybroken.py).
NO_WHY = {"feature_setup", "devices", "push_off", "ai_key", "key_missing"}


def why_ref(key: str) -> str:
    """Where the iPhone opens "Why is this broken?" for an item: the hub web page, signed in with Face ID."""
    from urllib.parse import quote

    return "thomascreek://hubweb?next=" + quote(f"/admin/why?key={quote(key, safe='')}", safe="")
WEB_LINKS = {"#keys": "/admin/connections#keys", "#services": "/admin/connections#services"}


def items(h: "Hub", now: float | None = None) -> list[dict[str, str]]:
    """Everything that needs an admin, worst first: TVs, then keys, services and phones waiting.

    Each item: key (stable while the problem lasts), kind, level (bad or warn), title, why, link (admin web
    page), action (its button there), ref (where the iPhone app opens it), short (a few words for a list)."""
    from . import tvstate
    from .routes import admin_health

    out: list[dict[str, str]] = []
    try:
        tvs = h.tv_app.tvs() or {}
        for t in tvstate.attention(h, now):
            tv_id = t["link"].split("/admin/devices/", 1)[-1].split("?", 1)[0]
            name, _, label = t["title"].partition(": ")
            test = str((tvs.get(tv_id) or {}).get("approved_by") or "").startswith("agent:")
            out.append({**t, "kind": "tv_test" if test else "tv", "key": f"tv:{tv_id}:{label}", "ref": f"thomascreek://tvs/{tv_id}",
                        "short": label[:1].upper() + label[1:] if label else "Needs a look", "name": name})
    except Exception as exc:  # noqa: BLE001 - the rest of the list still counts
        log.warning("needs you: TV states failed: %s", type(exc).__name__)
    for i in admin_health.attention_items(h):
        title, _, why = i["text"].partition(": ")
        link = WEB_LINKS.get(i["link"], i["link"])
        out.append({"kind": i["kind"], "key": i["key"], "level": i["level"], "title": title, "why": why,
                    "link": link, "action": "Approve" if link == "/admin/people" else "Open",
                    "ref": APP_REFS.get(i["kind"]) or (why_ref(i["key"]) if i["kind"] == "downloads"
                                                       else "thomascreek://systems"),
                    "short": i.get("short") or ("Broken" if i["level"] == "bad" else "Check soon"),
                    "name": i.get("name") or title})
    try:  # house-app features hidden from the family until a key is added (hub/features.py)
        for f in h.features.setup_list():
            title = f"{f['title']} is hidden in the app"
            out.append({"kind": "feature_setup", "key": f"feature_setup:{f['id']}", "level": "warn", "title": title,
                        "why": f["detail"] or "Needs setting up", "link": "/admin/connections#keys", "action": "Open",
                        "ref": APP_REFS["key_missing"], "short": "Needs setting up", "name": f["title"]})
    except Exception as exc:  # noqa: BLE001 - the rest of the list still counts
        log.warning("needs you: features failed: %s", type(exc).__name__)
    from .selffix import login_chores

    out = login_chores(h, out)  # a missing or refused login is a chore, never "isn't answering" (hub/selffix.py)
    out.sort(key=lambda i: (i["kind"] == "tv_test", 0 if i["level"] == "bad" else 1))
    return out


def count_words(items: list[dict[str, str]]) -> str:
    """"2 things are broken" when all are, else "3 things need you, 1 broken" (never "2 need you, 2 broken")."""
    n, bad = len(items), sum(1 for i in items if i["level"] == "bad")
    if bad == n:
        return f"{n} things are broken"
    return f"{n} things need you" + (f", {bad} broken" if bad else "")


def card_id(found: list[dict[str, str]]) -> str:
    """Changes when the set of problems does, so "Not now" on the card doesn't hide a new one."""
    digest = hashlib.sha1("|".join(sorted(i["key"] for i in found)).encode()).hexdigest()[:10]
    return f"needs_you:{digest}"


def push_words(new: list[dict[str, str]], total: int) -> tuple[str, str, str]:
    """(title, body, ref) for one push about the items newly worth telling."""
    if len(new) == 1:
        i = new[0]
        title = i["title"] if i["kind"] not in ("tv", "tv_test") else f"{i['name']}: {i['short'].lower()}"
        body = i["why"] or "Open to see what to do."
        if i.get("tried"):
            body += f" The hub tried first: {i['tried']}"
        ref = i["ref"]
    else:
        title = count_words(new)
        body = "; ".join((f"{i['name']}: {i['short'].lower()}" if i["kind"] in ("tv", "tv_test") else i["title"])
                         for i in new[:4])
        if len(new) > 4:
            body += f"; and {len(new) - 4} more"
        ref = "thomascreek://home"
    return title[:120], body[:600], ref


class NeedsYou:
    """Works out the list every CHECK_S, keeps it for the Home card, and pushes what's new to admins."""

    def __init__(self, hub: "Hub"):
        self.hub = hub
        self.latest: list[dict[str, str]] = []
        self.checked_at: float | None = None
        self.first_seen: dict[str, float] = {}
        self._task: asyncio.Task[None] | None = None

    def everything(self) -> list[dict[str, str]]:
        """The whole list as of the last check, chores included (worked out now if there hasn't been one)."""
        if self.checked_at is None:
            try:
                self.latest = items(self.hub)
                self.checked_at = time.time()
            except Exception as exc:  # noqa: BLE001 - Home opens without the card
                log.info("needs you: %s", type(exc).__name__)
                return []
        return self.latest

    def current(self, found: list[dict[str, str]] | None = None) -> list[dict[str, str]]:
        """What the Home card shows: real problems the hub isn't fixing right now. Chores wait in House upkeep.

        `found` is a list worked out just now (the admin Overview); without it, the last check's list."""
        from .selffix import is_upkeep

        sf = getattr(self.hub, "self_fix", None)
        held = sf.held() if sf is not None else set()
        out = []
        for i in self.everything() if found is None else found:
            if is_upkeep(i) or i["key"] in held:
                continue
            t = sf.tried(i["key"]) if sf is not None else None
            out.append({**i, "tried": t.words} if t is not None else i)
        return out

    def due(self, found: list[dict[str, str]], now: float) -> list[dict[str, str]]:
        """The items to push now, and the told list brought up to date. Updates `first_seen` too."""
        live = {i["key"] for i in found}
        self.first_seen = {k: t for k, t in self.first_seen.items() if k in live}
        for k in live:
            self.first_seen.setdefault(k, now)
        raw = self.hub.db.kv_get(KV)
        told: dict[str, dict[str, float]] = {k: dict(v) for k, v in (raw or {}).items() if isinstance(v, dict)}
        told = {k: v for k, v in told.items() if now - float(v.get("seen") or v.get("t") or 0) < FORGET_S}
        for k in live & told.keys():
            told[k]["seen"] = now
        from .selffix import is_upkeep

        sf = getattr(self.hub, "self_fix", None)
        held = sf.held(now) if sf is not None else set()
        out = []
        for i in found:
            if i["key"] in told or i["kind"] in TOLD_ELSEWHERE or i["key"] in held or is_upkeep(i):
                continue
            t = sf.tried(i["key"]) if sf is not None else None
            if t is not None:  # the hub already waited and tried: tell now, with what it tried
                out.append({**i, "tried": t.words})
                continue
            if now - self.first_seen[i["key"]] < (BAD_FOR_S if i["level"] == "bad" else WARN_FOR_S):
                continue
            out.append(i)
        self.hub.db.kv_set(KV, told)
        return out

    def mark_told(self, told_items: list[dict[str, str]], now: float, group: str | None = None) -> None:
        told = dict(self.hub.db.kv_get(KV) or {})
        told.update({i["key"]: {"t": now, "seen": now, **({"g": group} if group else {})} for i in told_items})
        self.hub.db.kv_set(KV, told)

    async def clear_fixed(self, found: list[dict[str, str]]) -> None:
        """A push whose problems have all gone leaves the inbox and the Lock Screen by itself (History keeps it)."""
        live = {i["key"] for i in found}
        raw = self.hub.db.kv_get(KV) or {}
        told: dict[str, dict] = {k: dict(v) for k, v in raw.items() if isinstance(v, dict)}
        groups: dict[str, list[str]] = {}
        for k, v in told.items():
            if v.get("g") and not v.get("cleared"):
                groups.setdefault(str(v["g"]), []).append(k)
        changed = False
        for g, keys in groups.items():
            if live.isdisjoint(keys):
                await self.hub.notify.clear_group(g, reason="fixed")
                for k in keys:
                    told[k]["cleared"] = 1
                changed = True
        if changed:
            self.hub.db.kv_set(KV, told)
        if not any(i["kind"] not in TOLD_ELSEWHERE for i in found):
            # Pushes from before each one had its own group: gone once nothing on the list is pushed about.
            await self.hub.notify.clear_group(LEGACY_GROUP, reason="fixed")

    async def check(self, now: float | None = None) -> list[dict[str, str]]:
        """One pass: refresh the list, tell admins about anything new. Returns what was pushed."""
        now = time.time() if now is None else now
        before = {i["key"] for i in self.latest}
        found = items(self.hub, now)
        starting = now - self.hub.started_at < STARTUP_GRACE_S
        sf = getattr(self.hub, "self_fix", None)
        if sf is not None and not starting:
            for i in found:
                self.first_seen.setdefault(i["key"], now)
            try:
                found = await sf.heal(found, self.first_seen, now)  # fix first, tell after
            except Exception as exc:  # noqa: BLE001 - telling still works without healing
                log.info("needs you: self-fix failed: %s", type(exc).__name__)
        self.latest, self.checked_at = found, now
        if {i["key"] for i in found} != before:
            self.hub.bus.publish({"type": "smart", "data": {}})  # Home redraws the card
        if starting:
            return []
        if sf is not None:
            try:
                await sf.sunday(found, now)
            except Exception as exc:  # noqa: BLE001
                log.info("needs you: upkeep reminder failed: %s", type(exc).__name__)
        await self.clear_fixed(found)
        new = self.due(found, now)
        if not new:
            return []
        title, body, ref = push_words(new, len(found))
        group = LEGACY_GROUP + ":" + hashlib.sha1("|".join(sorted(i["key"] for i in new)).encode()).hexdigest()[:10]
        await self.hub.notify.send(title=title, body=body, cat="systems", level="maintenance", roles=["admin"],
                                   ref=ref, group_key=group, sort=False)
        self.mark_told(new, now, group)
        log.info("needs you: told admins about %d item(s)", len(new))
        return new

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(45)
        while True:
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - next pass tries again
                log.info("needs you check: %s", type(exc).__name__)
            await asyncio.sleep(CHECK_S)
