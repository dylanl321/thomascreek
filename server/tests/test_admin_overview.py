"""The admin Overview (hub/overview.py, routes/admin_overview.py): says whether the house is OK with the same list the
iPhone's Home card shows, keeps chores in House upkeep, shows what the hub fixed and restarted by itself and when, and
what changed. It is fast and never breaks when a part can't be read."""

from __future__ import annotations

import time
from datetime import datetime

import pytest

from hub import needsyou, overview, selffix

from tests.test_tv_downloads import _sign_in


def _down(key="service:mealie", title="Recipes is down"):
    return {"kind": "service", "key": key, "level": "bad", "title": title, "why": "ConnectError", "link": "#services",
            "action": "Open", "ref": "thomascreek://systems", "short": "Broken", "name": title}


def _chore(key="key:plex:warn", title="Plex key expires in 9 days"):
    return {"kind": "key_check", "key": key, "level": "warn", "title": title, "why": "Renew it", "link": "/admin",
            "action": "Open", "ref": "thomascreek://hubweb", "short": "Check soon", "name": title}


@pytest.fixture
def found(monkeypatch):
    state: list[dict] = []
    monkeypatch.setattr(needsyou, "items", lambda h, now=None: list(state))
    return state


def test_a_chore_is_upkeep_not_needs_you_like_the_home_card(hub, found):
    found[:] = [_chore()]
    b = overview.build(hub)
    assert b["level"] == "ok" and b["counts"]["needs"] == 0 and b["counts"]["upkeep"] == 1
    assert b["sentence"] == "Everything in the house is working."
    assert b["needs"] == hub.needs_you.current(list(found)) == []
    assert b["upkeep"][0]["title"] == "Plex key expires in 9 days"


def test_a_broken_service_needs_you_and_a_held_one_is_fixing(hub, found):
    found[:] = [_down(), _down("service:plex", "Plex is down")]
    b = overview.build(hub)
    assert b["level"] == "bad" and b["counts"]["bad"] == 2 and b["sentence"] == "2 things are broken."
    hub.self_fix.attempts["service:plex"] = selffix.Attempt(action="nas_start", at=time.time(),
                                                            settle_until=time.time() + 90, title="Plex is down")
    b = overview.build(hub)
    assert [i["title"] for i in b["needs"]] == ["Recipes is down"]
    assert b["counts"]["fixing"] == 1 and b["fixing"][0]["label"] == "Start its app on the NAS"


def test_fixes_chart_and_automatic_restarts_with_times(hub, found):
    # Today at noon: in the first hour of a day, "an hour ago" is yesterday (failed at 00:03, Dec 24 2026).
    now = datetime.now(hub.policy.now().tzinfo).replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
    selffix.log(hub, key="service:frigate", area="house", action="frigate_restart", by="hub", ok=True,
                words="Frigate froze, so the hub restarted it.", title="Frigate", now=now - 3600)
    selffix.log(hub, key="service:plex", area="house", action="nas_start", by="hub", ok=False,
                words="Started its app on the NAS. It didn't help.", title="Plex is down", now=now - 86400 - 60)
    selffix.log(hub, key="service:x", area="house", action="recheck", by="hub", ok=True,
                words="Checked it again: fixed.", title="Recipes is down", now=now - 120)
    selffix.log(hub, key="service:y", area="house", action="recheck", by="admin:p1", ok=True, words="ok", now=now - 60)
    b = overview.build(hub, now)
    f = b["fixes"]
    assert len(f["days"]) == 7 and f["fixed"] == 2 and f["tried"] == 1 and f["by_admin"] == 1
    assert f["days"][-1]["fixed"] == 2 and f["days"][-1]["restarts"] == 1 and f["days"][-2]["tried"] == 1
    kinds = [(r["kind"], r["ok"]) for r in b["restarts"]]
    assert ("frigate_restart", True) in kinds and ("nas_start", False) in kinds
    assert all(r["when"] for r in b["restarts"])
    assert b["counts"]["fixed"] == 2


def test_hub_restarts_are_remembered_and_a_hang_says_so(hub, found, monkeypatch, tmp_path):
    hangs = tmp_path / "hangs"
    hangs.mkdir()
    monkeypatch.setattr(overview, "_hangs_dir", lambda h: hangs)
    monkeypatch.setenv("HUB_BUILD", "aaaaaaa1")
    hub.started_at = time.time() - 7200
    overview.boots(hub)
    # The hub hangs, its watchdog writes a note, and it starts again.
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(time.time() - 3700))
    (hangs / f"hang-{stamp}.txt").write_text("stuck")
    hub.started_at = time.time() - 3600
    overview.boots(hub)
    # Then it is updated to a new build.
    monkeypatch.setenv("HUB_BUILD", "bbbbbbb2")
    hub.started_at = time.time() - 60
    b = overview.build(hub)
    kinds = [r["kind"] for r in b["restarts"]]
    assert kinds[:2] == ["hub_update", "hub_hang"]
    assert any(c["words"] == "The hub was updated" and c["what"] == "aaaaaaa → bbbbbbb" for c in b["changes"])
    assert len(hub.db.kv_get(overview.KV_BOOTS)) == 3
    overview.build(hub)
    assert len(hub.db.kv_get(overview.KV_BOOTS)) == 3  # the same start is remembered once


