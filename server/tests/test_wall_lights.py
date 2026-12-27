"""Lights for a film, a show or the PlayStation, picked on the wall (hub/walllights.py)."""

from __future__ import annotations

import time

import pytest

from hub import actions, walllights
from hub.adapters.base import NoAnswer
from hub.walllights import KV_NOW

from .test_playstation import _does, helper, linked  # noqa: F401
from .test_wall_on import lamp  # noqa: F401
from .test_wall_media import EID, FILM, ROOM, _box, _get, _plays, _until, tablet  # noqa: F401

UP = "vod:plex:70"
FULL = {"brightness": 255, "supported_color_modes": ["brightness"], "color_mode": "brightness"}
LAMPS = {
    "light.front": ("Basement Main Room Front Overhead", FULL),
    "light.couch": ("Basement Main Room Couch Lamp", {**FULL, "brightness": 128}),
    "light.steps": ("Basement Seating", FULL),
    "light.led": ("Basement Movie Screen", {"brightness": 255, "supported_color_modes": ["rgb", "color_temp"],
                                            "color_mode": "rgb", "rgb_color": [10, 20, 30]}),
    "light.led_1": ("Basement Movie Screen Segment 1", FULL),
    "switch.candle": ("Basement Main Room Candle Lamp", {}),
    "switch.fan": ("Basement Main Room Office Fan", {}),
}


@pytest.fixture
def room(hub, tablet, monkeypatch):  # noqa: F811
    hub.home.areas = {**hub.home.areas, ROOM: {"id": ROOM, "name": "Basement Main Room"}}
    for eid in [e for e, a in hub.home.entity_area.items() if a == ROOM and e.startswith(("light.", "switch."))]:
        del hub.home.entity_area[eid]
    for eid, (name, attrs) in LAMPS.items():
        hub.home.states[eid] = {"entity_id": eid, "state": "on", "attributes": {"friendly_name": name, **attrs}}
        hub.home.entity_area[eid] = ROOM
    hub.home.states["scene.calm"] = {"entity_id": "scene.calm", "state": "x", "attributes": {
        "friendly_name": "Basement Calm"}}
    hub.home.states["scene.all_on"] = {"entity_id": "scene.all_on", "state": "x", "attributes": {
        "friendly_name": "Basement All On"}}
    hub.home.entity_area = {**hub.home.entity_area, "scene.calm": ROOM, "scene.all_on": ROOM}
    monkeypatch.setattr(hub.wall, "mode", lambda: "home_day")
    return tablet


def _house(hub):
    """Home Assistant that does what it is told, on top of what `_box` answers for the TV."""
    before = hub.ha.call_service

    async def call(domain, service, data):
        if domain not in ("light", "switch"):
            return await before(domain, service, data)
        hub.calls.append((domain, service, data))
        for eid in [data["entity_id"]] if isinstance(data["entity_id"], str) else data["entity_id"]:
            st = hub.home.states[eid]
            st["state"] = "on" if service == "turn_on" else "off"
            if "brightness_pct" in data:
                st["attributes"]["brightness"] = round(data["brightness_pct"] * 2.55)
            if "rgb_color" in data:
                st["attributes"]["rgb_color"] = data["rgb_color"]
        return None

    hub.ha.call_service = call


def _now(hub):
    out = {}
    for eid in LAMPS:
        st = hub.home.states[eid]
        out[eid.split(".")[1]] = 0 if st["state"] == "off" else round(st["attributes"].get("brightness", 255) / 2.55)
    return out


def _tile(hub, ph, **params):
    s = _who(hub, ph)
    return hub.wall_lights.tile(s, params, hub.wall_tiles.cards._button)


def _who(hub, ph):
    return hub.subject_for(hub.db.device(ph.device_id), at_home=True)


def _pick(ph, scene, kind="movie"):
    return _does(ph, "lights.scene", {"scene": scene, "kind": kind})


def _wait(ok):
    for _ in range(200):
        if ok():
            return
        time.sleep(0.01)
    raise AssertionError("it never came to that")


async def _over(hub, monkeypatch, after=walllights.STARTS_S + 1):
    at = time.time()
    monkeypatch.setattr(walllights.time, "time", lambda: at + after)
    await hub.wall_lights.tick()
    monkeypatch.setattr(walllights.time, "time", lambda: at + after + walllights.OVER_S + 1)
    await hub.wall_lights.tick()


