"""One Basement on the House page (hub/roomgroups.py), and the steam shower in it (Dylan, Dec 27 2026)."""

from __future__ import annotations

import asyncio
import time

import pytest

from hub import scans
from tests.test_house_rooms import sent
from tests.test_wall_map import _state


@pytest.fixture
def cellar(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(type(hub.house_rooms), "folder", tmp_path / "house_rooms")
    hub.house_rooms._rows = None
    hub.config.hub.dry_run = False
    for a, name in (("basement_bathroom", "Basement Bathroom"), ("basement_main_room", "Basement Main Room"),
                    ("dylans", "Den")):
        hub.home.areas[a] = {"id": a, "name": name, "floor_id": None, "symbol": "stairs", "shared": False}
    _state(hub, "light.bath", "on", "basement_bathroom", friendly_name="Bath")
    _state(hub, "light.movie", "off", "basement_main_room", friendly_name="Movie")
    _state(hub, "light.den", "on", "dylans", friendly_name="Den")
    _state(hub, "switch.shower_blower", "off", "basement_bathroom", friendly_name="Shower Blower")
    hub.home.states["climate.steam_shower"] = {"entity_id": "climate.steam_shower", "state": "off", "attributes": {
        "friendly_name": "Steam Shower", "current_temperature": 71, "temperature": 105}}


def _home(ph):
    r = ph.client.get("/v1/home", headers=ph.h)
    assert r.status_code == 200, r.text
    return r.json()


def _do(ph, **body):
    return ph.client.post("/v1/actions", headers=ph.h, json=body)


def _shower(body):
    return next((d for d in body["devices"] if d["id"] == "climate.steam_shower"), None)


def test_the_basement_is_one_group_and_its_rooms_stay_rooms(hub, people, cellar):
    body = _home(people["phones"]["Avery"])
    (g,) = body["groups"]
    assert (g["id"], g["name"], g["summary"]) == ("basement", "Basement", "2 lights on")
    assert set(g["room_ids"]) == {"basement_bathroom", "basement_main_room", "dylans"}
    assert set(g["room_ids"]) <= {r["id"] for r in body["rooms"]}
    assert "kitchen" not in g["room_ids"]


def test_its_3d_rooms_go_with_it_also_one_only_a_scan_knows(hub, people, cellar):
    for rid in ("basement_bathroom", "library", "attic"):
        hub.house_rooms.keep(rid, sent(rid))
    assert _home(people["phones"]["Avery"])["groups"][0]["model_ids"] == ["basement_bathroom"]
    # A closet that is no room in Home Assistant is tied to its scan, and the scan knows its floor.
    hub.house_rooms._of.update(library="scan:library", attic="scan:attic")
    hub.db.kv_set(scans.KV_HOUSE, {"rooms": [{"name": "Library", "story": -1}, {"name": "Attic", "story": 1}]})
    assert _home(people["phones"]["Avery"])["groups"][0]["model_ids"] == ["basement_bathroom", "library"]


def test_one_room_is_no_group_and_a_child_keeps_their_own(hub, people, cellar):
    assert "groups" not in _home(people["phones"]["Theo"])
    hub.home.areas["dylans"]["floor_id"] = "up"     # Home Assistant's own floor wins over the usual
    hub.home.areas["basement_main_room"]["hidden"] = True
    assert "groups" not in _home(people["phones"]["Avery"])


def test_the_map_on_the_wall_decides_where_a_room_is(hub, people, cellar):
    hub.wall_map.arrange({"rooms": {"theo_room": {"floor": "basement"}, "dylans": {"floor": "up"}}})
    got = set(_home(people["phones"]["Avery"])["groups"][0]["room_ids"])
    assert "theo_room" in got and "dylans" not in got


def test_the_steam_shower_is_in_the_bathroom_and_no_thermostat(hub, people, cellar):
    body = _home(people["phones"]["Avery"])
    d = _shower(body)
    assert (d["kind"], d["room_id"], d["available"], d["state"]["on"]) == ("shower", "basement_bathroom", True, False)
    assert d["actions"] == ["shower.preheat"]
    assert d["id"] in next(r for r in body["rooms"] if r["id"] == "basement_bathroom")["device_ids"]
    assert _shower(_home(people["phones"]["Theo"])) is None
    hub.home.states["climate.steam_shower"]["state"] = "unavailable"
    d = _shower(_home(people["phones"]["Avery"]))
    assert not d["available"] and not d["state"]["on"]


def test_starting_it_asks_for_a_face_and_always_has_an_end(hub, people, cellar):
    ph, start = people["phones"]["Avery"], {"action": "shower.preheat", "target": "climate.steam_shower"}
    refused = _do(ph, **start, params={"minutes": 15})
    assert refused.status_code == 428 and not hub.calls
    plan = hub.actions.plan(_subject(hub, ph), "shower.preheat", "climate.steam_shower", {"minutes": 15})
    assert plan.decision.allowed and plan.decision.tier == "secure"
    # The switch on its page in builds up to 62: 20 minutes.
    old = hub.actions.plan(_subject(hub, ph), "shower.set", "climate.steam_shower", {"on": True})
    assert (old.action, old.params["minutes"], old.decision.tier) == ("shower.preheat", 20, "secure")
    assert not hub.actions.plan(_subject(hub, people["phones"]["Theo"]), "shower.preheat", "climate.steam_shower",
                                {}).decision.allowed


async def _run(hub, ph, params):
    s = _subject(hub, ph)
    return await hub.actions.run(s, hub.actions.plan(s, "shower.preheat", "climate.steam_shower", params))


def test_it_heats_for_the_time_picked_and_stops_without_a_face(hub, people, cellar):
    ph = people["phones"]["Avery"]
    assert asyncio.run(_run(hub, ph, {"minutes": 15}))["message"] == "The steam shower is starting"
    assert ("climate", "set_hvac_mode", {"entity_id": "climate.steam_shower", "hvac_mode": "heat"}) in hub.calls
    (off,) = hub.timers.pending("steam.off")
    assert 14 * 60 < off["due_at"] - time.time() <= 15 * 60
    hub.home.states["climate.steam_shower"]["state"] = "heat"
    state = _shower(_home(ph))["state"]
    assert state["on"] and state["ends_at"]
    r = _do(ph, action="shower.preheat", target="climate.steam_shower", params={"on": False})
    assert r.status_code == 200, r.text
    assert ("climate", "set_hvac_mode", {"entity_id": "climate.steam_shower", "hvac_mode": "off"}) in hub.calls


def _subject(hub, ph):
    return hub.subject_for(hub.db.device(ph.device_id), at_home=True)
