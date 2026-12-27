"""The wall's radar pictures and the cards added with them (hub/wallradar.py, hub/wallweather.py, hub/wallcards.py)."""

from __future__ import annotations

import io
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx
from PIL import Image

from hub import forecast as F
from hub import wallradar as R
from hub import wallweather as W
from hub import weather
from hub.wallcards import QUESTIONS

from .test_wall_cards import _at, _show, _state
from .test_wall_screens import _tablet

HOME = (40.0, -83.0)
PICTURES = set("""
clear-day clear-night cloudy drizzle extreme-rain extreme-snow fog fog-day fog-night hail moon-first-quarter
moon-full moon-last-quarter moon-new moon-waning-crescent moon-waning-gibbous moon-waxing-crescent
moon-waxing-gibbous mostly-clear-day mostly-clear-night overcast partly-cloudy-day partly-cloudy-day-rain
partly-cloudy-day-snow partly-cloudy-night partly-cloudy-night-rain partly-cloudy-night-snow rain sleet snow
thunderstorms thunderstorms-day-rain thunderstorms-night-rain thunderstorms-rain umbrella wind
""".split())


def _picture(color, kind="PNG", mode="RGBA"):
    out = io.BytesIO()
    Image.new(mode, (256, 256), color).save(out, kind)
    return out.getvalue()


@pytest.fixture
def tablet(hub, home_client, people):
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


@pytest.fixture
def sky(hub, monkeypatch):
    """A house with radar: green rain everywhere, a white map, and the last scan at 23:20Z."""
    async def home():
        return HOME

    async def point(lat, lon):
        return {"forecast": None}

    monkeypatch.setattr(hub.forecasts, "home", home)
    monkeypatch.setattr(hub.forecasts, "nws_point", point)
    with respx.mock(assert_all_called=False) as mock:
        mock.list = mock.get(F.IEM_TMS).mock(return_value=httpx.Response(200, json={"services": [
            {"id": "ridge_uscomp_n0q", "utc_valid": "2026-12-23T23:20:00Z"}]}))
        mock.radar = mock.get(url__regex=r".*USCOMP-N0Q-\d{12}/.*").mock(return_value=httpx.Response(
            200, content=_picture((0, 200, 0, 255)), headers={"content-type": "image/png"}))
        mock.map = mock.get(url__startswith="https://basemap.nationalmap.gov/").mock(return_value=httpx.Response(
            200, content=_picture((255, 255, 255), "JPEG", "RGB"), headers={"content-type": "image/jpeg"}))
        yield mock


def _radar(hub, tablet, **params):
    return _show(hub, tablet, {"tile": "radar", "x": 0, "y": 0, "w": 7, "h": 5, "params": params})["radar"]["card"]


def test_the_radar_tile_lists_a_loop_and_the_newest_picture_for_an_older_app(tablet, hub, sky):
    card = _radar(hub, tablet)
    near, region = card["loop"]["views"]
    assert (near["name"], region["name"]) == ("Nearby", "Region") and len(near["frames"]) == 11
    assert near["frames"][-1] == "/v1/wall/radar/near/202612232320/740x500.jpg"
    assert near["frames"][0].endswith("/202612232230/740x500.jpg") and card["images"] == near["frames"][-1:]
    assert _radar(hub, tablet, view="region")["loop"]["views"][0]["name"] == "Region"


def test_a_radar_picture_is_made_once_with_the_map_dark_and_the_rain_over_it(tablet, hub, sky):
    path = _radar(hub, tablet)["images"][0]
    r = tablet.client.get(path, headers=tablet.h)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert "immutable" in r.headers["cache-control"]
    im = Image.open(io.BytesIO(r.content))
    red, green, blue = im.convert("RGB").getpixel((370, 120))
    assert im.size == (740, 500) and green > 150 and red < 40 and blue < 40  # a white map would have shone through
    assert max(im.convert("RGB").getpixel((370, 250))) > 230                 # the house
    reads = sky.radar.call_count
    assert reads == len(R.covering(*R.pixel(*HOME, 8), 8, 740, 500))
    assert tablet.client.get(path, headers=tablet.h).content == r.content and sky.radar.call_count == reads


