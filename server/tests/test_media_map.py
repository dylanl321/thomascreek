"""The media pipeline map (/admin/media): always seven steps in order, known words only, no addresses, a thin map
from what the hub already watches when the detector isn't there, and fixes that need the page's CSRF token, ask
the fix module first, and run only safe re-reads without it."""

from __future__ import annotations

import json
import types

from hub import mediamap
from tests.test_tv_downloads import _sign_in
from tests.test_why_broken import _arrs, _quota_rows


def test_any_snapshot_draws_seven_steps_in_order_with_known_words():
    bad = "full at http://u:p@seed.example.com"
    m = mediamap.normalize({"steps": [{"id": "fetch", "status": "bad", "headline": bad},
                                      {"id": "nonsense", "status": "ok"}],
                            "issues": [{"id": "x", "step": "fetch", "status": "warn", "title": "slow"},
                                       {"id": "y", "step": "bring", "status": "stuck", "title": "down"}],
                            "titles": [{"key": "radarr:1", "name": "Wicker", "step": "fetch", "status": "ok"},
                                       {"key": "radarr:2", "name": "Odd", "step": "moon", "status": "weird"}]})
    assert [s["id"] for s in m["steps"]] == list(mediamap.STEP_IDS)
    fetch = m["steps"][2]
    assert fetch["status"] == "stuck" and fetch["word"] == "Stuck" and "seed.example.com" not in json.dumps(m)
    assert all(s["status"] == "unknown" for s in m["steps"] if s["id"] != "fetch")
    assert [i["id"] for i in m["issues"]] == ["y", "x"]  # stuck first
    assert m["titles"][0]["status"] == "moving"
    assert m["titles"][1]["step"] == "ask" and m["titles"][1]["status"] == "waiting"
    assert m["status"] == "stuck"


def test_the_example_is_the_real_jam_and_every_title_has_a_journey():
    m = mediamap.normalize(mediamap.demo(now=1_800_000_000))
    assert m["status"] == "stuck" and m["issues"][0]["id"] == "seedbox-quota"
    assert any(f["risk"] == "asks" for f in m["issues"][0]["fixes"])
    j = mediamap.journey(m, "demo:0")
    assert [s["status"] for s in j["journey"]][:3] == ["ok", "ok", "stuck"] and j["journey"][3]["status"] == "off"
    assert j["fixes"] and "1770 GB" in j["why"]
    assert len(m["history"]) == 48 and set(m["history"][-1]["steps"]) == set(mediamap.STEP_IDS)


async def test_without_the_detector_the_map_comes_from_the_download_watch(hub, monkeypatch):
    _arrs(hub, monkeypatch, _quota_rows(40))
    await hub.download_watch.check()
    m = await mediamap.snapshot(hub)
    assert m["source"] == "fallback"
    fetch = next(s for s in m["steps"] if s["id"] == "fetch")
    assert fetch["status"] == "stuck" and "40 stopped" in fetch["headline"]
    assert m["issues"] and m["issues"][0]["fixes"][0]["id"] == "downloads_recheck"
    assert next(s for s in m["steps"] if s["id"] == "bring")["status"] == "unknown"


async def test_the_detector_wins_when_it_is_there(hub):
    calls = []

    class Fake:
        def map(self):
            return {"version": "7", "steps": [{"id": "bring", "status": "slow", "headline": "29 waiting"}],
                    "history": [{"at": 1, "steps": {"bring": {"status": "slow", "moving": 1, "stuck": 0}}}]}

        async def stop(self):
            return None

        async def check(self, slow=False):
            calls.append("check" + (" slow" if slow else ""))

    hub.mediapipe = Fake()
    m = await mediamap.snapshot(hub, fresh=True)
    assert calls == ["check slow"] and m["version"] == "7" and m["steps"][3]["status"] == "slow"
    assert m["history"][0]["steps"]["bring"] == "slow"


def test_the_page_is_admin_only_and_draws_from_boot_data(hub, people, home_client, away_client):
    assert away_client.get("/admin/media").status_code == 403
    assert "Sign in" in home_client.get("/admin/media").text or "class=code" in home_client.get("/admin/media").text
    assert home_client.get("/admin/media/map.json").status_code == 401
    _sign_in(home_client, people)
    r = home_client.get("/admin/media")
    assert r.status_code == 200 and "id=pm-boot" in r.text and "Media pipeline" in r.text
    assert "img-src 'self'" in r.headers["content-security-policy"]
    assert "href=/admin/media class=on" in r.text
    demo = home_client.get("/admin/media/map.json?demo=1").json()
    assert demo["source"] == "demo" and len(demo["steps"]) == 7
    assert home_client.get("/admin/media/title.json?key=demo:0").json()["journey"]


