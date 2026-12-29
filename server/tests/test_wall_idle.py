"""The wall tablets' screensaver: the house behind it, looks that follow the day, the night, and the glance line."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from hub import wallidle, wallphotos
from hub import wallscreens as ws

from .test_wall_screens import _tablet

CLOCK = {"tile": "clock", "x": 0, "y": 0, "w": 4, "h": 2}


@pytest.fixture
def tablet(hub, home_client, people):
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


def _at(hub, monkeypatch, text):
    monkeypatch.setattr(hub.policy, "now", lambda: datetime.fromisoformat(text).replace(tzinfo=hub.policy.tz))


def _idle(hub, ph, **idle):
    hub.wall.save_screen("test", {"layout": [CLOCK], "idle": idle})
    hub.wall.assign(ph.device_id, "test")
    return _read(ph)


def _read(ph):
    r = ph.client.get("/v1/wall/screen", headers=ph.h)
    assert r.status_code == 200, r.text
    return r.json()["screen"]["idle"]


def _kinds(part):
    return [t["tile"] for t in part["layout"]]


def _glance(hub, ph):
    hub.wall.save_screen("test", {"layout": [{"tile": "glance", "x": 0, "y": 0, "w": 12, "h": 1}]})
    hub.wall.assign(ph.device_id, "test")
    r = ph.client.get("/v1/wall/data", headers=ph.h)
    return r.json()["tiles"]["glance@0,0"]


# ---------------------------------------------------------------- the house behind it

def test_every_season_and_light_has_its_picture_in_both_shapes():
    for day in range(0, 365, 15):
        name = wallidle.season(datetime(2026, 1, 1) + timedelta(days=day))
        for light in ("dawn", "day", "dusk", "night"):
            for shape in ("wide", "tall"):
                assert wallidle._path(f"{name}-{light}-{shape}"), (name, light, shape)
    assert wallidle.season(datetime(2026, 12, 24)) == "christmas" and wallidle.season(datetime(2026, 1, 9)) == "winter"


@pytest.mark.parametrize("minute,light", [(3 * 60, "night"), (7 * 60 + 10, "dawn"), (12 * 60, "day"),
                                          (18 * 60, "dusk"), (22 * 60, "night")])
def test_the_light_follows_the_sun(minute, light):
    assert wallidle.light(minute) == light


def test_the_house_reaches_the_tablet_as_a_photo_it_can_read(tablet, hub, monkeypatch):
    _at(hub, monkeypatch, "2026-12-24T12:00:00")
    bg = _idle(hub, tablet, style="scene", shows=["weather"],
               background={"kind": "house", "motion": "snow"})["background"]
    assert bg["kind"] == "photo" and bg["motion"] == "snow" and "/christmas-day-wide." in bg["images"][0]
    r = tablet.client.get(bg["images"][0], headers=tablet.h)
    assert r.status_code == 200 and r.content[8:12] == b"WEBP" and "immutable" in r.headers["cache-control"]
    for bad in ("nothing-day-wide.0123456789.webp", "..%2f..%2fwall_starters.json"):
        assert tablet.client.get(f"/v1/wall/scenes/{bad}", headers=tablet.h).status_code == 404


def test_photos_nobody_has_added_yet_are_the_sky_not_a_black_screen(tablet, hub, monkeypatch):
    monkeypatch.setattr(wallphotos, "files", lambda h: {})
    assert _idle(hub, tablet, style="photo", shows=[], background={"kind": "album"})["background"]["kind"] == "sky"


# ---------------------------------------------------------------- by the hour

def test_what_it_shows_follows_the_day_and_the_look_stays(tablet, hub, monkeypatch):
    _at(hub, monkeypatch, "2026-12-24T08:00:00")
    morning = _idle(hub, tablet, style="scene", shows=["weather"], through_day=True)
    assert {"clock", "glance", "wear"} <= set(_kinds(morning)) and "through_day" not in morning
    told = []
    monkeypatch.setattr(hub.bus, "publish", lambda e: told.append(e["type"]))
    tablet.client.get("/v1/wall/now", headers=tablet.h)
    assert "wall_screen" not in told
    _at(hub, monkeypatch, "2026-12-24T17:30:00")
    tablet.client.get("/v1/wall/now", headers=tablet.h)  # asked all the time; the screen itself only now and then
    assert told.count("wall_screen") == 1 and "wall_data" in told
    assert {"meals", "bedtimes"} <= set(_kinds(_read(tablet)))
    tablet.client.get("/v1/wall/now", headers=tablet.h)
    assert told.count("wall_screen") == 1


@pytest.mark.parametrize("cols,rows", [(12, 8), (8, 12)])
def test_the_scene_look_leaves_the_picture_clear_below(cols, rows):
    tiles = ws.compose_idle("scene", list(ws.IDLE_SHOWS), cols, rows)
    ws._layout(tiles, "idle", cols, rows)
    assert max(t["y"] + t["h"] for t in tiles) <= rows - rows // 4
    assert next(t for t in tiles if t["tile"] == "glance")["w"] == cols


# ---------------------------------------------------------------- the night

def test_at_night_a_dim_clock_in_the_quiet_hours(tablet, hub):
    night = _idle(hub, tablet, style="clock", shows=["weather"], face="ring")["night"]
    quiet = hub.home_alerts.settings()["quiet"]
    assert (night["from"], night["to"]) == (quiet["from"], quiet["to"]) and night["brightness"] <= 0.1
    clock = next(t for t in night["layout"] if t["tile"] == "clock")
    assert clock["params"]["face"] == "ring" and "near" not in clock["params"]
    assert all(t["params"]["near"] for t in night["layout"] if t["tile"] in ("glance", "weather"))
    data = tablet.client.get("/v1/wall/data", headers=tablet.h).json()["tiles"]
    assert any(k.startswith("glance@") for k in data)


def test_a_screensaver_tile_opens_what_it_opens_on_a_page(tablet, hub, monkeypatch):
    monkeypatch.setitem(hub.wall_pages.kinds, "weather", None)
    idle = _idle(hub, tablet, style="clock", shows=["weather"])
    for part in (idle, idle["night"]):
        assert next(t for t in part["layout"] if t["tile"] == "weather")["open"] == "weather:hours"


def test_the_night_can_be_dark_or_left_alone_and_keeps_the_screens_own_hours(tablet, hub):
    assert _idle(hub, tablet, style="clock", shows=[], at_night="dark")["night"]["layout"] == []
    assert "night" not in _idle(hub, tablet, style="clock", shows=[], at_night="same")
    assert "night" not in _idle(hub, tablet, layout=[CLOCK])  # arranged by hand: only when asked for
    hub.wall.save_screen("test", {"layout": [CLOCK], "night": {"from": "20:00", "to": "07:00", "brightness": 0.2},
                                  "idle": {"style": "clock", "shows": []}})
    night = _read(tablet)["night"]
    assert (night["from"], night["to"], night["brightness"]) == ("20:00", "07:00", 0.2)
    with pytest.raises(ws.WallError):
        ws.check_screen("x", {"layout": [CLOCK], "idle": {"style": "clock", "at_night": "disco"}})


# ---------------------------------------------------------------- the glance line

@pytest.fixture
def quiet_house(hub, monkeypatch):
    """No forecast, no calendar, nothing finished: each test adds what it is about."""
    async def none(self):
        return {}

    monkeypatch.setattr("hub.wallcards.WallCards._forecast", none)
    monkeypatch.setattr("hub.wallglance.kidbedtime.kids", lambda h, now=None: [])
    monkeypatch.setattr(hub.home, "appliances", lambda: [])
    monkeypatch.setattr(hub.wall_tiles, "countdown", lambda s, t: {})
    monkeypatch.setattr(type(hub.family_board), "enabled", False, raising=False)
    hub.home.dinner = None


def test_nothing_to_say_takes_no_room(tablet, hub, monkeypatch, quiet_house):
    _at(hub, monkeypatch, "2026-08-05T11:00:00")
    assert _glance(hub, tablet)["hide"] is True


def test_christmas_eve_and_dinner(tablet, hub, monkeypatch, quiet_house):
    _at(hub, monkeypatch, "2026-12-24T16:00:00")
    hub.home.dinner = {"title": "Roast chicken"}
    monkeypatch.delitem(hub.wall_pages.kinds, "meals", raising=False)
    monkeypatch.delitem(hub.wall_pages.kinds, "calendar", raising=False)
    rows = _glance(hub, tablet)["card"]["rows"]
    assert [r["name"] for r in rows] == ["Dinner: Roast chicken", "Christmas is tomorrow"]
    assert all("open" not in r for r in rows)  # without a page for it nothing pretends to open
    monkeypatch.setitem(hub.wall_pages.kinds, "meals", None)
    got = _glance(hub, tablet)
    assert got["open"] == got["card"]["rows"][0]["open"] == "meals:"


def test_the_most_pressing_first_and_three_at_most(tablet, hub, monkeypatch, quiet_house):
    _at(hub, monkeypatch, "2026-12-24T07:30:00")

    async def wet(self):
        return {"next_hour": "Rain starting in about 30 min.", "daily": [
            {"condition": "Rain", "high": 41, "symbol": "cloud.rain.fill", "rain_chance": 90}], "now": {"temp": 34}}

    monkeypatch.setattr("hub.wallcards.WallCards._forecast", wet)
    monkeypatch.setattr(hub.wall_tiles, "countdown", lambda s, t: {
        "at": (hub.policy.now() + timedelta(minutes=8)).isoformat(), "warn_min": 10, "alert_min": 3})
    rows = _glance(hub, tablet)["card"]["rows"]
    assert len(rows) == 3
    assert rows[0]["name"] == "Out the door in 8 min" and rows[0]["tone"] == "warn" and "coat" in rows[0]["value"]
    assert rows[1]["name"] == "Rain starting in about 30 min"


def test_a_rule_that_breaks_never_costs_the_line(tablet, hub, monkeypatch, quiet_house):
    _at(hub, monkeypatch, "2026-12-24T12:00:00")
    monkeypatch.setattr(hub.home, "appliances", lambda: 1 / 0)
    assert _glance(hub, tablet)["card"]["rows"][0]["name"] == "Christmas is tomorrow"


def test_the_starters_use_the_house_and_pass_their_own_checks():
    for sid in ("kitchen", "basement", "default"):
        saved = ws.check_screen(sid, json.loads(json.dumps(ws.STARTERS[sid])))
        assert saved["idle"]["background"]["kind"] == "house"
        assert ("day_board" if sid == "kitchen" else "glance") in _kinds(saved["idle"])


def test_a_tile_with_nothing_to_say_leaves_the_screensavers_picture_alone(hub, tablet, monkeypatch):
    async def week():
        return []

    monkeypatch.setattr(type(hub.mealie), "enabled", property(lambda _: True))
    monkeypatch.setattr(hub.mealie, "week", week)
    place = {"tile": "meals", "x": 0, "w": 6, "h": 4}
    idle = {"layout": [{**place, "y": 4, "params": {"bare": True}}]}
    hub.wall.save_screen("test", {"layout": [{**place, "y": 0}], "idle": idle})
    hub.wall.assign(tablet.device_id, "test")
    tiles = tablet.client.get("/v1/wall/data", headers=tablet.h).json()["tiles"]
    assert tiles["meals@0,4"]["hide"] and "hide" not in tiles["meals@0,0"]      # in a box on a page it still says so
