"""Whose TV it is: kids or everyone, who it opens as, and the TV set the box is plugged into (hub/tvplace.py)."""

from __future__ import annotations

import time

from hub import tvwho
from hub.tvfleet import report

from tests.test_tv_api import TV_ID
from tests.test_tv_api import _config as config_of
from tests.test_tv_downloads import _sign_in
from tests.test_tv_fleet import BODY
from tests.test_tvs import _tv

LG = "media_player.lg_un8570"


def _screens(hub):
    def add(eid, name, platform, **attrs):
        hub.home.states[eid] = {"entity_id": eid, "state": "on", "attributes": {"friendly_name": name, **attrs}}
        hub.home.media_links[eid] = {"platform": platform}
    hub.home.media_links = {}
    add(LG, "LG TV", "webostv", supported_features=128 | 256 | 1024 | 4 | 8 | 2048,
        source_list=["HDMI 1", "HDMI 2", "Netflix"])
    add("media_player.den_cast", "Den speaker", "cast")
    add("media_player.shield_box", "living room Shield", "androidtv_remote")
    add("media_player.hisense", "Hisense TV", "androidtv_remote")


def _config(client, key):
    return config_of(client, key, int(time.time()))


def _patch(phone, **body):
    return phone.client.patch(f"/v1/tvs/{TV_ID}/settings", headers=phone.h, json=body)


def test_a_grown_up_makes_it_the_kids_tv_that_opens_as_a_child(hub, home_client, people):
    key, _ = _tv(hub, home_client)
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    picks = dylan.client.get(f"/v1/tvs/{TV_ID}/choices", headers=dylan.h).json()
    child = next(p for p in picks["people"] if p["name"].startswith("Theo"))
    grown = next(p for p in picks["people"] if not p["child"])
    assert child["child"] and picks["rooms"]
    assert theo.client.get(f"/v1/tvs/{TV_ID}/choices", headers=theo.h).status_code == 403

    assert _patch(dylan, opens_as=grown["id"]).status_code == 200
    assert _config(home_client, key).json()["opens_as"] == grown["id"]
    # Made a kids' TV: the grown-up it opened as goes, and can't come back.
    assert _patch(dylan, name="Playroom TV", profile="kids").status_code == 200
    cfg = _config(home_client, key).json()
    assert cfg["name"] == "Playroom TV" and cfg["profile"] == "kids" and cfg["opens_as"] is None
    assert _patch(dylan, opens_as=grown["id"]).status_code == 400
    assert _patch(dylan, opens_as="nobody").status_code == 400
    assert _patch(dylan, opens_as=child["id"]).status_code == 200
    one = dylan.client.get(f"/v1/tvs/{TV_ID}", headers=dylan.h).json()
    assert one["opens_as"] == child["id"] and one["watching"]["person_id"] == child["id"]
    assert hub.tv_app.approved_config(TV_ID)["opens_as"] == child["id"]
    # What the Apple TV reads when it starts, whoever is picked in the meantime.
    assert tvwho.public(hub, TV_ID)["opens_as"] == child["id"]
    tvwho.claim(hub, TV_ID, None, by="tv")
    assert tvwho.public(hub, TV_ID)["opens_as"] == child["id"]


def test_a_child_profile_gets_the_kids_categories_the_provider_really_has(hub, home_client, monkeypatch):
    key, _ = _tv(hub, home_client)
    hub.tv_app.set_kids_categories(["Old Kids Name"])
    monkeypatch.setattr(hub.tv_catalog, "_title_categories", lambda: {"en - kids movies", "en - drama"})
    monkeypatch.setattr(hub.tv_catalog, "_category_names",
                        lambda: {"en - kids movies", "en - drama", "us| kids", "us| news"})
    assert _config(home_client, key).json()["kids_categories"] == ["en - kids movies", "us| kids"]
    # A saved name the provider still has keeps the grown-up's own list, spelled as saved.
    hub.tv_app.set_kids_categories(["EN - Kids Movies"])
    assert _config(home_client, key).json()["kids_categories"] == ["EN - Kids Movies"]


