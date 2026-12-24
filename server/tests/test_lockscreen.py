"""Idea 13: one thing owns the Lock Screen. The hub picks at most one Live Activity per person; safety always wins."""

from __future__ import annotations

import asyncio
import time

from hub import lockscreen, nowplaying_live

from tests.test_nowplaying_live import FakeApns, _playing
from tests.test_tvs import _tv


def _it(kind, urgency, subject=None, score=None, until=None):
    return lockscreen.item(kind, subject or kind, urgency, kind, symbol="circle", score=score, until=until)


def test_choose_urgency_then_score_and_the_card_up_stays():
    now = 1000.0
    pkg, laundry = _it("package", "fyi"), _it("laundry", "soon")
    leak = _it("hazard", "safety")
    assert lockscreen.choose([pkg, laundry], now=now)["kind"] == "laundry"
    assert lockscreen.choose([pkg, laundry, leak], current="laundry", now=now)["kind"] == "hazard"
    # Two of the same weight don't take turns: the one already up keeps the Lock Screen.
    bed = _it("bedtime", "soon")
    assert lockscreen.choose([laundry, bed], current="bedtime", now=now)["kind"] == "bedtime"
    assert lockscreen.choose([laundry, bed], now=now)["kind"] == "laundry"
    # A moment that is over is gone; nothing left means nothing on the Lock Screen.
    assert lockscreen.choose([_it("package", "fyi", until=now - 1)], now=now) is None
    held = {**pkg, "held": {"by": "devices", "reason": "dead"}}
    assert lockscreen.choose([held], now=now) is None


def test_the_editor_can_hold_items_but_never_a_safety_one(hub, people):
    class Ed:
        def ctx(self, subject, screen, owner=None):
            assert screen == "lock" and owner == f"person:{people['dylan']['id']}"
            return {}

        def edit(self, items, ctx):
            return []  # holds everything

    hub.editor = Ed()  # type: ignore[attr-defined]
    try:
        items = [_it("package", "fyi"), _it("hazard", "safety")]
        assert [i["kind"] for i in lockscreen._edit(hub, people["dylan"], items)] == ["hazard"]
    finally:
        del hub.editor


def _tokens(home_client, ph, start, running=None):
    r = home_client.post("/v1/devices/live-activity", headers=ph.h, json={"lock_start_token": start, "env": "sandbox"})
    assert r.status_code == 200, r.text
    if running:
        r = home_client.post("/v1/devices/live-activity", headers=ph.h,
                             json={"lock_activity_token": running, "activity_id": "m1", "env": "sandbox"})
        assert r.status_code == 200, r.text


def _events(apns, token=None):
    return [(t, p["aps"]["event"]) for t, p, _ in apns.sent if token is None or t == token]


def test_a_package_takes_the_lock_screen_from_now_playing(hub, home_client, people, monkeypatch):
    monkeypatch.setattr(lockscreen, "_bedtimes", lambda h, person, now: [])  # run at bedtime, that card would come first
    monkeypatch.setattr(nowplaying_live, "kick", lambda h: None)
    monkeypatch.setattr(lockscreen, "kick", lambda h: None)
    _, tv_headers = _tv(hub, home_client)
    apns = FakeApns()
    hub.apns = apns  # type: ignore[assignment]
    dylan = people["phones"]["Dylan"]
    home_client.post("/v1/devices/live-activity", headers=dylan.h, json={"now_playing_start_token": "aa11"})
    _tokens(home_client, dylan, "ee11")

    # Only the TV: Now playing owns the Lock Screen, no House moment card.
    _playing(home_client, tv_headers, "Bluey", people["dylan"]["id"])
    asyncio.run(lockscreen.sync(hub))
    assert _events(apns) == [("aa11", "start")]
    assert lockscreen.owner(hub, people["dylan"]["id"])["kind"] == "now_playing"
    home_client.post("/v1/devices/live-activity", headers=dylan.h,
                     json={"now_playing_activity_token": "bb11", "activity_id": "np1"})

    # A package at the door: the TV card ends and one House moment card starts, for Dylan only.
    apns.sent.clear()
    hub.alerts.record("package", "A package at the front door", "Front door", [people["dylan"]])
    asyncio.run(lockscreen.sync(hub))
    assert sorted(_events(apns)) == [("bb11", "end"), ("ee11", "start")]
    start = [p for t, p, _ in apns.sent if t == "ee11"][0]["aps"]
    assert start["attributes-type"] == "HouseMomentAttributes"
    assert start["content-state"]["kind"] == "package" and start["content-state"]["urgency"] == "fyi"
    assert start["stale-date"] > time.time()

    # Nothing changes: nothing is sent, and Now playing doesn't come back while the package owns the screen.
    apns.sent.clear()
    asyncio.run(lockscreen.sync(hub))
    assert apns.sent == []

    # The package moment passes: the House moment card ends and Now playing comes back for the same show.
    home_client.post("/v1/devices/live-activity", headers=dylan.h,
                     json={"lock_activity_token": "ff11", "activity_id": "m1"})
    apns.sent.clear()
    hub.db.execute("DELETE FROM alert_log WHERE kind='package'")
    asyncio.run(lockscreen.sync(hub))
    assert sorted(_events(apns)) == [("aa11", "start"), ("ff11", "end")]


