"""The house in 3D on the wall tablets (hub/wallmodel.py, and what hub/wallmap.py says of it)."""

from __future__ import annotations

import base64
import gzip
import json
import math
import struct
import time

import pytest

from hub import agentlogins, wallmodel
from hub import wallmapplan as shapes
from tests.test_wall_map import MAP, NOW, _get, _rooms, _state
from tests.test_wall_screens import _tablet

BUILT_IN = {"living_room", "kitchen", "basement_main_room", "dylans", "property"}


@pytest.fixture
def tablet(hub, home_client, people):
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


def _open(body: bytes):
    """A mesh file as the tablet reads it: (corners in metres, their shade and lamp shares, triangles)."""
    assert body[:4] == b"TCH1"
    n, count, scale, wide = struct.unpack_from("<IIfI", body, 4)
    assert len(body) == 20 + n * 20 + count * wide and count % 3 == 0
    rows = [struct.unpack_from("<4h12B", body, 20 + i * 20) for i in range(n)]
    faces = struct.unpack_from(f"<{count}{'H' if wide == 2 else 'I'}", body, 20 + n * 20)
    return [tuple(v * scale for v in r[:3]) for r in rows], [r[8:] for r in rows], \
        [faces[i:i + 3] for i in range(0, count, 3)]


def _normal(points, face):
    a, b, c = (points[i] for i in face)
    u, w = [b[i] - a[i] for i in range(3)], [c[i] - a[i] for i in range(3)]
    n = (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
    size = math.hypot(*n) or 1.0
    return [v / size for v in n]


def _area(points, faces, up=False):
    total = 0.0
    for f in faces:
        a, b, c = (points[i] for i in f)
        if up and max(a[1], b[1], c[1]) > 0.01:
            continue
        total += abs((b[0] - a[0]) * (c[2] - a[2]) - (b[2] - a[2]) * (c[0] - a[0])) / 2
    return total


# ------------------------------------------------------------------------------------------------------- the models

def test_the_models_in_the_repository_are_whole_and_small():
    models = wallmodel.load()
    assert set(models) == BUILT_IN
    assert sum(len(m.body) for m in models.values()) < 5 << 20, "a tablet holds them all"
    for m in models.values():
        points, _, faces = _open(m.body)
        assert len(faces) < 60000, m.key
        assert max(max(f) for f in faces) < len(points)
        assert 1 <= len(m.about["lamps"]) <= wallmodel.LAMPS


def test_the_lamps_are_the_ones_the_house_app_links():
    """tools/wall_model.py copied them; a new link in ios/Rooms needs the tool run again."""
    from pathlib import Path

    rooms = Path(__file__).parents[2] / "ios" / "Rooms"
    if not rooms.exists():
        pytest.skip("the hub alone, without the app beside it")
    known = {e["id"] for f in rooms.glob("*/hub-mapping.json")
             for d in json.loads(f.read_text())["devices"].values() for e in d["entities"] if e.get("id")}
    for m in wallmodel.load().values():
        assert {e for la in m.about["lamps"] for e in la["entities"]} <= known, m.key


@pytest.mark.parametrize("break_it", [
    lambda b: b[:-2], lambda b: b"NOPE" + b[4:], lambda b: b[:20] + b[20:-2] + b"\xff\xff",
    lambda b: b[:16] + struct.pack("<I", 3) + b[20:]])
def test_a_broken_mesh_is_refused(break_it):
    good = wallmodel.load()["dylans"]
    wallmodel.checked("dylans", good.body, good.about)
    with pytest.raises(ValueError):
        wallmodel.checked("dylans", break_it(good.body), good.about)


# ------------------------------------------------------------------------------- a model where the room was scanned

@pytest.mark.parametrize("key", ["dylans", "basement_main_room"])
@pytest.mark.parametrize("turn", [0, 1, 2, 3])
def test_a_model_is_turned_the_way_the_scan_saw_its_furniture(key, turn):
    m = wallmodel.load()[key]
    x0, z0, x1, z1 = wallmodel.footprint(m.about["floor"], turn)
    low, high = wallmodel.STANDS
    a0, b0, a1, b1 = m.about["floor"]
    free = wallmodel.FREE
    spots = {tuple(round(v, 1) for v in wallmodel.turned((x, z), turn)) for x, y, z in _open(m.body)[0]
             if low < y < high and a0 + free < x < a1 - free and b0 + free < z < b1 - free}
    room = _room(shapes.box(x0, z0, x1 - x0, z1 - z0),
                 furniture=[shapes.box(x - 0.15, z - 0.15, 0.3, 0.3) for x, z in spots])
    assert wallmodel.likely_turn(m, room) == turn


def test_a_model_is_stretched_to_the_scan_unless_it_is_another_room():
    m = wallmodel.load()["dylans"]
    x0, z0, x1, z1 = m.about["floor"]
    size = (x1 - x0) * 1.1, (z1 - z0) * 0.9
    got = wallmodel.fitted(m, size, 0)
    assert wallmodel.footprint(got.about["floor"])[2:] == pytest.approx(
        (got.about["floor"][0] + size[0], got.about["floor"][1] + size[1]))
    was, now = _open(m.body)[0], _open(got.body)[0]
    for old, new in list(zip(was, now, strict=True))[::97]:
        assert new == pytest.approx((old[0] * 1.1, old[1], old[2] * 0.9), abs=0.01), "and no taller"
    assert got.url != m.url, "a tablet that holds the old one reads the new one"
    side = wallmodel.footprint(wallmodel.fitted(m, (size[1], size[0]), 1).about["floor"], 1)
    assert (side[2] - side[0], side[3] - side[1]) == pytest.approx((size[1], size[0]))
    assert wallmodel.fitted(m, (size[0] * 3, size[1]), 0) is m


def test_a_new_scan_never_takes_the_place_of_a_hand_made_model(hub, tablet, monkeypatch):
    hub.home.areas["dylans"] = {"id": "dylans", "name": "Basement Bedroom", "floor_id": None}
    scan = {"outline": shapes.box(3, 2, 4, 4.4), "walls": [], "doors": [], "windows": [], "furniture": [], "stairs": [],
            "name": "Basement Bedroom", "story": -1}
    monkeypatch.setattr(hub.wall_map, "_scanned", lambda: [scan])
    room = _rooms(_get(tablet, MAP))["dylans"]
    assert room["drawn"] == "model" and room["scan"] == "Basement Bedroom"
    assert shapes.bounds([room["outline"]]) == (3, 2, 7, 6.4), "it stands where it was scanned"
    assert "dylans" in room["model"]["url"] and len(room["model"]["lamps"]) > 1, "with its own lamps"
    assert tablet.client.get(room["model"]["url"], headers=tablet.h).status_code == 200


def _scan(name, *outline, **more):
    return {"outline": list(outline), "walls": [], "doors": [], "windows": [], "furniture": [], "stairs": [],
            "name": name, "story": 0, **more}


def test_the_kitchens_model_stands_over_the_laundry_scanned_beside_it(hub, tablet, monkeypatch):
    """The model has both rooms in it. The kitchen steps back for the hall, and the model doesn't lie in it."""
    kitchen = _scan("Kitchen", [0, 0], [5, 0], [5, 4], [4.5, 4], [4.5, 8], [0, 8])
    laundry = _scan("Laundry", *shapes.box(0, 8.15, 4.5, 2.2))
    hall = _scan("Hall", *shapes.box(4.65, 4.1, 2, 6))
    scans = [kitchen, laundry, hall]
    monkeypatch.setattr(hub.wall_map, "_scanned", lambda: scans)
    hub.wall_map.arrange({"rooms": {"kitchen": {"turn": 0}}})
    rooms = _rooms(_get(tablet, MAP))
    x0, z0, x1, z1 = shapes.bounds([rooms["kitchen"]["outline"]])
    assert rooms["kitchen"]["drawn"] == "model" and (x0, z0, z1) == (0, 0, 10.35) and x1 <= 4.65
    names = [r["name"] for r in rooms.values()]
    assert "Laundry" not in names and "Hall" in names

    # Far from the kitchen it is another laundry.
    laundry["outline"] = shapes.box(0, 30, 4.5, 2.2)
    hub.wall_map.arrange({"rooms": {"kitchen": {"turn": 180}}})
    rooms = _rooms(_get(tablet, MAP))
    assert "Laundry" in [r["name"] for r in rooms.values()]
    assert shapes.bounds([rooms["kitchen"]["outline"]]) == (0, 0, 5, 8)


def test_a_rooms_very_name_goes_before_a_longer_one(hub, tablet, monkeypatch):
    hub.home.areas["master"] = {"id": "master", "name": "Master", "floor_id": "main"}
    monkeypatch.setattr(hub.wall_map, "_scanned", lambda: [_scan("Master Closet", *shapes.box(6, 0, 2, 2)),
                                                           _scan("Master", *shapes.box(0, 0, 5, 5))])
    rooms = _rooms(_get(tablet, MAP))
    assert shapes.bounds([rooms["master"]["outline"]]) == (0, 0, 5, 5)
    assert "Master Closet" in [r["name"] for r in rooms.values()]


@pytest.mark.parametrize("floors", [[], [{"id": "main", "name": "Main Floor"}]])
def test_the_story_above_is_never_drawn_on_the_main_floor(hub, tablet, monkeypatch, floors):
    """Home Assistant has no upstairs, and may even have the guest room on the main floor."""
    hub.home.floors = floors
    for a in hub.home.areas.values():
        a["floor_id"] = "main" if floors else None
    hub.home.areas["guest"] = {"id": "guest", "name": "Guest", "floor_id": "main" if floors else None}
    monkeypatch.setattr(hub.wall_map, "_scanned", lambda: [
        _scan("Kitchen", *shapes.box(0, 0, 5, 10)), _scan("Guest Room", *shapes.box(0, 0, 4, 4), story=1),
        _scan("Guest Closet", *shapes.box(4.2, 0, 2, 2), story=1)])
    got = _get(tablet, MAP)
    up, main = got["floors"][0], got["floors"][1]
    assert (up["id"], up["name"], up["level"]) == ("upstairs", "Upstairs", 2)
    assert {r["name"] for r in up["rooms"]} == {"Guest", "Guest Closet"}
    assert main["name"] == "Main Floor" and got["start"] == main["id"]
    assert "Kitchen" in {r["name"] for r in main["rooms"]}
    # A room nobody scanned can be put there by hand.
    hub.wall_map.arrange({"rooms": {"theo_room": {"floor": "upstairs"}}})
    assert "theo_room" in {r["id"] for r in _get(tablet, MAP)["floors"][0]["rooms"]}


def test_a_speakers_place_is_no_room(hub, tablet):
    hub.home.areas["kitchen_connect"] = {"id": "kitchen_connect", "name": "Kitchen Connect", "floor_id": "main"}
    hub.home.states["media_player.amp"] = {"entity_id": "media_player.amp", "state": "idle",
                                           "attributes": {"friendly_name": "Amp", "device_class": "speaker"}}
    hub.home.entity_area["media_player.amp"] = "kitchen_connect"
    assert "kitchen_connect" not in _rooms(_get(tablet, MAP))
    hub.home.states["light.pantry"] = {"entity_id": "light.pantry", "state": "off", "attributes": {}}
    hub.home.entity_area["light.pantry"] = "kitchen_connect"
    assert "kitchen_connect" in _rooms(_get(tablet, MAP)), "a room with a light is a room"


# ------------------------------------------------------------------------------------------------- a room from its plan

def _room(outline, **more):
    return {"id": "bar", "drawn": "sketch", "outline": outline, "label": shapes.label_spot(outline), **more}


def test_a_guessed_room_is_a_low_tray_seen_from_above():
    m, x, z = wallmodel.raised(_room([[10, 20], [14, 20], [14, 23], [10, 23]]))
    points, light, faces = _open(m.body)
    assert (x, z) == (10, 20) and max(p[1] for p in points) == pytest.approx(wallmodel.LOW, abs=0.01)
    edge = [f for f in faces if min(points[i][1] for i in f) < -0.01]
    assert edge and all(abs(_normal(points, f)[1]) < 0.01 for f in edge), "the slab it stands on is seen from the side"
    faces = [f for f in faces if f not in edge]
    floor = [f for f in faces if all(points[i][1] < 0.01 for i in f)]
    assert all(_normal(points, f)[1] > 0.9 for f in floor), "the floor faces up"
    assert _area(points, floor) == pytest.approx(12, rel=0.02)
    # walls are only drawn from inside, so turning the house never puts one in the way
    for f in faces:
        n, mid = _normal(points, f), [sum(points[i][k] for i in f) / 3 for k in range(3)]
        if abs(n[1]) < 0.5:
            assert n[0] * (2 - mid[0]) + n[2] * (1.5 - mid[2]) > 0
    at = {p: li for p, li in zip(points, light, strict=True)}
    middle = min((p for p in at if abs(p[1]) < 0.01), key=lambda p: math.dist(p, (2, 0, 1.5)))
    corner = min((p for p in at if abs(p[1]) < 0.01), key=lambda p: math.dist(p, (0, 0, 0)))
    assert at[middle][1] > at[corner][1] + 30, "the light is a pool, not a flat colour"


def test_a_room_that_goes_round_a_corner_keeps_its_shape():
    ell = [[0, 0], [6, 0], [6, 2], [2, 2], [2, 5], [0, 5]]
    for outline in (ell, ell[::-1]):
        points, _, faces = _open(wallmodel.raised(_room(outline))[0].body)
        assert _area(points, faces, up=True) == pytest.approx(18, rel=0.02)
    assert wallmodel.triangles([[0, 0], [1, 0], [2, 0]]) != [] and wallmodel.triangles([]) == []


def test_a_scanned_room_has_walls_a_doorway_and_its_furniture():
    m, _, _ = wallmodel.raised(_room(
        [[0, 0], [4, 0], [4, 4], [0, 4]], drawn="scan", walls=[[0, 0, 1, 0], [2, 0, 4, 0], [4, 0, 4, 4], [0, 4, 0, 0]],
        doors=[[1, 0, 2, 0]], windows=[[0, 4, 4, 4]], furniture=[[[1, 1], [2, 1], [2, 2], [1, 2]]],
        stairs=[{"outline": [[3, 1], [4, 1], [4, 3], [3, 3]], "steps": [[3, 1.5, 4, 1.5], [3, 2, 4, 2]]}]))
    points, _, _ = _open(m.body)
    assert max(p[1] for p in points) == pytest.approx(wallmodel.WALL, abs=0.01)
    assert not [p for p in points if p[1] > 0.1 and abs(p[2]) < 0.05 and 1.05 < p[0] < 1.95], "nothing in the doorway"
    assert max(p[1] for p in points if p[2] > 3.95 and 0.2 < p[0] < 3.8) == pytest.approx(wallmodel.SILL, abs=0.01)


# ----------------------------------------------------------------------------------------------------- what is sent

def test_a_modelled_room_is_real_and_the_kitchen_sits_by_the_living_room(hub, tablet):
    got = _get(tablet, MAP)
    rooms = _rooms(got)
    kitchen, living, garage = rooms["kitchen"], rooms["living_room"], rooms["garage"]
    assert kitchen["drawn"] == living["drawn"] == "model" and garage["drawn"] == "sketch"
    assert "Kitchen" not in got["not_scanned"] and "Garage" in got["not_scanned"]
    assert kitchen["model"]["z"] - living["model"]["z"] == pytest.approx(6.82)
    assert [la["name"] for la in kitchen["model"]["lamps"]][0] == "under_cabinet_lights"
    assert "light." not in json.dumps(kitchen["model"])
    for r in rooms.values():
        if r["drawn"] in ("yard", "house"):
            continue
        raw = tablet.client.get(r["model"]["url"], headers=tablet.h)
        assert raw.status_code == 200 and "immutable" in raw.headers["cache-control"], r["name"]
        points, _, _ = _open(raw.content)
        x0, z0, x1, z1 = shapes.bounds([r["outline"]])
        assert min(p[0] for p in points) + r["model"]["x"] == pytest.approx(x0, abs=0.15)
        assert max(p[2] for p in points) + r["model"]["z"] == pytest.approx(z1, abs=0.15)


def test_a_turned_model_stays_on_its_outline(hub, tablet):
    hub.wall_map.arrange({"rooms": {"kitchen": {"x": 3, "z": 4, "turn": 90}}})
    room = _rooms(_get(tablet, MAP))["kitchen"]
    x0, z0, x1, z1 = shapes.bounds([room["outline"]])
    points, _, _ = _open(hub.wall_map.models["kitchen"].body)
    spots = [wallmodel.turned((p[0], p[2]), room["model"]["turn"]) for p in points]
    assert (x0, z0) == (3, 4) and x1 - x0 > z1 - z0, "it lies the other way now"
    assert min(s[0] for s in spots) + room["model"]["x"] == pytest.approx(x0, abs=0.05)
    assert max(s[1] for s in spots) + room["model"]["z"] == pytest.approx(z1, abs=0.05)
    from hub.wallmap import MapError

    with pytest.raises(MapError):
        hub.wall_map.arrange({"rooms": {"kitchen": {"turn": 45}}})


def test_a_device_the_model_knows_hangs_where_it_really_is(hub, tablet):
    _state(hub, "light.kitchen_table_overhead", "on", "kitchen", friendly_name="Table")
    room = _rooms(_get(tablet, MAP))["kitchen"]
    pins = {p["id"]: p for p in room["pins"]}
    lamp = pins["light.kitchen_table_overhead"]
    assert lamp["placed"] and lamp["up"] == pytest.approx(1.77)
    assert lamp["at"] == [pytest.approx(-1.3), pytest.approx(6.95 + 6.82)]
    assert room["model"]["lamps"][lamp["lamp"]]["name"] == "dining_pendant"
    assert "up" not in pins["light.kitchen"]


def test_the_map_opens_on_a_shared_tablet_and_not_for_a_child(hub, people, tablet):
    assert "map" in _get(tablet, "/v1/wall/screen?app=0.7.0")["opens"]
    child = next(p for p in people["phones"].values()
                 if hub.db.person(hub.db.device(p.device_id)["person_id"])["role"] == "child")
    assert not hub.wall_pages.may_open(hub.subject_for(hub.db.device(child.device_id), True), "map:kitchen")


def test_each_lamp_shines_as_bright_as_it_is(hub, tablet):
    _state(hub, "light.kitchen_table_overhead", "on", "kitchen", brightness=128, friendly_name="Table")
    _state(hub, "light.kitchen_under_cabinet", "on", "kitchen", friendly_name="Under Cabinet")
    _state(hub, "light.kitchen_under_counter", "off", "kitchen", friendly_name="Under Counter")
    _state(hub, "light.kitchen_counter_lamp", "unavailable", "kitchen", friendly_name="Counter Lamp")
    _state(hub, "select.fcb97e702032_hood_light_level", "Dim", "kitchen", options=["Off", "Dim", "High"])
    _state(hub, "sun.sun", "below_horizon", elevation=-12.4, azimuth=251.7)
    got = _get(tablet, NOW)
    names = [la["name"] for la in _rooms(_get(tablet, MAP))["kitchen"]["model"]["lamps"]]
    level = {n: row[0] for n, row in zip(names, got["lamps"]["kitchen"], strict=True)}
    assert level["dining_pendant"] == pytest.approx(0.5, abs=0.02)
    assert level["under_cabinet_lights"] == 0.5, "one of its two is on"
    assert level["table_lamp_booth"] == 0 and level["recessed_lights"] == 0
    assert got["lamps"]["garage"] == [[0, None]] and got["lamps"]["property"][0][0] > 0.4
    assert got["sun"] == {"up": -12, "from": 252}
    hub.home.states.pop("sun.sun")
    assert _get(tablet, NOW)["sun"] is None


def test_the_lot_is_outside_with_the_house_where_it_stands(hub, tablet):
    outside = _get(tablet, MAP)["floors"][-1]
    assert outside["id"] == "outside" and outside["model"]["url"].startswith("/v1/wall/map/model/property-")
    house = next(r for r in outside["rooms"] if r["drawn"] == "house")
    x0, z0, x1, z1 = hub.wall_map.models["property"].about["house"]
    assert house["outline"][0] == [x0, z0] and outside["bounds"][0] < x0 and outside["bounds"][3] > z1


def test_a_mesh_is_packed_for_the_way_and_an_old_name_says_what_to_do(hub, tablet, people, home_client):
    url = _rooms(_get(tablet, MAP))["kitchen"]["model"]["url"]
    plain = tablet.client.get(url, headers={**tablet.h, "Accept-Encoding": "identity"})
    packed = tablet.client.get(url, headers={**tablet.h, "Accept-Encoding": "gzip"})
    assert packed.headers["content-encoding"] == "gzip" and packed.content == plain.content
    assert len(gzip.compress(plain.content)) < len(plain.content)
    gone = tablet.client.get("/v1/wall/map/model/kitchen-000000000000.bin", headers=tablet.h)
    assert gone.status_code == 404 and "Open the map again" in gone.text
    theo = people["phones"]["Theo"]
    assert theo.client.get(url, headers=theo.h).status_code == 403
    assert home_client.get(url).status_code == 401


# --------------------------------------------------------------------------------------------- a model this hub keeps

def _sent(hub, **about):
    m = hub.wall_map.models["property"]
    return {"about": {**m.about, **about}, "mesh": base64.b64encode(m.body).decode()}


def test_the_real_house_is_kept_on_this_hub_and_its_windows_follow_their_rooms(hub, home_client, away_client, tablet):
    _, key = agentlogins.create(hub.db, "Mac tools")
    _, reader = agentlogins.create(hub.db, "Reader", scopes=("scans.read",))
    h, path = {"Authorization": f"Bearer {key}"}, "/v1/agent/wall/map/model/property"
    lamps = [{"name": n, "words": [n], "entities": [], "color": "#ffce92"} for n in ("kitchen", "garage", "upstairs")]
    doc = _sent(hub, lamps=lamps)
    assert home_client.put(path, headers={"Authorization": f"Bearer {reader}"}, json=doc).status_code == 401
    assert away_client.put(path, headers=h, json=doc).status_code == 403
    assert home_client.put("/v1/agent/wall/map/model/nowhere", headers=h, json=doc).status_code == 400
    assert home_client.put("/v1/agent/wall/map/model/..%2Fhub", headers=h, json=doc).status_code in (400, 404)
    assert home_client.put(path, headers=h, json={"about": {}, "mesh": "AAAA"}).status_code == 400
    r = home_client.put(path, headers=h, json=doc)
    assert r.status_code == 200, r.text
    folder = wallmodel.own_folder(hub)
    assert wallmodel.load(wallmodel.FOLDER, folder)["property"].about["lamps"] == lamps, "still there after a restart"
    _state(hub, "light.up", "on", "theo_room", friendly_name="Lamp")
    got = _get(tablet, NOW)["lamps"]["property"]
    assert got[0][0] == _get(tablet, NOW)["rooms"]["kitchen"]["glow"] > 0
    assert got[1][0] == 0 and got[2][0] > 0, "the garage is dark, a room upstairs is lit"


def test_a_big_house_is_raised_quickly():
    t = time.perf_counter()
    for i in range(30):
        wallmodel.raised(_room([[0, 0], [5 + i / 10, 0], [5 + i / 10, 4], [0, 4]]))
    assert time.perf_counter() - t < 3
