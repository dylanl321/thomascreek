"""Dead smart home devices leave every screen after 3 days and become one fix per cause; plain names (Dec 23 2026)."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any

from hub.devnames import acceptable, clean, needs_tidy
from hub.devsweep import DEAD_AFTER_S, dead_since_from_history

from tests.conftest import HOME_IP  # noqa: F401 - shared fixtures

DAY = 86400.0


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _dead(eid: str, name: str, since: float, restored: bool = True) -> dict[str, Any]:
    attrs: dict[str, Any] = {"friendly_name": name}
    if restored:
        attrs["restored"] = True
    return {"entity_id": eid, "state": "unavailable", "attributes": attrs, "last_changed": _iso(since),
            "last_updated": _iso(since)}


def _house(hub, now: float) -> None:
    """Today's real picture, cut down: GE Home and Roborock gone from Home Assistant, the Master ecobee unpaired
    (homekit loaded, entity restored), a fresh outage on a lamp, and a lamp that's dead with its integration up."""
    home = hub.home
    old = now - 5 * DAY
    for st in (_dead("water_heater.ntz100487q_lower_oven", "NTZ100487Q Lower Oven", old),
               _dead("water_heater.vv142830_fridge", "VV142830 Fridge", old),
               _dead("sensor.vv142830_fridge_temp", "VV142830 Fridge Temperature", old),
               _dead("vacuum.s8_maxv_ultra", "", old),
               _dead("climate.master", "Master", old),
               _dead("climate.upstairs", "Upstairs", old),
               _dead("light.porch", "Porch", old, restored=False),
               _dead("light.desk", "Desk lamp", now - 3600, restored=False)):
        home.states[st["entity_id"]] = st
    for eid, area in (("water_heater.ntz100487q_lower_oven", "kitchen"), ("water_heater.vv142830_fridge", "kitchen"),
                      ("climate.master", "theo_room"), ("light.porch", "front"), ("light.desk", "living_room"),
                      ("vacuum.s8_maxv_ultra", "living_room")):
        home.entity_area[eid] = area
    home.entity_meta = {
        "water_heater.ntz100487q_lower_oven": {"platform": "ge_home"},
        "water_heater.vv142830_fridge": {"platform": "ge_home"},
        "sensor.vv142830_fridge_temp": {"platform": "ge_home"},
        "vacuum.s8_maxv_ultra": {"platform": "roborock"},
        "climate.master": {"platform": "homekit_controller", "config_entry_id": None},
        "climate.upstairs": {"platform": "homekit_controller", "config_entry_id": None},
        "light.porch": {"platform": "hue", "device_id": "dev_porch", "config_entry_id": "e_hue"},
        "light.desk": {"platform": "hue", "device_id": "dev_desk", "config_entry_id": "e_hue"},
        "light.kitchen": {"platform": "hue", "config_entry_id": "e_hue"},
    }
    home.states["climate.upstairs_2"] = {"entity_id": "climate.upstairs_2", "state": "heat_cool",
                                         "attributes": {"friendly_name": "Upstairs"}}
    sw = hub.devsweep
    sw.entries = {"e_hue": {"entry_id": "e_hue", "domain": "hue", "state": "loaded"},
                  "e_hk": {"entry_id": "e_hk", "domain": "homekit_controller", "state": "loaded"}}
    sw.entries_ok = True


def test_history_dates_a_device_from_its_last_real_state():
    start = 1000.0
    rows = [{"state": "on", "last_changed": _iso(1000)}, {"state": "unavailable", "last_changed": _iso(5000)},
            {"state": "on", "last_changed": _iso(6000)}, {"state": "unavailable", "last_changed": _iso(9000)}]
    assert dead_since_from_history(rows, start) == 9000
    assert dead_since_from_history([{"state": "unavailable", "last_changed": _iso(1200)}], start) == start
    assert dead_since_from_history([{"state": "on", "last_changed": _iso(1200)}], start) is None
    assert dead_since_from_history([], start) is None


