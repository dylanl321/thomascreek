"""Alerts that arrive fast and leave when they're over (hub/alertlife.py, Alerts, Notifier.clear_group)."""

from __future__ import annotations

import asyncio
import time

import pytest

from hub import alerts as alerts_mod
from hub.push import PushResult

pytestmark = pytest.mark.usefixtures("ordinary_day")


@pytest.fixture
def apns(hub, people):
    """Every grown-up's phone has a push token; Apple answers after `delay` seconds."""
    hub.vault.set("apns.auth_key_p8", "k")
    hub.vault.set("apns.key_id", "ABC")
    hub.config.apns.team_id = "T"
    hub.frigate._info = {"140_frontdoor": {"enabled": True}, "140_driveway": {"enabled": True}}
    for i, name in enumerate(("Dylan", "Avery", "Theo")):
        hub.db.update("devices", "id", people["phones"][name].device_id,
                      {"apns_token": f"tok{i}", "apns_env": "sandbox"})
    for p in ("dylan", "avery", "theo"):
        hub.alerts.set_prefs(people[p]["id"], {"on": True})
    box: dict = {"sent": [], "delay": 0.0}

    async def fake_send(token, payload, **kw):
        if box["delay"]:
            await asyncio.sleep(box["delay"])
        box["sent"].append((token, payload, kw))
        return PushResult(True, 200)

    hub.apns.send = fake_send  # type: ignore[method-assign]
    return box


LEAK = {"device_class": "moisture", "friendly_name": "Laundry leak"}


def _auth(phone):
    return {"Authorization": f"Bearer {phone.token}"}


def _bell(hub):
    hub.home.states["event.front_doorbell"] = {"entity_id": "event.front_doorbell", "state": "2026-11-12T10:00:00",
                                               "attributes": {"device_class": "doorbell", "friendly_name": "Doorbell"}}


async def _ring(hub):
    return await hub.alerts.on_state("event.front_doorbell", {"state": "2026-11-12T10:00:00"},
                                     {"state": "2026-11-12T10:05:00", "attributes": {"device_class": "doorbell"},
                                      "last_changed": "2026-11-12T10:05:00+00:00"})


def _published(hub):
    out = []
    orig = hub.bus.publish

    def publish(ev, **kw):
        out.append((ev, kw))
        return orig(ev, **kw)

    hub.bus.publish = publish  # type: ignore[method-assign]
    return out


async def test_everyone_is_pushed_at_once_not_one_after_another(hub, people, apns):
    _bell(hub)
    apns["delay"] = 0.2
    t0 = time.monotonic()
    assert await _ring(hub) == 2  # the two grown-ups
    took = time.monotonic() - t0
    alerts = [s for s in apns["sent"] if s[2].get("push_type", "alert") == "alert"]
    assert len(alerts) == 2
    assert took < 0.35, took  # one Apple round trip, not one per person
    assert alerts[0][1]["group"] == "doorbell"  # the app clears by this name later


async def test_the_tv_hears_the_doorbell_before_the_phones(hub, people, apns):
    _bell(hub)
    order = []
    pub = _published(hub)
    orig = hub.apns.send

    async def send(token, payload, **kw):
        order.append("push")
        return await orig(token, payload, **kw)

    hub.apns.send = send  # type: ignore[method-assign]
    orig_raise = hub.home_alerts._raise

    def raise_(*a, **kw):
        order.append("tv")
        return orig_raise(*a, **kw)

    hub.home_alerts._raise = raise_  # type: ignore[method-assign]
    await _ring(hub)
    assert order[0] == "tv"
    assert any(e["type"] == "home_alert" for e, _ in pub)


async def test_opening_the_front_door_answers_the_ring_everywhere(hub, people, apns):
    _bell(hub)
    await _ring(hub)
    assert hub.db.one("SELECT COUNT(*) AS n FROM inbox WHERE group_key='doorbell' AND acked_at IS NULL", [])["n"] == 2
    pub = _published(hub)
    ended = []

    async def answered(door):
        ended.append(door)
        return 1

    hub.household.doorbell_answered = answered  # type: ignore[method-assign]
    apns["sent"].clear()
    await hub.alerts.on_state("lock.front_door", {"state": "locked"},
                              {"state": "unlocked", "attributes": {"friendly_name": "Front door"}})
    assert ended == ["Front door"]
    assert hub.db.one("SELECT COUNT(*) AS n FROM inbox WHERE group_key='doorbell' AND acked_at IS NULL", [])["n"] == 0
    clears = [s for s in apns["sent"] if s[2].get("push_type") == "background"]
    assert len(clears) == 2 and all(s[1]["clear_groups"] == ["doorbell"] for s in clears)
    assert any(e["type"] == "home_alert_end" and e["data"]["reason"] == "answered" for e, _ in pub)
    assert any(e["type"] == "alert_clear" and e["data"]["group"] == "doorbell" for e, _ in pub)
    # A second door opening later does nothing: the ring is already answered.
    apns["sent"].clear()
    await hub.alerts.on_state("lock.front_door", {"state": "locked"},
                              {"state": "unlocked", "attributes": {"friendly_name": "Front door"}})
    assert apns["sent"] == []


