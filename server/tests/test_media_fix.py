"""Pipeline fixes (hub/mediafix.py), built from what really broke in Dec 2026: each previews, runs, checks itself
and is recorded; safe ones run by themselves with cooldowns and a breaker; anything that removes torrents or files
runs only with the token from its own preview, for exactly the list shown."""

from __future__ import annotations

import copy
import json
import time
from typing import Any

import pytest

from hub import mediafix

GIB = 1024 ** 3


class FakeArr:
    """Radarr/Sonarr answers kept in memory; records every write."""

    def __init__(self, app: str):
        self.app = app
        self.rows: list[dict[str, Any]] = []
        self.history: list[dict[str, Any]] = []
        self.releases: list[dict[str, Any]] = []
        self.on_disk: set[int] = set()
        self.calls: list[tuple[str, str, Any]] = []

    async def get_json(self, path: str, params: dict[str, Any] | None = None, **kw: Any) -> Any:
        if path == "/api/v3/queue":
            return {"records": copy.deepcopy(self.rows)}  # fresh JSON each time, as the real API answers
        if path == "/api/v3/history":
            return {"records": self.history}
        if path.startswith("/api/v3/movie/"):
            i = int(path.rsplit("/", 1)[-1])
            return {"title": "Wicker", "year": 2026, "hasFile": i in self.on_disk}
        if path == "/api/v3/movie":
            return [{"id": i, "hasFile": True} for i in self.on_disk]
        if path == "/api/v3/manualimport":
            return []
        return {}

    async def post_json(self, path: str, body: Any = None, **kw: Any) -> Any:
        self.calls.append(("POST", path, body))
        if path == "/api/v3/release":
            self.rows.append({"id": 999, "movieId": 7, "movie": {"title": "Wicker", "hasFile": False},
                              "trackedDownloadState": "downloading", "title": "Wicker.2026.Other"})
        return {}

    async def request(self, method: str, path: str, params: dict[str, Any] | None = None, json: Any = None,
                      **kw: Any) -> Any:
        self.calls.append((method, path, {"params": params, "json": json}))
        if method == "DELETE":
            ids = set((json or {}).get("ids") or [int(path.rsplit("/", 1)[-1])] if path[-1].isdigit() else
                      (json or {}).get("ids") or [])
            self.rows = [r for r in self.rows if r["id"] not in ids]

        class R:
            content = b"[]"

            def __init__(self, data: Any):
                self._d = data

            def json(self) -> Any:
                return self._d

        return R(self.releases if path == "/api/v3/release" else {})


class FakeSeedbox:
    def __init__(self):
        self.torrents_: list[dict[str, Any]] = []
        self.deleted: list[str] = []
        self.started: list[str] = []
        self.quota = 1770 * GIB

    async def torrents(self, **kw: Any) -> list[dict[str, Any]]:
        return list(self.torrents_)

    async def space(self) -> dict[str, Any]:
        used = sum(t["size"] for t in self.torrents_)
        return {"used_bytes": used, "total_bytes": self.quota, "estimated": True}

    async def delete(self, hashes: list[str], delete_files: bool = True) -> None:
        self.deleted += hashes
        self.torrents_ = [t for t in self.torrents_ if t["hash"] not in hashes]

    async def start(self, hashes: list[str]) -> None:
        self.started += hashes
        for t in self.torrents_:
            if t["hash"] in hashes:
                t["state"] = "downloading"


@pytest.fixture
def chain(hub, monkeypatch):
    radarr, sonarr, sb = FakeArr("radarr"), FakeArr("sonarr"), FakeSeedbox()
    for name, fake in (("radarr", radarr), ("sonarr", sonarr)):
        a = getattr(hub, name)
        a.cfg.enabled, a.cfg.url = True, "http://arr.invalid"
        for m in ("get_json", "post_json", "request"):
            monkeypatch.setattr(a, m, getattr(fake, m))
    s = hub.seedbox
    s.cfg.enabled, s.cfg.url, s.cfg.username = True, "http://seedbox.invalid", "me"
    hub.vault.set("seedbox.password", "pw-very-secret")
    for m in ("torrents", "space", "delete", "start"):
        monkeypatch.setattr(s, m, getattr(sb, m))
    monkeypatch.setattr(hub.config.media_fix, "search_wait_s", 0.0)
    monkeypatch.setattr(mediafix, "SETTLE_S", 0.0)
    return {"radarr": radarr, "sonarr": sonarr, "seedbox": sb}