def test_nothing_to_light_for_no_tile(hub, room):
    assert _tile(hub, room)["hide"]
    _plays(hub, title="Dune", movie_id=FILM)
    hub.home.states[EID]["state"] = "playing"
    got = _tile(hub, room)["card"]["buttons"]
    assert [b["title"] for b in got] == ["Movie", "Cozy", "Game", "Bright", "Calm"]
    assert not any("confirm" in b for b in got), "one tap"
    _plays(hub, title="Monk", episode_id="ep:thomas-creek:501")
    assert _tile(hub, room)["card"]["buttons"][0]["title"] == "Cozy", "the usual one for a show"


def test_a_scene_sets_each_lamp_by_what_it_is(hub, room):
    _house(hub)
    _plays(hub, title="Dune", movie_id=FILM)
    hub.home.states[EID]["state"] = "playing"
    r = _pick(room, "movie")
    assert r.status_code == 200 and r.json()["message"] == "Movie lights", r.text
    assert _now(hub) == {"front": 0, "couch": 0, "steps": 10, "led": 8, "led_1": 100, "candle": 0, "fan": 100}
    led = next(c[2] for c in hub.calls if c[2]["entity_id"] == "light.led")
    assert led["rgb_color"] == (255, 176, 102) or list(led["rgb_color"]) == [255, 176, 102]
    steps = next(c[2] for c in hub.calls if c[2]["entity_id"] == "light.steps")
    assert "rgb_color" not in steps and steps["transition"] == walllights.FADE_S
    buttons = {b["title"]: b["icon"] for b in _tile(hub, room)["card"]["buttons"]}
    assert buttons["Movie"] == "✅" and "As it was" in buttons
    assert _pick(room, "as_it_was").json()["message"] == "The lights are as they were"
    assert _now(hub)["front"] == 100 and _now(hub)["couch"] == 50
    assert "As it was" not in {b["title"] for b in _tile(hub, room)["card"]["buttons"]}


def test_a_start_sets_the_last_pick_once_it_plays(hub, room):
    _box(hub)
    _house(hub)
    page = _get(room, "/title", ref=UP).json()["lights"]
    assert page["on"] == "as_it_was" and page["options"][0] == {"id": "movie", "name": "Movie"}
    room.client.post("/v1/wall/media/play", headers=room.h, json={"ref": UP})
    _until(room, "playing")
    time.sleep(0.05)
    assert _now(hub)["front"] == 100, "nobody has picked one yet"
    room.client.post("/v1/wall/media/play", headers=room.h, json={"ref": UP, "lights": "movie"})
    _wait(lambda: _now(hub)["front"] == 0)
    assert _get(room, "/title", ref=UP).json()["lights"]["on"] == "movie"
    assert _get(room, "/title", ref="series:plex:80").json()["lights"]["on"] == "as_it_was", "a show has its own"


def test_the_next_episode_leaves_a_hands_change_alone(hub, room):
    _box(hub)
    _house(hub)
    for ref in ("ep:thomas-creek:501", "ep:thomas-creek:502"):
        room.client.post("/v1/wall/media/play", headers=room.h, json={"ref": ref, "lights": "cozy"})
        if ref.endswith("501"):
            _wait(lambda: _now(hub)["couch"] == 25)
            hub.home.states["light.front"]["state"] = "on"
    _until(room, "playing")
    time.sleep(0.05)
    assert _now(hub)["front"] == 100


def test_an_unknown_scene_never_stops_the_film(hub, room):
    _box(hub)
    r = room.client.post("/v1/wall/media/play", headers=room.h, json={"ref": FILM, "lights": "scene.gone"})
    assert r.status_code == 200
    assert _pick(room, "scene.gone").status_code == 404


async def test_the_lamps_come_back_but_for_one_changed_by_hand(hub, room, monkeypatch):
    _house(hub)
    _plays(hub, title="Dune", movie_id=FILM)
    hub.home.states[EID]["state"] = "playing"
    _pick(room, "movie")
    await _over(hub, monkeypatch)
    assert _now(hub)["front"] == 0, "it still plays"
    hub.home.states["light.couch"].update(state="on")
    hub.home.states["light.couch"]["attributes"]["brightness"] = 200
    hub.home.states[EID]["state"] = "off"
    await _over(hub, monkeypatch)
    now = _now(hub)
    assert now["front"] == 100 and now["steps"] == 100 and now["candle"] == 100 and now["couch"] == 78
    assert hub.home.states["light.led"]["attributes"]["rgb_color"] == [10, 20, 30]
    assert hub.db.kv_get(KV_NOW) == {}


async def test_paused_for_the_night_wakes_nobody_and_bedtime_is_dim(hub, room, monkeypatch):
    _house(hub)
    _plays(hub, title="Dune", movie_id=FILM)
    hub.home.states[EID]["state"] = "paused"
    _pick(room, "movie")
    await _over(hub, monkeypatch, 5 * 3600)
    assert _now(hub)["front"] == 0
    monkeypatch.setattr(hub.wall, "mode", lambda: "bedtime")
    hub.home.states[EID]["state"] = "off"
    await _over(hub, monkeypatch)
    assert _now(hub)["front"] == walllights.LATE_PCT


