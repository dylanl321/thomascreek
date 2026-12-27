"""What the projector shows, in whose colour, and the main page while it is on (hub/wallon.py)."""

from __future__ import annotations

import time

import pytest

from hub import wallon
from hub.wallon import by_id, service

from .test_playstation import _does, _job, _switches, _tiles, helper, linked  # noqa: F401
from .test_wall_activity import RESTING, _plays, _screen, tablet  # noqa: F401
from .test_wall_playing import AVR, _now, _shows

EID = "media_player.basement_apple_tv"
PSN = "media_player.playstation_5"


@pytest.fixture
def lamp(hub, monkeypatch):
    """The projector, on."""
    said = {"state": "on", "turned": []}

    async def look():
        return said["state"]

    async def turn(on):
        said["turned"].append(on)

    monkeypatch.setattr(type(hub.projector), "enabled", True)
    monkeypatch.setattr(hub.projector, "shown", lambda: said["state"])
    monkeypatch.setattr(hub.projector, "look", look)
    monkeypatch.setattr(hub.projector, "turn", turn)
    _receiver(hub, "PS5")
    return said


def _receiver(hub, source, state="on"):
    _shows(hub, source, state)
    hub.home.states[AVR]["attributes"].update(volume_level=0.54, is_volume_muted=False)


def _psn(hub, title, state="playing"):
    hub.home.states[PSN] = {"entity_id": PSN, "state": state, "attributes": {
        "friendly_name": "PlayStation 5", "device_class": "receiver", "media_content_type": "game",
        "media_title": title}}


def _kinds(body):
    return [(t["tile"], (t.get("params") or {}).get("style")) for t in body["screen"]["layout"]]


def test_whose_it_is():
    assert service({}, {"movie_id": "vod:plex:7"}).id == "plex" and service({}, {"movie_id": "vod:3:7"}).id == "house"
    said = {"Netflix": "netflix", "Plex": "plex", "YouTube": "youtube", "Disney+": "disney", "Max": "max",
            "Thomas Creek TV": "house", "Climax Player": "appletv", "TV": "appletv", "Music": "music"}
    assert {k: service({"app_name": k}).id for k in said} == said
    assert service({"app_id": "com.netflix.Netflix"}).id == "netflix" and service({}).id == "appletv"
    for s in wallon.BY_ID.values():     # words on a dark page
        r, g, b = wallon._rgb(s.accent)
        assert 0.2126 * r + 0.7152 * g + 0.0722 * b >= 100, s.id


def test_the_film_view_and_the_light_take_its_colour(hub, tablet):  # noqa: F811
    plain = _screen(tablet)
    _plays(hub, "playing", "Dune")
    hub.home.states[EID]["attributes"]["app_name"] = "Plex"
    got = _screen(tablet)
    assert got["screen"]["id"] == "basement_movie" and got["theme"]["colors"]["accent"] == by_id("plex").accent
    assert got["screen"]["background"]["colors"] == by_id("plex").ground and got["rev"] != plain["rev"]
    assert got["theme"]["night"] == plain["theme"]["night"]
    light = _now(tablet)["light"]
    assert (light["color"], light["level"], light["why"]) == ("#E5A00D", 0.12, "Plex is on")
    _plays(hub, "paused", "Dune")
    light = _now(tablet)["light"]
    assert (light["level"], light["why"]) == (0.35, "Plex is paused")
    hub.home.states[EID]["attributes"]["app_name"] = "Netflix"
    assert _now(tablet)["light"]["color"] == "#E50914"
    assert hub.wall.themes()["calm_dark"]["colors"]["accent"] == "#5fd0b2", "the house's own theme is untouched"


def test_tablets_hear_that_the_colour_changed(hub, tablet, monkeypatch):  # noqa: F811
    _plays(hub, "playing", "Dune")
    _screen(tablet)
    told = []
    publish = hub.bus.publish
    monkeypatch.setattr(hub.bus, "publish", lambda ev: (told.append(ev["type"]), publish(ev)))
    _now(tablet)
    assert "wall_screen" not in told
    hub.home.states[EID]["attributes"]["app_name"] = "Netflix"
    _now(tablet)
    assert told.count("wall_screen") == 1
    _now(tablet)
    assert told.count("wall_screen") == 1


def test_tablets_hear_that_the_next_episode_began(hub, tablet, monkeypatch):  # noqa: F811
    _plays(hub, "playing", "Two")
    hub.home.states[EID]["attributes"].update(media_series_title="Monk", media_season=1, media_episode=2)
    _now(tablet)
    told = []
    monkeypatch.setattr(hub.bus, "publish", lambda ev: told.append(ev["type"]))
    _now(tablet)
    assert told == []
    hub.home.states[EID]["attributes"].update(media_episode=3, media_title="Three")
    _now(tablet)
    assert told, "the show's name is the same, the episode isn't"