def test_a_radar_picture_with_a_hole_in_it_is_not_sent_and_one_without_a_map_is(tablet, hub, sky):
    path = _radar(hub, tablet)["images"][0]
    sky.map.mock(return_value=httpx.Response(500))
    sky.radar.mock(return_value=httpx.Response(503))
    assert tablet.client.get(path, headers=tablet.h).status_code == 404
    sky.radar.mock(return_value=httpx.Response(200, content=_picture((0, 200, 0, 0)),
                                               headers={"content-type": "image/png"}))
    first = tablet.client.get(path, headers=tablet.h)
    sky.map.mock(return_value=httpx.Response(200, content=_picture((255, 255, 255), "JPEG", "RGB"),
                                             headers={"content-type": "image/jpeg"}))
    # The plain one isn't kept: the next asker gets the map.
    assert first.status_code == 200 and tablet.client.get(path, headers=tablet.h).content != first.content


@pytest.mark.parametrize("path", ["near/202612232319/740x500", "far/202612232320/740x500", "near/202612232320/741x500",
                                  "near/202612232320/9000x500", "near/../740x500"])
def test_a_picture_nobody_listed_is_refused(tablet, hub, sky, path):
    assert tablet.client.get(f"/v1/wall/radar/{path}.jpg", headers=tablet.h).status_code == 404


async def test_the_radar_is_made_before_a_tablet_asks(tablet, hub, sky, monkeypatch):
    hub.db.execute("UPDATE devices SET last_seen_at=0")
    assert await hub.wall_radar.warm() == 0 and sky.radar.call_count == 0   # nobody is looking
    hub.db.execute("UPDATE devices SET last_seen_at=?", (time.time(),))
    monkeypatch.setattr(hub.wall, "screens", lambda: {"a": {"layout": [], "pages": [
        {"layout": [{"tile": "radar", "w": 7, "h": 5}]}, {"layout": [{"tile": "radar", "w": 7, "h": 5}]}]}})
    assert await hub.wall_radar.warm() == 22        # eleven scans, near and region
    assert "202612232320" in str(sky.radar.calls[0].request.url)    # the newest first
    reads = sky.radar.call_count, sky.list.call_count
    assert await hub.wall_radar.warm() == 0
    hub.forecasts._c.clear()    # the radar's list has aged out, and the radar is slow: a tablet doesn't wait for it
    loop = await hub.wall_radar.loop(740, 500)
    path = loop["views"][0]["frames"][-1]
    assert (await hub.wall_radar.picture("near", path.split("/")[5], 740, 500))[:2] == b"\xff\xd8"
    assert (sky.radar.call_count, sky.list.call_count) == reads


def test_a_child_never_gets_the_radar(hub, people, sky):
    kid = people["phones"]["Theo"]
    got = kid.client.get("/v1/wall/radar/near/202612232320/740x500.jpg", headers=kid.h)
    assert got.status_code == 403 and sky.radar.call_count == 0
    s = hub.subject_for(hub.db.device(kid.device_id), True)
    assert hub.wall._for(s, [{"tile": "radar", "x": 0, "y": 0, "w": 7, "h": 5}]) == []


async def test_a_kept_radar_tile_is_never_shown_as_a_later_scan(hub, sky):
    fc = hub.forecasts
    await fc.radar("US")
    await fc.tile("nexrad", "m05m", 6, 18, 24)
    assert "USCOMP-N0Q-202612232315/6/18/24.png" in str(sky.radar.calls.last.request.url)
    fc._c["radar:us"] = (fc._c["radar:us"][0], F.iem_frames("2026-12-23T23:25:00Z"))
    await fc.tile("nexrad", "m05m", 6, 18, 24)
    assert "202612232320" in str(sky.radar.calls.last.request.url) and sky.radar.call_count == 2
    await fc.tile("nexrad", "m10m", 6, 18, 24)  # what was "5 minutes ago" before: already here
    assert sky.radar.call_count == 2


def test_the_map_under_the_house_is_centred():
    x, y = R.pixel(0, 0, 1)
    assert (x, y) == (256, 256)
    spots = R.covering(*R.pixel(*HOME, 8), 8, 740, 500)
    assert min(s[2] for s in spots) <= 0 and max(s[2] for s in spots) + 256 >= 740
    assert min(s[3] for s in spots) <= 0 and max(s[3] for s in spots) + 256 >= 500


# ---------------------------------------------------------------- cards