def test_devices_dead_three_days_are_hidden_everywhere_and_come_back_by_themselves(hub, people, home_client):
    now = time.time()
    _house(hub, now)
    sw = hub.devsweep
    sw.sweep(now)
    assert sw.hidden("light.porch") and sw.hidden("climate.master")
    assert not sw.hidden("light.desk")  # an hour is not three days
    assert not sw.hidden("light.kitchen")

    snap = home_client.get("/v1/home", headers=people["phones"]["Dylan"].h).json()
    ids = {d["id"] for d in snap["devices"]}
    assert "light.porch" not in ids and "climate.master" not in ids
    assert "light.desk" in ids and "light.kitchen" in ids
    assert "water_heater.ntz100487q_lower_oven" not in hub.kitchen.ovens()

    # The room editor still lists it, marked
    d = hub.home.device("light.porch", _admin_subject(people), include_hidden=True)
    assert d is not None and d["dead_since"]

    # It answers again: shown at once, forgotten by the next sweep, and the apps are told to reload
    events: list[dict[str, Any]] = []
    hub.bus.publish = events.append  # type: ignore[method-assign]
    hub.home.states["light.porch"] = {**hub.home.states["light.porch"], "state": "off",
                                      "attributes": {"friendly_name": "Porch"}}
    assert not sw.hidden("light.porch")
    out = sw.sweep(now + 60)
    assert out["back"] == ["light.porch"] and "light.porch" not in sw.since
    assert any(e.get("data", {}).get("reason") == "devices_back" for e in events)
    snap = home_client.get("/v1/home", headers=people["phones"]["Dylan"].h).json()
    assert "light.porch" in {d["id"] for d in snap["devices"]}


def _admin_subject(people):
    from hub.policy import Subject

    return Subject(person_id=people["dylan"]["id"], role="admin")


def test_dead_since_survives_a_home_assistant_restart(hub):
    now = time.time()
    _house(hub, now)
    hub.devsweep.sweep(now)
    first = hub.devsweep.since["light.porch"]
    # Home Assistant restarts: last_changed is now, but the hub keeps its own date
    hub.home.states["light.porch"]["last_changed"] = _iso(now + 10)
    hub.devsweep._since = None  # read back from the database, as after a hub restart
    hub.devsweep.sweep(now + 20)
    assert hub.devsweep.since["light.porch"] == first


def test_one_fix_per_cause_with_plain_words(hub):
    now = time.time()
    _house(hub, now)
    hub.devsweep.sweep(now)
    causes = {c["key"]: c for c in hub.devsweep.causes()}
    assert set(causes) == {"missing:ge_home", "missing:roborock", "unpaired:homekit_controller", "leftover",
                           "offline:dev_porch"}
    ge = causes["missing:ge_home"]
    assert ge["title"] == "Add GE Home (SmartHQ) back to Home Assistant"
    assert ge["names"] == ["Lower oven", "Fridge"]  # sensors aren't named, model numbers are gone
    # The fridge's temperature sensor is hidden too but isn't a separate thing to fix
    assert len(ge["entities"]) == 2 and ge["watched"]  # a fridge the house can't watch
    assert hub.devsweep.hidden("sensor.vv142830_fridge_temp")
    assert "may be fine" in ge["why"] and "Add integration" in ge["fix"]
    # Master has no working copy: pair it again, never delete it. Upstairs has one: the old entry is a leftover.
    assert causes["unpaired:homekit_controller"]["entities"] == ["climate.master"]
    assert causes["unpaired:homekit_controller"]["title"] == "Pair Master with Home Assistant again"
    assert "HomeKit code" in causes["unpaired:homekit_controller"]["fix"]
    assert causes["leftover"]["entities"] == ["climate.upstairs"]
    assert causes["offline:dev_porch"]["title"] == "Porch isn't answering"
    jobs = hub.devsweep.upkeep_jobs(now)
    assert {j["key"] for j in jobs} == {f"devices:{k}" for k in causes}
    assert all(j["level"] == "warn" and j["title"] and j["why"] for j in jobs)
    items = {i["id"]: i for i in hub.devsweep.upkeep_items()}
    assert items["devices:missing:ge_home"]["urgency"] == "soon"
    assert items["devices:offline:dev_porch"]["urgency"] == "fyi"
    assert all(i["where"] == ["upkeep"] for i in items.values())