async def test_the_game_has_a_name_where_home_assistant_knows_it(hub, tablet, linked, lamp):  # noqa: F811
    linked.says = b"HTTP/1.1 200 Ok\nhost-id:AA00\nhost-type:PS5\nhost-name:Den\n"
    await hub.wall_activity.refresh()
    assert hub.wall_activity.console("PS5")["game"] is None
    _psn(hub, "Astro Bot")
    assert hub.wall_activity.console("PS5")["game"] == "Astro Bot"
    assert hub.wall_picture.sound()["volume"] == 54, "its player isn't the receiver"
    _psn(hub, None, "on")
    assert hub.wall_activity.console("PS5")["game"] is None


async def test_the_main_page_while_the_projector_is_on(hub, tablet, linked, lamp, monkeypatch):  # noqa: F811
    lamp["state"] = "off"
    assert ("console", "power") in _kinds(_screen(tablet, "?id=basement"))
    lamp["state"] = "on"
    linked.says = b"HTTP/1.1 200 Ok\nhost-id:AA00\nhost-type:PS5\nhost-name:Den\n"
    await hub.wall_activity.refresh()
    _psn(hub, "Astro Bot")
    got = _screen(tablet, "?id=basement")
    kinds = _kinds(got)
    assert kinds[:3] == [("clock", None), ("console", "room"), ("console", "keys")] and kinds[-1][0] == "floor"
    assert got["theme"]["colors"]["accent"] == by_id("playstation").accent
    me = hub.subject_for(hub.db.device(tablet.device_id), True)

    def card(style):
        tile = next(t for t in got["screen"]["layout"] if (t.get("params") or {}).get("style") == style)
        return hub.wall_tiles.cards.console(me, tile)

    room = card("room")
    assert room["title"] == "On the projector" and room["card"]["big"] == "Astro Bot"
    assert room["card"]["sub"].startswith("PlayStation, on for") and room["card"]["sub"].endswith("volume 54")
    assert _switches(card("keys")) == ["Quieter", "Louder", "Apple TV", "All off"]
    _receiver(hub, "APPLE")
    _plays(hub, "paused", "Dune")
    hub.home.states[EID]["attributes"]["app_name"] = "Plex"
    assert card("room")["card"]["big"] == "Dune" and card("room")["card"]["sub"] == "Paused on Plex · volume 54"
    assert _switches(card("keys"))[2] == "PlayStation"
    # An episode, in Home Assistant's words and in our own app's: the show, and which one under it.
    hub.home.states[EID]["attributes"].update(media_series_title="Monk", media_season=1, media_episode=2,
                                              media_title="Two")
    assert card("room")["card"]["big"] == "Monk"
    assert card("room")["card"]["sub"] == "S1 E2 · Two · Paused on Plex · volume 54"
    monkeypatch.setattr(hub.wall_on, "_view", lambda s, params: {
        "state": "playing", "title": "Monk", "line": "Monk · S1 E3 · Three", "episode_line": "S1 E3 · Three",
        "service": "house"})
    assert card("room")["card"]["big"] == "Monk"
    assert card("room")["card"]["sub"] == f"S1 E3 · Three · {by_id('house').name} · volume 54"
    linked.says = RESTING
    await hub.wall_activity.refresh()
    assert _switches(card("keys"))[2] == "PlayStation"
    _receiver(hub, "PS5")
    assert _switches(card("keys")) == ["Turn on", "Play game", "Apple TV", "All off"], "it rests there"


async def test_a_paused_film_gives_way_to_the_console(hub, tablet, linked, lamp):  # noqa: F811
    linked.says = b"HTTP/1.1 200 Ok\nhost-id:AA00\nhost-type:PS5\nhost-name:Den\n"
    await hub.wall_activity.refresh()
    _receiver(hub, "APPLE")
    _plays(hub, "paused", "Dune")
    assert _screen(tablet)["screen"]["id"] == "basement_movie"
    _receiver(hub, "PS5")
    assert _screen(tablet)["screen"]["id"] == "basement_game"
    assert hub.wall_activity.gives_way("Basement Apple TV"), "nor does its remote stay on standby"
    _plays(hub, "playing", "Dune")
    assert _screen(tablet)["screen"]["id"] == "basement_movie"


async def test_all_off_is_everything(hub, tablet, linked, lamp, helper, monkeypatch):  # noqa: F811
    pressed = []

    async def press(_s, _p, key):
        pressed.append(key)
        return {"message": None}

    monkeypatch.setattr(hub.wall_media, "press", press)
    _plays(hub, "playing", "Dune")
    linked.says = b"HTTP/1.1 200 Ok\nhost-id:AA00\nhost-type:PS5\nhost-name:Den\n"
    await hub.wall_activity.refresh()
    r = _does(tablet, "projector.off", {"player": "Basement Apple TV"})
    assert r.status_code == 200, r.text
    await _job(hub)
    assert pressed == ["power_off"] and lamp["turned"] == [False]
    assert ("media_player", "turn_off", {"entity_id": AVR}) in hub.calls
    assert _does(tablet, "projector.show", {"player": "Basement Apple TV"}).status_code == 400
    assert _does(tablet, "projector.off", {}).status_code == 400


