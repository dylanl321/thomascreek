"""The parts of the media pipeline between "asked for" and "in Radarr's library" (Dec 23 2026).

- `Prowlarr`: the indexers Radarr and Sonarr search through (v1 API, API key).
- `Seedbox`: the remote qBittorrent that does every download (WebUI API v2, a login kept in the vault).
- `SeedSync`: copies finished downloads from the seedbox home (its own small HTTP API, optional basic login).

Reads are used by the pipeline map (hub/mediapipe.py); writes only by the pipeline fixes (hub/mediafix.py), which
preview and record every change. No address, login or cookie is ever logged: errors carry the service's short reason.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from urllib.parse import quote

import httpx

from .base import Adapter, AdapterError, NotConfigured, ServiceError

GIB = 1024 ** 3


class Prowlarr(Adapter):
    name = "prowlarr"
    title = "Indexers (Prowlarr)"
    ping_path = "/api/v1/system/status"

    def auth_headers(self) -> dict[str, str]:
        key = self.secret(self.cfg.token_secret)
        return {"X-Api-Key": key} if key else {}

    async def indexers(self) -> list[dict[str, Any]]:
        """[{id, name, enable, disabled_till, reason, protocol, privacy}]: each indexer and whether it is failing."""
        rows = await self.get_json("/api/v1/indexer")
        status = {int(s.get("indexerId") or 0): s for s in (await self.get_json("/api/v1/indexerstatus") or [])}
        out = []
        for r in rows or []:
            s = status.get(int(r.get("id") or 0)) or {}
            out.append({"id": r.get("id"), "name": r.get("name"), "enable": bool(r.get("enable")),
                        "disabled_till": s.get("disabledTill"), "reason": s.get("mostRecentFailure") and "failing",
                        "protocol": r.get("protocol"), "privacy": r.get("privacy")})
        return out

    async def health_items(self) -> list[dict[str, Any]]:
        return list(await self.get_json("/api/v1/health") or [])

    async def set_enabled(self, indexer_id: int, on: bool) -> dict[str, Any]:
        """Switch one indexer on or off. Reversible: the indexer and its settings stay."""
        row = await self.get_json(f"/api/v1/indexer/{int(indexer_id)}")
        row["enable"] = bool(on)
        resp = await self.request("PUT", f"/api/v1/indexer/{int(indexer_id)}", json=row)
        return resp.json() if resp.content else row

    async def test_all(self) -> list[dict[str, Any]]:
        """Prowlarr tests every indexer; answers [{id, isValid, validationFailures}]."""
        return list(await self.post_json("/api/v1/indexer/testall") or [])


class Seedbox(Adapter):
    """The seedbox's qBittorrent. Signs in with the saved login and keeps the session cookie in memory only."""

    name = "seedbox"
    title = "Seedbox"

    def __init__(self, cfg, vault):
        super().__init__(cfg, vault)
        self._signed_in = False
        self._lock = asyncio.Lock()
        self.version: str | None = None

    # The seedbox is a hosted service, so its address and user name can be saved on the hub's Connections page
    # next to the password instead of in the hub's settings.
    URL_SECRET = "seedbox.url"
    USER_SECRET = "seedbox.username"

    def _fill(self) -> None:
        if not self.cfg.url and self.vault.has(self.URL_SECRET):
            self.cfg.url = str(self.vault.get(self.URL_SECRET) or "").strip() or None
        if not self.cfg.username and self.vault.has(self.USER_SECRET):
            self.cfg.username = str(self.vault.get(self.USER_SECRET) or "").strip() or None

    @property
    def enabled(self) -> bool:
        self._fill()
        return bool(self.cfg.enabled and self.cfg.url and self.cfg.username and self.cfg.password_secret
                    and self.vault.has(self.cfg.password_secret))

    @property
    def quota_bytes(self) -> int | None:
        gib = self.cfg.extra.get("quota_gib")
        return int(float(gib) * GIB) if gib else None

    async def _login(self) -> None:
        pw = self.secret(self.cfg.password_secret)
        if not pw or not self.cfg.username:
            raise NotConfigured("The seedbox login isn't saved")
        resp = await super().request("POST", "/api/v2/auth/login", data={"username": self.cfg.username, "password": pw},
                                     headers={"Referer": str(self.client().base_url)})
        if resp.text.strip().lower() != "ok.":
            self._fail("the seedbox refused the hub's login")
            raise ServiceError(self.last_error or "login refused", 403, "login refused")
        self._signed_in = True

    async def request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        async with self._lock:
            if not self._signed_in:
                await self._login()
        kw.setdefault("headers", {})["Referer"] = str(self.client().base_url)
        try:
            return await super().request(method, path, **kw)
        except ServiceError as exc:
            if exc.status != 403:
                raise
            self._signed_in = False  # the session ran out: sign in again once
            async with self._lock:
                await self._login()
            return await super().request(method, path, **kw)

    async def ping(self) -> None:
        self.version = (await self.request("GET", "/api/v2/app/version")).text.strip()[:20] or None

    async def torrents(self, **filters: Any) -> list[dict[str, Any]]:
        """The raw /api/v2/torrents/info list (hash, name, state, progress, dlspeed, eta, size, category, tracker,
        amount_left, completion_on, added_on, ...)."""
        return list(await self.get_json("/api/v2/torrents/info", params=filters or None) or [])

    async def space(self) -> dict[str, Any] | None:
        """{"used_bytes", "total_bytes", "free_disk_bytes", "estimated"}. A shared seedbox has a quota the API doesn't
        show, so with `quota_gib` set the total is that and the used part is what qBittorrent holds."""
        state = (await self.get_json("/api/v2/sync/maindata") or {}).get("server_state") or {}
        free = state.get("free_space_on_disk")
        quota = self.quota_bytes
        if quota is None and free is None:
            return None
        used = sum(int(t.get("downloaded") or 0) if t.get("progress", 0) < 1 else int(t.get("size") or 0)
                   for t in await self.torrents())
        return {"used_bytes": used, "total_bytes": quota or (used + int(free or 0)),
                "free_disk_bytes": int(free) if free is not None else None, "estimated": True}

    async def _post_form(self, path: str, data: dict[str, Any]) -> None:
        await self.request("POST", path, data=data)

    async def delete(self, hashes: list[str], delete_files: bool = True) -> None:
        """Remove torrents (and their files). Only after an admin confirmed the exact list (mediafix)."""
        if hashes:
            await self._post_form("/api/v2/torrents/delete", {"hashes": "|".join(hashes),
                                                              "deleteFiles": "true" if delete_files else "false"})

    async def start(self, hashes: list[str]) -> None:
        """Start stopped torrents again (qBittorrent 5 says start, 4 said resume)."""
        if not hashes:
            return
        data = {"hashes": "|".join(hashes)}
        try:
            await self._post_form("/api/v2/torrents/start", data)
        except ServiceError as exc:
            if exc.status != 404:
                raise
            await self._post_form("/api/v2/torrents/resume", data)

    async def recheck(self, hashes: list[str]) -> None:
        if hashes:
            await self._post_form("/api/v2/torrents/recheck", {"hashes": "|".join(hashes)})

    async def reannounce(self, hashes: list[str]) -> None:
        if hashes:
            await self._post_form("/api/v2/torrents/reannounce", {"hashes": "|".join(hashes)})


