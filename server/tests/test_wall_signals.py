"""The camera a wall shows over its page and the colour of its own light (hub/wallsignals.py)."""

from __future__ import annotations

import time
from datetime import datetime

import pytest

from .test_wall_cameras import cams  # noqa: F401  the house's cameras
from .test_wall_screens import _tablet


@pytest.fixture
def at_noon(hub, ordinary_day, monkeypatch):
    monkeypatch.setattr(hub.home_alerts, "quiet", lambda now: False)
    monkeypatch.setattr(hub.policy, "now", lambda: datetime(2026, 12, 23, 12, 0, tzinfo=hub.policy.tz))
    monkeypatch.setattr(hub.household, "open_things", list)
    monkeypatch.setattr(hub.alerts, "hazards", list)
    monkeypatch.setattr(hub.home, "appliances", list)
    monkeypatch.setattr(hub.housemode, "wall_for", lambda room, screens, own=None: {"screen": own, "light": None})


@pytest.fixture
def tablet(hub, home_client, people, cams, at_noon):  # noqa: F811
    return _tablet(hub, home_client, "Basement Wall Tablet", "android-wall", area="basement_main_room")


def _now(ph):
    r = ph.client.get("/v1/wall/now", headers=ph.h)
    assert r.status_code == 200, r.text
    return r.json()


def _event(cam="driveway", label="person", id_="e1", ago=1.0, **more):
    return {"id": id_, "camera": cam, "label": label, "start_time": time.time() - ago, **more}


def test_movement_is_a_small_card_that_goes_by_itself(hub, tablet, monkeypatch):
    assert _now(tablet)["alert"] is None
    hub.wall_signals.note(_event())
    got = _now(tablet)
    assert got["alert"]["kind"] == "movement" and got["alert"]["big"] is False
    assert got["alert"]["title"] == "Someone at Driveway" and 40 <= got["alert"]["left_s"] <= 45
    assert got["alert"]["camera"]["frame_url"] == "/v1/wall/cameras/driveway/frame.jpg"
    assert got["light"]["color"] == "#8FB4FF" and got["light"]["level"] < 0.5
    hub.wall_signals.note(_event("garden", "dog", "e2"))
    assert _now(tablet)["alert"]["title"] == "An animal at Garden", "the newest one"
    later = time.time() + 60
    monkeypatch.setattr("hub.wallsignals.time.time", lambda: later)
    assert _now(tablet)["alert"] is None


def test_traffic_old_news_and_quiet_hours_show_nothing(hub, tablet, monkeypatch):
    hub.wall_signals.note(_event(label="car"))
    hub.wall_signals.note(_event(id_="e2", false_positive=True))
    hub.wall_signals.note(_event(id_="e3", ago=7200))
    assert _now(tablet)["alert"] is None
    hub.wall_signals.note(_event(id_="e4"))
    monkeypatch.setattr(hub.home_alerts, "quiet", lambda now: True)
    assert _now(tablet)["alert"] is None


def test_the_same_visit_does_not_start_again(hub, tablet):
    told = []
    hub.bus.publish = lambda ev: told.append(ev["type"])
    hub.wall_signals.note(_event())
    hub.wall_signals.note(_event())
    assert told == ["wall_now"]


def test_the_doorbell_is_large_until_somebody_answers(hub, tablet, monkeypatch):
    hub.wall_signals.note(_event("garden"))
    monkeypatch.setattr(hub.home_alerts, "quiet", lambda now: True)
    hub.home_alerts.note_doorbell("event.front_door", "front_door")
    got = _now(tablet)
    assert got["alert"]["big"] is True and got["alert"]["camera"]["id"] == "front_door", "the night too"
    assert got["light"] == {"color": "#FFFFFF", "level": 1.0, "pulse": True, "why": "Someone's at the door"}
    soon = time.time() + 15
    monkeypatch.setattr("hub.wallsignals.time.time", lambda: soon)
    assert _now(tablet)["light"]["color"] == "#8FB4FF"
    hub.home_alerts.end("doorbell", reason="answered")
    assert _now(tablet)["alert"] is None
    assert hub.home_alerts.end("doorbell") == [], "answered once"


def test_alerts_switched_off_and_children(hub, tablet, people):
    hub.wall_signals.note(_event())
    hub.home_alerts.note_doorbell("event.front_door", "front_door")
    child = people["phones"]["Theo"]
    assert _now(child)["alert"] is None, "kids only when a grown-up switched it on"
    hub.home_alerts.set_settings({"kids": True})
    got = _now(child)["alert"]
    assert got["kind"] == "doorbell" and "camera" not in got, "told, without a camera they may not see"
    hub.home_alerts.set_settings({"enabled": False})
    assert _now(tablet)["alert"] is None