def _stale(n: int) -> list[dict[str, Any]]:
    return [{"id": i, "movieId": 100 + i, "movie": {"title": f"Film {i}", "year": 2020, "hasFile": True},
             "trackedDownloadState": "importPending", "status": "completed", "title": f"Film.{i}"} for i in range(n)]


def _torrent(h: str, state: str, size_gib: float, progress: float = 1.0, age_d: float = 10) -> dict[str, Any]:
    return {"hash": h, "name": f"Release.{h}", "state": state, "size": int(size_gib * GIB), "progress": progress,
            "category": "radarr", "added_on": time.time() - age_d * 86400}


def test_catalog_says_what_each_fix_is_and_danger_never_runs_alone(hub):
    cat = mediafix.catalog(hub)
    by = {f["id"]: f for f in cat["fixes"]}
    assert {"seedbox_cleanup", "queue_clear_stale", "seedsync_parallel", "other_release", "service_restart"} <= set(by)
    assert all(not f["can_auto"] and not f["auto"] for f in cat["fixes"] if f["risk"] != "safe")
    assert by["seedbox_cleanup"]["risk"] == "danger" and by["seedbox_cleanup"]["confirm"]
    assert not by["seedbox_cleanup"]["ready"] and "seedbox" in by["seedbox_cleanup"]["not_ready"].lower()


def test_issues_map_to_fixes_and_a_down_service_gets_a_restart(hub, chain):
    hub.truenas.cfg.enabled, hub.truenas.cfg.url = True, "wss://nas.invalid"
    ids = [f["id"] for f in mediafix.fixes_for(hub, "seedbox-quota", "fetch")]
    assert ids[:2] == ["seedbox_cleanup", "qbit_restart_errored"] and ids[-1] == "recheck"
    assert mediafix.fixes_for(hub, "seedbox-quota", "fetch")[0]["risk"] == "danger"
    assert "service_restart" in [f["id"] for f in mediafix.fixes_for(hub, "radarr-down", "file")]
    # A fix whose service isn't connected isn't offered.
    assert "indexer_disable" not in [f["id"] for f in mediafix.fixes_for(hub, "tracker-limit", "find")]


async def test_leftover_rows_preview_then_clear_without_touching_the_seedbox(hub, chain):
    r = chain["radarr"]
    r.rows = _stale(43) + [{"id": 500, "movieId": 9, "movie": {"title": "Real", "hasFile": False},
                            "trackedDownloadState": "downloading", "title": "Real.2026"}]
    p = await mediafix.run(hub, "queue_clear_stale", dry_run=True)
    assert p["state"] == "preview" and p["preview"]["count"] == 43 and not r.calls
    out = await mediafix.run(hub, "queue_clear_stale", by="Dylan")
    assert out["state"] == "done" and out["verified"] is True and "43" in out["message"]
    deletes = [c for c in r.calls if c[0] == "DELETE"]
    assert deletes and all(c[2]["params"]["removeFromClient"] == "false" and c[2]["params"]["blocklist"] == "false"
                           for c in deletes)
    assert [x["id"] for x in r.rows] == [500]  # the real download stays
    rec = mediafix.get_run(hub, out["run"])
    assert rec["by"] == "Dylan" and rec["steps"] and rec["preview"]["count"] == 43
    assert hub.db.one("SELECT * FROM activity WHERE action='pipeline.fix'")["outcome"] == "ok"