def test_many_offline_devices_of_one_integration_are_one_job_and_noise_is_left_out(hub):
    now = time.time()
    _house(hub, now)
    old = now - 5 * DAY
    home = hub.home
    for i in range(4):
        eid = f"light.govee_{i}"
        home.states[eid] = _dead(eid, f"H608B_{i}A{i}F", old, restored=False)
        home.entity_area[eid] = "living_room"
        home.entity_meta[eid] = {"platform": "govee_light_local", "device_id": f"dev_g{i}"}
    unnamed = "light.0xa4c138a3d254e82e"
    home.states[unnamed] = _dead(unnamed, "", old, restored=False)
    home.entity_area[unnamed] = "kitchen"
    home.entity_meta[unnamed] = {"platform": "mqtt", "device_id": "dev_z"}
    phone = "sensor.iphone_sim_2"
    home.states[phone] = _dead(phone, "iPhone SIM 2", old, restored=False)
    home.entity_meta[phone] = {"platform": "mobile_app", "device_id": "dev_phone"}
    long = "light.outdoor_left"
    home.states[long] = _dead(long, "Outdoor left up lighting do not turn off ever please", old, restored=False)
    home.entity_area[long] = "front"
    home.entity_meta[long] = {"platform": "wled", "device_id": "dev_w"}
    for dom in ("govee_light_local", "mqtt", "wled", "mobile_app"):
        hub.devsweep.entries[f"e_{dom}"] = {"entry_id": f"e_{dom}", "domain": dom, "state": "loaded"}
    hub.devsweep.sweep(now)
    causes = {c["key"]: c for c in hub.devsweep.causes()}
    many = causes["offline_many:govee_light_local"]
    assert many["title"] == "4 Govee devices aren't answering" and len(many["entities"]) == 4
    assert not any(k.startswith("offline:dev_g") for k in causes)
    assert causes["offline:dev_z"]["title"] == "An unnamed light isn't answering"
    assert causes["offline:dev_w"]["title"].startswith("Outdoor left up lighting do not turn off ever please")
    assert not any("dev_phone" in k for k in causes)  # a phone's own sensors aren't house devices
    assert hub.devsweep.hidden(phone)  # still hidden


def test_integration_that_cannot_sign_in_is_one_sign_in_job(hub):
    now = time.time()
    _house(hub, now)
    hub.devsweep.entries["e_hue"] = {"entry_id": "e_hue", "domain": "hue", "state": "setup_error",
                                     "reason": "Authentication failed"}
    hub.devsweep.sweep(now)
    causes = {c["key"]: c for c in hub.devsweep.causes()}
    assert causes["down:e_hue"]["title"] == "Sign in to Philips Hue again"
    assert "Authentication failed" in causes["down:e_hue"]["why"]


def test_editor_step_holds_dead_device_items_but_never_safety(hub):
    now = time.time()
    _house(hub, now)
    hub.devsweep.sweep(now)
    items = [{"id": "a", "subject": "device:light.porch", "urgency": "fyi", "payload": {"title": "Porch is on"}},
             {"id": "b", "subject": "device:light.porch", "urgency": "safety", "payload": {}},
             {"id": "c", "subject": "device:light.kitchen", "urgency": "fyi", "payload": {}}]
    out = hub.devsweep.editor_step(items, None)
    assert out[0]["held"]["by"] == "devices" and "Not responding for 5 days" == out[0]["held"]["reason"]
    assert not out[1].get("held") and not out[2].get("held")


def test_plain_names_follow_the_rules():
    assert clean("NTZ100487Q Lower Oven") == "Lower oven"
    assert clean("VV142830 Fridge Ice Boost") == "Fridge ice boost"
    assert clean("light.living_room_lamp") == "Living room lamp"
    assert clean("KITCHEN LIGHTS") == "Kitchen lights"
    assert clean("GE Fridge", manufacturer="GE Appliances") == "Fridge"
    assert clean("Dylan's office TV") == "Dylan's office TV"
    assert needs_tidy("NTZ100487Q Lower Oven") and needs_tidy("") and needs_tidy("s8_maxv_ultra")
    # Capitals and room words alone are not junk
    assert not needs_tidy("Living Room TV") and not needs_tidy("Basement Main Room Front Overhead")
    assert acceptable("Lower oven", "NTZ100487Q Lower Oven")
    assert not acceptable("Oven NTZ100487Q", "NTZ100487Q Oven")
    assert not acceptable("Lower oven with a very long name added", "NTZ100487Q Lower Oven")
    assert not acceptable("Avery's oven", "NTZ100487Q Oven")  # no person the name didn't have