def test_the_light_goes_by_urgency(hub, tablet, monkeypatch):
    monkeypatch.setattr(hub.home, "appliances", lambda: [
        {"name": "Washer", "type": "washer", "available": True, "status": "Finished"}])
    assert _now(tablet)["light"]["why"] == "Washer is done"
    monkeypatch.setattr(hub.wall_tiles, "steam", lambda s, tile=None: {"on": True})
    assert _now(tablet)["light"]["why"] == "The steam shower is on"
    monkeypatch.setattr(hub.household, "open_things", lambda: [{"kind": "garage", "title": "Garage is open"}])
    assert _now(tablet)["light"]["why"] != "Garage is open", "not in the middle of the day"
    monkeypatch.setattr(hub.policy, "now", lambda: datetime(2026, 12, 23, 23, 0, tzinfo=hub.policy.tz))
    assert _now(tablet)["light"]["why"] == "Garage is open"
    monkeypatch.setattr(hub.home_alerts, "quiet", lambda now: True)
    assert _now(tablet)["light"]["level"] < 0.2, "dim at night"
    hub.home.states["binary_sensor.sink_leak"] = {"state": "on", "attributes": {
        "device_class": "moisture", "friendly_name": "Kitchen sink"}}
    monkeypatch.setattr(hub.alerts, "hazards", lambda: ["binary_sensor.sink_leak"])
    got = _now(tablet)["light"]
    assert got["why"] == "Water leak: Kitchen sink" and got["pulse"] is True


def test_a_school_morning_counts_down(hub, tablet, monkeypatch):
    monkeypatch.setattr(hub.housemode, "school_day", lambda day: (True, "School day"))
    monkeypatch.setattr(hub.config.house_mode, "out_the_door", "08:15")
    for minute, color in ((0, None), (7, "#E8B04A"), (13, "#E5665A")):
        monkeypatch.setattr(hub.policy, "now", lambda m=minute: datetime(2026, 12, 2, 8, m, tzinfo=hub.policy.tz))
        got = _now(tablet)["light"]
        assert (got or {}).get("color") == color or color is None and "Out the door" not in str(got)


def test_a_light_that_fails_keeps_the_doorbell(hub, tablet, monkeypatch):
    def broken():
        raise RuntimeError("no")

    monkeypatch.setattr(hub.alerts, "hazards", broken)
    hub.home_alerts.note_doorbell("event.front_door", "front_door")
    got = _now(tablet)
    assert got["alert"]["big"] is True and got["light"] is None


def test_the_everyday_light_is_there_when_nothing_else_is(hub, tablet, people, monkeypatch):
    got = _now(tablet)["light"]
    assert got["color"] == "#5FD0B2" and got["why"] == "Everyday light" and got["pulse"] is False
    me = hub.subject_for(hub.db.device(tablet.device_id), True)
    glow = hub.wall.glow(me, tablet.device_id)
    assert glow and hub.wall_signals.now(me, None, "playing", glow)["light"] is None, "a film wants the dark"
    monkeypatch.setattr(hub.home, "appliances", lambda: [
        {"name": "Washer", "type": "washer", "available": True, "status": "Finished"}])
    assert _now(tablet)["light"]["why"] == "Washer is done", "news comes first"
    monkeypatch.setattr(hub.home, "appliances", list)
    monkeypatch.setattr(hub.wall, "mode", lambda: "away")
    assert _now(tablet)["light"] is None
    monkeypatch.setattr(hub.wall, "mode", lambda: "home_day")
    monkeypatch.setattr(hub.home_alerts, "quiet", lambda now: True)
    assert _now(tablet)["light"] is None


def test_the_everyday_light_can_be_changed_or_off(hub, tablet):
    saved = {k: v for k, v in hub.wall.screens()["basement"].items() if k != "id"}
    assert "glow" not in tablet.client.get("/v1/wall/screen", headers=tablet.h).json()["screen"]
    hub.wall.save_screen("basement", {**saved, "glow": {"color": "#FF0000", "level": 0.2}})
    assert _now(tablet)["light"]["color"] == "#FF0000"
    hub.wall.save_screen("basement", {**saved, "glow": False})
    assert _now(tablet)["light"] is None
    hub.wall.save_screen("basement", {k: v for k, v in saved.items() if k != "glow"})
    assert _now(tablet)["light"]["color"] == "#5FD0B2", "saved before there was one"
    for bad in ({"color": "teal"}, {"color": "#FF0000", "level": 3}, "on"):
        with pytest.raises(Exception, match="glow"):
            hub.wall.save_screen("basement", {**saved, "glow": bad})
