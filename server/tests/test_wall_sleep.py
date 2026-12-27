"""The hours a wall tablet's screen is off, set on the tablet and on the Wall tablets page (hub/wallsleep.py)."""

from __future__ import annotations

from datetime import datetime

import pytest

from hub.wallpages import check

from .test_wall_screens import _tablet
from .test_wall_web import _no_fully, _sign_in

pytestmark = pytest.mark.usefixtures("ordinary_day")


@pytest.fixture(autouse=True)
def for_real(hub):
    hub.config.hub.dry_run = False


@pytest.fixture
def kitchen(hub, home_client, people):
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


@pytest.fixture
def master(hub, home_client, people):
    return _tablet(hub, home_client, "Master Wall Tablet", "android-wall", area="master")


def _screen(ph) -> dict:
    r = ph.client.get("/v1/wall/screen", headers=ph.h)
    assert r.status_code == 200, r.text
    return r.json()


def _set(ph, status=200, **params):
    r = ph.client.post("/v1/actions", json={"action": "wall.sleep", "params": params}, headers=ph.h)
    assert r.status_code == status, r.text
    return r.json()


def test_a_bedroom_starts_with_the_night_off_and_other_rooms_stay_on(hub, home_client, kitchen, master):
    assert _screen(kitchen)["sleep"] == {"on": False, "from": "22:00", "to": "06:30", "wake_s": 10, "set": True}
    assert _screen(master)["sleep"]["on"] is True
    bath = _tablet(hub, home_client, "Bath Wall Tablet", "android-wall", area="master_bathroom")
    assert _screen(bath)["sleep"]["on"] is False


def test_set_on_the_tablet_it_reaches_that_tablet_only(hub, kitchen, master, monkeypatch):
    told = []
    monkeypatch.setattr(hub.bus, "publish", lambda e, *a, **k: told.append(e["type"]))
    before = _screen(master)
    said = _set(kitchen, on=True)
    assert "Off from 10:00 PM to 6:30 AM. A touch lights it for 10 seconds." in str(said)
    assert {"wall_screen", "wall_page"} <= set(told)
    _set(kitchen, **{"from": "23:30"})
    _set(kitchen, wake_s="15")      # a choice sends its id, which is text
    assert _screen(kitchen)["sleep"] == {"on": True, "from": "23:30", "to": "06:30", "wake_s": 15, "set": True}
    assert _screen(master)["rev"] == before["rev"]


def test_what_makes_no_sense_is_refused_and_changes_nothing(kitchen):
    before = _screen(kitchen)["sleep"]
    for bad in ({}, {"from": "25:00"}, {"to": "22:00"}, {"wake_s": 2}, {"wake_s": "nan"}, {"wake_s": "soon"},
                {"on": "yes"}, {"device": "x"}):
        _set(kitchen, 400, **bad)
    assert _screen(kitchen)["sleep"] == before


def test_the_page_on_the_tablet_shows_the_hours_only_while_they_count(hub, kitchen):
    def page():
        r = kitchen.client.get("/v1/wall/page", params={"ref": "sleep:"}, headers=kitchen.h)
        assert r.status_code == 200, r.text
        return check(r.json())

    assert [c["id"] for s in page()["sections"] for c in s.get("controls") or []] == ["on"]
    _set(kitchen, on=True, to="06:45")
    controls = {c["id"]: c for s in page()["sections"] for c in s.get("controls") or []}
    assert list(controls) == ["on", "from", "to", "wake_s"]
    for c in list(controls.values())[1:]:
        assert c["value"] in [o["id"] for o in c["options"]]
    assert controls["to"]["options"][0] == {"id": "06:45", "title": "6:45 AM"}


def test_a_childs_tablet_and_a_phone_dont_set_it(hub, people, home_client):
    kid = _tablet(hub, home_client, "Bedroom Wall Tablet", "android-wall", area="theo_room")
    got = _screen(kid)["sleep"]
    assert got["on"] is True and got["set"] is False
    _set(kid, 403, on=False)
    assert kid.client.get("/v1/wall/page", params={"ref": "sleep:"}, headers=kid.h).status_code == 403
    dylan = people["phones"]["Dylan"]
    _set(dylan, 403, on=True)
    assert "sleep" not in _screen(dylan)