def test_the_box_is_plugged_into_a_tv_and_its_power_and_volume_go_there(hub, home_client, people):
    _screens(hub)
    _tv(hub, home_client)
    report(hub, TV_ID, BODY, time.time())
    dylan = people["phones"]["Dylan"]
    picks = dylan.client.get(f"/v1/tvs/{TV_ID}/choices", headers=dylan.h).json()["screens"]
    assert [s["name"] for s in picks] == ["Hisense TV", "LG TV", "Theo's TV"]  # no speakers and no boxes
    assert picks[1]["inputs"] == ["HDMI 1", "HDMI 2"]

    assert _patch(dylan, screen={"entity_id": "media_player.den_cast"}).status_code == 400
    assert _patch(dylan, screen={"entity_id": LG, "input": "HDMI 9"}).status_code == 400
    assert _patch(dylan, screen={"entity_id": LG, "input": "HDMI 2"}).status_code == 200
    one = dylan.client.get(f"/v1/tvs/{TV_ID}", headers=dylan.h).json()
    assert one["screen"] == {"entity_id": LG, "name": "LG TV", "input": "HDMI 2"}
    row = next(r for r in dylan.client.get("/v1/tv/phone/tvs", headers=dylan.h).json()["tvs"] if r["id"] == TV_ID)
    assert "power_off" in row["controls"] and "mute" in row["controls"]
    hub.config.hub.dry_run = True
    pressed = dylan.client.post(f"/v1/tv/phone/tvs/{TV_ID}/press", headers=dylan.h, json={"key": "mute"})
    assert pressed.status_code == 200 and pressed.json()["via"] == "screen", pressed.text

    # The box joins Home Assistant: the choice moves to where the remote and All off look.
    hub.tv_names.apply({TV_ID: {"media_entity": "media_player.shield_box"}})
    assert hub.hookups.get("media_player.shield_box") == {"display": LG, "input": "HDMI 2"}
    assert _patch(dylan, screen=None).status_code == 200
    assert hub.hookups.get("media_player.shield_box") is None
    assert dylan.client.get(f"/v1/tvs/{TV_ID}", headers=dylan.h).json()["screen"] is None

    # A TV Home Assistant doesn't have is still named.
    assert _patch(dylan, screen={"name": "  Playroom   LG "}).status_code == 200
    assert dylan.client.get(f"/v1/tvs/{TV_ID}", headers=dylan.h).json()["screen"]["name"] == "Playroom LG"


def test_the_web_page_offers_all_three(hub, home_client, people):
    _screens(hub)
    _tv(hub, home_client)
    _sign_in(home_client, people)
    path = f"/admin/devices/{TV_ID}"
    page = home_client.get(path).text
    assert "Kids' TV</option>" in page and "Ask who's watching" in page and "LG TV</option>" in page
    csrf = page.split("name=csrf value=")[1].split(">")[0].strip("'\"")
    child = next(p["id"] for p in hub.db.people() if p["role"] == "child")
    home_client.post(f"{path}/who", data={"csrf": csrf, "profile": "kids", "opens_as": child})
    home_client.post(f"{path}/screen", data={"csrf": csrf, "entity_id": LG, "name": ""})
    tv = hub.tv_app.tvs()[TV_ID]
    assert tv["profile"] == "kids" and tv["opens_as"] == child and tv["screen"]["entity_id"] == LG
    assert "Plugged into</dt><dd>LG TV" in home_client.get(path).text


def test_a_tv_home_assistant_only_has_as_a_speaker_is_offered_by_name(hub, home_client, people):
    _screens(hub)
    _tv(hub, home_client)

    def add(eid, name, platform):
        hub.home.states[f"media_player.{eid}"] = {"state": "idle", "attributes": {"friendly_name": name}}
        hub.home.media_links[f"media_player.{eid}"] = {"platform": platform}
    add("oled", '55" OLED', "cast")
    add("oled_air", '55" OLED+ (AirPlay)', "music_assistant")
    add("oled_ma", '55" OLED', "music_assistant")
    add("frame", "Samsung The Frame 55", "dlna_dmr")
    add("webos", "[LG] webOS TV UN8570PUC", "dlna_dmr")
    add("lg_cast", "LG TV", "cast")  # already in the list as the real thing
    add("box", "GoogleTV2349", "cast")
    add("plex", "Plex (Plex for Samsung - TV 2022)", "plex")
    add("itself", hub.tv_app.tvs()[TV_ID]["name"] + "+", "cast")
    dylan = people["phones"]["Dylan"]
    picks = dylan.client.get(f"/v1/tvs/{TV_ID}/choices", headers=dylan.h).json()["screens"]
    assert [s["name"] for s in picks] == ['55" OLED', "[LG] webOS TV UN8570PUC", "Hisense TV", "LG TV",
                                          "Samsung The Frame 55", "Theo's TV"]
    # Home Assistant can't switch it, so only the name is kept and nothing is sent to that player.
    assert _patch(dylan, screen={"entity_id": picks[0]["entity_id"]}).status_code == 200
    one = dylan.client.get(f"/v1/tvs/{TV_ID}", headers=dylan.h).json()
    assert one["screen"] == {"entity_id": None, "name": '55" OLED', "input": None}
    _sign_in(home_client, people)
    page = home_client.get(f"/admin/devices/{TV_ID}").text
    assert " selected>55&quot; OLED</option>" in page
