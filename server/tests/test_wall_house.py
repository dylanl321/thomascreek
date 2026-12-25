"""The house in 3D on the wall tablets: the sun, the light layers, real lamp levels and somebody walking in."""

from __future__ import annotations

import base64
import io
import json
import time
from datetime import UTC, datetime

import pytest
from PIL import Image

from hub import agentlogins, wallidle
from hub import wallhouse as wh
from hub.wallscreens import compose_idle

from .test_wall_kids import theo  # noqa: F401
from .test_wall_screens import _tablet

LAMP = "light.test_kitchen_lamp"
SIZE = (64, 40)


def _layer(folder, name, colour, alpha=None):
    im = Image.new("RGB" if alpha is None else "RGBA", SIZE, colour if alpha is None else (*colour, alpha))
    im.save(folder / name, "WEBP", lossless=True)


@pytest.fixture
def pictures(tmp_path, monkeypatch):
    """A tiny room and a tiny house, drawn like the real ones."""
    room, out = tmp_path / "rooms" / "kitchen", tmp_path / "data" / "wall_house" / "outside"
    for f in (room, out, out / "near0"):
        f.mkdir(parents=True)
    _layer(room, "day.webp", (100, 100, 100), 255)
    _layer(room, "pendant.webp", (120, 120, 120))
    _layer(room, "sun0.webp", (90, 90, 90))
    room.joinpath("room.json").write_text(json.dumps({
        "room": "kitchen", "windows": 180, "suns": [{"file": "sun0", "turn": 0, "height": 25}],
        "lamps": [{"lamp": "pendant", "label": "Pendant", "at": [[0.5, 0.3]], "entities": [LAMP]},
                  {"lamp": "ghost", "label": "Not set up", "at": [[0.1, 0.1]], "entities": []}]}))
    for f in (out, out / "near0"):
        _layer(f, "day.webp", (90, 90, 90), 200)
        _layer(f, "w0.webp", (150, 150, 150))
        _layer(f, "eaves.webp", (80, 80, 80))
    out.joinpath("outside.json").write_text(json.dumps({
        "suns": [{"file": "sun0", "turn": 180, "height": 30}], "closer": 5,
        "windows": [{"file": "w0", "room": "kitchen", "at": [0.4, 0.5]}],
        "fly": [{"folder": "near0", "room": "kitchen", "file": "w0", "at": [0.4, 0.5]}]}))
    monkeypatch.setattr(wh, "ROOMS", tmp_path / "rooms")
    monkeypatch.setattr(wh, "outside_folder", lambda: out)
    for f in (wh.rooms, wh._meta, wh._drawn_entities):
        f.cache_clear()
    yield out
    for f in (wh.rooms, wh._meta, wh._drawn_entities):
        f.cache_clear()


@pytest.fixture
def tablet(hub, home_client, people, pictures):
    _lamp(hub, "off")
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


def _lamp(hub, state, **attributes):
    hub.home.states[LAMP] = {"entity_id": LAMP, "state": state,
                             "attributes": {"friendly_name": "Pendant", "supported_color_modes": ["brightness"],
                                            **attributes}}
    hub.home.entity_area[LAMP] = "kitchen"


def _at(hub, monkeypatch, text):
    monkeypatch.setattr(hub.policy, "now", lambda: datetime.fromisoformat(text).replace(tzinfo=hub.policy.tz))
    hub.housemode._cache = None        # what the hour was a moment ago, by the real clock: at six it is dinner's screen


def _read(ph):
    r = ph.client.get("/v1/wall/house", headers=ph.h)
    assert r.status_code == 200, r.text
    return r.json()