def _forecast(hub, monkeypatch, *, radar=False, **more):
    """`radar`: the test brings its own scan (`sky`). Otherwise none is read: the real one said "Light rain" in here
    while it rained outside (Dec 27 2026)."""
    async def home():
        return HOME

    async def forecast(lat, lon):
        return {"now": {"temp": 34, "feels": 25, "condition": "overcast", "symbol": "cloud.fill", "art": "overcast",
                        "wind": 9, "wind_dir": "NW", "gust": 22, "humidity": 61},
            "hourly": [], "daily": [{"high": 36}], **more}

    monkeypatch.setattr(hub.forecasts, "home", home)
    monkeypatch.setattr(hub.forecasts, "forecast", forecast)

    async def dry():
        return None

    if not radar:
        monkeypatch.setattr(hub.wall_radar, "over_home", dry)


def test_rain_soon_shows_each_quarter_hour_or_when_it_is_next_likely(tablet, hub, monkeypatch):
    _at(hub, monkeypatch, "2026-12-23T17:45:00")
    at = datetime(2026, 12, 23, 17, 45)
    amounts = [0, 0.01, 0.05, 0.2, 0, 0, 0, 0]
    _forecast(hub, monkeypatch, next_hour="Heavy rain starting in about 15 min.", minutely=[
        {"t": (at + timedelta(minutes=15 * i)).isoformat(timespec="minutes"), "precip": v}
        for i, v in enumerate(amounts)])
    got = _show(hub, tablet, {"tile": "rain"})["rain"]
    assert got["line"].startswith("Heavy rain")
    cols = got["card"]["columns"]
    assert [c["sub"] for c in cols][:5] == ["Dry", "Light", "Steady", "Heavy", "Dry"]
    assert [c["art"] for c in cols][:5] == [None, "drizzle", "rain", "extreme-rain", None]
    assert [c["top"] for c in cols][:3] == ["Now", "6", "6:15"] and cols[3]["tone"] == "warn"
    _forecast(hub, monkeypatch, minutely=[{"t": "2026-12-23T17:45", "precip": 0}],
              hourly=[{"t": "2026-12-24T03:00", "rain_chance": 20}, {"t": "2026-12-24T16:00", "rain_chance": 70}])
    assert _show(hub, tablet, {"tile": "rain"})["rain"]["card"]["sub"] == "70% chance around 4 pm tomorrow"
    # The hour we are in says so, and an hour already past in a kept forecast is not offered at all.
    hours = [{"t": f"2026-12-23T{h}:00", "rain_chance": c} for h, c in ((18, 90), (19, 58), (21, 62))]
    _forecast(hub, monkeypatch, hourly=hours)
    _at(hub, monkeypatch, "2026-12-23T19:25:00")
    assert _show(hub, tablet, {"tile": "rain"})["rain"]["card"]["sub"] == "58% chance this hour"
    _at(hub, monkeypatch, "2026-12-23T20:05:00")
    assert _show(hub, tablet, {"tile": "rain"})["rain"]["card"]["sub"] == "62% chance around 9 pm"


def test_an_echo_is_read_by_its_color_and_becomes_an_amount():
    assert [R.echo(_picture(c), 128, 0) for c in ((65, 105, 163, 255), (15, 188, 21, 255), (255, 226, 0, 255),
                                                  (248, 0, 0, 255), (248, 0, 0, 0))] == [10, 24, 40, 50, 0]
    assert [round(R.inches(d), 3) for d in (0, 20, 30, 40, 50)] == [0, 0.004, 0.023, 0.12, 0.624]


def _scan(sky, color, minutes_old=4):
    at = datetime.now(timezone.utc) - timedelta(minutes=minutes_old)
    sky.list.mock(return_value=httpx.Response(200, json={"services": [
        {"id": "ridge_uscomp_n0q", "utc_valid": f"{at:%Y-%m-%dT%H:%M:00Z}"}]}))
    sky.radar.mock(return_value=httpx.Response(200, content=_picture(color), headers={"content-type": "image/png"}))


HEAVY, NOTHING = (248, 0, 0, 255), (0, 0, 0, 0)