async def test_a_door_opening_with_no_ring_clears_nothing(hub, people, apns):
    await hub.alerts.on_state("lock.front_door", {"state": "locked"},
                              {"state": "unlocked", "attributes": {"friendly_name": "Front door"}})
    assert apns["sent"] == []


async def test_a_leak_that_dries_is_updated_never_removed(hub, people, apns):
    hub.home.states["binary_sensor.laundry_leak"] = {
        "entity_id": "binary_sensor.laundry_leak", "state": "off",
        "attributes": {"device_class": "moisture", "friendly_name": "Laundry leak"}}
    hub.alerts.__dict__.pop("_scanned", None)
    n = await hub.alerts.on_state("binary_sensor.laundry_leak", {"state": "off"},
                                  {"state": "on", "attributes": LEAK})
    assert n == 2  # children's hazard alerts start off
    first = [s for s in apns["sent"] if s[2].get("push_type", "alert") == "alert"]
    assert first[0][2]["collapse_id"] == "hazard:binary_sensor.laundry_leak"
    apns["sent"].clear()
    await hub.alerts.on_state("binary_sensor.laundry_leak", {"state": "on"},
                              {"state": "off", "attributes": LEAK})
    assert not any(s[2].get("push_type") == "background" for s in apns["sent"])  # nothing taken away
    quiet = [s for s in apns["sent"] if s[2].get("push_type", "alert") == "alert"]
    assert len(quiet) == 2 and all("sound" not in s[1]["aps"] for s in quiet)
    assert all(s[1]["aps"]["alert"]["body"].startswith("Dry again") for s in quiet)
    # The inbox keeps it: someone still has to look.
    assert hub.db.one("SELECT COUNT(*) AS n FROM inbox WHERE group_key=? AND acked_at IS NULL",
                      ["hazard:binary_sensor.laundry_leak"])["n"] == 2


async def test_a_garage_that_closes_takes_its_alert_away(hub, people, apns):
    eid = "cover.large_garage"
    hub.home.states[eid]["state"] = "open"
    hub.home.states[eid]["last_changed"] = "2026-11-12T01:00:00+00:00"
    hub.alerts.__dict__.pop("_scanned", None)
    assert await hub.alerts.check_garages() == 2
    apns["sent"].clear()
    hub.home.states[eid]["state"] = "closed"
    await hub.alerts.on_state(eid, {"state": "open"}, {"state": "closed", "attributes": {"device_class": "garage"}})
    clears = [s for s in apns["sent"] if s[2].get("push_type") == "background"]
    assert len(clears) == 2 and clears[0][1]["clear_groups"] == [f"garage:{eid}"]


async def test_a_camera_alert_leaves_after_the_person_does(hub, people, apns, monkeypatch):
    monkeypatch.setattr(alerts_mod, "LEFT_S", 0.01)
    e = {"id": "p1", "camera": "140_frontdoor", "label": "person", "has_snapshot": True, "start_time": time.time()}
    assert await hub.alerts.on_frigate(e) == 2
    apns["sent"].clear()
    assert await hub.alerts.frigate_ended({**e, "end_time": time.time()}) is True
    await asyncio.sleep(0.05)
    clears = [s for s in apns["sent"] if s[2].get("push_type") == "background"]
    assert len(clears) == 2 and clears[0][1]["clear_groups"] == ["cam:140_frontdoor"]
    # A late picture doesn't bring it back.
    assert await hub.alerts.refresh_frigate({**e, "frame_time": 5.0}) == 0


async def test_someone_new_on_the_camera_keeps_the_alert(hub, people, apns, monkeypatch):
    monkeypatch.setattr(alerts_mod, "LEFT_S", 0.05)
    e = {"id": "p1", "camera": "140_frontdoor", "label": "person", "has_snapshot": True, "start_time": time.time()}
    await hub.alerts.on_frigate(e)
    await hub.alerts.frigate_ended({**e, "end_time": time.time()})
    hub.alerts._last.clear()  # past the cooldown
    await hub.alerts.on_frigate({**e, "id": "p2"})
    apns["sent"].clear()
    await asyncio.sleep(0.1)
    assert not any(s[2].get("push_type") == "background" for s in apns["sent"])