async def test_seedbox_cleanup_needs_the_token_for_exactly_the_list_shown(hub, chain):
    sb, r = chain["seedbox"], chain["radarr"]
    sb.torrents_ = [_torrent("aa", "stoppedUP", 40), _torrent("bb", "stoppedUP", 10),
                    _torrent("cc", "uploading", 5),          # still seeding: kept
                    _torrent("dd", "stoppedUP", 7)]          # never imported: kept
    r.history = [{"eventType": "downloadFolderImported", "downloadId": h.upper()} for h in ("aa", "bb", "cc")]
    first = await mediafix.run(hub, "seedbox_cleanup")
    assert first["state"] == "needs_confirm" and first["token"] and not sb.deleted
    assert first["preview"]["count"] == 2 and first["preview"]["bytes"] == 50 * GIB
    assert "Release.aa" in json.dumps(first["preview"]["items"])
    # A made-up token, or the right one after the list changed, does nothing.
    assert (await mediafix.run(hub, "seedbox_cleanup", confirm="nope"))["state"] == "needs_confirm"
    sb.torrents_.append(_torrent("ee", "stoppedUP", 3))
    r.history.append({"eventType": "downloadFolderImported", "downloadId": "EE"})
    changed = await mediafix.run(hub, "seedbox_cleanup", confirm=first["token"])
    assert changed["state"] == "needs_confirm" and "changed" in changed["message"] and not sb.deleted
    done = await mediafix.run(hub, "seedbox_cleanup", confirm=changed["token"], by="Dylan")
    assert done["state"] == "done" and done["verified"] and sorted(sb.deleted) == ["aa", "bb", "ee"]
    assert {t["hash"] for t in sb.torrents_} == {"cc", "dd"}
    # The token is single use.
    assert (await mediafix.run(hub, "seedbox_cleanup", confirm=changed["token"]))["state"] in ("done",)  # nothing left


async def test_danger_and_asks_fixes_never_run_by_themselves(hub, chain):
    out = await mediafix.run(hub, "seedbox_cleanup", auto=True)
    assert not out["ok"] and "safe" in out["message"]
    with pytest.raises(mediafix.FixError):
        mediafix.set_auto(hub, "seedbox_drop_dead", True)


async def test_stopped_downloads_wait_for_room_then_start(hub, chain):
    sb = chain["seedbox"]
    sb.quota = 100 * GIB
    sb.torrents_ = [_torrent("x1", "error", 50, 0.4, 1), _torrent("x2", "error", 49, 0.1, 1)]
    full = await mediafix.run(hub, "qbit_restart_errored")
    assert full["state"] == "done" and full["changed"] is False and "full" in full["message"] and not sb.started
    sb.quota = 1000 * GIB
    out = await mediafix.run(hub, "qbit_restart_errored", wait_s=30)
    assert sorted(sb.started) == ["x1", "x2"] and out["state"] == "done"


async def test_the_automatic_pass_runs_safe_fixes_once_then_waits(hub, chain):
    chain["radarr"].rows = _stale(5)
    ran = await hub.media_fix.tick()
    assert [r["fix"] for r in ran] == ["queue_clear_stale"] and ran[0]["auto"]
    import asyncio

    await asyncio.sleep(0.05)
    assert mediafix.recent_runs(hub, fix="queue_clear_stale")[0]["by"] == "automatic"
    chain["radarr"].rows = _stale(5)
    assert await hub.media_fix.tick() == []          # cooldown
    mediafix.set_auto(hub, "queue_clear_stale", False)
    assert await hub.media_fix.tick(now=time.time() + 7200) == []   # switched off
    mediafix.set_auto(hub, None, False)
    assert mediafix.catalog(hub)["auto"] is False


