"""One model of what the hub knows and how it connects (hub/links.py), its card and the How it connects page.

The case that started it: the Playlists page said a login was busy, the TVs page said the TV holding it was off,
and the network page had that TV offline, and nothing on any of them pointed at the others.
"""

from __future__ import annotations

import re
import time

from hub import iptvplay, links

from tests.test_admin_suite import _tv
from tests.test_tv_api import TV_ID
from tests.test_tv_downloads import _sign_in

MAC_TV = "AA:BB:CC:00:00:01"
MAC_THEO = "AA:BB:CC:00:00:02"
MAC_STRAY_TV = "AA:BB:CC:00:00:03"


def _house(hub, people, home_client):
    _tv(hub, home_client)
    tvs = hub.tv_app.tvs()
    tvs[TV_ID]["ip"] = "10.9.0.20"
    hub.tv_app._save_tvs(tvs)
    hub.home.areas = {"kids_room": {"name": "Kids' room"}, "theo_room": {"name": "Theo's room"}}
    hub.netdevices.rows = [
        {"mac": MAC_TV, "name": "Android TV", "online": False, "ip": "10.9.0.20", "vendor": "NVIDIA"},
        {"mac": MAC_THEO, "name": "Theo (Tablet)", "online": True, "ip": "10.9.0.30", "vendor": "Apple"},
        {"mac": MAC_STRAY_TV, "name": "Hisense TV", "online": True, "ip": "10.9.0.40", "type": "tv"},
    ]
    hub.db.kv_set("netdev.state", {MAC_THEO: {"name": "Theo's iPad", "owner": people["theo"]["id"], "type": "tablet"}})
    iptvplay.add_login(hub, "eagle", "http://provider.invalid", "two", "user-not-shown", "pw-not-shown")
    hub.db.kv_set(iptvplay.KV_SESSIONS, [
        {"session": "s1", "tv": TV_ID, "provider": "eagle", "login": "two", "since": time.time(), "title": "Bluey"},
        {"session": "s2", "tv": "phone:" + people["phones"]["Avery"].device_id, "provider": "eagle", "login": "two",
         "since": time.time(), "title": "A grown-up film"}])
    links.forget(hub)


def test_the_graph_joins_tv_room_network_login_and_people(hub, people, home_client):
    _house(hub, people, home_client)
    g = links.house(hub)
    tv = g.nodes[f"tv:{TV_ID}"]
    assert set(tv["links"]) >= {"room:kids_room", f"net:{MAC_TV}", "login:eagle/two"}
    assert g.nodes[f"net:{MAC_THEO}"]["links"][f"person:{people['theo']['id']}"] == "owns"
    assert "room:theo_room" in g.nodes[f"person:{people['theo']['id']}"]["links"]
    login = g.nodes["login:eagle/two"]
    assert login["kind"] == "login" and "provider:eagle" in login["links"]
    # A phone holding a login is joined to it, but never with what it plays; no login name, password or address.
    phone = f"phone:{people['phones']['Avery'].device_id}"
    assert phone in login["links"]
    text = repr(g.nodes)
    for secret in ("user-not-shown", "pw-not-shown", "provider.invalid", "A grown-up film"):
        assert secret not in text


def test_loose_ends_point_across_pages(hub, people, home_client):
    _house(hub, people, home_client)
    ends = {e["ref"]: e for e in links.loose_ends(hub)}
    assert f"net:{MAC_STRAY_TV}" in ends and "without Thomas Creek" in ends[f"net:{MAC_STRAY_TV}"]["text"]
    texts = " ".join(e["text"] for e in links.loose_ends(hub))
    assert "isn't matched" not in texts  # the TV is matched by its address


def test_wall_tablets_join_their_room_and_screen(hub, people, home_client):
    _house(hub, people, home_client)
    wall_person = hub.db.add_person("Kitchen wall", "tablet", areas=["kitchen"])
    dev = people["phones"]["Avery"].device_id  # reuse a real enrolled device as the tablet
    hub.db.update("devices", "id", dev, {"person_id": wall_person["id"]})
    hub.home.areas["kitchen"] = {"name": "Kitchen"}
    links.forget(hub)
    g = links.house(hub)
    tab = g.nodes[f"tablet:{dev}"]
    assert "room:kitchen" in tab["links"]
    assert any(r.startswith("screen:") for r in tab["links"])
    assert "house:home" in tab["links"]
    assert f"person:{wall_person['id']}" not in g.nodes  # a tablet is the house and a room, never a person
    assert not any(r.startswith("person:") for r in tab["links"])


def test_card_page_and_panel(hub, people, home_client):
    _house(hub, people, home_client)
    assert home_client.get(f"/admin/links/card?ref=tv:{TV_ID}").status_code == 401
    _sign_in(home_client, people)
    links.forget(hub)
    card = home_client.get(f"/admin/links/card?ref=tv:{TV_ID}").text
    assert "Kids&#x27; room" in card and "Main login" not in card and "Login two" in card
    assert f"data-ref='net:{MAC_TV}'" in card
    data = home_client.get(f"/admin/links/card.json?ref=tv:{TV_ID}").json()
    assert {x["ref"] for x in data["links"]} >= {"room:kids_room", "login:eagle/two"}
    for tab in ("loose", "tvs", "people", "rooms", "playlists"):
        page = home_client.get(f"/admin/links?tab={tab}").text
        assert "How it connects" in page and "id=lk " in page, tab
    page = home_client.get("/admin/links?tab=playlists").text
    assert re.search(r"Login two.*Kids", page, re.S)
    assert "user-not-shown" not in page and "A grown-up film" not in page
    assert "doesn't know this one" in home_client.get("/admin/links/card?ref=tv:nope").text


def test_test_tvs_stay_out_and_childrens_devices_point_at_network(hub, people, home_client):
    _house(hub, people, home_client)
    tvs = hub.tv_app.tvs()
    tvs[TV_ID].update(name="Dylan's MacBook Pro", ip="10.9.9.9")  # a simulator: never on the network list
    hub.tv_app._save_tvs(tvs)
    hub.db.kv_set("netdev.suggest", {MAC_STRAY_TV: {"owner": people["theo"]["id"], "why": "name"}})
    links.forget(hub)
    ends = links.loose_ends(hub)
    assert not any(e["ref"] == f"tv:{TV_ID}" for e in ends)
    kid = next(e for e in ends if e.get("page") == "/admin/network/devices")
    assert "Theo" in kid["text"] and kid["ref"] == ""
    _sign_in(home_client, people)
    page = home_client.get("/admin/links?tab=loose").text
    assert "href='/admin/network/devices'" in page
