"""The house as a floor plan on the wall tablets (hub/wallmap.py, hub/wallmapplan.py, hub/routes/wallmap.py)."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone

import pytest

from hub import agentlogins, scans, wallmodel
from hub import wallmapplan as shapes
from tests.test_scans import DOOR, A, World, _one_room_scan, _walk_scan, fake_convert  # noqa: F401
from tests.test_wall_screens import _tablet

MAP, NOW = "/v1/wall/map", "/v1/wall/map/now"


@pytest.fixture(autouse=True)
def no_models(hub):
    """These are about rooms without a 3D model; test_wall_model.py has the others."""
    hub.wall_map.models.clear()


@pytest.fixture
def tablet(hub, home_client, people):
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


@pytest.fixture
def cams(hub, monkeypatch):
    hub.frigate._info = {"front_house": {"name": "140 Front House", "enabled": True, "online": True, "order": 1},
                         "creek": {"name": "Back Creek", "enabled": True, "online": True, "order": 2},
                         "porch": {"name": "Front Porch", "enabled": True, "online": False, "order": 3}}
    monkeypatch.setattr(hub.camera_sense, "cameras", lambda: list(hub.frigate._info))


def _state(hub, eid, state, area=None, changed=None, **attrs):
    hub.home.states[eid] = {"entity_id": eid, "state": state, "attributes": attrs, "last_changed": changed}
    if area:
        hub.home.entity_area[eid] = area


def _iso(ago: float) -> str:
    return datetime.fromtimestamp(time.time() - ago, tz=timezone.utc).isoformat()


def _get(ph, path):
    r = ph.client.get(path, headers=ph.h)
    assert r.status_code == 200, r.text
    return r.json()


def _rooms(body):
    return {r["id"]: r for f in body["floors"] for r in f["rooms"]}


def _hits(a, b):
    ax0, az0, ax1, az1 = shapes.bounds([a])
    bx0, bz0, bx1, bz1 = shapes.bounds([b])
    return ax0 < bx1 and bx0 < ax1 and az0 < bz1 and bz0 < az1


# ------------------------------------------------------------------------------------------------------- the drawing

def test_every_room_is_on_its_floor_and_a_guess_is_called_one(hub, tablet):
    got = _get(tablet, MAP)
    assert [f["id"] for f in got["floors"]] == ["up", "main"], "top floor first"
    assert got["start"] == "main" and got["here"] == "kitchen", "it opens on the floor the tablet hangs on"
    main = got["floors"][1]
    assert {r["id"] for r in main["rooms"]} == {"kitchen", "living_room", "garage", "front"}
    assert all(r["drawn"] == "sketch" for r in main["rooms"])
    assert "Not scanned yet" in main["note"] and "Kitchen" in got["not_scanned"]
    for i, r in enumerate(main["rooms"]):
        assert not any(_hits(r["outline"], other["outline"]) for other in main["rooms"][i + 1:]), "no room on another"
        assert shapes.inside(r["outline"], r["label"])
        assert all(shapes.inside(r["outline"], p["at"]) for p in r["pins"])
    kitchen = _rooms(got)["kitchen"]
    assert kitchen["open"] == "room:kitchen" and kitchen["pins"][0]["open"] == "device:light.kitchen"


def test_a_basements_main_room_is_in_the_basement(hub, tablet):
    hub.home.floors = []
    hub.home.areas["main_room"] = {"id": "main_room", "name": "Basement Main Room", "floor_id": None}
    hub.wall_map.arrange({"rooms": {"main_room": {"w": 6, "d": 5}}})
    got = {f["name"]: {r["id"] for r in f["rooms"]} for f in _get(tablet, MAP)["floors"]}
    assert "main_room" in got["Basement"] and "main_room" not in got["Main Floor"], got


def test_a_scan_finds_the_model_that_has_another_name(hub, tablet, people, tmp_path):
    hub.wall_map.models = wallmodel.load()
    for a in ("dylans", "basement_main_room"):
        hub.home.areas[a] = {"id": a, "name": a.replace("_", " ").title(), "floor_id": None}
    cellar = next(f for f in _get(tablet, MAP)["floors"] if f["id"] == "basement")
    assert {"dylans", "basement_main_room"} <= {r["id"] for r in cellar["rooms"]}, \
        "in the basement before anything is scanned"
    _one_room_scan(tmp_path, people["phones"]["Avery"], "Movie Room", A, [DOOR], World(angle_deg=12, offset=(0.4, 2)),
                   "20261115-090000-movie")
    rooms = [r for f in _get(tablet, MAP)["floors"] for r in f["rooms"]]
    assert [r["drawn"] for r in rooms if r["id"] == "basement_main_room"] == ["model"]
    assert "Movie Room" not in {r["name"] for r in rooms}, "once, not twice"


def test_it_is_only_sent_again_when_something_changed(hub, tablet):
    for path in (NOW, MAP):
        hub.home.states["light.kitchen"]["state"] = "on"
        first = tablet.client.get(path, headers=tablet.h)
        again = {**tablet.h, "If-None-Match": first.headers["etag"]}
        assert tablet.client.get(path, headers=again).status_code == 304
        hub.home.states["light.kitchen"]["state"] = "off"
        assert tablet.client.get(path, headers=again).status_code == (304 if path == MAP else 200), \
            "a light doesn't redraw the house"


def test_scanned_rooms_are_real_and_the_others_go_beside_them(hub, tablet, people, tmp_path):
    hub.home.areas["basement_entry"] = {"id": "basement_entry", "name": "Basement Entry", "floor_id": None}
    hub.home.areas["bar"] = {"id": "bar", "name": "Basement Bar", "floor_id": None}
    _state(hub, "light.stairs", "on", "basement_entry", friendly_name="Basement Entry Stairs")
    _state(hub, "light.bar", "off", "bar", friendly_name="Bar")
    avery = people["phones"]["Avery"]
    _one_room_scan(tmp_path, avery, "Basement Entry Down Stairs", A, [DOOR], World(angle_deg=12, offset=(0.4, 2)),
                   "20261115-090000-entry")
    scan = next(r for r in scans.records(hub))
    assert scan["status"] == "ready", scan
    got = _get(tablet, MAP)
    cellar = got["floors"][-1]
    assert cellar["id"] == "basement" and cellar["name"] == "Basement"
    rooms = {r["id"]: r for r in cellar["rooms"]}
    entry, bar = rooms["basement_entry"], rooms["bar"]
    assert entry["drawn"] == "scan" and entry["walls"] and entry["doors"], "matched by its name"
    assert entry["name"] == "Basement Entry" and entry["open"] == "room:basement_entry"
    assert bar["drawn"] == "sketch" and not _hits(entry["outline"], bar["outline"])
    assert cellar["note"].startswith("Basement Bar is not scanned yet")
    assert "Basement Entry" not in got["not_scanned"] and "Basement Bar" in got["not_scanned"]
    # the walls stop where the door is
    x0, z0, x1, z1 = entry["doors"][0]
    mid = ((x0 + x1) / 2, (z0 + z1) / 2)
    assert min(shapes.edge_gap([w[:2], w[2:]], mid) for w in entry["walls"]) > 0.2

    # Someone says the scan is of another room: the entry is a sketch again.
    hub.wall_map.arrange({"links": {"Basement Entry Down Stairs": "bar"}})
    rooms = _rooms(_get(tablet, MAP))
    assert rooms["bar"]["drawn"] == "scan" and rooms["basement_entry"]["drawn"] == "sketch"


def test_a_walk_nobody_named_the_rooms_of_stays_off_the_wall(hub, tablet, people, tmp_path):
    """The first scan of a whole floor put "Room 4" over the kitchen for the family to see."""
    avery = people["phones"]["Avery"]
    _one_room_scan(tmp_path, avery, "Kitchen", A, [DOOR], World(), "20261115-090000-kitchen")
    _one_room_scan(tmp_path, avery, "Bedroom", A, [DOOR], World(), "20261115-100000-bed")

    def drawn():
        got = _get(tablet, MAP)
        return got, {r["name"]: (r["drawn"], r["outline"]) for f in got["floors"] for r in f["rooms"]}

    _, before = drawn()
    assert before["Kitchen"][0] == before["Bedroom"][0] == "scan"
    sid = _walk_scan(tmp_path, avery, "Main Floor", "20261226-090000-walk")
    assert "Bathroom" in [r["name"] for r in scans.get(hub, sid)["rooms"]]
    got, now = drawn()
    assert now == before, "and the walk's own Bedroom doesn't take the good one's place"
    waits = "A new scan of this floor shows here once its rooms have names."
    assert [f["note"].startswith(waits) for f in got["floors"] if any(r["name"] == "Kitchen" for r in f["rooms"])] \
        == [True]
    assert sum(waits in (f["note"] or "") for f in got["floors"]) == 1

    # Somebody says which rooms they are.
    hub.wall_map.arrange({"links": {"Living room": "", "Bathroom": "", "Bedroom": ""}})
    got, now = drawn()
    assert {"Kitchen", "Living room", "Bathroom", "Bedroom"} <= set(now) and waits not in json.dumps(got)
    hub.wall_map.arrange({"links": {"Living room": None, "Bathroom": None, "Bedroom": None}})
    assert drawn()[1] == before

    # Or draws them, under any name.
    room = [[-50, -50], [50, -50], [50, 50], [-50, 50]]
    r = avery.client.put(f"/v1/scans/{sid}/areas", headers=avery.h,
                         json={"areas": [{"name": "Sunroom", "outline": room}]})
    assert r.status_code == 200, r.text
    got, now = drawn()
    assert now["Sunroom"][0] == "scan" and "Bathroom" not in now and waits not in json.dumps(got)


def test_a_name_the_hub_made_up():
    from hub.roomkit.separate import made_up

    assert all(made_up(n) for n in ("Room 4", "Room", "Bathroom", "Bathroom 2", "Living room"))
    assert not any(made_up(n) for n in ("Master Bathroom", "Library", "Main Floor", "Kids Living Room", "Hall 2"))


def test_a_cameras_name_says_which_corner_of_the_house():
    house = shapes.box(0, 0, 40, 16)
    at = {n: shapes.around(n, [tuple(p) for p in house]) for n in (
        "Back Drive", "Backyard", "Front House", "Front Right", "Driveway", "Side Gate", "Mailbox")}
    assert at["Back Drive"][0] > 40 and at["Back Drive"][1] < 0
    assert 0 < at["Backyard"][0] < 40 and at["Backyard"][1] < 0
    assert 0 < at["Front House"][0] < 40 and at["Front House"][1] > 16
    assert at["Front Right"][0] > 40 and at["Front Right"][1] > 16
    assert at["Driveway"][0] > 40 and 0 < at["Driveway"][1] < 16
    assert at["Side Gate"][0] < 0 and at["Mailbox"][1] > 20


def test_many_cameras_on_one_side_stand_apart(hub, tablet, monkeypatch):
    hub.home.entity_area.pop("camera.driveway")
    hub.frigate._info = {f"back{i}": {"name": f"Back {i}", "enabled": True, "online": True, "order": i}
                         for i in range(5)}
    monkeypatch.setattr(hub.camera_sense, "cameras", lambda: list(hub.frigate._info))
    house = next(r for r in _get(tablet, MAP)["floors"][-1]["rooms"] if r["drawn"] == "house")
    x0, _, x1, _ = shapes.bounds([house["outline"]])
    xs = sorted(p["at"][0] for p in house["pins"])
    assert x0 < xs[0] and xs[-1] < x1 and min(b - a for a, b in zip(xs, xs[1:], strict=False)) > (x1 - x0) / 6


def test_a_room_drawn_by_hand_on_the_plan_stands_where_it_was_drawn(hub, tablet, people, tmp_path):
    hub.home.areas["basement_entry"] = {"id": "basement_entry", "name": "Basement Entry", "floor_id": None}
    hub.home.areas["store"] = {"id": "store", "name": "Basement Garage", "floor_id": None}
    _state(hub, "light.stairs", "on", "basement_entry", friendly_name="Basement Entry Stairs")
    _state(hub, "light.store", "off", "store", friendly_name="Basement Garage Light")
    avery = people["phones"]["Avery"]
    _one_room_scan(tmp_path, avery, "Basement Entry Down Stairs", A, [DOOR], World(), "20261115-090000-entry")
    x0, z0, x1, z1 = shapes.bounds([_rooms(_get(tablet, MAP))["basement_entry"]["outline"]])
    beside = [[x1 + 0.15, z0], [x1 + 4, z0], [x1 + 4, z1], [x1 + 0.15, z1]]
    desk = [[x0 + 1, z0 + 1], [x0 + 2, z0 + 1], [x0 + 2, z0 + 1.5], [x0 + 1, z0 + 1.5]]
    said = avery.client.put("/v1/scans/house/fixes", headers=avery.h, json={"rooms": {"Basement Entry Down Stairs": {
        "spaces": [{"name": "Basement Garage", "outline": beside}], "items": [{"name": "Desk", "outline": desk}]}}})
    assert said.status_code == 200, said.text
    got = _get(tablet, MAP)
    rooms = _rooms(got)
    assert shapes.bounds([rooms["store"]["outline"]]) == pytest.approx((x1 + 0.15, z0, x1 + 4, z1), abs=0.02)
    assert rooms["store"]["drawn"] == "sketch" and "Basement Garage" in got["not_scanned"]
    assert "Garage" not in (got["floors"][-1]["note"] or ""), "its place is no guess any more"
    assert any(shapes.inside(f, (x0 + 1.5, z0 + 1.2)) for f in rooms["basement_entry"]["furniture"])

    # A place set on the map's own page still wins.
    hub.wall_map.arrange({"rooms": {"store": {"x": 40, "z": 40}}})
    assert _rooms(_get(tablet, MAP))["store"]["outline"][0] == [40, 40]


def test_a_scan_of_no_known_room_doesnt_take_the_cameras(hub, tablet, people, cams, tmp_path):
    hub.home.entity_area.pop("camera.driveway")
    _one_room_scan(tmp_path, people["phones"]["Avery"], "Wine Store", A, [DOOR], World(), "20261115-090000-wine")
    got = _get(tablet, MAP)
    wine = next(r for r in _rooms(got).values() if r["name"] == "Wine Store")
    assert wine["drawn"] == "scan" and wine["area"] is None and wine["pins"] == []
    house = next(r for r in got["floors"][-1]["rooms"] if r["drawn"] == "house")
    assert {p["id"] for p in house["pins"]} == {"creek", "front_house", "porch"}


def test_a_wall_is_cut_where_its_door_and_window_are():
    solid, gaps = shapes._pieces({"a": [0, 0], "b": [5, 0]}, [
        {"offset": 3.5, "width": 1, "kind": "window"}, {"offset": 1, "width": 0.9, "kind": "door"}])
    assert [(round(a[0], 2), round(b[0], 2)) for a, b in solid] == [(0, 1), (1.9, 3.5), (4.5, 5)]
    assert len(gaps["door"]) == len(gaps["window"]) == 1


def test_many_devices_dont_sit_on_each_other(hub, tablet):
    for i in range(20):
        _state(hub, f"light.k{i:02}", "on", "kitchen", friendly_name=f"Kitchen Spot {i}")
    pins = _rooms(_get(tablet, MAP))["kitchen"]["pins"]
    assert len(pins) == 14 and pins[0]["name"] == "Spot 0", "the room's own name isn't said twice"
    spots = [p["at"] for p in pins]
    near = min(abs(a[0] - b[0]) + abs(a[1] - b[1]) for i, a in enumerate(spots) for b in spots[i + 1:])
    assert near > 0.5


def test_cameras_go_round_the_house_by_their_names(hub, tablet, cams):
    hub.home.entity_area.pop("camera.driveway")
    outside = _get(tablet, MAP)["floors"][-1]
    assert outside["id"] == "outside" and "Not to scale" in outside["note"]
    house = next(r for r in outside["rooms"] if r["drawn"] == "house")
    at = {p["id"]: p["at"] for p in house["pins"]}
    _, top, _, bottom = shapes.bounds([house["outline"]])
    assert at["creek"][1] < top and at["front_house"][1] > bottom and at["porch"] != at["front_house"]
    front = next(p for p in house["pins"] if p["id"] == "front_house")
    assert front["name"] == "Front House" and front["open"] == "camera:front_house"
    now = _get(tablet, NOW)["pins"]
    assert now["porch"]["line"] == "No picture" and now["front_house"]["line"] == "Nothing lately"


# ------------------------------------------------------------------------------------------------------- what goes on

def test_what_is_lit_open_playing_warm_and_moving(hub, tablet):
    _state(hub, "light.k2", "off", "kitchen", friendly_name="Sink")
    _state(hub, "sensor.k", "71.4", "kitchen", device_class="temperature")
    _state(hub, "binary_sensor.k", "off", "kitchen", _iso(240), device_class="motion", friendly_name="Motion")
    _state(hub, "binary_sensor.l", "on", "living_room", _iso(3), device_class="motion", friendly_name="Motion")
    _state(hub, "binary_sensor.closet", "on", "living_room", _iso(3), device_class="door", friendly_name="Closet")
    got = _get(tablet, NOW)
    kitchen, living = got["rooms"]["kitchen"], got["rooms"]["living_room"]
    assert (kitchen["lights_on"], kitchen["lights"], kitchen["temp"]) == (1, 2, "71°")
    assert 0 < kitchen["glow"] < 0.5, "one of two, at half"
    assert kitchen["moved"] == "Moved 4 min ago" and not kitchen["moving"]
    assert living["moving"] and living["glow"] == 0 and living["open"] == ["Closet"] and living["tone"] == "warn"
    assert got["line"] == "Closet open. 1 light on. Movement in Living Room"
    assert got["pins"]["light.kitchen"]["line"] == "50%"


def test_a_room_is_dimmed_as_one_by_who_may_and_says_what_stands_open(hub, tablet):
    _state(hub, "light.k2", "off", "kitchen", friendly_name="Sink")
    _state(hub, "binary_sensor.closet", "on", "living_room", _iso(3), device_class="door", friendly_name="Closet")
    rooms = _get(tablet, NOW)["rooms"]
    assert rooms["kitchen"]["level"] == 50, "of the lamps that are on"
    assert rooms["kitchen"]["dim"] == {"action": "room.lights", "target": "kitchen", "param": "brightness"}
    assert rooms["living_room"]["open_line"] == "Closet open" and not rooms["kitchen"].get("open_line")
    _state(hub, "light.kitchen", "on", "kitchen", supported_color_modes=["onoff"])
    _state(hub, "light.k2", "unavailable", "kitchen", friendly_name="Sink")
    kitchen = _get(tablet, NOW)["rooms"]["kitchen"]
    assert "dim" not in kitchen, "nothing there dims"
    assert kitchen["switch"] == {"action": "room.lights", "target": "kitchen", "param": "on"}
    _state(hub, "light.kitchen", "unavailable", "kitchen", supported_color_modes=["onoff"])
    assert not {"dim", "switch"} & set(_get(tablet, NOW)["rooms"]["kitchen"]), "no lamp there answers"


def test_each_light_can_be_dimmed_or_switched_and_none_is_left_out(hub, tablet):
    for i in range(16):
        _state(hub, f"binary_sensor.a{i:02}", "off", "kitchen", friendly_name=f"Window {i}", device_class="window")
    _state(hub, "light.sink", "off", "kitchen", friendly_name="Kitchen Sink", supported_color_modes=["onoff"])
    _state(hub, "light.gone", "unavailable", "kitchen", friendly_name="Kitchen Shelf")
    drawn = _rooms(_get(tablet, MAP))["kitchen"]["pins"]
    assert {"light.kitchen", "light.sink", "light.gone"} <= {p["id"] for p in drawn[:4]}
    pins = _get(tablet, NOW)["pins"]
    assert pins["light.sink"]["switch"] == {"action": "light.set", "target": "light.sink", "param": "on"}
    assert "dim" not in pins["light.sink"]
    assert pins["light.kitchen"]["dim"] == {"action": "light.set", "target": "light.kitchen", "param": "brightness"}
    assert not {"tap", "switch", "dim"} & set(pins["light.gone"])


def test_a_lights_name_leaves_out_its_room_also_by_the_rooms_old_name(hub):
    short = hub.wall_map._short
    assert short("Den Old Sofa Lamp", "Movie Room", "den_old") == "Sofa Lamp"
    assert short("Living Room Living Room Shelves", "Living Room", "living_room") == "Shelves"
    assert short("Kitchen", "Kitchen", "kitchen") == "Kitchen"
    assert short("Candy Wall", "Movie Room", None) == "Candy Wall"


def test_a_press_switches_a_light_asks_twice_for_a_lock_and_never_moves_the_garage(hub, tablet):
    pins = _get(tablet, NOW)["pins"]
    assert pins["light.kitchen"]["tap"] == {"title": "Turn off", "action": "light.set", "target": "light.kitchen",
                                            "params": {"on": False}}
    assert pins["lock.front_door"]["tap"]["confirm"] == "Tap again to unlock Front door"
    assert "tap" not in pins["cover.large_garage"] and "tap" not in pins["climate.theo_room"]
    hub.home.states["lock.front_door"]["state"] = "unlocked"
    pin = _get(tablet, NOW)["pins"]["lock.front_door"]
    assert "confirm" not in pin["tap"] and pin["tone"] == "warn", "locking needs no second press"
    hub.home.states["light.kitchen"]["state"] = "unavailable"
    pin = _get(tablet, NOW)["pins"]["light.kitchen"]
    assert pin["line"] == "Not answering" and "tap" not in pin
    assert hub.calls == []


# --------------------------------------------------------------------------------------------------------------- who

def test_only_grown_ups_and_shared_tablets_at_home(hub, tablet, people, away_client, home_client):
    phones = people["phones"]
    for path in (MAP, NOW):
        assert phones["Avery"].client.get(path, headers=phones["Avery"].h).status_code == 200
        assert phones["Theo"].client.get(path, headers=phones["Theo"].h).status_code == 403
        assert away_client.get(path, headers=phones["Avery"].h).status_code == 403
        assert home_client.get(path).status_code == 401
    kid = _tablet(hub, home_client, "Theo Wall Tablet", "android-wall", "theo_room")
    hub.wall_kids.choose("theo_room", people["theo"]["id"])
    assert kid.client.get(MAP, headers=kid.h).status_code == 403, "a child's tablet acts as the child"


def test_a_tablet_without_the_right_to_doors_and_cameras_sees_none(hub, home_client, people, cams):
    ipad = _tablet(hub, home_client, "Old iPad", "iOS")
    _state(hub, "binary_sensor.closet", "on", "living_room", device_class="door")
    body, now = _get(ipad, MAP), _get(ipad, NOW)
    kinds = {p["kind"] for r in _rooms(body).values() for p in r["pins"]}
    assert not kinds & {"lock", "garage", "door", "camera"}
    assert not {"lock.front_door", "cover.large_garage", "binary_sensor.closet", "creek"} & set(now["pins"])
    assert not now["rooms"]["living_room"]["open"]


def test_a_guests_room_says_nothing_about_movement(hub, tablet):
    hub.db.add_person("Guest", "guest", areas=["living_room"])
    _state(hub, "binary_sensor.l", "on", "living_room", _iso(3), device_class="motion", friendly_name="Motion")
    got = _get(tablet, NOW)
    assert "binary_sensor.l" not in got["pins"] and not got["rooms"]["living_room"]["moving"]


# -------------------------------------------------------------------------------------------------- moving things round

def test_a_room_and_a_device_stay_where_they_are_put(hub, tablet):
    events = []
    hub.bus.publish = events.append
    hub.wall_map.arrange({"rooms": {"kitchen": {"x": 20, "z": 3, "w": 5, "d": 4}, "garage": {"floor": "up"}},
                          "pins": {"light.kitchen": {"fx": 0.5, "fz": 0.25}}})
    assert events == [{"type": "wall_page", "data": {"ref": "map:"}}]
    got = _get(tablet, MAP)
    kitchen = _rooms(got)["kitchen"]
    assert kitchen["outline"][0] == [20, 3] and kitchen["outline"][2] == [25, 7]
    assert kitchen["pins"][0]["at"] == [22.5, 4] and kitchen["pins"][0]["placed"]
    assert "garage" in {r["id"] for r in got["floors"][0]["rooms"]}
    hub.wall_map.arrange({"rooms": {"kitchen": {"w": 6}}})
    assert _rooms(_get(tablet, MAP))["kitchen"]["outline"][2] == [26, 7], "a new size keeps its place"
    hub.wall_map.arrange({"rooms": {"kitchen": None}, "pins": {"light.kitchen": None}})
    assert not _rooms(_get(tablet, MAP))["kitchen"]["pins"][0]["placed"]


@pytest.mark.parametrize("change", [
    {"rooms": {"nowhere": {"x": 1, "z": 1}}}, {"rooms": {"kitchen": {"x": 1}}}, {"rooms": {"kitchen": {"w": 0}}},
    {"rooms": {"kitchen": {"x": "1", "z": 1}}}, {"rooms": {"kitchen": {"floor": "moon"}}}, {"rooms": []},
    {"pins": {"light.kitchen": {"fx": 2, "fz": 0}}}, {"pins": {"light.none": {"fx": 0, "fz": 0}}},
    {"links": {"Library": "nowhere"}}, {"walls": {}}, {"cameras": {"creek": {"x": 1}}}])
def test_a_wrong_place_is_refused_and_nothing_moves(hub, change):
    from hub.wallmap import MapError

    with pytest.raises(MapError):
        hub.wall_map.arrange(change)
    assert not hub.wall_map.layout()["rooms"] and not hub.wall_map.layout()["pins"]


def test_an_agent_login_moves_rooms_but_no_devices(hub, home_client, away_client):
    _, key = agentlogins.create(hub.db, "Mac tools")
    _, reader = agentlogins.create(hub.db, "Reader", scopes=("scans.read",))
    h, path = {"Authorization": f"Bearer {key}"}, "/v1/agent/wall/map"
    got = home_client.get(path, headers=h)
    assert got.status_code == 200 and "pins" not in got.text and "light." not in got.text
    change = {"rooms": {"kitchen": {"x": 1, "z": 2}}}
    moved = home_client.put(path, headers=h, json=change)
    assert moved.status_code == 200 and _rooms(moved.json())["kitchen"]["outline"][0] == [1, 2]
    assert home_client.put(path, headers=h, json={"pins": {"light.kitchen": {"fx": 0, "fz": 0}}}).status_code == 400
    assert home_client.put(path, headers=h, json={"rooms": {"x": {}}}).status_code == 400
    assert home_client.put(path, headers={"Authorization": f"Bearer {reader}"}, json=change).status_code == 401
    assert home_client.get(path).status_code == 401
    assert away_client.get(path, headers=h).status_code == 403


def test_the_web_page_needs_a_sign_in_and_its_own_form(hub, home_client, away_client):
    page = home_client.get("/admin/wall/map")
    assert page.status_code == 200 and "<svg id=map" not in page.text, "the sign-in page"
    assert home_client.get("/admin/wall/map/plan").status_code == 401
    assert home_client.post("/admin/wall/map/save", data={"doc": "{}"}).status_code in (401, 403)
    assert away_client.get("/admin/wall/map").status_code == 403


def test_the_web_page_moves_a_room(hub, home_client, people):
    from tests.test_wall_web import _sign_in

    csrf = _sign_in(people, home_client)
    page = home_client.get("/admin/wall/map")
    assert "<svg id=map" in page.text and "Floor plan" in page.text
    assert "kitchen" in {a[1] for a in home_client.get("/admin/wall/map/plan").json()["areas"]}
    r = home_client.post("/admin/wall/map/save", data={
        "csrf": csrf, "doc": json.dumps({"rooms": {"kitchen": {"x": 4, "z": 4}}})})
    assert r.status_code == 200, r.text
    assert hub.wall_map.layout()["rooms"]["kitchen"] == {"x": 4, "z": 4}
    bad = home_client.post("/admin/wall/map/save", data={"csrf": csrf, "doc": "[]"})
    assert bad.status_code == 400 and bad.json()["message"]


# ------------------------------------------------------------------------------------------------------------- how fast

def test_a_big_house_is_drawn_and_read_quickly(hub, tablet):
    for i in range(30):
        hub.home.areas[f"r{i}"] = {"id": f"r{i}", "name": f"Room {i}", "floor_id": "main"}
        for k in range(20):
            _state(hub, f"light.r{i}_{k}", "on", f"r{i}", friendly_name=f"Lamp {k}")
    t = time.perf_counter()
    _get(tablet, MAP)
    first = time.perf_counter() - t
    t = time.perf_counter()
    _get(tablet, MAP)
    _get(tablet, NOW)
    print("first", first, "then", time.perf_counter() - t)
    assert first < 3 and time.perf_counter() - t < 1


# ---------------------------------------------------------------- the ways in

def test_the_house_card_opens_each_floor(tablet, hub):
    s = hub.subject_for(hub.db.device(tablet.device_id), True)
    got = asyncio.run(hub.wall_tiles.cards.house_3d(s, {}))
    assert got["card"]["rows"] and len(got["line"]) < 20
    floors = {f"map:{f['id']}": f for f in _get(tablet, MAP)["floors"]}
    for row in got["card"]["rows"]:
        assert row["open"] in floors and floors[row["open"]]["id"] != "outside"


def test_a_room_leads_to_itself_in_the_house(tablet, people, hub):
    def ways(ph, ref):
        body = _get(ph, f"/v1/wall/page?ref={ref}")
        return [b["open"] for x in body["sections"] for b in (x.get("card") or {}).get("buttons", []) if b.get("open")]

    assert ways(tablet, "room:kitchen") == ["map:kitchen"]
    kid = hub.subject_for(hub.db.device(people["phones"]["Theo"].device_id), True)
    page = asyncio.run(hub.wall_devices.room(kid, "theo_room", None, None))
    assert "map:" not in json.dumps(page)
    assert asyncio.run(hub.wall_tiles.cards.house_3d(kid, {})) == {"hide": True}


def test_a_contact_is_named_for_its_door_and_counted_once(tablet, hub):
    for eid, state, name in (("binary_sensor.closet", "off", "Theos Closet Door Sensor"),
                             ("binary_sensor.closet_2", "on", "Theos Closet Door Sensor Window/door is open")):
        _state(hub, eid, state, "theo_room", device_class="door", friendly_name=name)
    now = _get(tablet, NOW)
    assert now["rooms"]["theo_room"]["open"] == ["Theos Closet"]
    assert now["line"].startswith("Theos Closet open")
    pins = {p["id"]: p["name"] for p in _rooms(_get(tablet, MAP))["theo_room"]["pins"] if p["kind"] == "door"}
    assert pins == {"binary_sensor.closet": "Theos Closet"} and now["pins"]["binary_sensor.closet"]["on"]
    s = hub.subject_for(hub.db.device(tablet.device_id), True)
    assert asyncio.run(hub.wall_tiles.cards.house_3d(s, {}))["line"] == "1 open"


def test_the_rooms_over_the_garage_come_closer_to_the_other_bedrooms(hub, tablet, monkeypatch):
    def room(name, x, z, w=4, d=4, story=1):
        return {"name": name, "story": story, "outline": shapes.box(x, z, w, d), "walls": [[x, z, x + w, z]],
                "doors": [], "windows": [], "furniture": [shapes.box(x + 1, z + 1, 1, 1)], "stairs": [],
                "spaces": [{"name": "Attic", "outline": shapes.box(x, z + d, w, 1)}]}
    found = [room("Guest Bath", 0, 0, 3, 2), room("Guest", 0, 2.1), room("Loft", 25, 1, 6, 6),
             room("Loft Bath", 25, 7.1), room("Hall", 0, 0, 9, 9, 0), room("Garage", 12, 0, 8, 12, 0)]
    monkeypatch.setattr(hub.wall_map, "_scanned", lambda: found)
    rooms = {r["name"]: r for r in _rooms(_get(tablet, MAP)).values()}

    def left(name):
        return shapes.bounds([rooms[name]["outline"]])[0]

    assert left("Loft") == left("Loft Bath") == 25, "the largest part stays"
    assert left("Guest") == left("Guest Bath") == 25 - 3 - 4, "the others move as one, to 3 m from it"
    assert rooms["Guest"]["furniture"][0][0] == [left("Guest") + 1, 3.1], "with all that is in them"
    assert rooms["Guest"]["walls"][0][0] == left("Guest")
    assert left("Hall") == 0 and left("Garage") == 12, "3 m is not too far"
    assert found[1]["outline"][0] == [0, 2.1], "the house plan keeps the true place"


def test_a_room_without_a_shape_moves_nothing():
    far = shapes.box(20, 0, 9, 9)
    assert shapes.closer([[], shapes.box(0, 0, 4, 4), far]) == [(0, 0), (13, 0), (0, 0)]
    assert shapes.closer([[]]) == [(0, 0)] and shapes.closer([]) == []