async def test_the_breaker_stops_a_fix_that_keeps_missing_and_tells_the_admin(hub, chain, monkeypatch):
    r = chain["radarr"]

    async def sticky(method: str, path: str, **kw: Any) -> Any:  # Radarr takes the delete but keeps the rows
        r.calls.append((method, path, kw))

        class R:
            content = b""

            def json(self) -> Any:
                return {}

        return R()

    monkeypatch.setattr(hub.radarr, "request", sticky)
    r.rows = _stale(3)
    now = time.time()
    for _ in range(mediafix.BREAKER_FAILS):
        out = await mediafix.run(hub, "queue_clear_stale", auto=True, by="automatic", wait_s=5)
        assert out["verified"] is False
    assert "queue_clear_stale" in mediafix.paused(hub)
    assert not mediafix.auto_on(hub, mediafix.FIXES["queue_clear_stale"])
    assert await hub.media_fix.tick(now=now + 86400 * 2) == []
    from hub import needsyou

    assert any(i["key"] == "media_fix:queue_clear_stale" for i in needsyou.items(hub))
    mediafix.set_auto(hub, "queue_clear_stale", True)  # switching it back on clears the pause
    assert "queue_clear_stale" not in mediafix.paused(hub)


async def test_restart_only_what_stopped_and_never_the_hub(hub, chain, monkeypatch):
    hub.truenas.cfg.enabled, hub.truenas.cfg.url = True, "wss://nas.invalid"
    restarted: list[str] = []

    async def restart_app(name: str) -> None:
        restarted.append(name)

    monkeypatch.setattr(hub.truenas, "restart_app", restart_app)
    answers = {"radarr": True, "sonarr": False}

    async def fake_answers(h, svc):
        return answers.get(svc, True)

    monkeypatch.setattr(mediafix, "_answers", fake_answers)
    monkeypatch.setattr(hub.config.media_fix, "restart_wait_s", 10.0)
    p = await mediafix.run(hub, "service_restart", dry_run=True)
    assert p["preview"]["count"] == 1 and "Sonarr" in p["preview"]["summary"]

    async def back(svc):
        answers["sonarr"] = True

    out = await mediafix.run(hub, "service_restart", issue="sonarr-down", wait_s=0.01)
    answers["sonarr"] = True
    import asyncio

    for _ in range(40):
        r = mediafix.get_run(hub, out["run"])
        if r["state"] != "running":
            break
        await asyncio.sleep(0.5)
    assert restarted == ["sonarr"] and r["state"] == "done"
    monkeypatch.setitem(hub.config.media_fix.nas_apps, "sonarr", "thomascreek-hub")
    answers["sonarr"] = False
    await mediafix.run(hub, "service_restart", issue="sonarr-down", wait_s=1)
    assert restarted == ["sonarr"]


async def test_choose_another_copy_shows_the_swap_and_blocklists_the_stuck_one(hub, chain):
    r = chain["radarr"]
    r.rows = [{"id": 1, "movieId": 7, "movie": {"title": "Wicker", "year": 2026, "hasFile": False},
               "trackedDownloadState": "downloading", "status": "warning", "indexer": "TorrentLeech",
               "title": "Wicker.2026.Stuck", "statusMessages": [{"messages": ["torrent limit reached"]}]}]
    r.releases = [{"title": "Wicker.2026.Stuck", "approved": True, "guid": "g0", "indexerId": 1},
                  {"title": "Wicker.2026.1080p.AMZN", "approved": True, "guid": "g1", "indexerId": 2, "size": 5 * GIB,
                   "indexer": "Other", "seeders": 80, "releaseWeight": 10},
                  {"title": "Wicker.2026.Bad", "approved": False, "guid": "g2", "indexerId": 2}]
    p = await mediafix.run(hub, "other_release", title="radarr:7", dry_run=True)
    assert p["state"] == "preview" and "AMZN" in json.dumps(p["preview"]["items"])
    out = await mediafix.run(hub, "other_release", title="radarr:7", by="Dylan", wait_s=30)
    assert out["state"] == "done" and out["verified"]
    d = [c for c in r.calls if c[0] == "DELETE"][0]
    assert d[2]["params"]["blocklist"] == "true" and d[2]["params"]["removeFromClient"] == "false"
    assert ("POST", "/api/v3/release", {"guid": "g1", "indexerId": 2}) in r.calls


