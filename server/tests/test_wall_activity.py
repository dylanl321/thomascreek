"""A wall tablet's view follows what goes on in its room (hub/wallactivity.py)."""

from __future__ import annotations

import time

import pytest

from hub import wallactivity
from hub.routes.wall_web import home_screens
from hub.wallactivity import answer
from hub.wallmedia import Screen

from .test_wall_screens import _tablet

ON = b"HTTP/1.1 200 Ok\nhost-id:AA00\nhost-type:PS5\nhost-name:Den\nrunning-app-name:Astro Bot\n"
RESTING = b"HTTP/1.1 620 Server Standby\nhost-id:AA00\nhost-type:PS5\nhost-name:Den\nhost-request-port:997\n"


@pytest.fixture
def tablet(hub, home_client, people, monkeypatch):
    monkeypatch.setattr(hub.housemode, "wall_for", lambda room, screens, own=None: {"screen": own, "light": None})
    monkeypatch.setattr(hub.home_alerts, "quiet", lambda now: True)
    monkeypatch.setattr(hub.wall_activity, "_look", lambda: None)
    hub.home.states["media_player.basement_apple_tv"] = {
        "entity_id": "media_player.basement_apple_tv", "state": "off",
        "attributes": {"friendly_name": "Basement Apple TV"}}
    return _tablet(hub, home_client, "Basement Wall Tablet", "android-wall", area="basement_main_room")


def _screen(ph, q=""):
    return ph.client.get(f"/v1/wall/screen{q}", headers=ph.h).json()


def _plays(hub, state, title=None):
    st = hub.home.states["media_player.basement_apple_tv"]
    st["state"] = state
    st["attributes"]["media_title"] = title


async def _console(hub, monkeypatch, data):
    async def found():
        return [answer(data)] if data else []

    monkeypatch.setattr(hub.wall_activity, "search", found)
    await hub.wall_activity.refresh()


def test_what_a_console_says():
    assert answer(ON) == {"id": "AA00", "type": "PS5", "name": "Den", "on": True, "game": "Astro Bot"}
    assert answer(RESTING)["on"] is False
    for junk in (b"", b"\xff\xfe", b"HTTP/1.1 200 Ok\nhost-type:TV\nhost-id:1\n", b"HTTP/1.1 404 No\n"):
        assert answer(junk) is None


def test_a_film_takes_the_wall_and_gives_it_back(hub, tablet, monkeypatch):
    assert _screen(tablet)["screen"]["id"] == "basement"
    told = []
    publish = hub.bus.publish
    monkeypatch.setattr(hub.bus, "publish", lambda ev: (told.append(ev["type"]), publish(ev)))
    _plays(hub, "playing", "Paddington")
    got = _screen(tablet)
    assert got["screen"]["id"] == "basement_movie" and got["screen"]["home_screen"] == "basement"
    assert got["picked"] == {"screen": "basement_movie", "why": "Playing Paddington", "by": "activity"}
    assert "wall_screen" in told, "the other tablets in the room hear of it"
    home = _screen(tablet, "?id=basement")["screen"]
    assert home["id"] == "basement" and home["page_name"] == "Home"
    # One row of pages: what is on, then the tablet's own, all of them and as they always are.
    first, *rest = got["screen"]["pages"]
    assert got["screen"]["page_name"] == "On now" and "basement" not in [x["id"] for x in got["screen"]["links"]]
    assert first["name"] == "Home" and first["layout"] == home["layout"] and first["background"] == home["background"]
    assert [p["name"] for p in rest] == [p["name"] for p in home["pages"]] and rest[0]["background"]
    _plays(hub, "off")
    assert _screen(tablet)["screen"]["id"] == "basement_movie", "between two episodes it stays"
    later = time.time() + 200
    monkeypatch.setattr(wallactivity.time, "time", lambda: later)
    assert _screen(tablet)["screen"]["id"] == "basement"


def test_an_older_app_gets_the_home_it_can_draw(hub, tablet):
    _plays(hub, "playing", "Paddington")
    hub.db.update("devices", "id", tablet.device_id, {"app_version": "0.8.2"})
    page = _screen(tablet)["screen"]["pages"][0]
    assert page["name"] == "Home" and "floor" not in [t["tile"] for t in page["layout"]] and "before" not in page


def test_stop_gives_the_wall_back_at_once(hub, tablet):
    _plays(hub, "playing", "Paddington")
    assert _screen(tablet)["screen"]["id"] == "basement_movie"
    hub.wall_activity.over()
    assert _screen(tablet)["screen"]["id"] == "basement_movie", "the TV hasn't said yet that it stopped"
    _plays(hub, "off")
    assert _screen(tablet)["screen"]["id"] == "basement", "no waiting for a next episode"


def test_another_panel_keeps_a_way_home(hub, tablet):
    """A film view laid out for another panel can't take the tablet's pages: a link leads home."""
    hub.wall.save_screen("basement_movie", {"grid": {"cols": 8, "rows": 12}, "layout": [
        {"tile": "clock", "x": 0, "y": 0, "w": 4, "h": 2}]})
    _plays(hub, "playing", "Paddington")
    got = _screen(tablet)["screen"]
    assert not got.get("pages") and got["links"][0] == {"id": "basement", "name": "Home"}


def test_paused_for_long_is_over(hub, tablet, monkeypatch):
    _plays(hub, "paused", "Paddington")
    assert _screen(tablet)["screen"]["id"] == "basement_movie"
    later = time.time() + 31 * 60
    monkeypatch.setattr(wallactivity.time, "time", lambda: later)
    assert _screen(tablet)["screen"]["id"] == "basement"


