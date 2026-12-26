"""Firewalla MSP API, called directly by the hub, for a child's internet time.

Endpoints used (MSP API v2): GET /boxes, GET /devices, GET /rules, GET /flows (grouped, read only),
POST /rules (MSP 2.10+), POST /rules/:id/pause, POST /rules/:id/resume.

When Dylan links a device to a child, the hub creates one rule for it:
block, target internet, scope that device's MAC, with a note naming the hub.
It pauses the rule straight away, so linking changes nothing for the child.

  rule active (resumed) -> that device's internet is off
  rule paused           -> that device's internet is on

The hub only creates these per-device internet rules and pauses or resumes
them. The MSP API has no delete, so unlinking pauses the rule and leaves it
for removal in the Firewalla app. Rule ids listed by hand under
firewalla.person_rules in config work the same way.

The MSP account can hold more than one box. Everything here is limited to the
Thomas Creek box (firewalla.box: its gid or name). Devices, rules and alarms
are asked for by box and filtered again by gid, so another box's devices,
alarms or rules never reach the app or push alerts.

Firewalla answers a token only so many times in a few minutes, then refuses with
429 and says when to come back. So reads that several parts of the hub want
(devices, rules, alarms) are shared for a short while, and after a refusal
nothing at all is sent until the time Firewalla gave (kept over a restart).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import Counter, deque
from typing import Any
from urllib.parse import quote

import httpx

from ..config import FirewallaConfig
from ..vault import Vault
from .base import AdapterError

log = logging.getLogger("hub.firewalla")

SHARE_S = 50.0            # a read younger than this answers the next caller too (Wi-Fi presence asks every 60 s)
WINDOW_S = 300.0          # Firewalla counts requests over five minutes
HOLD_S = 300.0            # how long to stay quiet after a refusal that doesn't say
HOLD_MAX_S = 3600.0
KV_HOLD = "firewalla.hold_until"


class RateLimited(AdapterError):
    """Firewalla refused, or would refuse, because the token asked too often. Nothing is sent until `until`."""

    def __init__(self, until: float):
        self.until = until
        mins = max(1, round((until - time.time()) / 60))
        super().__init__("Firewalla is limiting how often the hub may ask it. Try again in about "
                         f"{mins} minute{'s' if mins != 1 else ''}")


_MAC = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$")


class Firewalla:
    name = "firewalla"
    title = "Network"

    def __init__(self, cfg: FirewallaConfig, vault: Vault, db=None):
        self.cfg = cfg
        self.vault = vault
        self.db = db
        self.last_error: str | None = None
        self.last_ok: float | None = None
        self._client: httpx.AsyncClient | None = None
        self._box: dict[str, Any] | None = None
        self._box_at = 0.0
        self._shared: dict[str, tuple[float, Any]] = {}          # what was asked -> (when, answer)
        self._asking: dict[str, asyncio.Task[Any]] = {}
        self._epoch = 0                                          # goes up with every change the hub makes
        self._asked: deque[tuple[float, str]] = deque(maxlen=1000)   # (when, what), for the log line on a refusal
        self._hold_until: float | None = None                    # None = not looked up in the database yet

    # -- the request limit ----------------------------------------------------
    @property
    def limited_until(self) -> float | None:
        """When Firewalla will answer again, while it is refusing; None when it isn't."""
        if self._hold_until is None:
            kept = self.db.kv_get(KV_HOLD) if self.db is not None else None
            until = float(kept) if isinstance(kept, (int, float)) else 0.0
            self._hold_until = until if until <= time.time() + HOLD_MAX_S else 0.0
        return self._hold_until if self._hold_until > time.time() else None

    def asked_lately(self) -> dict[str, int]:
        """How many requests the hub sent in the last five minutes, by kind."""
        since = time.time() - WINDOW_S
        return dict(Counter(what for at, what in self._asked if at > since))

    def _refused(self, resp: httpx.Response) -> RateLimited:
        now = time.time()
        wait = HOLD_S
        try:
            if resp.headers.get("retry-after"):
                wait = float(resp.headers["retry-after"])
            elif resp.headers.get("x-ratelimit-reset"):
                wait = float(resp.headers["x-ratelimit-reset"]) - now
        except ValueError:
            pass
        wait = min(HOLD_MAX_S, max(10.0, wait))
        self._hold_until = max(self._hold_until or 0.0, now + wait)
        if self.db is not None:
            self.db.kv_set(KV_HOLD, self._hold_until)
        asked = self.asked_lately()
        log.warning("Firewalla refused (429) for %d s. The hub sent %d requests in the last 5 minutes: %s",
                    int(wait), sum(asked.values()), ", ".join(f"{k} {n}" for k, n in sorted(asked.items())))
        self.last_error = "Firewalla answered 429"
        return RateLimited(self._hold_until)

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.enabled and self.cfg.msp_domain)

    def _c(self) -> httpx.AsyncClient:
        if not self.enabled:
            raise AdapterError("Network control is not set up")
        if self._client is None:
            token = self.vault.get(self.cfg.token_secret)
            if not token:
                raise AdapterError("Firewalla token is not in the vault")
            self._client = httpx.AsyncClient(
                base_url=f"https://{self.cfg.msp_domain}/v2",
                headers={"Authorization": f"Token {token}"},
                timeout=self.cfg.timeout_s,
            )
        return self._client

    async def _req(self, method: str, path: str, **kw: Any) -> Any:
        until = self.limited_until
        if until is not None:
            self.last_error = "Firewalla answered 429"
            raise RateLimited(until)
        client = self._c()
        self._asked.append((time.time(), path.split("/")[1] if method == "GET" else "changes"))
        try:
            resp = await client.request(method, path, **kw)
        except httpx.HTTPError as exc:
            self.last_error = "cannot reach Firewalla"
            raise AdapterError(self.last_error) from exc
        if resp.status_code == 429:
            raise self._refused(resp)
        if resp.status_code >= 400:
            self.last_error = f"Firewalla answered {resp.status_code}"
            raise AdapterError(self.last_error)
        self.last_ok, self.last_error = time.time(), None
        if method != "GET":
            self._epoch += 1
            self._shared.clear()  # the hub changed something: the next read is a new one
        return resp.json() if resp.content else None

    async def _get(self, path: str, params: dict[str, Any] | None = None, *, share_s: float = SHARE_S) -> Any:
        """A read several parts of the hub want: one request, and its answer serves the others for a moment."""
        key = f"{path}?{sorted((params or {}).items())}"
        kept = self._shared.get(key)
        if kept and time.time() - kept[0] < share_s:
            return kept[1]
        ask = f"{self._epoch}:{key}"      # a read begun before a change never answers a caller after it
        task = self._asking.get(ask)
        if task is None or task.done():
            epoch = self._epoch

            async def read() -> Any:
                try:
                    data = await self._req("GET", path, **({"params": params} if params else {}))
                    if share_s and epoch == self._epoch:
                        self._shared[key] = (time.time(), data)
                    return data
                finally:
                    self._asking.pop(ask, None)

            task = self._asking[ask] = asyncio.create_task(read())
            # Every caller may have given up waiting: the error is still looked at.
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
        return await asyncio.shield(task)

    @staticmethod
    def _rows(data: Any) -> list[dict[str, Any]]:
        rows = data.get("results", data) if isinstance(data, dict) else data
        return [r for r in rows or [] if isinstance(r, dict)]

    # -- which box ----------------------------------------------------------
    @staticmethod
    def _key(v: Any) -> str:
        return "".join(str(v or "").lower().split())

    async def box(self) -> dict[str, Any]:
        """The Thomas Creek box: {gid, name, online, ...}. Cached for 10 minutes."""
        if self._box and time.time() - self._box_at < 600:
            return self._box
        boxes = await self.boxes()
        want = self._key(self.cfg.box)
        pick = None
        if want:
            pick = next((b for b in boxes if self._key(b.get("gid")) == want), None) \
                or next((b for b in boxes if self._key(b.get("name")) == want), None)
        if pick is None and len(boxes) == 1:
            pick = boxes[0]
        if pick is None or not pick.get("gid"):
            names = ", ".join(str(b.get("name") or b.get("gid")) for b in boxes) or "none"
            self.last_error = f"no Firewalla box called {self.cfg.box!r} (boxes: {names})"
            raise AdapterError(self.last_error)
        self._box, self._box_at = pick, time.time()
        return pick

    async def gid(self) -> str:
        # Which box it is doesn't change while the hub runs, so an old answer is good enough here.
        return str((self._box or await self.box())["gid"])

    def _mine(self, rows: list[dict[str, Any]], gid: str) -> list[dict[str, Any]]:
        # Rows without a gid are kept: the request already asked for this box only.
        return [r for r in rows if not r.get("gid") or str(r.get("gid")) == gid]

    async def rules(self) -> list[dict[str, Any]]:
        gid = await self.gid()
        return self._mine(self._rows(await self._get("/rules", {"query": f"box.id:{gid}"})), gid)

    async def pause_rule(self, rule_id: str) -> None:
        await self._req("POST", f"/rules/{quote(rule_id)}/pause")

    async def resume_rule(self, rule_id: str) -> None:
        await self._req("POST", f"/rules/{quote(rule_id)}/resume")

    async def alarms(self, limit: int = 50) -> list[dict[str, Any]]:
        gid = await self.gid()
        data = await self._get("/alarms", {"query": f"box.id:{gid}", "limit": limit, "sortBy": "ts:desc"})
        return self._mine(self._rows(data), gid)

    async def ping(self) -> None:
        await self.box()

    async def boxes(self) -> list[dict[str, Any]]:
        return self._rows(await self._get("/boxes", share_s=0))

    async def devices(self) -> list[dict[str, Any]]:
        gid = await self.gid()
        out = []
        for d in self._mine(self._rows(await self._get("/devices", {"box": gid})), gid):
            raw = str(d.get("mac") or d.get("id") or "")
            # A VPN client's id is its key, not a MAC: keep its case.
            mac = raw.upper() if _MAC.match(raw.upper()) else raw
            net = d.get("network")
            out.append({"mac": mac, "name": d.get("name") or d.get("macVendor") or mac, "ip": d.get("ip"),
                        "online": d.get("online"), "gid": d.get("gid") or gid, "last_seen": d.get("lastSeen"),
                        "group": (d.get("group") or {}).get("name") if isinstance(d.get("group"), dict) else None,
                        "vendor": d.get("macVendor"), "network": net.get("name") if isinstance(net, dict) else None,
                        "type": d.get("deviceType") or d.get("type") or (
                            d["detect"].get("type") if isinstance(d.get("detect"), dict) else None),
                        "ip_reserved": d.get("ipReserved")})
        return out

    async def rename_device(self, mac: str, name: str) -> None:
        """Rename a device in the Firewalla app (MSP 2.9+, 32 characters at most)."""
        name = " ".join(str(name or "").split())[:32]
        if not name:
            raise AdapterError("A device name can't be empty")
        gid = await self.gid()
        await self._req("PATCH", f"/boxes/{quote(gid)}/devices/{quote(mac)}", json={"name": name})

    async def flows_grouped(self, group_by: str, *, start: float, end: float, query: str = "",
                            sort_by: str = "total:desc", limit: int = 500) -> list[dict[str, Any]]:
        """Flows of the Thomas Creek box between two times, grouped by Firewalla (GET /flows ?groupBy=).

        Each row is one group: {"device": {...} | None, "category": str | None, "domain": str | None,
        "region": str | None, "count": n, "download": bytes, "upload": bytes, "total": bytes}. Only the first
        page is read (at most 500 groups), which, sorted by `sort_by`, is the part worth looking at.
        """
        gid = await self.gid()
        q = f"box.id:{gid} ts:{int(start)}-{int(end)}" + (f" {query}" if query else "")
        data = await self._req("GET", "/flows", params={"query": q, "groupBy": group_by, "sortBy": sort_by,
                                                        "limit": max(1, min(500, limit))})
        out = []
        for r in self._rows(data):
            key: dict[str, Any] = r["key"] if isinstance(r.get("key"), dict) else r
            dev = key.get("device") if isinstance(key.get("device"), dict) else None
            down, up = int(r.get("download") or 0), int(r.get("upload") or 0)
            out.append({"device": dev, "category": key.get("category"), "domain": key.get("domain"),
                        "region": key.get("region") or key.get("country"), "count": int(r.get("count") or 0),
                        "download": down, "upload": up, "total": int(r.get("total") or down + up)})
        return out

    async def create_block_rule(self, mac: str, gid: str, note: str) -> str:
        body = {
            "action": "block", "direction": "bidirection", "gid": gid, "notes": note,
            "target": {"type": "internet"}, "scope": {"type": "device", "value": mac},
        }
        rule = await self._req("POST", "/rules", json=body)
        rule_id = str((rule or {}).get("id") or "")
        if not rule_id:
            raise AdapterError("Firewalla didn't return a rule id")
        return rule_id

    def rules_for(self, person_id: str) -> list[str]:
        ids = list(self.cfg.person_rules.get(person_id, []))
        if self.db is not None:
            ids += [r["rule_id"] for r in self.db.all("SELECT rule_id FROM network_rules WHERE person_id=?", [person_id])
                    if r["rule_id"] not in ids]
        return ids

    async def internet_state(self, person_id: str) -> dict[str, Any]:
        ids = set(self.rules_for(person_id))
        if not ids:
            return {"managed": False, "paused": False}
        rows = [r for r in await self.rules() if str(r.get("id")) in ids]
        # "paused" here means the child's internet is paused (block rule active).
        blocking = any(r.get("status") != "paused" for r in rows)
        return {"managed": True, "paused": blocking}

    def health(self) -> dict[str, Any]:
        return {"id": self.name, "title": self.title, "enabled": self.enabled,
                "ok": self.enabled and self.last_error is None, "last_ok": self.last_ok, "error": self.last_error,
                "box": (self._box or {}).get("name")}

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None