class _FakeWs:
    ready = True
    enabled = True

    def __init__(self):
        self.sent: list[dict[str, Any]] = []

    async def request(self, msg, **_kw):
        self.sent.append(msg)
        return {}


def test_names_are_suggested_approved_in_one_batch_and_undone(hub, people, home_client, monkeypatch):
    home = hub.home
    home.states["water_heater.ntz100487q_lower_oven"] = {
        "entity_id": "water_heater.ntz100487q_lower_oven", "state": "off",
        "attributes": {"friendly_name": "NTZ100487Q Lower Oven", "operation_list": ["Bake"]}}
    home.states["switch.vv142830_ice_boost"] = {"entity_id": "switch.vv142830_ice_boost", "state": "off",
                                                "attributes": {"friendly_name": "VV142830 Fridge Ice Boost"}}
    home.entity_area["water_heater.ntz100487q_lower_oven"] = "kitchen"
    home.entity_area["switch.vv142830_ice_boost"] = "kitchen"

    class Thought:
        data = {"names": [{"id": "switch.vv142830_ice_boost", "name": "Ice boost", "why": "Model number out"},
                          {"id": "light.kitchen", "name": "Should be ignored"}]}

    class Router:
        calls = 0

        async def think(self, **kw):
            Router.calls += 1
            assert kw["feature"] == "device_names"
            return Thought()

    monkeypatch.setattr(hub.brain, "router", Router())
    ws = _FakeWs()
    monkeypatch.setattr(hub, "ha_ws", ws)
    h = people["phones"]["Dylan"].h

    r = home_client.post("/v1/devices/tidy/refresh", headers=h)
    assert r.status_code == 200, r.text
    rows = {x["id"]: x for x in r.json()["rows"]}
    assert rows["switch.vv142830_ice_boost"]["suggested"] == "Ice boost"
    assert rows["switch.vv142830_ice_boost"]["source"] == "ai"
    assert "light.kitchen" not in rows  # a fine name isn't suggested
    # A second pass with nothing new doesn't ask the model again
    asyncio.run(hub.devnames.refresh())
    assert Router.calls == 1

    oven = "water_heater.ntz100487q_lower_oven"
    r = home_client.post("/v1/devices/tidy/accept", headers=h,
                         json={"ids": [oven, "switch.vv142830_ice_boost"], "names": {oven: "Bottom oven"}})
    assert r.status_code == 200, r.text
    assert sorted(r.json()["renamed"]) == sorted([oven, "switch.vv142830_ice_boost"])
    assert r.json()["rows"] == []
    assert {"type": "config/entity_registry/update", "entity_id": oven, "name": "Bottom oven"} in ws.sent
    assert hub.devnames.renamed()["NTZ100487Q Lower Oven"] == "Bottom oven"

    r = home_client.post("/v1/devices/tidy/undo", headers=h, json={"ids": [oven]})
    assert r.json()["undone"] == [oven]
    assert ws.sent[-1] == {"type": "config/entity_registry/update", "entity_id": oven, "name": None}


def test_only_admins_see_device_fixes_and_names(hub, people, home_client):
    for who in ("Avery", "Theo"):
        h = people["phones"][who].h
        assert home_client.get("/v1/devices/upkeep", headers=h).status_code == 403
        assert home_client.post("/v1/devices/tidy/accept", headers=h, json={"ids": ["x"]}).status_code == 403
    assert home_client.get("/v1/devices/upkeep", headers=people["phones"]["Dylan"].h).status_code == 200


def test_dead_after_is_three_days():
    assert DEAD_AFTER_S == 3 * DAY


def test_a_name_with_nothing_left_gets_its_kind(hub):
    home = hub.home
    home.states["light.h608b_546a"] = {"entity_id": "light.h608b_546a", "state": "off",
                                       "attributes": {"friendly_name": "H608B_546A"}}
    home.entity_area["light.h608b_546a"] = "living_room"
    rows = {r["id"]: r for r in asyncio.run(hub.devnames.refresh(use_ai=False))}
    assert rows["light.h608b_546a"]["suggested"] == "Light 546a"