def test_the_wall_tablets_page_sets_the_same_thing(hub, people, home_client, kitchen, monkeypatch):
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch))
    csrf = _sign_in(people, home_client)
    hub.db.update("devices", "id", kitchen.device_id, {"app_version": "0.9.5"})
    page = home_client.get("/admin/wall").text
    assert "Screen at night" in page and "Works from app 0.9.7 on" in page
    form = {"csrf": csrf, "device": kitchen.device_id, "on": "1", "from": "21:15", "to": "07:00", "wake_s": "20"}
    r = home_client.post("/admin/wall/sleep", data=form, follow_redirects=False)
    assert r.status_code == 303
    assert _screen(kitchen)["sleep"] == {"on": True, "from": "21:15", "to": "07:00", "wake_s": 20, "set": True}
    hub.db.update("devices", "id", kitchen.device_id, {"app_version": "0.9.7"})
    page = home_client.get("/admin/wall").text
    assert "Off from 9:15 PM to 7:00 AM" in page and "Works from app" not in page
    r = home_client.post("/admin/wall/sleep", data={**form, "to": "21:15"}, follow_redirects=False)
    assert "Not+saved" in r.headers["location"] or "Not%20saved" in r.headers["location"]
    form.pop("on")
    home_client.post("/admin/wall/sleep", data=form, follow_redirects=False)
    assert _screen(kitchen)["sleep"]["on"] is False


def test_a_bed_scene_of_its_floor_makes_the_basement_dark_until_morning(hub, home_client, people, monkeypatch):
    def at(text):
        when = datetime.fromisoformat(text).replace(tzinfo=hub.policy.tz)
        monkeypatch.setattr(hub.policy, "now", lambda: when)
        return when

    def scene(eid, name, area, ran):
        hub.home.states[eid] = {"entity_id": eid, "state": ran, "attributes": {"friendly_name": name}}
        hub.home.entity_area[eid] = area

    room = {"name": "Basement Main Room", "floor_id": "low", "symbol": "sofa"}
    hub.home.areas.update({"basement_main_room": {"id": "basement_main_room", **room},
                           "low_bed": {**room, "id": "low_bed", "name": "Low bedroom"},
                           "top_bed": {**room, "id": "top_bed", "name": "Top bedroom", "floor_id": "top"}})
    tablet = _tablet(hub, home_client, "Basement Wall Tablet", "android-wall", area="basement_main_room")
    scene("scene.top", "Top Sleep", "top_bed", at("2026-12-01T21:00:00").isoformat())
    scene("scene.low", "Low Sleep", "low_bed", "unknown")
    at("2026-12-01T22:50:00")
    assert _screen(tablet)["screen"]["id"] == "basement" and "bed_scene" not in _screen(tablet)["screen"]
    assert _screen(tablet)["sleep"]["on"] is False, "another floor's bedtime is not this one's"
    scene("scene.low", "Low Sleep", "low_bed", at("2026-12-01T22:45:00").isoformat())
    at("2026-12-01T22:46:00")
    night = {"on": True, "from": "23:00", "to": "06:30", "wake_s": 60, "set": True}
    assert _screen(tablet)["sleep"] == night
    at("2026-12-02T03:00:00")
    assert _screen(tablet)["sleep"] == night
    at("2026-12-02T06:31:00")
    assert _screen(tablet)["sleep"]["on"] is False
    scene("scene.low", "Low Sleep", "low_bed", at("2026-12-02T14:00:00").isoformat())
    at("2026-12-02T14:20:00")
    assert _screen(tablet)["sleep"]["on"] is False, "a nap leaves the wall alone"
    scene("scene.low", "Low Sleep", "low_bed", at("2026-12-03T00:30:00").isoformat())
    at("2026-12-03T01:00:00")
    assert _screen(tablet)["sleep"]["from"] == "00:45"
    _set(tablet, on=True)
    assert _screen(tablet)["sleep"]["from"] == "22:00", "chosen hours win"