def test_a_place_that_never_moves_is_a_pause_too(hub, tablet, monkeypatch):
    """Seen in the basement (Dec 23 2026): an episode stood at 61% for forty minutes and the TV never said paused."""
    at, now = time.time(), {"state": "playing", "title": "Psych", "position_s": 800}
    monkeypatch.setattr(hub.wall_media, "screen", lambda _s, _p: Screen("Projector", "tv1"))
    monkeypatch.setattr(hub.wall_media, "now", lambda _s, _sc: dict(now))

    def shown(minutes):
        monkeypatch.setattr(wallactivity.time, "time", lambda: at + minutes * 60)
        return _screen(tablet)["screen"]["id"]

    assert shown(0) == shown(25) == "basement_movie"
    now["position_s"] = 860
    assert shown(35) == shown(60) == "basement_movie", "it went on in between"
    assert shown(70) == "basement"
    now["position_s"] = 920
    assert shown(71) == "basement_movie", "and somebody pressed play again"
    del now["position_s"]
    assert shown(72) == shown(300) == "basement_movie", "live TV has no place to stand still at"


async def test_the_console_has_its_own_view(hub, tablet, monkeypatch):
    await _console(hub, monkeypatch, RESTING)
    assert _screen(tablet)["screen"]["id"] == "basement"
    await _console(hub, monkeypatch, ON)
    assert _screen(tablet)["screen"]["id"] == "basement_game"
    tiles = tablet.client.get("/v1/wall/data", headers=tablet.h).json()["tiles"]
    card = next(t for k, t in tiles.items() if k.startswith("console"))
    assert card["title"] == "Astro Bot" and card["card"]["big"] == "0 min"
    light = tablet.client.get("/v1/wall/now", headers=tablet.h).json()["light"]
    assert light["why"] == "The PlayStation is on"
    _plays(hub, "playing", "Paddington")
    assert _screen(tablet)["screen"]["id"] == "basement_movie", "a film comes first"
    assert tablet.client.get("/v1/wall/now", headers=tablet.h).json()["light"]["level"] <= 0.12, "and wants the dark"
    _plays(hub, "off")
    assert _screen(tablet)["screen"]["id"] == "basement_game", "no waiting for a next episode while a game is on"


async def test_a_console_that_stops_answering_is_off_after_a_minute(hub, tablet, monkeypatch):
    await _console(hub, monkeypatch, ON)
    since = hub.db.kv_get(wallactivity.KV_SINCE)
    await _console(hub, monkeypatch, None)
    assert hub.wall_activity.console("PS5") and hub.db.kv_get(wallactivity.KV_SINCE) == since
    later = time.time() + 90
    monkeypatch.setattr(wallactivity.time, "time", lambda: later)
    await _console(hub, monkeypatch, None)
    assert hub.wall_activity.console("PS5"), "nobody listened meanwhile: one lost answer isn't silence"
    monkeypatch.setattr(wallactivity.time, "time", lambda: later + 45)
    await _console(hub, monkeypatch, None)
    assert hub.wall_activity.console("PS5") is None and hub.db.kv_get(wallactivity.KV_SINCE) == {}


def test_other_rooms_and_the_model_never_get_these_views(hub, home_client, tablet, monkeypatch):
    offered = []

    def wall_for(room, screens, own=None):
        offered.extend(x["id"] for x in screens)
        return {"screen": own, "light": None}

    monkeypatch.setattr(hub.housemode, "wall_for", wall_for)
    _plays(hub, "playing", "Paddington")
    kitchen = _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")
    assert _screen(kitchen)["screen"]["id"] == "kitchen"
    assert not {"basement_movie", "basement_game"} & set(offered)


def test_activities_are_checked_and_kept(hub):
    layout = [{"tile": "clock", "x": 0, "y": 0, "w": 3, "h": 2}]
    from hub.wallscreens import WallError

    for bad in ({}, [{"when": "raining", "screen": "x"}], [{"when": "playing", "screen": "x"}]):
        with pytest.raises(WallError):
            hub.wall.save_screen("den", {"layout": layout, "activities": bad})
    row = {"when": "console", "console": "PS5", "screen": "basement_game"}
    assert hub.wall.save_screen("den", {"layout": layout, "activities": [row]})["activities"] == [row]


def test_the_basement_stays_the_basement_in_every_mode(hub, monkeypatch):
    monkeypatch.setattr(hub.wall, "_fits_room", lambda screen, home: True)
    screens = hub.wall.screens()
    for mode, swap in WALL_MODES.items():
        monkeypatch.setattr(hub.wall, "mode", lambda m=mode: m)
        monkeypatch.setattr(hub.housemode, "wall_for", lambda *_a, s=swap, **_k: {"screen": s, "by": "ai"})
        shown = hub.wall._moment(screens, screens["basement"])
        assert shown["id"] == "basement" and shown["_extra"]["picked"]["screen"] == "basement", mode
        assert hub.wall._moment(screens, screens["kitchen"])["id"] == "kitchen", "always the overview"
        assert hub.wall._moment(screens, screens["default"])["id"] == swap, "only where it was asked for"
    assert "basement" in {sc["id"] for sc in home_screens(screens)}, "still one a room can be given"


WALL_MODES = {"morning_rush": "family_day", "school_day": "family_day", "dinner": "dinner", "wind_down": "wind_down",
              "bedtime": "wind_down", "away": "family_day", "guests": "dinner"}
