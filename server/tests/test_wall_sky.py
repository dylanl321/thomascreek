"""The weather behind the wall tablets' tiles (hub/wallsky.py)."""

import time
from datetime import datetime, timezone

import pytest

from hub import wallsky
from hub.wallscreens import KV_SCREENS, STARTERS

from .test_wall_screens import tablet  # noqa: F401

AT = datetime(2026, 12, 24, 3, 0, tzinfo=timezone.utc)
HOME = (38.8, -77.3)


def _sky(**now):
    return wallsky.sky(now, AT)


def test_each_kind_of_weather_is_told_apart():
    clear = _sky(code=0, cloud=4, wind=3, wind_dir="W", visibility=10)
    assert 170 < clear.pop("moon") < 190  # a full moon that night
    assert clear == {"clouds": 0.04, "rain": 0.0, "snow": 0.0, "fog": 0.0, "wind": 3, "thunder": False, "zone": 0}
    drizzle, pour = _sky(code=51, cloud=100), _sky(code=65, cloud=100)
    assert 0 < drizzle["rain"] < pour["rain"] == 1.0
    assert _sky(code=73)["snow"] == 0.6 and _sky(code=73)["rain"] == 0
    storm = _sky(code=95, cloud=20)
    assert storm["thunder"] and storm["rain"] and storm["clouds"] > 0.9  # no rain out of a clear sky
    assert _sky(code=45)["fog"] == 0.7
    assert _sky(code=3, visibility=1)["fog"] > 0.4 and _sky(code=65, visibility=1)["fog"] == 0


@pytest.mark.parametrize(("came", "across"), [("W", 20), ("E", -20), ("NW", 14), ("S", 6), (None, 20)])
def test_the_wind_crosses_the_sky_the_way_it_blows(came, across):
    assert _sky(code=0, wind=20, wind_dir=came)["wind"] == across


def test_nothing_known_is_a_plain_cloudy_sky():
    got = _sky()
    assert got.pop("moon") >= 0
    assert got == {"clouds": 0.9, "rain": 0, "snow": 0, "fog": 0, "wind": 0, "thunder": False, "zone": 0}


def test_home_tells_every_screen_and_counts_rain_the_forecast_missed(hub, people, tablet):  # noqa: F811
    hub.config.smart.latitude, hub.config.smart.longitude = HOME
    now = {"temp": 50, "code": 0, "condition": "Clear", "symbol": "moon.stars.fill", "is_day": False, "cloud": 5}
    fc = {"now": now, "daily": [{}], "minutely": [], "hourly": []}
    hub.forecasts._c[f"forecast:{HOME[0]:.2f},{HOME[1]:.2f}"] = (time.time(), fc)
    wall = lambda: tablet.client.get("/v1/home", headers=tablet.h).json()["weather"]  # noqa: E731
    assert wall()["condition"] == "Clear" and wall()["sky"]["rain"] == 0
    hub.wall_radar._over = (datetime.now(timezone.utc), HOME, 0.05)
    assert wall()["condition"] == "Rain" and wall()["sky"]["rain"] == 0.6 and wall()["sky"]["clouds"] > 0.8
    phone = people["phones"]["Dylan"]
    # A phone says the same as the wall, on Home and when only its cards are fetched again.
    for path, key in (("/v1/home", "weather"), ("/v1/smart", "weather")):
        got = phone.client.get(path, headers=phone.h).json()[key]
        assert got["condition"] == "Rain" and got["sky"]["rain"] == 0.6 and "zone" in got["sky"]


@pytest.fixture
def noon(hub, monkeypatch):
    """By the real clock these would get the dinner screen from half past five on, not the kitchen's own."""
    at = datetime(2026, 12, 24, 12, 0, tzinfo=hub.policy.tz)
    monkeypatch.setattr(hub.policy, "now", lambda: at)
    hub.housemode._cache = None


def _screen(tablet, app="0.8.0"):  # noqa: F811
    return tablet.client.get(f"/v1/wall/screen?app={app}", headers=tablet.h).json()["screen"]


def test_the_home_screen_has_the_weather_behind_it_from_the_app_that_can_draw_it(hub, tablet, noon):  # noqa: F811
    sky = _screen(tablet)["background"]
    assert (sky["kind"], sky["motion"]) == ("sky", "weather") and sky["glass"] >= 0.7
    old = _screen(tablet, "0.7.3")
    assert "background" not in old and old["idle"]["background"]["motion"] == "weather"


def test_a_screen_saved_earlier_gets_the_sky_and_a_plain_one_stays_plain(hub, tablet, noon):  # noqa: F811
    db = hub.db
    saved = {k: v for k, v in STARTERS["kitchen"].items() if k != "background"}
    db.kv_set(KV_SCREENS, {"kitchen": saved})
    assert _screen(tablet)["background"]["kind"] == "sky"
    hub.wall.save_screen("kitchen", {**saved, "background": None})
    assert "background" not in _screen(tablet)