def test_a_leak_replaces_the_card_in_place_and_lights_it_up(hub, home_client, people, monkeypatch):
    monkeypatch.setattr(lockscreen, "_bedtimes", lambda h, person, now: [])  # run at bedtime, that card would come first
    monkeypatch.setattr(lockscreen, "kick", lambda h: None)
    apns = FakeApns()
    hub.apns = apns  # type: ignore[assignment]
    dylan, avery = people["phones"]["Dylan"], people["phones"]["Avery"]
    _tokens(home_client, dylan, "ee11", running="ff11")
    _tokens(home_client, avery, "ee22", running="ff22")
    hub.alerts.record("package", "A package at the front door", "Front door", [people["dylan"], people["avery"]])
    asyncio.run(lockscreen.sync(hub))
    assert sorted(_events(apns)) == [("ff11", "update"), ("ff22", "update")]
    assert all("alert" not in p["aps"] for _, p, _ in apns.sent)  # a package is quiet

    apns.sent.clear()
    hub.alerts._hazard_open["binary_sensor.basement_leak"] = {"what": "Water leak", "people": [people["dylan"]["id"]],
                                                             "at": time.time()}
    asyncio.run(lockscreen.sync(hub))
    assert _events(apns) == [("ff11", "update")]  # Avery wasn't told about the leak: her package stays
    aps = apns.sent[0][1]["aps"]
    assert aps["content-state"]["kind"] == "hazard" and aps["content-state"]["urgency"] == "safety"
    assert aps["alert"]["title"].startswith("Water leak")

    # The leak clears: the package comes back, quietly.
    apns.sent.clear()
    hub.alerts._hazard_open.clear()
    asyncio.run(lockscreen.sync(hub))
    assert _events(apns) == [("ff11", "update")] and "alert" not in apns.sent[0][1]["aps"]
    assert apns.sent[0][1]["aps"]["content-state"]["kind"] == "package"


def test_the_doorbell_ends_the_card_and_it_comes_back_after(hub, home_client, people, monkeypatch):
    monkeypatch.setattr(lockscreen, "kick", lambda h: None)
    apns = FakeApns()
    hub.apns = apns  # type: ignore[assignment]
    dylan = people["phones"]["Dylan"]
    _tokens(home_client, dylan, "ee11", running="ff11")
    hub.alerts.record("package", "A package at the front door", "Front door", [people["dylan"]])
    asyncio.run(lockscreen.sync(hub))

    apns.sent.clear()
    hub.household.ring = {"at": time.time(), "people": [people["dylan"]["id"]]}
    asyncio.run(lockscreen.sync(hub))
    assert _events(apns) == [("ff11", "end")]
    assert lockscreen.owner(hub, people["dylan"]["id"])["kind"] == "doorbell"

    apns.sent.clear()
    hub.household.ring = None
    asyncio.run(lockscreen.sync(hub))
    assert _events(apns) == [("ee11", "start")]