async def test_a_fix_needs_the_token_and_only_safe_rereads_run_without_the_fix_module(hub, people, home_client,
                                                                                     monkeypatch):
    from hub.routes import mediamap_web

    monkeypatch.setattr(mediamap_web, "_fixer", lambda: None)  # the built-in fallback, as before hub/mediafix.py
    posted = _arrs(hub, monkeypatch, _quota_rows(30))
    await hub.download_watch.check()
    csrf = _sign_in(home_client, people)
    assert home_client.post("/admin/media/fix", json={"fix": "downloads_recheck"}).status_code == 403
    r = home_client.post("/admin/media/fix", json={"fix": "seedbox_cleanup", "issue": "seedbox-quota"},
                         headers={"X-CSRF": csrf}).json()
    assert r["ok"] is False and "isn't installed" in r["message"] and not posted
    r = home_client.post("/admin/media/fix", json={"fix": "downloads_recheck", "issue": "downloads-0"},
                         headers={"X-CSRF": csrf}).json()
    assert r["ok"] and posted and r["map"]["steps"][2]["id"] == "fetch"


async def test_the_fix_module_gets_the_press_with_its_confirm_token(hub, people, home_client, monkeypatch):
    got = []

    async def run(h, fix, issue=None, title=None, dry_run=False, by="", confirm=None, wait_s=20.0):
        got.append((fix, issue, title, dry_run, confirm, by))
        if dry_run:
            return {"ok": True, "state": "preview", "token": "t1", "preview": {"summary": "140 torrents"}}
        return {"ok": True, "state": "done", "message": "Removed 140"}

    fake = types.ModuleType("hub.mediafix")
    fake.run = run  # type: ignore[attr-defined]
    monkeypatch.setitem(__import__("sys").modules, "hub.mediafix", fake)
    import hub as hubpkg

    monkeypatch.setattr(hubpkg, "mediafix", fake, raising=False)
    csrf = _sign_in(home_client, people)
    body = {"fix": "seedbox_cleanup", "issue": "seedbox-quota"}
    pv = home_client.post("/admin/media/fix", json={**body, "dry_run": True}, headers={"X-CSRF": csrf}).json()
    assert pv["state"] == "preview" and pv["token"] == "t1" and pv["map"] is None
    done = home_client.post("/admin/media/fix", json={**body, "confirm": "t1"}, headers={"X-CSRF": csrf}).json()
    assert done["message"] == "Removed 140" and done["map"]
    assert got[1][4] == "t1" and got[1][5] == "Dylan"


async def test_posters_go_through_the_pages_own_cookie_route(hub, people, home_client):
    m = mediamap.normalize({"steps": [], "titles": [
        {"key": "radarr:7", "name": "Wicker", "poster": "/v1/pipeline/poster/radarr:7"},
        {"key": "radarr:8", "name": "Odd", "poster": "https://elsewhere.example/p.jpg"}]})
    assert m["titles"][0]["poster"] == "/admin/media/poster/radarr:7" and m["titles"][1]["poster"] is None

    class Fake:
        def map(self):
            return None

        async def stop(self):
            return None

        async def poster(self, key):
            return (b"\xff\xd8jpeg", "image/jpeg") if key == "radarr:7" else None

    hub.mediapipe = Fake()
    assert home_client.get("/admin/media/poster/radarr:7").status_code == 401
    _sign_in(home_client, people)
    r = home_client.get("/admin/media/poster/radarr:7")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content.startswith(b"\xff\xd8")
    assert home_client.get("/admin/media/poster/radarr:9").status_code == 204


def test_title_journey_keeps_all_seven_steps_when_the_detector_saw_only_one():
    snap = mediamap.normalize({"steps": [{"id": s, "status": "ok"} for s in mediamap.STEP_IDS],
                               "titles": [{"key": "radarr:1", "name": "A Film", "step": "file", "status": "stuck",
                                           "note": "Waiting to be filed"}]})
    base = mediamap.journey(snap, "radarr:1")
    got = mediamap._overlay(base["journey"], [{"step": "file", "status": "ok", "at": 100.0,
                                               "note": "No files found at http://u:p@nas.example.com"}])
    assert [j["step"] for j in got] == list(mediamap.STEP_IDS)
    filing = got[4]
    assert filing["status"] == "stuck" and filing["at"] == 100.0 and "nas.example.com" not in filing["note"]
    assert [j["status"] for j in got[:4]] == ["ok"] * 4 and got[5]["status"] == "off"
