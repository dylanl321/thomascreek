"""GET /v1/apps and hub/apps.py: full app/system directory, live status, pinning, uselog ordering, URL checks."""

from __future__ import annotations

import re
import time
from pathlib import Path

from hub import apps
from hub.policy import Subject


def _ids(body: dict) -> set[str]:
    return {item["id"] for g in body["groups"] for item in g["items"]}


def _by_id(body: dict) -> dict[str, dict]:
    return {item["id"]: item for g in body["groups"] for item in g["items"]}


def test_role_and_capability_filtering(hub, people, home_client):
    admin = home_client.get("/v1/apps", headers=people["phones"]["Dylan"].h)
    assert admin.status_code == 200, admin.text
    admin_ids = _ids(admin.json())
    assert {"doors", "cameras", "climate", "systems", "storage", "hub-web", "upkeep", "brain", "tv-fleet",
            "dinners", "shopping", "kids-devices", "alert-settings", "routines", "taste", "use",
            "suggestions", "vpn", "profile"} <= admin_ids

    adult = home_client.get("/v1/apps", headers=people["phones"]["Avery"].h)
    assert adult.status_code == 200, adult.text
    adult_ids = _ids(adult.json())
    assert {"doors", "cameras", "dinners", "shopping", "kids-devices", "vpn", "ambiance",
            "door-tv", "channel-health", "tv-bedtime", "guests"} <= adult_ids
    assert not ({"systems", "storage", "hub-web", "upkeep", "brain", "tv-fleet", "people", "hidden-devices"}
                & adult_ids)

    kid = home_client.get("/v1/apps", headers=people["phones"]["Theo"].h)
    assert kid.status_code == 200, kid.text
    kid_ids = _ids(kid.json())
    assert {"chores", "weather", "watch", "downloads", "holiday", "inbox", "profile",
            "alert-settings", "routines", "taste", "use", "suggestions"} <= kid_ids
    assert not ({"doors", "cameras", "climate", "kids-devices", "kids-online", "kids-ipads",
                 "systems", "storage", "people", "vpn"} & kid_ids)


def test_pending_phone_is_refused(home_client):
    from tests.conftest import Phone

    ph = Phone(home_client, "Unassigned")
    ph.enroll()
    ph.sign_in()
    r = home_client.get("/v1/apps", headers=ph.h)
    assert r.status_code == 403


def test_live_detail_and_warn_tone(hub, people, home_client, monkeypatch):
    # Unlock front door (already in area "front") -> doors tile reports warn tone and open count
    hub.home.states["lock.front_door"]["state"] = "unlocked"
    # Pretend a NAS app crashed
    hub.home.systems = {"storage": [], "apps": {"total": 12, "crashed": 2, "updates": 3}}
    # Pretend Mealie is enabled with 22 saved recipes
    hub.mealie.cfg.enabled = True
    hub.mealie.cfg.url = "http://mealie.test"
    hub.features._recipes = (time.time(), 22)

    body = home_client.get("/v1/apps", headers=people["phones"]["Dylan"].h).json()
    items = _by_id(body)
    assert items["doors"]["tone"] == "warn" and "open" in items["doors"]["detail"]
    assert items["systems"]["tone"] == "warn" and items["systems"]["detail"] == "2 crashed"
    assert items["storage"]["tone"] == "warn" and items["storage"]["detail"] == "2 crashed"
    assert items["nas-updates"]["tone"] == "warn" and items["nas-updates"]["detail"] == "3 updates"
    assert items["recipes"]["detail"] == "22 saved"


