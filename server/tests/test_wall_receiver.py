"""The projector's receiver with no HDMI control to lean on (hub/wallpicture.py): on, off, its volume, its inputs."""

from __future__ import annotations

import asyncio
import time
from urllib.parse import unquote

import pytest

from hub import wallpicture
from hub.policy import Subject
from hub.wallpicture import KV_CONSOLE

from .test_playstation import _job, _switches, _tiles, helper, linked  # noqa: F401
from .test_projector import Told
from .test_tv_downloads import _sign_in
from .test_wall_activity import ON, RESTING
from .test_wall_activity import tablet as basement  # noqa: F401
from .test_wall_media import FILM, _box, _get, _play, _plays, _until, tablet  # noqa: F401
from .test_wall_playing import AVR, _now, _press, _shows

HERE = ("APPLE", "DVD", "Fire TV", "Xbox")      # nothing is called after the console


@pytest.fixture(autouse=True)
def not_told(hub):
    hub.config.playstation.receiver_input = ""


def _avr(hub, source, state="on", **more):
    _shows(hub, source, state, HERE)
    hub.home.states[AVR]["attributes"].update({"volume_level": 0.54, "is_volume_muted": False, **more})


def _asked(hub):
    return [(c[1], c[2].get("source", c[2].get("volume_level", c[2].get("is_volume_muted")))) for c in hub.calls
            if c[2].get("entity_id") == AVR]


def test_a_film_turns_it_on_and_to_the_apple_tv(hub, tablet):  # noqa: F811
    hub.wall_picture.pause = lambda _s: asyncio.sleep(0.01)
    _avr(hub, None, "off")
    _box(hub)
    _play(tablet, FILM)
    _until(tablet, "playing")
    time.sleep(0.3)
    assert _asked(hub)[:2] == [("turn_on", None), ("select_source", "APPLE")]


def test_its_volume_is_on_the_remote(hub, tablet):  # noqa: F811
    _avr(hub, "APPLE")
    _plays(hub, title="Dune", movie_id=FILM)
    now = _get(tablet, "/now").json()
    assert now["receiver"] == {"volume": 54, "muted": False, "input": "Apple TV"}
    keys = {b["key"]: b["title"] for b in now["buttons"]}
    assert keys["mute"] == "Volume 54" and {"volume_up", "volume_down"} <= set(keys)
    assert _press(tablet, "volume_up").json()["now"]["receiver"]["volume"] == 56
    assert _press(tablet, "volume_up").json()["now"]["receiver"]["volume"] == 58, "before Home Assistant says so"
    muted = _press(tablet, "mute").json()["now"]
    assert muted["receiver"]["muted"] and {"key": "mute", "title": "Muted"} in muted["buttons"]
    assert not _press(tablet, "volume_down").json()["now"]["receiver"]["muted"]
    assert _asked(hub) == [("volume_set", 0.56), ("volume_set", 0.58), ("volume_mute", True), ("volume_set", 0.56),
                           ("volume_mute", False)]


async def test_nobody_goes_past_the_top(hub):
    _avr(hub, "APPLE", volume_level=0.79)
    assert (await hub.wall_picture.louder(1))["volume"] == 80 and (await hub.wall_picture.louder(1))["volume"] == 80
    hub.wall_picture._level.clear()
    _avr(hub, "APPLE", volume_level=0.9)
    assert (await hub.wall_picture.louder(1))["volume"] == 90, "set by its own remote: not turned down either"
    _avr(hub, None, "off")
    assert await hub.wall_picture.louder(1) is None


@pytest.mark.parametrize(("source", "goes"), [("APPLE", True), ("Xbox", False)])
def test_off_takes_it_along_unless_it_shows_something_else(hub, tablet, source, goes):  # noqa: F811
    hub.projector = Told("on")
    _avr(hub, source)
    _plays(hub, title="Dune", movie_id=FILM)
    assert [x["title"] for x in _get(tablet, "/now").json()["off"]] == [
        "Stop the film", "Everything off" if goes else "Turn off the Apple TV"]
    assert _press(tablet, "power_off").status_code == 200
    assert (("turn_off", None) in _asked(hub)) is goes


def test_everything_off_takes_a_console_along(hub, tablet, monkeypatch):  # noqa: F811
    hub.projector = Told("on")
    _avr(hub, "APPLE")
    _plays(hub, title="Dune", movie_id=FILM)
    monkeypatch.setattr(hub.playstation, "ready", lambda: True)
    monkeypatch.setattr(hub.playstation, "shown", lambda: {"state": "on"})
    asked = []

    async def run(_s, action, params):
        asked.append((action, params["player"]))
        return "Turning everything off"

    monkeypatch.setattr(hub.wall_on, "run", run)
    assert _get(tablet, "/now").json()["off"][-1]["key"] == "all_off"
    assert _press(tablet, "all_off").json()["message"] == "Turning everything off"
    assert asked == [("projector.off", "Theater Box")]