def test_a_device_with_several_parts_is_named_once_and_the_schema_is_strict(hub):
    from hub.devnames import SCHEMA, rules_why

    now = time.time()
    _house(hub, now)
    home = hub.home
    old = now - 5 * DAY
    for i in range(3):
        for eid, name in ((f"light.shelf_{i}", f"Shelf {i}"), (f"switch.shelf_{i}_dnd", f"Shelf {i} do not disturb")):
            home.states[eid] = _dead(eid, name, old, restored=False)
            home.entity_area[eid] = "living_room"
            home.entity_meta[eid] = {"platform": "mqtt", "device_id": f"dev_shelf{i}"}
    hub.devsweep.entries["e_mqtt"] = {"entry_id": "e_mqtt", "domain": "mqtt", "state": "loaded"}
    hub.devsweep.sweep(now)
    many = {c["key"]: c for c in hub.devsweep.causes()}["offline_many:mqtt"]
    assert many["title"] == "3 MQTT devices aren't answering"
    assert many["names"] == ["Shelf 0", "Shelf 1", "Shelf 2"]
    item = SCHEMA["properties"]["names"]["items"]
    assert SCHEMA["additionalProperties"] is False and item["additionalProperties"] is False
    assert set(item["required"]) == set(item["properties"])
    assert rules_why("NTZ100487Q Oven") == "Model number taken out"
    assert rules_why("Office Voice Assistant Assistant") == "Repeated word taken out"
    assert rules_why("KITCHEN LIGHTS") == "Capitals evened out"


def test_rules_rows_go_back_to_the_ai_after_a_failed_call(hub, monkeypatch):
    home = hub.home
    home.states["light.office_lamp_lamp"] = {"entity_id": "light.office_lamp_lamp", "state": "off",
                                             "attributes": {"friendly_name": "Office Lamp Lamp"}}
    home.entity_area["light.office_lamp_lamp"] = "office"
    eid = "light.office_lamp_lamp"

    class Thought:
        data: dict[str, Any] = {}
        error = "BadRequestError"

    class Router:
        calls = 0

        async def think(self, **kw):
            Router.calls += 1
            return Thought()

    monkeypatch.setattr(hub.brain, "router", Router())
    rows = {r["id"]: r for r in asyncio.run(hub.devnames.refresh())}
    assert rows[eid]["source"] == "rules" and rows[eid]["why"] == "Repeated word taken out"
    # An older build's "why" is brought up to date on the next pass, without another call
    pending = hub.db.kv_get("devices.tidy")
    pending[eid]["why"] = "Model number taken out"
    hub.db.kv_set("devices.tidy", pending)
    rows = {r["id"]: r for r in asyncio.run(hub.devnames.refresh())}
    assert rows[eid]["why"] == "Repeated word taken out"
    assert Router.calls == 1
    # The AI answers now; a pull to refresh asks it again for the row it never answered
    Thought.error = None
    Thought.data = {"names": [{"id": eid, "name": "Office lamp", "why": "Repeated word out"}]}
    rows = {r["id"]: r for r in asyncio.run(hub.devnames.refresh(force=True))}
    assert Router.calls == 2
    assert rows[eid]["source"] == "ai" and rows[eid]["suggested"] == "Office lamp"


def test_a_restored_entity_its_working_integration_dropped_is_gone_not_unpaired(hub):
    now = time.time()
    _house(hub, now)
    home = hub.home
    st = _dead("camera.back_drive", "Back drive", now - 5 * DAY)
    home.states["camera.back_drive"] = st
    home.entity_area["camera.back_drive"] = "front"
    home.entity_meta["camera.back_drive"] = {"platform": "frigate"}
    hub.devsweep.entries["e_fr"] = {"entry_id": "e_fr", "domain": "frigate", "state": "loaded"}
    hub.devsweep.sweep(now)
    causes = {c["key"]: c for c in hub.devsweep.causes()}
    assert "unpaired:frigate" not in causes
    gone = causes["gone:frigate"]
    assert gone["title"].endswith("no longer has Back drive")
    assert "renamed, replaced or removed" in gone["why"]
    assert causes["unpaired:homekit_controller"]["title"] == "Pair Master with Home Assistant again"