def test_now_playing_stays_on_a_phone_without_the_new_card(hub, home_client, people, monkeypatch):
    """Dec 23: before the app build with the House moment card, a package or a weather watch took Now playing away
    and nothing came in its place."""
    monkeypatch.setattr(nowplaying_live, "kick", lambda h: None)
    monkeypatch.setattr(lockscreen, "kick", lambda h: None)
    _, tv_headers = _tv(hub, home_client)
    apns = FakeApns()
    hub.apns = apns  # type: ignore[assignment]
    dylan = people["phones"]["Dylan"]
    home_client.post("/v1/devices/live-activity", headers=dylan.h, json={"now_playing_start_token": "aa11"})
    hub.alerts.record("package", "A package at the front door", "Front door", [people["dylan"]])
    _playing(home_client, tv_headers, "Bluey", people["dylan"]["id"])
    asyncio.run(lockscreen.sync(hub))
    assert _events(apns) == [("aa11", "start")]
    assert lockscreen.owner(hub, people["dylan"]["id"])["kind"] == "now_playing"


def test_switched_off_means_no_card(hub, home_client, people, monkeypatch):
    monkeypatch.setattr(lockscreen, "kick", lambda h: None)
    apns = FakeApns()
    hub.apns = apns  # type: ignore[assignment]
    dylan = people["phones"]["Dylan"]
    _tokens(home_client, dylan, "ee11")
    r = home_client.put("/v1/alerts", headers=dylan.h, json={"prefs": {"lock_screen": False}})
    assert r.status_code == 200, r.text
    assert hub.alerts.prefs(people["dylan"]["id"])["lock_screen"] is False
    hub.alerts.record("package", "A package at the front door", "Front door", [people["dylan"]])
    asyncio.run(lockscreen.sync(hub))
    assert apns.sent == []


def test_bedtime_counts_down_for_the_child_and_the_parents(hub, people, monkeypatch):
    from datetime import datetime

    from hub import smart

    monkeypatch.setattr(smart, "_bedtime", lambda sm, p: 20 * 60 + 30)
    tz = hub.policy.tz
    now = datetime(2026, 12, 23, 20, 10, tzinfo=tz).timestamp()
    kid = lockscreen._bedtimes(hub, hub.db.person(people["theo"]["id"]), now)
    mom = lockscreen._bedtimes(hub, hub.db.person(people["avery"]["id"]), now)
    assert kid[0]["payload"]["title"] == "Bedtime" and mom[0]["payload"]["title"] == "Theo's bedtime"
    assert kid[0]["payload"]["endsAtUnix"] == datetime(2026, 12, 23, 20, 30, tzinfo=tz).timestamp()
    late = datetime(2026, 12, 23, 20, 31, tzinfo=tz).timestamp()
    assert lockscreen._bedtimes(hub, hub.db.person(people["theo"]["id"]), late) == []


def test_weather_watch_matters_more_when_you_are_out(hub, people, monkeypatch):
    watch = {"id": "w1", "event": "Flood Watch", "level": "watch", "onset": None, "ends": None}
    monkeypatch.setattr(hub.forecasts, "cached_home_alerts", lambda: [watch])
    dylan = hub.db.person(people["dylan"]["id"])
    now = time.time()
    facts = lockscreen.house_facts(hub, now)
    home = [i for i in lockscreen.candidates(hub, dylan, facts, now) if i["kind"] == "weather"]
    assert home[0]["urgency"] == "soon"
    monkeypatch.setattr(hub.household, "presence", lambda p: {"home": False})
    away = [i for i in lockscreen.candidates(hub, dylan, facts, now) if i["kind"] == "weather"]
    assert away[0]["urgency"] == "act" and "out" in (away[0]["payload"]["detail"] or "")
    theo = hub.db.person(people["theo"]["id"])
    assert not [i for i in lockscreen.candidates(hub, theo, facts, now) if i["kind"] == "weather"]