def test_api_is_admin_only_and_previews(hub, people, chain):
    dylan, avery = people["phones"]["Dylan"], people["phones"]["Avery"]
    assert avery.client.get("/v1/admin/pipeline/fixes", headers=avery.h).status_code == 403
    assert avery.client.post("/v1/admin/pipeline/fix", json={"fix": "recheck"}, headers=avery.h).status_code == 403
    chain["radarr"].rows = _stale(2)
    r = dylan.client.post("/v1/admin/pipeline/fix", json={"fix": "queue_clear_stale", "dry_run": True}, headers=dylan.h)
    assert r.status_code == 200 and r.json()["preview"]["count"] == 2
    r = dylan.client.post("/v1/admin/pipeline/fix", json={"fix": "queue_clear_stale"}, headers=dylan.h)
    run = r.json()["run"]
    assert dylan.client.get(f"/v1/admin/pipeline/fix/runs/{run}", headers=dylan.h).json()["fix"] == "queue_clear_stale"
    assert dylan.client.get("/v1/admin/pipeline/fix/runs", headers=dylan.h).json()["runs"][0]["by"] == "Dylan"
    assert dylan.client.post("/v1/admin/pipeline/fix", json={"fix": "nope"}, headers=dylan.h).status_code == 404
    r = dylan.client.post("/v1/admin/pipeline/fixes/seedbox_cleanup/auto", json={"on": True}, headers=dylan.h)
    assert r.status_code == 400


async def test_messages_never_carry_an_address(hub, chain, monkeypatch):
    from hub.adapters.base import Unreachable

    async def boom(**kw: Any) -> Any:
        raise Unreachable("cannot reach Seedbox at http://user:pw@10.0.0.5:8080/api: ConnectError")

    monkeypatch.setattr(hub.seedbox, "torrents", boom)
    out = await mediafix.run(hub, "seedbox_reannounce")
    assert not out["ok"] and "10.0.0.5" not in out["message"] and "pw" not in out["message"]


async def test_seedbox_signs_in_again_when_its_session_runs_out_and_never_logs_the_password(hub, caplog):
    import httpx

    sb = hub.seedbox
    hub.vault.set("seedbox.url", "http://seedbox.invalid/qbt")
    hub.vault.set("seedbox.username", "me")
    hub.vault.set("seedbox.password", "pw-very-secret")
    assert sb.enabled
    seen: list[str] = []
    state = {"sid": None, "logins": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path)
        if req.url.path.endswith("/auth/login"):
            state["logins"] += 1
            state["sid"] = f"s{state['logins']}"
            return httpx.Response(200, text="Ok.", headers={"set-cookie": f"SID={state['sid']}; path=/"})
        if f"SID={state['sid']}" not in req.headers.get("cookie", "") or state["logins"] == 1 and len(seen) == 2:
            return httpx.Response(403, text="Forbidden")
        return httpx.Response(200, json=[{"hash": "aa", "state": "stoppedUP"}])

    sb._client = httpx.AsyncClient(base_url=sb.cfg.url, transport=httpx.MockTransport(handler))
    rows = await sb.torrents()
    assert rows[0]["hash"] == "aa" and state["logins"] == 2  # first session refused once: signed in again
    assert "pw-very-secret" not in caplog.text


async def test_seedsync_settings_are_sent_encoded_twice(hub):
    import httpx

    ss = hub.seedsync
    ss.cfg.enabled, ss.cfg.url = True, "http://seedsync.invalid"
    got: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        got.append(req.url.raw_path.decode())
        if req.url.path == "/server/config/get":
            return httpx.Response(200, json={"lftp": {"num_max_parallel_downloads": 1}})
        return httpx.Response(200, text="ok")

    ss._client = httpx.AsyncClient(base_url=ss.cfg.url, transport=httpx.MockTransport(handler))
    hub.config.media_fix.seedsync_parallel = 4
    p = await mediafix.run(hub, "seedsync_parallel", dry_run=True)
    assert p["preview"]["items"][0]["detail"] == "1 → 4"
    await ss.set_config("lftp", "remote_path", "/a b")
    assert got[-1] == "/server/config/set/lftp/remote_path/%252Fa%2520b"