class SeedSync(Adapter):
    """SeedSync's web API (github.com/ipsingh06/seedsync): status, config, the file list and a few commands."""

    name = "seedsync"
    title = "SeedSync"
    ping_path = "/server/status"

    USER_SECRET = "seedsync.username"
    API_KEY_SECRET = "seedsync.api_key"

    def auth_headers(self) -> dict[str, str]:
        """SeedSync (Dylan's fork) locks every /server route with an API key once Settings, Web, API key is set
        (Dec 23 2026: the hub got 401 "API key required"). The key is saved on the hub's Connections page and
        sent as X-Api-Key. A user name and password are still sent as basic auth when SeedSync sits behind a
        login proxy instead."""
        headers: dict[str, str] = {}
        if self.vault.has(self.API_KEY_SECRET):
            key = self.secret(self.API_KEY_SECRET)
            if key:
                headers["X-Api-Key"] = key
        pw = self.secret(self.cfg.password_secret) if self.vault.has(self.cfg.password_secret or "") else None
        user = self.cfg.username or (self.secret(self.USER_SECRET) if self.vault.has(self.USER_SECRET) else None)
        if pw and user:
            import base64

            headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
        return headers

    async def status(self) -> dict[str, Any]:
        return dict(await self.get_json("/server/status") or {})

    async def config(self) -> dict[str, Any]:
        return dict(await self.get_json("/server/config/get") or {})

    async def set_config(self, section: str, key: str, value: Any) -> str:
        """SeedSync wants the value encoded twice in the path."""
        v = quote(quote(str(value), safe=""), safe="")
        return (await self.request("GET", f"/server/config/set/{quote(section)}/{quote(key)}/{v}")).text[:200]

    async def restart(self) -> None:
        await self.request("GET", "/server/command/restart")

    async def queue(self, file_name: str) -> None:
        await self.request("GET", "/server/command/queue/" + quote(quote(file_name, safe=""), safe=""))

    async def files(self, wait_s: float = 6.0) -> list[dict[str, Any]]:
        """The model's files, read from the first `model-init` event of SeedSync's event stream:
        [{name, state, local_size, remote_size, pair_id?, ...}]."""
        client = self.client()
        deadline = time.monotonic() + wait_s
        event = ""
        try:
            async with client.stream("GET", "/server/stream", headers=self.auth_headers(),
                                     timeout=httpx.Timeout(wait_s, connect=4.0)) as resp:
                if resp.status_code >= 400:
                    raise ServiceError(f"SeedSync answered {resp.status_code}", resp.status_code)
                async for line in resp.aiter_lines():
                    if line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:") and event == "model-init":
                        rows = json.loads(line[5:].strip() or "[]")
                        self.last_ok, self.last_error = time.time(), None
                        return [r for r in rows if isinstance(r, dict)]
                    if time.monotonic() > deadline:
                        break
        except httpx.HTTPError as exc:
            self._fail(f"cannot read SeedSync's file list: {type(exc).__name__}")
            raise AdapterError(self.last_error) from exc
        raise AdapterError("SeedSync sent no file list in time")