@pytest.mark.parametrize(("color", "old", "said"), [(HEAVY, 4, True), (NOTHING, 4, False), (HEAVY, 40, False)])
def test_rain_on_the_radar_is_never_called_dry(tablet, hub, sky, monkeypatch, color, old, said):
    _scan(sky, color, old)
    hour = f"{datetime.now():%Y-%m-%dT%H:00}"
    _forecast(hub, monkeypatch, radar=True, next_hour="No rain in the next two hours.",
              minutely=[{"t": hour, "precip": 0}] * 8, hourly=[{"t": hour, "temp": 50, "rain_chance": 5}] * 6)
    got = _show(hub, tablet, {"tile": "rain"}, {"tile": "hourly"}, {"tile": "outside"})
    rain, hourly = got["rain"]["card"], got["hourly"]
    if said:
        assert rain["big"] == "Heavy rain now" and rain["art"] == "extreme-rain" and "missed it" in rain["sub"]
        assert hourly["line"] == "Heavy rain now, seen on the radar."
        assert [c["sub"] for c in hourly["card"]["columns"]][0] == "100%"
        assert got["outside"]["card"]["sub"].startswith("Heavy rain")
    else:
        assert rain["big"] == "Dry" and hourly["line"] == "No rain in the next two hours."


def test_the_radar_never_overrules_a_forecast_that_has_the_rain():
    fc = {"minutely": [{"t": "", "precip": 0.05}], "now": {}}
    assert F.with_rain_seen(fc, {"inches": 0.6, "at": "1 am"}) is fc and F.with_rain_seen(fc, None) is fc
    cold = F.with_rain_seen({"now": {"temp": 28}}, {"inches": 0.03, "at": "1 am"})
    assert cold["next_hour"] == "Snow now, seen on the radar." and cold["seen"]["snow"]


def test_outside_and_what_to_wear(tablet, hub, monkeypatch):
    _forecast(hub, monkeypatch)
    got = _show(hub, tablet, {"tile": "outside"}, {"tile": "wear"})
    assert got["outside"]["card"] == {"icon": "☁️", "art": "overcast", "big": "34°",
                                      "sub": "Overcast · feels like 25° · wind NW 9 mph, gusts 22 · humidity 61%"}
    assert [c["sub"] for c in got["wear"]["card"]["columns"]] == ["Winter coat", "Gloves and hat", "Sneakers"]


def test_warnings_are_named_with_their_end(tablet, hub, monkeypatch):
    monkeypatch.setattr(hub.forecasts, "cached_home_alerts", lambda: [
        {"event": "Winter Storm Warning", "level": "warning", "ends": "2026-12-24T06:00:00-05:00", "headline": "Snow"},
        {"event": "Wind Advisory", "level": "advisory"}])
    rows = _show(hub, tablet, {"tile": "warnings"})["warnings"]["card"]["rows"]
    assert [(r["name"], r["tone"]) for r in rows] == [("Winter Storm Warning", "alert"), ("Wind Advisory", None)]
    assert rows[0]["sub"].startswith("Until ") and "value" not in rows[0]
    # A watch that ends at 7 tomorrow must not read as one that ended at 7 today.
    _at(hub, monkeypatch, "2026-12-23T19:25:00")
    monkeypatch.setattr(hub.forecasts, "cached_home_alerts", lambda: [
        {"event": "Flood Watch", "level": "watch", "ends": "2026-12-24T19:00:00-05:00"}])
    got = _show(hub, tablet, {"tile": "warnings"}, {"tile": "heads_up"})
    assert got["warnings"]["card"]["rows"][0]["sub"] == "Until tomorrow 7 pm"
    assert got["heads_up"]["card"]["rows"][0]["sub"] == "Until tomorrow 7 pm"
    monkeypatch.setattr(hub.forecasts, "cached_home_alerts", lambda: [])
    assert _show(hub, tablet, {"tile": "warnings"})["warnings"]["line"] == "No weather warnings"


def test_the_weeks_ahead_in_words(tablet, hub, monkeypatch, sky):
    async def outlook(lat, lon, country):
        assert country == "US"
        return [{"title": "6–10 days", "temp": {"tone": "warm", "words": "60% chance warmer"},
                 "precip": {"tone": "even", "words": "equal chances"}},
                {"title": "January", "temp": {"tone": "even", "words": "equal chances"}, "precip": None}]

    monkeypatch.setattr(hub.forecasts, "outlook", outlook)
    rows = _show(hub, tablet, {"tile": "outlook"})["outlook"]["card"]["rows"]
    assert [r["sub"] for r in rows] == ["60% chance warmer", "About normal for the time of year"]


