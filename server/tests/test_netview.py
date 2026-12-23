"""The Network area's overview and Security pages (hub/netview.py): one fast snapshot, kids only for what someone
does online (Dylan, Dec 23 2026: "Just kids for now. No adults anything"), and nothing here changes a rule."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from hub import netsense, netview
from tests.test_netsense import AVERY_MAC, DYLAN_MAC, ODD_MAC, THEO_MAC, TV_MAC, net  # noqa: F401  (fixture)
from tests.test_tv_downloads import _sign_in

GB = 1024 ** 3


def _alarm(aid: int, t: int, mac: str | None, name: str = "", ago_s: float = 3600, **remote: Any) -> dict[str, Any]:
    dev = {"id": mac, "name": name, "port_info": {"protocol": "tcp", "port": 8443}} if mac else {"id": "if:wan"}
    return {"aid": aid, "type": t, "ts": time.time() - ago_s, "message": f"alarm {aid} about 203.0.113.9",
            "device": dev, "remote": {"ip": "203.0.113.9", "domain": "far.example", **remote}}


ALARMS = [
    _alarm(1, 1, ODD_MAC, "MainPC", intel_category="malware", region="PK"),
    _alarm(2, 1, DYLAN_MAC, "Dylan's iPhone", intel_category="malware"),
    _alarm(3, 8, DYLAN_MAC, "Dylan's iPhone", domain="youtube.com"),       # a grown-up's video: dropped
    _alarm(4, 9, ODD_MAC, "Unknown"),                                       # nobody's gaming: dropped
    _alarm(5, 10, THEO_MAC, "Theo's iPad", domain="bad.example"),          # a child's: shown
    _alarm(6, 14, TV_MAC, "Living Room TV"),
    _alarm(7, 15, None, ago_s=7200),
    _alarm(8, 7, AVERY_MAC, "Avery's iPhone"),                              # a grown-up coming and going: dropped
]


@pytest.fixture
def fw(net, hub, monkeypatch):  # noqa: F811
    calls: list[str] = []
    state = {"delay": 0.0, "alarms": list(ALARMS)}

    async def box():
        calls.append("box")
        await asyncio.sleep(state["delay"])
        return {"gid": "g", "name": "140Thomas", "model": "goldpro", "version": "1.985", "online": True}

    async def alarms(limit: int = 50):
        calls.append("alarms")
        await asyncio.sleep(state["delay"])
        return state["alarms"]

    async def rules():
        calls.append("rules")
        await asyncio.sleep(state["delay"])
        return [{"id": "r1", "action": "block", "status": "active", "target": {"type": "internet"}},
                {"id": "r2", "action": "allow", "status": "active", "target": {"type": "domain"}},
                {"id": "r3", "action": "block", "status": "paused", "target": {"type": "category"}}]

    monkeypatch.setattr(hub.firewalla, "box", box)
    monkeypatch.setattr(hub.firewalla, "alarms", alarms)
    monkeypatch.setattr(hub.firewalla, "rules", rules)
    hub.netdevices.rows = [
        {"mac": m, "name": n, "online": on, "vendor": "Apple", "type": t, "network": "LAN 1", "gid": "g"}
        for m, n, on, t in ((DYLAN_MAC, "Dylan's iPhone", True, "phone"), (AVERY_MAC, "Avery's iPhone", False, "phone"),
                            (THEO_MAC, "Theo's iPad", True, "tablet"), (TV_MAC, "Living Room TV", True, "tv"),
                            (ODD_MAC, "MainPC", True, "desktop"))]
    hub.netdevices.rows_at = time.time()
    hub.__dict__.pop("_netview_cache", None)
    state["calls"] = calls
    return state


def test_snapshot_keeps_activity_to_the_kids_and_never_names_a_grown_up(fw, hub):
    snap = asyncio.run(netview.snapshot(hub))
    kinds = {(a["id"], a["device"]) for a in snap["alarms"]}
    assert kinds == {("1", "MainPC"), ("2", "A grown-up's device"), ("5", "Theo's iPad"), ("6", "Living Room TV"),
                     ("7", None)}
    text = repr(snap)
    for leak in ("youtube.com", "203.0.113.9", "Dylan's iPhone", "Avery's iPhone", "far.example"):
        assert leak not in text, leak
    pc = next(a for a in snap["alarms"] if a["id"] == "1")
    assert pc["detail"] == "reached a known malware address (PK)"
    theo = snap["kids"][0]
    assert theo["name"] == "Theo" and theo["paused"] is True and theo["devices"][0]["name"] == "Theo's iPad"
    assert snap["rules"]["active"] == 2 and snap["rules"]["paused"] == 1 and snap["rules"]["kids"] == 1
    assert snap["devices"]["total"] == 5 and snap["devices"]["online"] == 4
    assert [p["device"] for p in snap["ports"]] == ["Living Room TV"]
    assert any("security alarm" in n["text"] for n in snap["needs"])
    assert netview.badge(hub) == (len([n for n in snap["needs"] if n["level"] != "note"]), "bad")


def test_three_reads_at_once_and_cached(fw, hub):
    fw["delay"] = 0.3
    started = time.monotonic()
    asyncio.run(netview.snapshot(hub))
    assert time.monotonic() - started < 0.6          # box, alarms and rules in parallel
    n = len(fw["calls"])
    asyncio.run(netview.snapshot(hub))
    assert len(fw["calls"]) == n                       # second look comes from the cache


def test_a_slow_part_is_left_out_not_waited_for(fw, hub, monkeypatch):
    monkeypatch.setattr(netview, "CALL_S", 0.05)

    async def slow(limit: int = 50):
        await asyncio.sleep(1)
        return []

    monkeypatch.setattr(hub.firewalla, "alarms", slow)
    snap = asyncio.run(netview.snapshot(hub))
    assert snap["errors"] == {"alarms": "too slow"} and snap["needs"][0]["level"] == "bad"


def test_pages(fw, hub, people, home_client, away_client):
    assert away_client.get("/admin/network").status_code == 403
    _sign_in(home_client, people)
    first = home_client.get("/admin/network")             # nothing read yet: a placeholder, not a wait
    assert first.status_code == 200 and "data-src='/admin/network/part'" in first.text
    assert "Needs you" not in first.text
    part = home_client.get("/admin/network/part")
    assert part.status_code == 200 and "Needs you" in part.text and "<html" not in part.text
    page = home_client.get("/admin/network")               # now straight from the snapshot
    assert page.status_code == 200, page.text
    t = page.text
    assert "Kids' internet" in t and "Internet paused" in t and "Needs you" in t and "<svg class=nv-chart" in t
    assert 'href=/admin/network class=on' in t and "Security and rules" in t
    for leak in ("youtube.com", "203.0.113.9", "Avery&#x27;s iPhone</span>"):
        assert leak not in t, leak
    sec = home_client.get("/admin/network/security").text
    assert "Open to the internet" in sec and "port 8443 open to the internet" in sec and "Adult site" in sec
    assert "A grown-up&#x27;s device" in sec and "Dylan&#x27;s iPhone" not in sec
    old = home_client.get("/admin/network?view=kids&period=24h", follow_redirects=False)
    assert old.status_code == 307 and old.headers["location"].startswith("/admin/network/kids?")
    fresh = home_client.get("/admin/network?fresh=1", follow_redirects=False)
    assert fresh.status_code == 303
    assert "Open to the internet" in home_client.get("/admin/network/security/part").text
    away = home_client.__class__(home_client.app, base_url=str(home_client.base_url))
    assert away.get("/admin/network/part").status_code in (401, 403)


def test_page_never_waits_on_a_slow_firewalla(fw, hub, people, home_client):
    _sign_in(home_client, people)
    fw["delay"] = 1.0
    started = time.monotonic()
    r = home_client.get("/admin/network")
    assert r.status_code == 200 and time.monotonic() - started < 0.8


def test_devices_page_has_search_filters_and_one_dialog(fw, hub, people, home_client):
    _sign_in(home_client, people)
    t = home_client.get("/admin/network/devices").text
    assert t.count("<dialog") == 1 and t.count("data-edit>") == 5 and "id=dq" in t
    assert "data-f='online'" in t and "data-f='hidden'" in t and 'href=/admin/network/devices class=on' in t


def test_kids_daily_chart_drops_a_device_given_to_a_grown_up(fw, hub, people):  # noqa: F811
    today = netsense._today(hub)
    hub.db.kv_set(netsense.DAILY_KV, {today: {THEO_MAC: [2 * GB, 0], DYLAN_MAC: [5 * GB, 0]}})
    sc = netsense.Scope("kids", {"role": "admin"})
    days, who = netsense.daily(hub, sc)
    assert who == [(people["theo"]["id"], "Theo")] and days[-1][people["theo"]["id"]] == 2.0
    assert len(days) == 14 and DYLAN_MAC not in repr(days)
    hub.db.execute("DELETE FROM network_rules")
    hub.db.kv_set("presence.wifi_devices", {people["dylan"]["id"]: {"x": {"mac": THEO_MAC, "at": 1}}})
    days, who = netsense.daily(hub, sc)
    assert who == [] and all(set(d) == {"day", "label"} for d in days)


def test_stale_snapshot_shows_at_once_and_reads_behind(fw, hub):
    async def go():
        first = await netview.snapshot(hub)
        first["at"] -= netview.TTL_S + 5
        fw["delay"] = 0.5
        started = time.monotonic()
        again = await netview.snapshot(hub)
        assert time.monotonic() - started < 0.1 and again is first     # the old one, at once
        await hub._netview_task
        assert hub._netview_cache is not first
    asyncio.run(go())


def test_a_full_page_of_alarms_says_how_far_back_it_reaches(fw, hub, monkeypatch):
    monkeypatch.setattr(netview, "ALARM_LIMIT", 3)
    snap = asyncio.run(netview.snapshot(hub, fresh=True))
    assert snap["alarms_since"] and snap["alarms_since"] <= time.time() - 7000
