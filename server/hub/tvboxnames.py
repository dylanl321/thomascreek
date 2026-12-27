"""Real names for TVs that join as a model name, and their Home Assistant remote.

Since tvOS 16 an app reads its Apple TV's name only as "Apple TV" (Apple keeps the name the family gave it behind an
entitlement), so every Apple TV joined the hub as "Apple TV" and the lists showed a row of identical names (Dylan,
Dec 6 2026). The Apple TV still announces its own name on the home network (`_companion-link._tcp`, the name in
Settings > General > About > Name, the same one AirPlay shows), and the hub already listens for it to add TVs to Home
Assistant (`remotes.mdns_scan`). Here the hub matches that announcement to the TV by address and takes its name.

Rules:
- Only a name that says nothing ("TV", "Apple TV", "Android TV", the model) is replaced. A name a person typed on the
  iPhone or the web page (`name_set`) is never replaced, by this or by the TV joining again.
- A TV with no Home Assistant media player is linked to the one Home Assistant has for the same box: same MAC first,
  else the same name, and only when exactly one matches and no other TV holds it. That gives the iPhone's remote and
  the hub's power, app and key buttons for Apple TVs, which have no network debugging.
- Runs after a TV asks to join, and every 10 minutes for TVs still named generically. Nothing is sent to a TV.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from . import tvplace
from .remotes import APPLE_MODELS, Found, _norm, model_name

log = logging.getLogger("hub.tvboxnames")

EVERY_S = 600
FIRST_S = 45
GENERIC = ({"", "tv", "appletv", "androidtv", "googletv", "smarttv", "thetv", "shield", "shieldandroidtv",
            "chromecast", "chromecastwithgoogletv"}
           | {_norm(m) for m in APPLE_MODELS.values()} | {_norm(m) for m in APPLE_MODELS})
_APPLE_MODEL = re.compile(r"appletv\d*k?(\d+(st|nd|rd|th)gen)?")


def generic(name: str | None, model: str | None = None) -> bool:
    """True for a name that only says what kind of box it is."""
    n = _norm(name)
    return n in GENERIC or (bool(model) and n == _norm(model)) or bool(_APPLE_MODEL.fullmatch(n))


def keeps(tv: dict[str, Any], incoming: str | None) -> str:
    """The name a TV that joins again should have: a person's name stays, a real name beats a generic one."""
    old = str(tv.get("name") or "")
    new = str(incoming or "").strip()[:80]
    if tv.get("name_set") and old:
        return old
    if old and not generic(old, tv.get("model")) and generic(new, tv.get("model")):
        return old
    return new or old or "TV"


def plan(tvs: dict[str, dict[str, Any]], scan: list[Found], macs: dict[str, str | None],
         entities: dict[str, dict[str, Any]], states: dict[str, Any], links: dict[str, dict[str, Any]]
         ) -> dict[str, dict[str, Any]]:
    """install id -> fields to change. Pure, so tests can feed it what the network and Home Assistant say."""
    by_ip = {f.host: f for f in scan}
    held = {str(tv.get("media_entity")) for tv in tvs.values() if tv.get("media_entity")}
    # Home Assistant's media players for Apple TV and Android TV boxes, with the MACs and names it knows them by.
    players = [e for e in entities.values() if e.get("entity_id")]
    out: dict[str, dict[str, Any]] = {}
    for tid, tv in tvs.items():
        if tv.get("status") == "revoked":
            continue
        change: dict[str, Any] = {}
        ip = tv.get("ip")
        seen = by_ip.get(ip) if ip else None
        name = str(tv.get("name") or "")
        if seen is not None and not tv.get("model"):
            change["model"] = model_name(seen.kind, seen.model)
        eid = tv.get("media_entity")
        if not eid:
            mac = macs.get(ip) if ip else None
            hits = [e for e in players if mac and mac in (e.get("macs") or set())]
            if not hits and not generic(name, tv.get("model")):
                hits = [e for e in players if _norm(name) in (e.get("names") or set())]
            if not hits and seen is not None and not generic(seen.name):
                hits = [e for e in players if _norm(seen.name) in (e.get("names") or set())]
            free = [e for e in hits if e["entity_id"] not in held]
            if len(free) == 1:
                eid = free[0]["entity_id"]
                change["media_entity"] = eid
                held.add(eid)
        if not tv.get("name_set") and generic(name, tv.get("model")):
            better = None
            if seen is not None and not generic(seen.name):
                better = seen.name
            elif eid:
                st = states.get(eid) or {}
                friendly = str((st.get("attributes") or {}).get("friendly_name") or "")
                if friendly and not generic(friendly) and (links.get(eid) or {}).get("platform") in (
                        "apple_tv", "androidtv_remote", "androidtv"):
                    better = friendly
            if better:
                change["name"] = better.strip()[:80]
        if change:
            out[tid] = change
    return out