async def test_after_all_off_the_tablet_is_back_on_its_own_page(hub, tablet, linked, lamp, monkeypatch):  # noqa: F811
    """It stayed on the film page: the Apple TV had just played, or still said so (Dec 27 2026)."""
    async def press(_s, _p, _key):
        return {"message": None}

    monkeypatch.setattr(hub.wall_media, "press", press)
    _plays(hub, "paused", "Dune")
    assert _screen(tablet)["screen"]["id"] == "basement_movie"
    told = []
    monkeypatch.setattr(hub.bus, "publish", lambda ev: told.append(ev["type"]))
    assert _does(tablet, "projector.off", {"player": "Basement Apple TV"}).status_code == 200
    await _job(hub)
    assert "wall_screen" in told
    _plays(hub, "off")
    assert _screen(tablet)["screen"]["id"] == "basement", "no waiting for a next episode"
    _plays(hub, "paused", "Dune")
    lamp["state"] = "cooling"
    assert _screen(tablet)["screen"]["id"] == "basement", "a box that still says it has a film, on a dark wall"
    lamp["state"] = "on"
    assert _screen(tablet)["screen"]["id"] == "basement_movie"


async def test_all_off_from_the_console_page_ends_the_film_view_too(hub, tablet, linked, lamp, helper):  # noqa: F811
    _plays(hub, "playing", "Dune")
    assert _screen(tablet)["screen"]["id"] == "basement_movie"
    await hub.playstation.dark()
    _plays(hub, "off")
    assert lamp["turned"] == [False] and _screen(tablet)["screen"]["id"] == "basement"


def test_a_projector_that_goes_quiet_for_a_moment_stays_on(hub, lamp, monkeypatch):
    assert hub.wall_on.lit()
    lamp["state"] = None
    assert hub.wall_on.lit()
    later = time.time() + 120
    monkeypatch.setattr(wallon.time, "time", lambda: later)
    assert not hub.wall_on.lit()


def test_a_page_laid_out_by_hand_keeps_its_shape(hub, tablet, lamp):  # noqa: F811
    own = hub.wall.screens()["basement"]
    layout = [*own["layout"][:2], {"tile": "photo", "x": 4, "y": 0, "w": 4, "h": 4}]
    hub.wall.save_screen("basement", {**own, "layout": layout})
    kinds = _kinds(_screen(tablet, "?id=basement"))
    assert ("console", "room") in kinds and ("console", "keys") not in kinds and len(kinds) == 3


def test_the_main_page_helps_beside_the_film_too(hub, tablet, lamp):  # noqa: F811
    _plays(hub, "playing", "Dune")
    screen = _screen(tablet)["screen"]
    assert screen["moment"] == "playing" and screen["pages"][0]["name"] == "Home"
    kinds = [(t["tile"], (t.get("params") or {}).get("style")) for t in screen["pages"][0]["layout"]]
    assert ("console", "room") in kinds and ("console", "keys") in kinds and ("console", "power") not in kinds


async def test_a_tile_never_says_silent_before_anybody_listened(hub, tablet, linked, monkeypatch):  # noqa: F811
    seen = dict(hub.wall_activity.consoles)
    later = time.time() + 600       # no tablet was awake for ten minutes
    monkeypatch.setattr(time, "time", lambda: later)
    assert _tiles(tablet, "power")["card"]["big"] == "Resting"
    linked.says = None
    await hub.wall_activity.refresh()
    assert _tiles(tablet, "power")["card"]["big"] == "Resting", "one answer went missing"
    monkeypatch.setattr(time, "time", lambda: later + 45)
    await hub.wall_activity.refresh()
    assert _tiles(tablet, "power")["card"]["big"] == "Not answering"
    hub.wall_activity.consoles, hub.wall_activity.asked = {}, 0.0
    assert seen and _tiles(tablet, "power")["card"]["big"] == "Looking for it"


def test_tiles_are_read_again_when_something_else_is_on(hub, tablet, monkeypatch):  # noqa: F811
    _now(tablet)
    told = []
    publish = hub.bus.publish
    monkeypatch.setattr(hub.bus, "publish", lambda ev: (told.append(ev["type"]), publish(ev)))
    _now(tablet)
    assert "wall_data" not in told
    _plays(hub, "playing", "Dune")
    _now(tablet)
    assert "wall_data" in told


def test_pages_are_read_again_once_the_projector_is_known(hub, tablet, lamp, monkeypatch):  # noqa: F811
    lamp["state"] = None        # the hub has just started
    assert ("console", "room") not in _kinds(_screen(tablet, "?id=basement"))
    told = []
    publish = hub.bus.publish
    monkeypatch.setattr(hub.bus, "publish", lambda ev: (told.append((ev.get("data") or {}).get("reason")), publish(ev)))
    _now(tablet)
    assert "projector" not in told
    lamp["state"] = "on"
    _now(tablet)
    assert told.count("projector") == 1 and ("console", "room") in _kinds(_screen(tablet, "?id=basement"))
    _now(tablet)
    assert told.count("projector") == 1