def test_pinning_and_uselog_ordering(hub, people, home_client):
    dylan_id = people["dylan"]["id"]
    h = people["phones"]["Dylan"].h
    owner = f"person:{dylan_id}"
    now = time.time()

    # Record enough presses for uselog to treat cameras and climate as frequently used
    for i in range(4):
        hub.uselog.record(owner, "app:cameras", "press", now=now - i * 60)
    for i in range(3):
        hub.uselog.record(owner, "app:climate", "press", now=now - i * 60)
    for i in range(5):
        hub.uselog.record(owner, "app:doors", "press", now=now - i * 60)

    # Pin doors and shopping
    assert home_client.put("/v1/me/favorites/app/doors", headers=h).status_code == 200
    assert home_client.put("/v1/me/favorites/app/shopping", headers=h).status_code == 200
    # Reorder pinned apps
    r = home_client.post("/v1/me/favorites/app/order", headers=h, json={"ids": ["shopping", "doors"]})
    assert r.status_code == 200

    body = home_client.get("/v1/apps", headers=h).json()
    assert [x["id"] for x in body["pinned"]] == ["shopping", "doors"]
    assert all(x["pinned"] is True for x in body["pinned"])
    # Pinned items are excluded from frequent; cameras (4) comes before climate (3)
    freq_ids = [x["id"] for x in body["frequent"]]
    assert "doors" not in freq_ids and freq_ids[:2] == ["cameras", "climate"]
    # Within house group, pinned doors leads, then most-used cameras & climate
    house_items = next(g["items"] for g in body["groups"] if g["id"] == "house")
    assert house_items[0]["id"] == "doors"
    assert house_items[1]["id"] == "cameras"
    assert house_items[2]["id"] == "climate"


def test_url_allowed_enforces_roles_and_entities(hub, people):
    admin = Subject(person_id=people["dylan"]["id"], role="admin", at_home=True)
    adult = Subject(person_id=people["avery"]["id"], role="adult", at_home=True)
    kid = Subject(person_id=people["theo"]["id"], role="child", areas=["theo_room"], at_home=True)
    pending = Subject(person_id=None, role="pending", at_home=True)

    hub.frigate._info = {"front_door": {"enabled": True}}

    # Screen URLs
    assert apps.url_allowed(hub, admin, "thomascreek://systems")[0] is True
    assert apps.url_allowed(hub, adult, "thomascreek://systems")[0] is False
    assert apps.url_allowed(hub, admin, "thomascreek://tvs/fleet")[0] is True
    assert apps.url_allowed(hub, adult, "thomascreek://tvs/fleet")[0] is False
    assert apps.url_allowed(hub, adult, "thomascreek://kids")[0] is True
    assert apps.url_allowed(hub, kid, "thomascreek://kids")[0] is False
    assert apps.url_allowed(hub, kid, "thomascreek://doors")[0] is False
    assert apps.url_allowed(hub, kid, "thomascreek://chores")[0] is True
    assert apps.url_allowed(hub, kid, "thomascreek://vpn")[0] is False
    assert apps.url_allowed(hub, adult, "thomascreek://vpn")[0] is True
    assert apps.url_allowed(hub, pending, "thomascreek://weather")[0] is False

    # Alias and scheme safety
    assert apps.url_allowed(hub, adult, "thomascreek://meals")[0] is True
    assert apps.url_allowed(hub, adult, "thomascreek://tv-guide")[0] is True
    assert apps.url_allowed(hub, adult, "https://example.com")[0] is False
    assert apps.url_allowed(hub, adult, "thomascreek://nope/123")[0] is False

    # Entity URLs
    assert apps.url_allowed(hub, kid, "thomascreek://room/theo_room")[0] is True
    assert apps.url_allowed(hub, kid, "thomascreek://room/kitchen")[0] is False
    assert apps.url_allowed(hub, adult, "thomascreek://room/kitchen")[0] is True
    assert apps.url_allowed(hub, kid, "thomascreek://device/light.theo_room")[0] is True
    assert apps.url_allowed(hub, kid, "thomascreek://device/lock.front_door")[0] is False
    assert apps.url_allowed(hub, admin, "thomascreek://nas/app/plex")[0] is True
    assert apps.url_allowed(hub, adult, "thomascreek://nas/app/plex")[0] is False
    assert apps.url_allowed(hub, kid, "thomascreek://camera/front_door")[0] is False
    assert apps.url_allowed(hub, adult, "thomascreek://camera/front_door")[0] is True


def test_links_only_to_things_that_exist_and_that_this_person_may_see(hub, people):
    adult = Subject(person_id=people["avery"]["id"], role="adult", at_home=True)
    for gone in ("room/nope", "rooms/nope", "dollhouse/nope", "camera/nope", "person/nope", "remote/nope"):
        assert apps.url_allowed(hub, adult, f"thomascreek://{gone}")[0] is False, gone
    model = next(iter(hub.house_rooms.of()), None)
    if model:
        assert apps.url_allowed(hub, adult, f"thomascreek://dollhouse/{model}")[0] is True
    # A camera kept from one person is not offered to them.
    hub.frigate._info = {"front_door": {"enabled": True}}
    assert apps.url_allowed(hub, adult, "thomascreek://camera/front_door")[0] is True
    adult.denies.append({"action": "camera.view"})
    assert apps.url_allowed(hub, adult, "thomascreek://camera/front_door")[0] is False