async def test_a_console_left_on_doesnt_keep_the_films_lights(hub, room, monkeypatch):
    _house(hub)
    _plays(hub, title="Dune", movie_id=FILM)
    hub.home.states[EID]["state"] = "playing"
    _pick(room, "movie")
    monkeypatch.setattr(hub.wall_activity, "console", lambda want: {"id": "ps5"})
    hub.home.states[EID]["state"] = "off"
    await _over(hub, monkeypatch)
    assert _now(hub)["front"] == 100


async def test_nobody_home_no_lights(hub, room, monkeypatch):
    _house(hub)
    _plays(hub, title="Dune", movie_id=FILM)
    hub.home.states[EID]["state"] = "playing"
    _pick(room, "movie")
    monkeypatch.setattr(hub.wall, "mode", lambda: "away")
    hub.home.states[EID]["state"] = "off"
    await _over(hub, monkeypatch)
    assert _now(hub)["front"] == 0


def test_bright_halfway_isnt_the_next_films(hub, room):
    _house(hub)
    _plays(hub, title="Dune", movie_id=FILM)
    hub.home.states[EID]["state"] = "playing"
    _pick(room, "movie")
    _pick(room, "bright")
    assert _now(hub)["front"] == 100 and hub.wall_lights.picked(ROOM, "movie") == "movie"
    _pick(room, "as_it_was")
    assert _now(hub)["couch"] == 50, "as before the first of them"


async def test_the_playstation_sets_its_own(hub, room, linked):  # noqa: F811
    _house(hub)
    hub.wall_lights.pick(ROOM, "game", "game")
    assert _does(room, "console.power", {"on": True}).status_code == 200
    _wait(lambda: _now(hub)["led"] == 70)
    assert hub.home.states["light.led"]["attributes"]["rgb_color"] in ((47, 107, 255), [47, 107, 255])
    assert hub.db.kv_get(KV_NOW)[ROOM]["kind"] == "game"


async def test_all_off_brings_the_lamps_back_at_once(hub, room, linked, lamp, helper):  # noqa: F811
    _house(hub)
    hub.wall_lights.pick(ROOM, "game", "game")
    r = _does(room, "projector.show", {"player": "Basement TV", "to": "console"})
    assert r.status_code == 200, r.text
    _wait(lambda: _now(hub)["front"] == 0)
    assert hub.db.kv_get(KV_NOW)[ROOM]["kind"] == "game"
    r = _does(room, "projector.off", {"player": "Basement TV"})
    assert r.status_code == 200, r.text
    _wait(lambda: _now(hub)["front"] == 100)
    assert hub.db.kv_get(KV_NOW) == {}


def test_a_room_scene_of_the_house_works_too(hub, room):
    _house(hub)
    _plays(hub, title="Dune", movie_id=FILM)
    hub.home.states[EID]["state"] = "playing"
    assert _pick(room, "scene.calm").json()["message"] == "Calm lights"
    assert ("scene", "turn_on", {"entity_id": "scene.calm"}) in hub.calls
    hub.home.states["light.front"]["state"] = "off"
    _pick(room, "as_it_was")
    assert _now(hub)["front"] == 100


def test_practice_mode_changes_and_keeps_nothing(hub, room):
    hub.config.hub.dry_run = True
    hub.calls.clear()
    assert _pick(room, "movie").status_code == 200
    assert not hub.calls and not hub.db.kv_get(KV_NOW)


def test_the_tick_shows_before_a_slow_plug_has_answered(hub, room, monkeypatch):
    """The two plug lamps in the real room took 14 to 18 s, one after the other, and nothing showed meanwhile."""
    hub.home.states["switch.circle"] = {"entity_id": "switch.circle", "state": "off", "attributes": {
        "friendly_name": "Basement Main Room Circle Lamp"}}
    hub.home.entity_area["switch.circle"] = ROOM
    hub.home.states["switch.candle"]["state"] = "off"
    _plays(hub, title="Dune", movie_id=FILM)
    hub.home.states[EID]["state"] = "playing"
    _house(hub)
    does, seen, told = hub.ha.call_service, [], []
    publish = hub.bus.publish
    monkeypatch.setattr(hub.bus, "publish", lambda e, **k: (told.append(e.get("type")), publish(e, **k))[1])

    async def slow(domain, service, data):
        await does(domain, service, data)
        if domain == "switch":
            seen.append((data["entity_id"], hub.wall_lights.on(ROOM)["scene"], "wall_data" in told))
            raise NoAnswer("Home Assistant didn't answer in time")
        return None

    hub.ha.call_service = slow
    r = _pick(room, "bright")
    assert r.json()["message"] == "Bright lights", r.text
    assert len(seen) == 1 and sorted(seen[0][0]) == ["switch.candle", "switch.circle"], "both plugs in one call"
    assert seen[0][1:] == ("bright", True)


