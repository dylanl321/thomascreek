"""What plays, on every page of a wall tablet, and whose picture the projector shows (hub/wallpicture.py)."""

from __future__ import annotations

import asyncio
import time

import pytest

from hub.projector import INPUT_KV
from hub.wallactivity import answer

from .test_projector import Told
from .test_wall_activity import ON, RESTING
from .test_wall_media import ATV, FILM, _box, _get, _play, _plays, _until, tablet  # noqa: F401

AVR = "media_player.receiver"
MENU = b"HTTP/1.1 200 Ok\nhost-id:AA00\nhost-type:PS5\nhost-name:Den\n"      # on, with nothing running


def _shows(hub, source, state="on", inputs=("APPLE", "PS5", "Tuner")):
    hub.home.states[AVR] = {"entity_id": AVR, "state": state, "attributes": {
        "friendly_name": "Receiver", "device_class": "receiver", "source": source, "source_list": list(inputs)}}


def _console(hub, monkeypatch, data):
    async def found():
        return [answer(data)]

    monkeypatch.setattr(hub.wall_activity, "search", found)


def _now(ph):
    return ph.client.get("/v1/wall/now", headers=ph.h).json()


def _press(ph, key):
    return ph.client.post("/v1/wall/media/press", headers=ph.h, json={"key": key})


def _switched(hub):
    return [c[2]["source"] for c in hub.calls if c[1] == "select_source" and c[2]["entity_id"] == AVR]


def test_every_page_knows_what_plays(hub, tablet, monkeypatch):  # noqa: F811
    assert "playing" not in _now(tablet)
    _plays(hub, title="Dune", movie_id=FILM, position_s=60, duration_s=6000)
    got = _now(tablet)["playing"]
    assert got["now"]["title"] == "Dune" and {"pause"} <= {b["key"] for b in got["now"]["buttons"]}
    assert "idle" not in got, "this screen has no film view"
    ours = {"player": "Theater Box", "name": "Projector", "style": "now"}
    media = {"tile": "media", "x": 0, "y": 0, "w": 8, "h": 6, "params": ours}
    clock = {"tile": "clock", "x": 8, "y": 0, "w": 4, "h": 2}
    hub.wall.save_screen("theater_film", {"layout": [media], "idle": {
        "after_s": 45, "dim": 0.35, "layout": [media, clock]}})
    hub.wall.save_screen("theater", {**hub.wall.screens()["theater"], "activities": [
        {"when": "playing", "player": "Theater Box", "screen": "theater_film"}]})
    idle = _now(tablet)["playing"]["idle"]
    assert [t["tile"] for t in idle["layout"]] == ["media", "clock"] and idle["dim"] > 0
    # "Stay on home", and a screen that was opened from there: the remote still reaches the TV
    assert _get(tablet, "/now", id="theater").json()["title"] == "Dune"
    hub.wall_activity._places["Theater Box"] = (hub.wall_activity._places["Theater Box"][0], time.time() - 40 * 60)
    got = _now(tablet)["playing"]
    assert got["now"]["title"] == "Dune" and "idle" not in got, "the way back stays, the screensaver goes"
    hub.wall_activity._places["Theater Box"] = (hub.wall_activity._places["Theater Box"][0], time.time() - 5 * 3600)
    assert "playing" not in _now(tablet), "nobody has been watching for long"


def test_the_wall_says_whose_picture_it_is_and_switches_it(hub, tablet):  # noqa: F811
    _shows(hub, "APPLE")
    _plays(hub, title="Dune", movie_id=FILM)
    now = _get(tablet, "/now").json()
    assert now["showing"] == {"name": "Apple TV", "ours": True} and now["line"] == "Playing Dune"
    assert "show_here" not in [b["key"] for b in now["buttons"]]
    _shows(hub, "PS5")
    now = _get(tablet, "/now").json()
    assert now["showing"] == {"name": "PlayStation", "ours": False}
    assert now["line"] == "Playing Dune, but the projector shows the PlayStation"
    assert {"key": "show_here", "title": "Switch to the Apple TV"} in now["buttons"]
    r = _press(tablet, "show_here").json()
    assert r["message"] == "Switching the projector to the Apple TV" and _switched(hub) == ["APPLE"]
    assert r["now"]["showing"]["ours"], "Home Assistant says so a little later"


@pytest.mark.parametrize(("state", "inputs"), [
    ("off", ("APPLE", "PS5")), ("on", ("DVD", "PS5")), ("on", ("Apple", "Apple 2"))])
def test_nothing_is_said_when_it_cannot_be_told(hub, tablet, state, inputs):  # noqa: F811
    _shows(hub, "PS5", state, inputs)
    _plays(hub, title="Dune", movie_id=FILM)
    now = _get(tablet, "/now").json()
    assert "showing" not in now and "show_here" not in [b["key"] for b in now["buttons"]]
    assert _press(tablet, "show_here").status_code == 503 and not _switched(hub)


def test_an_input_can_be_named_by_hand(hub, tablet):  # noqa: F811
    _shows(hub, "PS5", inputs=("DVD", "PS5"))
    assert hub.wall_picture.look("dvd").here == "DVD" and hub.wall_picture.look("Blu-ray") is None


def test_a_dark_projector_is_the_first_thing_to_say(hub, tablet):  # noqa: F811
    hub.projector = Told("off")
    _shows(hub, "PS5")
    _plays(hub, title="Dune", movie_id=FILM)
    now = _get(tablet, "/now").json()
    assert now["line"] == "Playing Dune, but the projector is off" and "showing" not in now


@pytest.mark.parametrize(("console", "switched"), [
    (MENU, ["APPLE"]),      # only woken by the projector
    (RESTING, ["APPLE"]),   # its picture is still up
    (ON, []),               # somebody is playing
])
def test_after_a_start_what_only_woke_up_gives_it_back(hub, tablet, monkeypatch, console, switched):  # noqa: F811
    _console(hub, monkeypatch, console)
    hub.wall_picture.pause = lambda _s: asyncio.sleep(0.01)
    _shows(hub, "PS5")
    _box(hub)
    _play(tablet, FILM)
    _until(tablet, "playing")
    time.sleep(0.3)
    assert _switched(hub)[:1] == switched
    assert len(_switched(hub)) <= 2


def test_stop_ends_the_watch(hub, tablet, monkeypatch):  # noqa: F811
    _console(hub, monkeypatch, MENU)
    hub.wall_picture.pause = lambda _s: asyncio.sleep(0.01)
    _shows(hub, "APPLE")
    _box(hub)
    _play(tablet, FILM)
    _until(tablet, "playing")
    _press(tablet, "stop")
    _shows(hub, "PS5")
    time.sleep(0.1)
    assert not _switched(hub)


def test_the_projectors_own_input_is_learned_only_from_our_picture(hub, tablet):  # noqa: F811
    seen = []
    hub.projector = Told("on")
    hub.projector.learn = lambda: seen.append(1)
    _shows(hub, "PS5")
    _plays(hub, title="Dune", movie_id=FILM)
    _get(tablet, "/now")
    assert not seen and hub.db.kv_get(INPUT_KV) is None
    _shows(hub, "APPLE")
    _get(tablet, "/now")
    assert seen