def test_what_comes_after_the_screen_is_dropped():
    assert apps.plain_url("thomascreek://hubweb?code=ABCDEFGH") == "thomascreek://hubweb"
    assert apps.plain_url("thomascreek://weather#x") == "thomascreek://weather"
    assert apps.plain_url("thomascreek://room/kitchen") == "thomascreek://room/kitchen"


def test_the_dock_is_the_hubs_choice(hub, people, home_client):
    h = people["phones"]["Dylan"].h

    def dock():
        return [x["id"] for x in home_client.get("/v1/apps", headers=h).json()["dock"]]
    first = dock()
    assert len(first) == apps.DOCK and first[0] in apps.STARTERS
    for i in range(3):
        hub.uselog.record(f"person:{people['dylan']['id']}", "app:climate", "press", now=time.time() - i * 60)
    # One opened screen or one star leads, and the rest stays filled up.
    assert dock()[0] == "climate" and len(dock()) == apps.DOCK
    assert home_client.put("/v1/me/favorites/app/doors", headers=h).status_code == 200
    now = dock()
    assert now[:2] == ["doors", "climate"] and len(now) == len(set(now)) == apps.DOCK + 1
    kid = home_client.get("/v1/apps", headers=people["phones"]["Theo"].h).json()
    assert not {x["id"] for x in kid["dock"]} & {"cameras", "doors", "kids-devices"}
    assert all(x["about"] for g in kid["groups"] for x in g["items"])
    entries = {x["id"]: x for g in home_client.get("/v1/apps", headers=h).json()["groups"] for x in g["items"]}
    assert "thermostat" in entries["climate"]["keywords"]


def test_an_open_lock_without_a_room_is_on_the_doors_page(hub, people, home_client):
    h = people["phones"]["Dylan"].h

    def doors():
        got = home_client.get("/v1/apps", headers=h).json()
        return next(x["detail"] for g in got["groups"] for x in g["items"] if x["id"] == "doors")

    def locks(phone="Dylan"):
        return [d for d in home_client.get("/v1/home", headers=people["phones"][phone].h).json()["devices"]
                if d["kind"] == "lock"]
    for st in hub.home.states.values():
        if st["entity_id"].startswith(("lock.", "cover.")):
            st["state"] = "locked" if st["entity_id"].startswith("lock.") else "closed"
    assert doors() == "All closed"
    before = len(locks())
    for n in ("one", "two"):    # Home Assistant lists this lock twice, in no room
        hub.home.states[f"lock.new_{n}"] = {"entity_id": f"lock.new_{n}", "state": "unlocked",
                                            "attributes": {"friendly_name": "Side gate lock"},
                                            "last_updated": "2026-12-29T01:00:00+00:00"}
    assert doors() == "1 open"
    assert [d["name"] for d in locks() if not d["room_id"]] == ["Side gate lock"] and len(locks()) == before + 1
    assert not [d for d in locks("Theo") if d["name"] == "Side gate lock"]
    # Two locks of one model are two doors, told apart.
    hub.home.entity_device.update({"lock.new_one": "dev_a", "lock.new_two": "dev_b"})
    assert [d["name"] for d in locks() if not d["room_id"]] == ["Side gate lock", "Side gate lock 2"]
    assert doors() == "2 open"
    for n in ("one", "two"):
        hub.home.states[f"lock.new_{n}"]["state"] = "unavailable"
    assert doors() == "2 not answering"


def test_the_iphone_only_knows_the_ids():
    """The phone maps its screens to entries of this list and keeps no second list of titles or rules."""
    swift = (Path(__file__).parents[2] / "ios/App/Features/Apps/AppsView.swift").read_text()
    catalog = swift.split("enum AppCatalog {", 1)[1].split("\n}\n", 1)[0]
    ids = re.findall(r'case [^:]+: "([a-z0-9-]+)"', catalog)
    assert len(ids) > 50 and set(ids) <= set(apps.BY_ID)