def _middle(raw):
    return Image.open(io.BytesIO(raw)).convert("RGB").getpixel((SIZE[0] // 2, SIZE[1] // 2))


# ---------------------------------------------------------------- the sun

@pytest.mark.parametrize("when,turn,high", [
    # Greenwich at noon: due south, at 90 - latitude +- the tilt of the earth.
    (datetime(2026, 6, 21, 12, 2, tzinfo=UTC), 180, 61.96),
    (datetime(2026, 12, 21, 11, 58, tzinfo=UTC), 180, 15.08),
    (datetime(2026, 3, 20, 12, 7, tzinfo=UTC), 180, 38.5),
])
def test_the_sun_stands_where_it_really_is(when, turn, high):
    a, h = wh.sun_at(when, 51.48, 0.0)
    assert abs(a - turn) < 1.5 and abs(h - high) < 0.6


def test_a_sun_nobody_drew_is_left_out_instead_of_shining_from_the_wrong_side():
    suns = [{"turn": 180, "height": 30}, {"turn": 90, "height": 10}]
    assert wh.nearest_sun(suns, 175, 35) == 0
    assert wh.nearest_sun(suns, 445, 8) == 1        # 445 degrees is 85
    assert wh.nearest_sun(suns, 0, 30) is None and wh.nearest_sun([], 180, 30) is None


# ---------------------------------------------------------------- the pictures

def test_a_window_lights_up_when_a_light_goes_on_in_its_room(tablet, hub, monkeypatch):
    _at(hub, monkeypatch, "2026-12-24T19:00:00")
    for eid, area in hub.home.entity_area.items():
        if area == "kitchen" and eid.startswith("light.") and eid in hub.home.states:
            monkeypatch.setitem(hub.home.states[eid], "state", "off")
    dark = _read(tablet)["outside"]
    _lamp(hub, "on")
    lit = _read(tablet)["outside"]
    assert dark["picture"] != lit["picture"] and lit["closer"]["at"] == [0.4, 0.5] and lit["closer"]["times"] == 5
    a, b = (tablet.client.get(o["picture"], headers=tablet.h) for o in (dark, lit))
    assert a.status_code == b.status_code == 200 and "immutable" in b.headers["cache-control"]
    assert sum(_middle(b.content)) > sum(_middle(a.content)) + 60
    assert tablet.client.get(lit["closer"]["picture"], headers=tablet.h).status_code == 200


def test_only_addresses_the_hub_writes_are_drawn(tablet):
    good = _read(tablet)["outside"]["picture"].rsplit("/", 1)[1]
    for bad in ("far.webp", good.replace("far", "near9"), good[:-13] + "00000000.webp",
                "lamp-kitchen-..%2froom.12345678.webp", "lamp-kitchen-nothing.12345678.webp",
                "room-nowhere-5-n-0-0-n-d.12345678.webp"):
        assert tablet.client.get(f"/v1/wall/house/{bad}", headers=tablet.h).status_code == 404, bad


def test_an_old_app_gets_the_same_house_as_a_photo(tablet, hub, monkeypatch):
    _at(hub, monkeypatch, "2026-12-24T12:00:00")
    hub.wall.save_screen("test", {"layout": [{"tile": "clock", "x": 0, "y": 0, "w": 4, "h": 2}],
                                  "idle": {"style": "scene", "shows": [], "background": {"kind": "house"}}})
    hub.wall.assign(tablet.device_id, "test")
    idle = tablet.client.get("/v1/wall/screen", headers=tablet.h).json()["screen"]["idle"]
    bg = idle["background"]
    assert [t["h"] for t in idle["layout"] if t["tile"] == "clock"] == [2]          # up in the sky, off the house
    assert bg["kind"] == "photo" and "/v1/wall/house/far-" in bg["images"][0]


def test_without_the_private_pictures_the_drawn_seasons_stay(tablet, hub, tmp_path, monkeypatch):
    monkeypatch.setattr(wh, "outside_folder", lambda: tmp_path / "nothing")
    b = _read(tablet)
    assert "outside" not in b and b["room"]["id"] == "kitchen"


# ---------------------------------------------------------------- the room

def test_the_lamps_are_as_bright_as_they_are(tablet, hub):
    _lamp(hub, "on", brightness=128)
    room = _read(tablet)["room"]
    assert [x["id"] for x in room["lamps"]] == ["pendant"]          # one the hub knows nothing about isn't sent
    lamp = room["lamps"][0]
    assert 0.45 < lamp["level"] < 0.55 and lamp["color"] == wh.WARM and lamp["switch"] == [LAMP]
    r = tablet.client.get(lamp["picture"], headers=tablet.h)
    assert r.status_code == 200 and r.content[8:12] == b"WEBP"
    assert tablet.client.get(room["picture"], headers=tablet.h).status_code == 200
    _lamp(hub, "off")
    assert _read(tablet)["room"]["lamps"][0]["level"] == 0


def test_every_drawn_room_is_complete():
    """The real pictures in this repository."""
    found = sorted(wh.ROOMS.glob("*/room.json"))
    assert len(found) == 4
    for f in found:
        info = json.loads(f.read_text())
        for name in ["day", *(x["lamp"] for x in info["lamps"]), *(x["file"] for x in info["suns"])]:
            assert (f.parent / f"{name}.webp").is_file(), (f.parent.name, name)
        assert all(0 <= v <= 1 for x in info["lamps"] for at in x["at"] for v in at)
        assert sum(p.stat().st_size for p in f.parent.iterdir()) < 2_500_000
        assert any(x["entities"] for x in info["lamps"])


# ---------------------------------------------------------------- somebody walks in

def _walk(hub, area="kitchen", kind="motion"):
    eid = f"binary_sensor.{area}_{kind}"
    hub.home.states[eid] = {"entity_id": eid, "state": "on", "attributes": {"device_class": kind}}
    hub.home.entity_area[eid] = area
    hub.wall_house.note([eid])


@pytest.fixture
def told(hub, monkeypatch):
    out = []
    monkeypatch.setattr(hub.bus, "publish", lambda e, device_id=None, **_: out.append((e["type"], device_id)))
    return out


def test_only_the_tablet_in_that_room_hears_somebody_walk_in_and_once(tablet, hub, told):
    _walk(hub)
    assert told == []                                               # nobody asked for the house yet
    _read(tablet)
    told.clear()
    _walk(hub, "garage")
    _walk(hub, kind="door")
    assert told == []
    hub.wall_house._moved.clear()
    _walk(hub)
    _walk(hub)
    assert told == [("wall_arrive", tablet.device_id)]
    hub.wall_house._moved["kitchen"] = time.time() - wh.EMPTY_S - 1  # empty for a while
    _walk(hub)
    assert len(told) == 2


def test_a_lamp_that_changes_reaches_the_picture(tablet, hub, told):
    _read(tablet)
    told.clear()
    hub.wall_house.note([LAMP])
    assert told == [("wall_house", tablet.device_id)]


def test_no_show_at_night(tablet, hub, monkeypatch):
    hub.wall.save_screen("test", {"layout": [{"tile": "clock", "x": 0, "y": 0, "w": 4, "h": 2}],
                                  "night": {"from": "21:30", "to": "06:00", "brightness": 0.1}})
    hub.wall.assign(tablet.device_id, "test")
    for text, show in (("2026-12-24T18:00:00", True), ("2026-12-24T23:00:00", False), ("2026-12-25T05:30:00", False)):
        _at(hub, monkeypatch, text)
        assert _read(tablet)["arrive"] is show, text


def test_the_lights_along_the_roof_come_from_the_show(hub):
    assert wh.eaves_colour({"look": "off"}) is None and wh.eaves_colour("?") is None
    assert wh.eaves_colour({"look": "warm"}) and wh.eaves_colour({"running": True})


@pytest.mark.parametrize("cols,rows", [(12, 8), (8, 12)])
def test_the_words_leave_the_house_clear(cols, rows):
    tiles = compose_idle("scene", ["heads_up", "glance", "weather", "hourly", "calendar"], cols, rows, middle=True)
    taken = [(t["tile"], t["y"], t["y"] + t["h"]) for t in tiles]
    assert {"clock", "glance", "weather"} <= {t[0] for t in taken}
    assert all(b <= 4 or a >= rows - 2 for _, a, b in taken) and all(b <= rows for *_, b in taken)
    cells = [(x, y) for t in tiles for x in range(t["x"], t["x"] + t["w"]) for y in range(t["y"], t["y"] + t["h"])]
    assert len(cells) == len(set(cells))


def _shape(n=20):
    return {k: [0.5] * n for k in ("trees", "roof", "foot", "far_bank", "near_bank")}


def test_the_tablet_hears_where_the_house_stands_in_the_picture(hub, tablet, pictures):
    """The app lays the clock and the words out by the house's own shapes; without them, by the grid."""
    assert "shape" not in _read(tablet)["outside"]
    told = json.loads((pictures / "outside.json").read_text())
    (pictures / "outside.json").write_text(json.dumps({**told, "shape": _shape()}))
    wh._meta.cache_clear()
    assert _read(tablet)["outside"]["shape"] == _shape()
    idle = {"shows": ["weather"], "background": {"kind": "house"}, "layout": [{"tile": "clock"}]}
    screen, other = ({"id": "x", "idle": {**idle, "style": style}} for style in ("scene", "clock"))
    wallidle.dress(hub, screen)
    assert screen["idle"]["fit"] == "house" and "fit" not in screen["idle"]["night"]
    wallidle.dress(hub, other)
    assert "fit" not in other["idle"]


@pytest.mark.parametrize("shape,good", [
    (_shape(), True), (_shape(3), False), ({**_shape(), "roof": [0.5] * 9}, False),
    ({**_shape(), "roof": [7] * 20}, False), ({"roof": [0.5] * 20}, False), ([], False)])
def test_a_shape_is_checked_before_it_is_kept(shape, good):
    assert wh._is_shape(shape) is good


def test_a_childs_tablet_gets_the_house_and_no_word_from_the_calendar(theo, hub, pictures, monkeypatch):  # noqa: F811
    async def data(*_):
        raise AssertionError("the glance line isn't for a child's tablet")

    monkeypatch.setattr(hub.wall_tiles, "data", data)
    s = hub.subject_for(hub.db.device(theo.device_id), True)
    assert hub.wall._for(s, [{"tile": "glance", "x": 0, "y": 0, "w": 12, "h": 1}]) == []
    b = _read(theo)
    assert "line" not in b and b["outside"]["picture"]


def test_the_real_house_is_sent_by_the_mac_tools_and_kept_in_the_data_folder(hub, home_client, away_client, pictures):
    folder = wh.outside_folder()
    files = {str(p.relative_to(folder)): base64.b64encode(p.read_bytes()).decode()
             for p in folder.rglob("*.*")}
    files["sun0.webp"] = files["w0.webp"]
    _, key = agentlogins.create(hub.db, "Mac tools")
    _, reader = agentlogins.create(hub.db, "Reader", scopes=("scans.read",))
    h, path = {"Authorization": f"Bearer {key}"}, "/v1/agent/wall/house"
    other = {"Authorization": f"Bearer {reader}"}
    assert home_client.put(path, headers=other, json={"files": files}).status_code == 401
    assert away_client.put(path, headers=h, json={"files": files}).status_code == 403
    before = wh.meta(folder)
    for bad in ({}, {"files": {}}, {"files": {**files, "../x.webp": files["w0.webp"]}},
                {"files": {**files, "w1.webp": "AAAA"}}, {"files": {k: v for k, v in files.items() if k != "w0.webp"}}):
        assert home_client.put(path, headers=h, json=bad).status_code == 400
        assert wh.meta(folder) == before, "a bad upload changes nothing"
    r = home_client.put(path, headers=h, json={"files": files})
    assert r.status_code == 200, r.text
    assert (folder / "near0" / "w0.webp").is_file() and (folder / "sun0.webp").is_file()
    assert r.json()["version"] and r.json()["version"] != before["version"]
    assert home_client.delete(path, headers=h).json() == {"removed": True}
    assert wh.meta(folder) is None, "back to the drawn seasons"


@pytest.mark.usefixtures("ordinary_day")
def test_an_admins_test_device_sees_the_day_at_night_and_nobody_else_does(tablet, people, hub, monkeypatch):
    clock = [{"tile": "clock", "x": 0, "y": 0, "w": 4, "h": 2}]
    hub.wall.save_screen("test", {"layout": clock, "room": "kitchen", "idle": {
        "style": "scene", "shows": ["weather"], "through_day": True, "background": {"kind": "house"}},
        "night": {"from": "21:30", "to": "06:00", "brightness": 0.1}})
    hub.wall.assign(tablet.device_id, "test")
    _at(hub, monkeypatch, "2026-12-24T02:00:00")
    ph = people["phones"]["Dylan"]

    def get(path, who=ph):
        return who.client.get(path, headers=who.h)
    own = get("/v1/wall/screen", tablet).json()["screen"]
    day = get("/v1/wall/screen?id=test--13").json()["screen"]
    assert day["id"] == "test" and "night" not in day and "night" not in day["idle"]
    assert own["night"]["from"] == "21:30" and own["idle"]["night"]["layout"]
    house, dark = get("/v1/wall/house?id=test--1330").json(), get("/v1/wall/house?id=test").json()
    assert house["arrive"] and house["hello"] == "Good afternoon" and not dark["arrive"]
    assert house["outside"]["picture"] != dark["outside"]["picture"]
    assert get("/v1/wall/data?id=test--13").status_code == 200
    late = get("/v1/wall/screen?id=test--23").json()["screen"]
    assert (late["night"]["from"], late["idle"]["night"]["to"]) == ("00:00", "23:59")
    assert get("/v1/wall/screen", tablet).json()["screen"] == own       # nothing stayed behind
    for path in ("screen", "data", "house"):
        assert get(f"/v1/wall/{path}?id=test--13", tablet).status_code == 403
    assert get("/v1/wall/screen?id=test--25").status_code == 404


def test_a_room_named_in_words_is_the_drawn_one_also_for_an_admins_device(people, hub, home_client, pictures):
    _lamp(hub, "on", brightness=255)
    ph = people["phones"]["Dylan"]
    got = ph.client.get("/v1/wall/house?id=kitchen", headers=ph.h).json()      # the starter says "Kitchen"
    assert got["room"]["id"] == "kitchen" and got["outside"]["closer"]


def test_daylight_outshines_the_lamps_seen_from_the_garden(pictures):
    version = wh.meta(pictures)["version"]

    def lit(tone, bits, eaves="n"):
        raw = wh.draw(f"far-{tone}-n-0-{bits}-{eaves}-d.{version}.webp")
        return Image.open(io.BytesIO(raw)).convert("L").getpixel((32, 20))
    night, noon = lit(0, "1") - lit(0, "0"), lit(12, "1") - lit(12, "0")
    assert 0 < noon < night / 2
    assert lit(12, "0", "ffd9a0") - lit(12, "0") < (lit(0, "0", "ffd9a0") - lit(0, "0")) / 3


def test_a_room_with_every_lamp_off_can_still_be_seen(pictures):
    version = wh.meta(wh.rooms()["kitchen"])["version"]
    raw = wh.draw(f"room-kitchen-0-n-0-0-n-d.{version}.webp")
    r, _, b = Image.open(io.BytesIO(raw)).convert("RGB").getpixel((32, 20))
    assert 15 <= r < b < 60        # a day layer of 100: moonlight, and far from a lit room