class TvNames:
    def __init__(self, hub: Any):
        self.hub = hub
        self._lock = asyncio.Lock()
        self._kick: asyncio.Task[Any] | None = None
        self.last: dict[str, Any] = {}

    def wanted(self) -> bool:
        tvs = self.hub.tv_app.tvs() or {}
        return any(tv.get("status") != "revoked" and tv.get("ip") and (
            (not tv.get("name_set") and generic(tv.get("name"), tv.get("model"))) or not tv.get("media_entity"))
            for tv in tvs.values())

    async def sweep(self, fresh: bool = False) -> dict[str, dict[str, Any]]:
        async with self._lock:
            if not self.wanted():
                return {}
            remotes = self.hub.remotes
            tvs = self.hub.tv_app.tvs() or {}
            ips = sorted({str(tv["ip"]) for tv in tvs.values() if tv.get("ip")})
            try:
                scan = await remotes._scan_network(fresh)
            except Exception as exc:  # noqa: BLE001 - names wait for the next sweep
                log.warning("TV names: network scan failed: %s", exc)
                scan = []
            try:
                entities = await remotes._entities()
            except Exception as exc:  # noqa: BLE001 - no Home Assistant: names still come from the network
                log.info("TV names: Home Assistant players not read: %s", exc)
                entities = {}
            macs = await remotes._macs(ips) if entities else {}
            home = self.hub.home
            changes = plan(tvs, scan, macs, entities, home.states, home.media_links)
            if changes:
                self.apply(changes)
            self.last = {"at": time.time(), "seen": len(scan), "changed": len(changes)}
            return changes

    def apply(self, changes: dict[str, dict[str, Any]]) -> None:
        app = self.hub.tv_app
        tvs = app.tvs()  # read again: a TV may have joined or been renamed while the scan ran
        done = []
        for tid, change in changes.items():
            tv = tvs.get(tid)
            if tv is None:
                continue
            if "name" in change and (tv.get("name_set") or not generic(tv.get("name"), tv.get("model"))):
                change = {k: v for k, v in change.items() if k != "name"}
            if "media_entity" in change and tv.get("media_entity"):
                change = {k: v for k, v in change.items() if k != "media_entity"}
            if not change:
                continue
            before = tv.get("name")
            tv.update(change)
            tvs[tid] = tv
            done.append((tid, before, change))
        if not done:
            return
        app._save_tvs(tvs)
        pair = getattr(self.hub, "tv_pair", None)
        for tid, before, change in done:
            if "name" in change and pair is not None:
                pair.rename_pending(tid, change["name"])
            if "media_entity" in change and getattr(self.hub, "hookups", None) is not None:
                tvplace.link(self.hub, tid)
            self.hub.db.log("tv.name", "ok", target=tid, params={"from": before, **change}, source="hub")
            app.bump_config(tid)

    def kick(self) -> None:
        """Look for names soon, once (a TV just asked to join). Safe to call from a route."""
        if self._kick is not None and not self._kick.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def later() -> None:
            await asyncio.sleep(1)
            try:
                await self.sweep(fresh=True)
            except Exception as exc:  # noqa: BLE001
                log.warning("TV names: %s", exc)

        self._kick = loop.create_task(later())

    async def loop(self) -> None:
        await asyncio.sleep(FIRST_S)
        while True:
            try:
                await self.sweep()
            except Exception as exc:  # noqa: BLE001 - try again next time
                log.warning("TV names: %s", exc)
            await asyncio.sleep(EVERY_S)