async def test_the_consoles_input_is_learned_from_a_game(hub, linked, monkeypatch):  # noqa: F811
    _avr(hub, "Fire TV")
    pic = hub.wall_picture
    assert not await pic.to_console() and pic.look().words == "Fire TV"
    linked.says = ON
    await hub.wall_activity.refresh()
    assert not hub.db.kv_get(KV_CONSOLE), "not at the first sight"
    later = time.time() + 100
    monkeypatch.setattr(wallpicture.time, "time", lambda: later)
    pic.learn(False)
    pic.learn(True)
    assert not hub.db.kv_get(KV_CONSOLE), "it starts over when the game stopped in between"
    later += 100
    pic.learn(True)
    assert hub.db.kv_get(KV_CONSOLE) == {"name": "Fire TV", "picked": False} and pic.look().words == "PlayStation"
    _avr(hub, "APPLE")
    assert pic.elsewhere() and await pic.to_console() and _asked(hub)[-1] == ("select_source", "Fire TV")


async def test_the_apple_tvs_input_is_never_learned(hub, monkeypatch):
    _avr(hub, "APPLE")
    for t in (1000.0, 2000.0):
        monkeypatch.setattr(wallpicture.time, "time", lambda t=t: t)
        hub.wall_picture.learn(True)
    assert not hub.db.kv_get(KV_CONSOLE)


async def test_the_game_view_has_volume_and_all_off(hub, basement, linked, helper, monkeypatch):  # noqa: F811
    lamp = Told("on")
    turned = []

    async def look():
        return "on"

    async def turn(on):
        turned.append(on)

    lamp.enabled, lamp.look, lamp.turn, lamp.forget_wish = True, look, turn, lambda: None
    hub.projector = lamp
    _avr(hub, "Fire TV")
    assert hub.wall_picture.choose("Fire TV")
    linked.says = ON
    await hub.wall_activity.refresh()
    tile = _tiles(basement, None)
    assert _switches(tile) == ["Quieter", "Louder", "Open game", "Rest mode", "All off"]
    assert tile["card"]["sub"].endswith("volume 54")
    r = basement.client.post("/v1/actions", headers=basement.h, json={
        "action": "receiver.volume", "target": None, "params": {"by": 1}})
    assert r.status_code == 200 and _tiles(basement, None)["card"]["sub"].endswith("volume 56")
    linked.says = RESTING
    assert await hub.playstation.run("console.power", {"on": False, "all": True}) == "Turning everything off"
    await _job(hub)
    assert helper.of("/rest") and turned == [False] and ("turn_off", None) in _asked(hub)


async def test_a_rest_alone_leaves_the_room_as_it_is(hub, linked, helper):  # noqa: F811
    _avr(hub, "Fire TV")
    assert hub.wall_picture.choose("Fire TV")
    await hub.playstation.run("console.power", {"on": False})
    await _job(hub)
    assert not _asked(hub)


async def test_a_child_changes_no_volume(hub, people):
    child = Subject(person_id="kid", role="child")
    assert not hub.actions.plan(child, "receiver.volume", None, {"by": 1}).decision.allowed


def test_the_input_is_picked_on_the_connections_page(hub, people, home_client):
    csrf = _sign_in(home_client, people)
    assert "Its input on the receiver" not in home_client.get("/admin/connections").text, "there is no receiver"
    _avr(hub, "Fire TV")
    page = home_client.get("/admin/connections").text
    assert "Not known yet" in page and "Fire TV (showing now)" in page

    def post(name):
        r = home_client.post("/admin/playstation/input", data={"csrf": csrf, "input": name}, follow_redirects=False)
        return unquote(r.headers["location"])

    assert "no input of that name" in post("Betamax") and hub.db.kv_get(KV_CONSOLE) is None
    assert "is on Fire TV" in post("Fire TV") and hub.wall_picture.inputs()["console"] == "Fire TV"
    post("")
    assert hub.wall_picture.inputs()["console"] is None


def test_every_page_has_the_volume(hub, tablet):  # noqa: F811
    _avr(hub, "APPLE")
    _plays(hub, title="Dune", movie_id=FILM)
    assert _now(tablet)["playing"]["now"]["receiver"]["volume"] == 54


async def test_the_config_names_it_where_the_receiver_does_not(hub):
    hub.config.playstation.receiver_input = "fire tv"
    _avr(hub, "Fire TV")
    assert hub.wall_picture.look().words == "PlayStation" and hub.wall_picture.sound()["input"] == "PlayStation"
    assert hub.wall_picture.inputs()["picked"] is False
    hub.wall_picture.choose("Xbox")
    assert hub.wall_picture.look().words == "Fire TV", "what was picked by hand wins"


@pytest.mark.parametrize(("film", "times"), [(False, 2), (True, 0)])
async def test_a_waking_apple_tv_gives_the_picture_back(hub, linked, film, times):  # noqa: F811
    hub.config.playstation.receiver_input = "Fire TV"
    _avr(hub, "APPLE")      # and it stays so: Home Assistant never says it switched
    hub.wall_picture.keep_console(lambda: film)
    await hub.wall_picture._watch
    assert _asked(hub) == [("select_source", "Fire TV")] * times