async def test_an_app_that_refuses_the_hubs_key_is_up_and_never_restarted(hub, monkeypatch):
    from hub.adapters.base import ServiceError, Unreachable

    hub.truenas.cfg.enabled, hub.truenas.cfg.url = True, "wss://nas.invalid"
    p, s = hub.prowlarr, hub.seedsync
    p.cfg.enabled, p.cfg.url = True, "http://prowlarr.invalid"
    s.cfg.enabled, s.cfg.url = True, "http://seedsync.invalid"

    async def refused() -> None:
        raise ServiceError("Indexers (Prowlarr) refused the hub's credential", 401)

    async def gone() -> None:
        raise Unreachable("cannot reach SeedSync")

    monkeypatch.setattr(p, "ping", refused)
    monkeypatch.setattr(s, "ping", gone)
    out = await mediafix.run(hub, "service_restart", dry_run=True)
    assert out["preview"]["count"] == 1 and "SeedSync" in out["preview"]["summary"]
    assert "Prowlarr" not in out["preview"]["summary"]


def test_seedsync_behind_a_login_uses_the_saved_user_and_password(hub):
    s = hub.seedsync
    assert s.auth_headers() == {}
    hub.vault.set("seedsync.username", "dylan")
    hub.vault.set("seedsync.password", "pw-very-secret")
    import base64

    assert s.auth_headers()["Authorization"] == "Basic " + base64.b64encode(b"dylan:pw-very-secret").decode()


async def test_seedsync_api_key_goes_in_the_x_api_key_header(hub):
    """Dec 23: SeedSync answered 401 "API key required"; the fork wants X-Api-Key on every /server route."""
    import httpx

    s = hub.seedsync
    s.cfg.enabled, s.cfg.url = True, "http://seedsync.invalid"
    hub.vault.set("seedsync.api_key", "ss-key-very-secret")
    assert s.auth_headers() == {"X-Api-Key": "ss-key-very-secret"}
    seen: list[str | None] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.headers.get("x-api-key"))
        return httpx.Response(200, json={"server": {"up": True}})

    s._client = httpx.AsyncClient(base_url=s.cfg.url, transport=httpx.MockTransport(handler))
    assert (await s.status())["server"]["up"] is True
    assert seen == ["ss-key-very-secret"]


async def test_rows_whose_film_was_imported_after_the_grab_count_as_leftovers(hub, chain):
    """Radarr's queue keeps the film as it was at grab time (hasFile false); the library knows better."""
    r = chain["radarr"]
    r.rows = [{**row, "movie": {"title": row["movie"]["title"], "hasFile": False}} for row in _stale(43)]
    r.on_disk = {100 + i for i in range(43)}
    p = await mediafix.run(hub, "queue_clear_stale", dry_run=True)
    assert p["preview"]["count"] == 43
    r.on_disk = set()
    assert (await mediafix.run(hub, "queue_clear_stale", dry_run=True))["preview"]["nothing"]


async def test_seedsync_restart_redeploys_the_nas_app_not_its_own_restart(hub, monkeypatch):
    """SeedSync's own restart command ran it out of file descriptors; the fix redeploys the NAS app."""
    hub.truenas.cfg.enabled, hub.truenas.cfg.url = True, "wss://nas.invalid"
    restarted: list[str] = []
    own: list[bool] = []

    async def restart_app(name: str) -> None:
        restarted.append(name)

    async def own_restart() -> None:
        own.append(True)

    monkeypatch.setattr(hub.truenas, "restart_app", restart_app)
    monkeypatch.setattr(hub.seedsync, "restart", own_restart)
    fix = mediafix.FIXES["seedsync_restart"]
    ctx = mediafix.Ctx(hub, fix, None, None, {})
    msg = await mediafix._do_sync_restart(ctx, mediafix.Preview("Restart SeedSync's copier."))
    assert restarted == ["seedsync"] and not own
    assert "NAS" in msg