def test_a_plug_that_never_comes_on_is_named_alone(hub, room, monkeypatch):
    monkeypatch.setattr(actions, "LAMPS_SETTLE_S", 0.2)
    hub.home.states["switch.candle"]["state"] = "off"
    _plays(hub, title="Dune", movie_id=FILM)
    hub.home.states[EID]["state"] = "playing"
    _house(hub)
    does = hub.ha.call_service

    async def dead(domain, service, data):
        if domain == "switch":
            raise NoAnswer("Home Assistant didn't answer in time")
        return await does(domain, service, data)

    hub.ha.call_service = dead
    said = _pick(room, "bright").json()["message"]
    assert "Candle Lamp is slow to answer" in said and "Couch" not in said


def test_lamps_set_by_hand_are_saved_as_the_scene(hub, room, monkeypatch):
    _house(hub)
    _plays(hub, title="Dune", movie_id=FILM)
    hub.home.states[EID]["state"] = "playing"
    _pick(room, "cozy")
    titles = lambda: {b["title"]: b for b in _tile(hub, room)["card"]["buttons"]}  # noqa: E731
    at = time.time()
    monkeypatch.setattr(walllights.time, "time", lambda: at + walllights.SAVE_AFTER_S + 1)
    assert "Save as Cozy" not in titles(), "nothing was changed"
    hub.home.states["light.couch"]["attributes"]["brightness"] = 18     # 7%
    hub.home.states["light.front"]["state"] = "off"
    hub.home.states["light.led"]["attributes"].update(brightness=28, rgb_color=[255, 120, 0], color_mode="rgb")
    b = titles()["Save as Cozy"]
    assert b["confirm"] and b["params"]["save"] is True
    r = _does(room, "lights.scene", b["params"])
    assert r.json()["message"] == "Saved as Cozy", r.text
    assert "Save as Cozy" not in titles() and titles()["Cozy"]["icon"] == "✅"
    _pick(room, "bright")
    assert _now(hub)["couch"] == 100
    hub.calls.clear()
    _pick(room, "cozy")
    now = _now(hub)
    assert now["couch"] == 7 and now["front"] == 0 and now["led"] == 11
    assert any(list(c[2].get("rgb_color") or []) == [255, 120, 0] for c in hub.calls)
    _pick(room, "movie")
    assert _now(hub)["steps"] == 10, "the others stay as they were"
    assert _pick(room, "as_it_was").json()["message"] == "The lights are as they were"
    assert _now(hub)["front"] == 100


def test_what_can_not_be_saved(hub, room):
    _house(hub)
    save = {"save": True, "kind": "movie"}
    assert _does(room, "lights.scene", {"scene": "scene.calm", **save}).status_code == 400
    assert _does(room, "lights.scene", {"scene": "as_it_was", **save}).status_code == 400
    for eid in LAMPS:
        hub.home.states[eid]["state"] = "off"
    assert _does(room, "lights.scene", {"scene": "cozy", **save}).status_code == 409
    assert hub.wall_lights.looks(ROOM) == {}


def test_rooms_open_to_this_one_belong_to_its_scenes(hub, room):
    _house(hub)
    hub.home.areas = {**hub.home.areas, "basement_entry": {"id": "basement_entry", "name": "Basement Entry"},
                      "basement_bath": {"id": "basement_bath", "name": "Basement Bathroom"}}
    more = {"light.hall": ("Basement Entry Hallway", "basement_entry"),
            "light.wall": ("Basement Entry Wall Lights", "basement_entry"),
            "light.bath": ("Basement Bath Overhead", "basement_bath")}
    for eid, (name, area) in more.items():
        hub.home.states[eid] = {"entity_id": eid, "state": "on", "attributes": {"friendly_name": name, **FULL}}
        hub.home.entity_area[eid] = area
    _plays(hub, title="Dune", movie_id=FILM)
    hub.home.states[EID]["state"] = "playing"
    _pick(room, "cozy")
    st = hub.home.states
    assert st["light.hall"]["state"] == "off"
    assert round(st["light.wall"]["attributes"]["brightness"] / 2.55) == 25
    assert st["light.bath"]["attributes"]["brightness"] == 255, "not one of them"
    _pick(room, "as_it_was")
    assert st["light.hall"]["state"] == "on"
