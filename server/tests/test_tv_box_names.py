"""Apple TVs join as "Apple TV": the hub takes the name each one announces on the network (Dec 6 2026)."""

from __future__ import annotations

import asyncio
import time

from hub.remotes import Found
from hub.tvboxnames import generic, keeps, plan

from tests.conftest import HOME_IP
from tests.test_tv_api import Key

OFFICE = "tv_appletv_office_0123456789"
BASEMENT = "tv_appletv_basement_012345"


def test_generic_names_are_the_ones_that_say_only_the_kind_of_box():
    for name in ("Apple TV", "apple tv", "TV", "", None, "Apple TV 4K", "AppleTV14,1", "Apple TV 4K (3rd gen)",
                 "Android TV", "SHIELD"):
        assert generic(name), name
    for name in ("Dylan's office", "Basement Apple TV", "Living room TV", "Kids' room"):
        assert not generic(name), name
    assert generic("onn 4K", "onn 4K")


def test_a_person_name_stays_and_a_real_name_beats_a_generic_one():
    assert keeps({"name": "Office", "name_set": True}, "Living room TV") == "Office"
    assert keeps({"name": "Dylan's office"}, "Apple TV") == "Dylan's office"
    assert keeps({"name": "Apple TV"}, "Apple TV") == "Apple TV"
    assert keeps({"name": "SHIELD"}, "Living room Shield") == "Living room Shield"
    assert keeps({}, "") == "TV"


def _states():
    return {"media_player.dylans_office": {"state": "off", "attributes": {"friendly_name": "Dylan's office"}},
            "media_player.basement_apple_tv": {"state": "off", "attributes": {"friendly_name": "Basement Apple TV"}}}


def test_plan_names_by_address_and_links_home_assistant_by_mac_or_name():
    tvs = {
        OFFICE: {"name": "Apple TV", "ip": "10.0.1.40", "status": "approved"},
        BASEMENT: {"name": "Apple TV", "ip": "10.0.0.204", "status": "approved"},
        "tv_named_by_person_012345": {"name": "Apple TV", "name_set": True, "ip": "10.0.1.41", "status": "approved"},
        "tv_revoked_0123456789abc": {"name": "Apple TV", "ip": "10.0.1.42", "status": "revoked"},
    }
    scan = [Found("apple", "10.0.1.40", "Dylan's office", "AppleTV14,1"),
            Found("apple", "10.0.1.41", "Bedroom", "AppleTV6,2"),
            Found("apple", "10.0.1.42", "Old one", "AppleTV6,2")]
    entities = {"e1": {"entity_id": "media_player.dylans_office", "macs": {"aa:aa:aa:aa:aa:01"},
                       "names": {"dylansoffice"}},
                "e2": {"entity_id": "media_player.basement_apple_tv", "macs": {"aa:aa:aa:aa:aa:02"},
                       "names": {"basementappletv"}}}
    macs = {"10.0.0.204": "aa:aa:aa:aa:aa:02"}
    links = {"media_player.dylans_office": {"platform": "apple_tv"},
             "media_player.basement_apple_tv": {"platform": "apple_tv"}}
    out = plan(tvs, scan, macs, entities, _states(), links)
    # The office announces itself; Home Assistant has it by the same name
    assert out[OFFICE] == {"model": "Apple TV 4K (3rd gen)", "media_entity": "media_player.dylans_office",
                           "name": "Dylan's office"}
    # The basement box didn't answer the scan, but its MAC is Home Assistant's "Basement Apple TV"
    assert out[BASEMENT] == {"media_entity": "media_player.basement_apple_tv", "name": "Basement Apple TV"}
    # A name a person gave is never replaced; a removed TV is left alone
    assert "name" not in out.get("tv_named_by_person_012345", {})
    assert "tv_revoked_0123456789abc" not in out


def test_plan_never_gives_one_home_assistant_player_to_two_tvs():
    tvs = {OFFICE: {"name": "Apple TV", "ip": "10.0.1.40", "status": "approved",
                    "media_entity": "media_player.dylans_office"},
           BASEMENT: {"name": "Dylan's office", "ip": "10.0.1.50", "status": "approved"}}
    entities = {"e1": {"entity_id": "media_player.dylans_office", "macs": set(), "names": {"dylansoffice"}}}
    out = plan(tvs, [], {}, entities, _states(), {"media_player.dylans_office": {"platform": "apple_tv"}})
    assert out[OFFICE] == {"name": "Dylan's office"}  # from its own Home Assistant player
    assert BASEMENT not in out


def _pair_body(key: Key, install: str = OFFICE) -> dict:
    return {"install_id": install, "name": "Apple TV", "model": "AppleTV14,1", "app_version": "1.4.1",
            "suggested_room": "living_room", "public_key": key.pub}


def test_an_apple_tv_that_asks_to_join_gets_its_network_name_everywhere(hub, home_client, people):
    hub.remotes.scanner = lambda: [Found("apple", HOME_IP[0], "Living Room", "AppleTV14,1")]
    hub.remotes.mac_of = lambda ip: None
    dylan = people["phones"]["Dylan"]
    key = Key()
    first = home_client.post("/v1/tv/pair", json=_pair_body(key)).json()
    assert first["status"] == "pending"
    asyncio.run(hub.tv_names.sweep(fresh=True))
    tv = hub.tv_app.tvs()[OFFICE]
    assert tv["name"] == "Living Room" and not tv.get("name_set")
    listed = dylan.client.get("/v1/tv/pair", headers=dylan.h).json()["pending"]
    assert listed[0]["name"] == "Living Room"  # the iPhone's approval card shows it too

    # The parent taps Approve without typing a name: the found name stays
    dylan.client.post(f"/v1/tv/pair/{first['pair_id']}/approve", headers=dylan.h, json={})
    assert hub.tv_app.tvs()[OFFICE]["name"] == "Living Room"

    # The TV joins again (still saying "Apple TV"): the name stays
    ts = int(time.time())
    back = home_client.post("/v1/tv/pair", json={**_pair_body(key), "ts": ts,
                                                  "signature": key.sign(f"tvpair:{OFFICE}:{ts}".encode())}).json()
    assert back["status"] == "approved" and back["tv"]["name"] == "Living Room"
    assert hub.tv_app.tvs()[OFFICE]["name"] == "Living Room"


def test_a_name_typed_on_the_phone_wins_and_is_never_replaced(hub, home_client, people):
    hub.remotes.scanner = lambda: [Found("apple", HOME_IP[0], "Living Room", "AppleTV14,1")]
    hub.remotes.mac_of = lambda ip: None
    dylan = people["phones"]["Dylan"]
    key = Key()
    first = home_client.post("/v1/tv/pair", json=_pair_body(key)).json()
    dylan.client.post(f"/v1/tv/pair/{first['pair_id']}/approve", headers=dylan.h, json={"name": "Family room"})
    tv = hub.tv_app.tvs()[OFFICE]
    assert tv["name"] == "Family room" and tv["name_set"] is True
    assert asyncio.run(hub.tv_names.sweep(fresh=True)) == {} or "name" not in hub.tv_app.tvs()[OFFICE]
    assert hub.tv_app.tvs()[OFFICE]["name"] == "Family room"

    # Renamed from the phone's TV screen (PATCH settings): kept, and the TV hears about it
    done = dylan.client.patch(f"/v1/tvs/{OFFICE}/settings", headers=dylan.h, json={"name": "Den"})
    assert done.status_code == 200, done.text
    assert hub.tv_app.tvs()[OFFICE]["name"] == "Den" and hub.tv_app.tvs()[OFFICE]["name_set"] is True