def test_what_changed_shows_setup_changes_not_everyday_use_and_never_values(hub, people, found):
    dylan = people["dylan"]["id"]
    hub.db.log("admin.secret_set", "ok", person_id=dylan, target="tmdb.api_key", params={"value": "SECRET123"},
               source="web")
    hub.db.log("admin.secret_set", "ok", person_id=dylan, target="omdb.api_key", source="web")
    hub.db.log("lights.control", "ok", person_id=dylan, target="light.kitchen")
    hub.db.log("people.create", "ok", person_id=dylan, target=people["theo"]["id"])
    hub.db.log("mcp.approval", "waiting", person_id=dylan, target="r1")
    rows = overview.build(hub)["changes"]
    words = [r["words"] for r in rows]
    assert "Saved a key" in words and "Added a person" in words
    assert not any("light" in (r["what"] or "") for r in rows) and "Outside AI app approval" not in words
    key = next(r for r in rows if r["words"] == "Saved a key")
    assert key["n"] == 2 and "tmdb.api_key" in key["what"] and key["who"] == people["dylan"]["name"]
    person = next(r for r in rows if r["words"] == "Added a person")
    assert person["what"] == people["theo"]["name"]
    assert "SECRET123" not in str(rows)


def test_one_part_failing_never_breaks_the_page(hub, found, monkeypatch):
    from hub import tvstate

    def boom(*a, **k):
        raise RuntimeError("nope")

    monkeypatch.setattr(tvstate, "rows", boom)
    b = overview.build(hub)
    assert b["areas"]["tvs"] is None and b["areas"]["people"] is not None


def test_the_page_draws_every_part_and_links_each_graphic(hub, people, home_client, found):
    found[:] = [_down(), _chore()]
    selffix.log(hub, key="service:frigate", area="house", action="frigate_restart", by="hub", ok=True,
                words="Frigate froze, so the hub restarted it.", title="Frigate")
    _sign_in(home_client, people)
    t0 = time.perf_counter()
    page = home_client.get("/admin").text
    took = time.perf_counter() - t0
    assert "1 thing is broken." in page and "Needs you" in page and "Recipes is down" in page
    assert "House upkeep" in page and "Plex key expires in 9 days" in page
    assert "Automatic restarts" in page and "Frigate froze" in page
    assert "What changed" in page and "The house at a glance" in page
    for href in ("/admin/devices", "/admin/connections", "/admin/media", "/admin/people", "/admin/ai",
                 "/admin/updates"):
        assert f"href={href}>" in page
    assert "<svg class=chart" in page and "id=ov" in page and "this page took" in page
    assert took < 1.0


def test_signed_out_overview_shows_the_code_page(home_client):
    page = home_client.get("/admin").text
    assert "Sign in with the app" in page and "The house at a glance" not in page


def test_loose_ends_show_when_the_links_page_is_there(hub, found, monkeypatch):
    import sys
    import types

    from hub.routes import admin_overview

    assert overview.build(hub)["loose"] in (None, {"n": 0, "bad": 0, "top": []}) or "hub.links" in sys.modules
    fake = types.ModuleType("hub.links")
    fake.loose_ends = lambda h: [{"ref": "tv:1", "level": "warn", "text": "Den TV is on but not on the network",
                                  "next": "Check its Wi-Fi"}, {"ref": "x", "level": "na", "text": "ignored"}]
    monkeypatch.setitem(sys.modules, "hub.links", fake)
    b = overview.build(hub)
    assert b["loose"]["n"] == 2 and b["loose"]["top"][0]["text"].startswith("Den TV")  # as How it connects counts
    html = admin_overview._loose(b)
    assert "Loose ends" in html and "/admin/links" in html


def test_connections_count_matches_the_connections_page_and_the_menu_badge(hub, found):
    from hub.routes import admin_web, connections_web

    s = overview.build(hub)["areas"]["services"]
    sm = connections_web.summary(hub)
    assert s["total"] == sm["total"] and s["needs_you"] == sm["needs_you"] and len(s["bars"]) == sm["total"]
    badge = admin_web._counts(hub).get("/admin/connections", (0, ""))[0]
    assert badge == sm["needs_you"]