def test_every_moon_and_dry_weather_has_a_picture():
    moons = {"moon-" + n.removesuffix(" moon").lower().replace(" ", "-") for n in W.PHASE_NAMES}
    assert moons | {"umbrella"} <= PICTURES


def test_the_moon(tablet, hub, monkeypatch):
    # A total eclipse is a new moon, and the December full moon of 2026 is at 01:28 UTC on the 24th.
    new = W.moon_angle(datetime(2026, 8, 12, 17, 37, tzinfo=timezone.utc))
    assert min(new, 360 - new) < 1.5
    full = W.next_full_moon(datetime(2026, 12, 10, tzinfo=timezone.utc))
    assert abs(full - datetime(2026, 12, 24, 1, 28, tzinfo=timezone.utc)) < timedelta(hours=3)
    _at(hub, monkeypatch, "2026-12-16T21:00:00")
    card = _show(hub, tablet, {"tile": "moon"})["moon"]["card"]
    assert card["art"] == "moon-first-quarter"
    assert card["big"] == "First quarter" and "full moon Wed, Dec 23" in card["sub"]


def test_rooms_batteries_and_the_fridge(tablet, hub):
    hub.home.states.clear()
    hub.home.areas = {"kitchen": {"id": "kitchen", "name": "Kitchen"}}

    def sensor(name, value, kind, room="kitchen"):
        eid = f"sensor.{name.lower().replace(' ', '_')}"
        _state(hub, eid, value, friendly_name=name, device_class=kind)
        if room:
            hub.home.entity_area[eid] = room

    for name, value in (("Shelf", "70"), ("Window", "72"), ("Wall", "71"), ("Freezer", "-2"), ("Old", "unavailable")):
        sensor(name, value, "temperature")
    sensor("Damp", "41.6", "humidity")
    sensor("Back Door Battery Level", "8", "battery")
    sensor("Motion Battery", "80", "battery")
    sensor("Somebody's Phone Battery", "3", "battery", room=None)
    got = _show(hub, tablet, {"tile": "room_temps"}, {"tile": "batteries"}, {"tile": "fridge"})
    assert got["room_temps"]["card"]["rows"] == [{"name": "Kitchen", "value": "71°", "sub": "Humidity 42%",
                                                  "open": "room:kitchen"}]
    assert got["batteries"]["card"]["rows"] == [
        {"icon": "🪫", "name": "Back Door", "value": "8%", "sub": "Kitchen", "tone": "alert",
         "open": "device:sensor.back_door_battery_level"}]
    assert got["fridge"]["line"] == "The fridge isn't answering"


def test_a_new_question_every_day(tablet, hub, monkeypatch):
    seen = set()
    for day in range(1, 29):
        _at(hub, monkeypatch, f"2026-12-{day:02d}T18:00:00")
        seen.add(hub.wall_tiles.cards.question(None, {})["card"]["text"])
    assert len(seen) == 28 and len(set(QUESTIONS)) == len(QUESTIONS)


def test_every_kind_of_weather_has_a_picture_by_day_and_by_night():
    names = {weather.art(code, day) for code in weather.WMO for day in (True, False)}
    # The pictures in the TV repository, wall/src/main/assets/weather: a name that isn't there shows as an emoji.
    assert names | set(weather.HA_ART.values()) <= PICTURES and None not in names
    assert set(weather.HA_ART) == set(weather.HA_WORDS) - {"exceptional"}
    assert (weather.art(0), weather.art(0, False), weather.art(63, False)) == ("clear-day", "clear-night", "rain")
    assert weather.art(None) is None and weather.art(12345) is None


def test_the_forecast_names_its_pictures():
    fc = F.shape_forecast({
        "current": {"time": "2026-12-23T19:15", "temperature_2m": 40, "weather_code": 80, "is_day": 0},
        "hourly": {"time": ["2026-12-23T19:00", "2026-12-24T09:00"], "temperature_2m": [41, 45], "weather_code": [3, 1],
                   "is_day": [0, 1]},
        "daily": {"time": ["2026-12-23"], "weather_code": [75]}})
    assert fc["now"]["art"] == "partly-cloudy-night-rain"
    assert [h["art"] for h in fc["hourly"]] == ["partly-cloudy-night-rain", "mostly-clear-day"]
    assert fc["daily"][0]["art"] == "extreme-snow"