async def test_packages_stay_when_the_carrier_leaves(hub, people, apns):
    e = {"id": "k1", "camera": "140_frontdoor", "label": "package", "has_snapshot": True, "start_time": time.time()}
    assert await hub.alerts.on_frigate(e) == 2
    assert await hub.alerts.frigate_ended({**e, "end_time": time.time()}) is False


async def test_an_event_heard_late_goes_to_history_not_to_phones(hub, people, apns):
    e = {"id": "old1", "camera": "140_frontdoor", "label": "person", "has_snapshot": True,
         "start_time": time.time() - 3600}
    assert await hub.alerts.on_frigate(e) == 0
    assert apns["sent"] == []
    assert hub.alerts.history(people["dylan"]["id"], kind="camera")


async def test_the_picture_replaces_the_alert_quietly(hub, people, apns):
    e = {"id": "s1", "camera": "140_frontdoor", "label": "person", "has_snapshot": False, "start_time": time.time()}
    await hub.alerts.on_frigate(e)
    apns["sent"].clear()
    assert await hub.alerts.refresh_frigate({**e, "has_snapshot": True, "frame_time": 3.0}) == 2
    assert all("sound" not in s[1]["aps"] and s[1]["aps"]["interruption-level"] == "passive" for s in apns["sent"])


async def test_reading_it_on_one_phone_clears_your_other_phones_only(hub, people, apns, home_client):
    e = {"id": "r1", "camera": "140_frontdoor", "label": "person", "has_snapshot": True, "start_time": time.time()}
    await hub.alerts.on_frigate(e)
    dylan = people["phones"]["Dylan"]
    second = hub.db.devices(people["dylan"]["id"])[0]
    hub.db.insert("devices", {**{k: v for k, v in second.items() if k != "id"}, "id": "dev_ipad",
                              "apns_token": "ipad", "name": "Dylan's iPad",
                              "public_key": "ipad-key"})
    apns["sent"].clear()
    iid = hub.db.one("SELECT id FROM inbox WHERE person_id=? AND group_key='cam:140_frontdoor'",
                     [people["dylan"]["id"]])["id"]
    r = home_client.post("/v1/alerts/seen", json={"inbox_id": iid}, headers=_auth(dylan))
    assert r.status_code == 200, r.text
    tokens = [s[0] for s in apns["sent"] if s[2].get("push_type") == "background"]
    assert tokens == ["ipad"]  # not the phone that opened it, not Avery's
    assert hub.db.one("SELECT acked_at FROM inbox WHERE id=?", [iid])["acked_at"]
    avery_row = hub.db.one("SELECT acked_at FROM inbox WHERE person_id=? AND group_key='cam:140_frontdoor'",
                           [people["avery"]["id"]])
    assert avery_row["acked_at"] is None


async def test_timings_add_up_per_stage(hub, people, apns, home_client):
    _bell(hub)
    await _ring(hub)
    e = {"id": "t1", "camera": "140_frontdoor", "label": "person", "has_snapshot": True, "start_time": time.time() - 2}
    await hub.alerts.on_frigate(e)
    out = hub.alerts.timings.summary()
    assert set(out["kinds"]) == {"doorbell", "camera"}
    cam = out["kinds"]["camera"]["stages"]
    assert cam["heard"]["p50"] >= 1.9 and cam["push_last"]["p50"] >= cam["heard"]["p50"]
    r = home_client.get("/v1/alerts/timings", headers=_auth(people["phones"]["Dylan"]))
    assert r.status_code == 200 and r.json()["feed"] == "http_poll"
    r = home_client.get("/v1/alerts/timings", headers=_auth(people["phones"]["Avery"]))
    assert r.status_code == 403


async def test_frigate_websocket_events_reach_the_alerts(hub, people, apns):
    import json

    raw = json.dumps({"topic": "events", "payload": json.dumps({"type": "new", "after": {
        "id": "w1", "camera": "140_frontdoor", "label": "person", "start_time": time.time(),
        "has_snapshot": True, "false_positive": False}})})
    await hub._on_frigate_ws(raw)
    assert hub._frigate_seen["w1"]["alerted"] is True
    await hub._on_frigate_ws(json.dumps({"topic": "140_frontdoor/audio/rms", "payload": 1.0}))  # skipped
    end = json.dumps({"topic": "events", "payload": json.dumps({"type": "end", "after": {
        "id": "w1", "camera": "140_frontdoor", "label": "person", "start_time": time.time(),
        "end_time": time.time(), "has_snapshot": True, "false_positive": False}})})
    await hub._on_frigate_ws(end)
    assert hub._frigate_seen["w1"]["ended"] is True
    assert hub.alerts._cam_last["cam:140_frontdoor"]["ended"]
    assert hub._frigate_ws_url() is None or hub._frigate_ws_url().endswith("/ws")
