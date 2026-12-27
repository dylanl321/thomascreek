"""The weather's own pages on the wall (hub/wallpages/weather.py) and the radar to move (hub/wallradar.py)."""

from __future__ import annotations

import io
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from PIL import Image

from hub import forecast as F
from hub import wallradar as R
from hub.forecast import miles
from hub.wallpages import check
from hub.wallpages.weather import TABS

from .test_wall_cards import _at
from .test_wall_weather import HOME, _picture, sky, tablet  # noqa: F401  fixtures

NOW = datetime(2026, 12, 23, 20, 25)


def _raw(wet=0.0, gust=12):
    """Open-Meteo's answer for ten days from midnight on December 23."""
    hours = [datetime(2026, 12, 23) + timedelta(hours=i) for i in range(240)]
    days = [datetime(2026, 12, 23) + timedelta(days=i) for i in range(10)]
    n, d = len(hours), len(days)
    return {
        "timezone": "America/New_York",
        "current": {"time": "2026-12-23T20:15", "temperature_2m": 41.2, "apparent_temperature": 35, "is_day": 0,
                    "relative_humidity_2m": 80, "dew_point_2m": 34, "wind_speed_10m": 9, "wind_direction_10m": 300,
                    "wind_gusts_10m": gust, "pressure_msl": 1016, "visibility": 16000, "uv_index": 0,
                    "cloud_cover": 90, "precipitation": 0, "weather_code": 3},
        "minutely_15": {"time": [(NOW.replace(minute=15) + timedelta(minutes=15 * i)).strftime("%Y-%m-%dT%H:%M")
                                 for i in range(12)], "precipitation": [wet] * 12},
        "hourly": {"time": [h.strftime("%Y-%m-%dT%H:%M") for h in hours],
                   "temperature_2m": [40 + i % 24 for i in range(n)],
                   "apparent_temperature": [35 + i % 24 for i in range(n)],
                   "is_day": [int(7 < i % 24 < 17) for i in range(n)],
                   "precipitation_probability": [60 if i == 44 else 5 for i in range(n)],
                   "precipitation": [0.1 if i == 44 else 0 for i in range(n)], "weather_code": [3] * n,
                   "wind_speed_10m": [8] * n, "wind_direction_10m": [270] * n,
                   "wind_gusts_10m": [48 if i == 40 else gust for i in range(n)], "pressure_msl": [1016] * n},
        "daily": {"time": [x.strftime("%Y-%m-%d") for x in days], "weather_code": [61] * d,
                  "temperature_2m_max": [50 + i for i in range(d)], "temperature_2m_min": [30 + i for i in range(d)],
                  "precipitation_probability_max": [60] * d, "precipitation_sum": [0.3] + [0.0] * (d - 1),
                  "snowfall_sum": [0, 1.2] + [0] * (d - 2), "wind_speed_10m_max": [15] * d,
                  "wind_gusts_10m_max": [20, 48] + [20] * (d - 2), "wind_direction_10m_dominant": [270] * d,
                  "uv_index_max": [2] * d, "sunrise": [x.strftime("%Y-%m-%dT07:45") for x in days],
                  "sunset": [x.strftime("%Y-%m-%dT17:12") for x in days]}}


ALERT = {"id": "urn:oid:2.49/7", "event": "Flood Watch", "level": "watch", "headline": "Flooding is possible",
         "onset": None, "ends": "2099-01-01T00:00:00Z", "area": "The county", "sender": "NWS",
         "description": "Two inches of rain.", "instruction": "Stay off the creek road.",
         "polygon": [[-83.1, 39.9], [-82.9, 39.9], [-83.0, 40.1]]}


@pytest.fixture
def house(hub, monkeypatch):
    _at(hub, monkeypatch, NOW.isoformat())
    state = {"raw": _raw(), "alerts": []}

    async def home():
        return HOME

    async def forecast(lat, lon):
        return F.shape_forecast(state["raw"])

    async def point(lat, lon):
        return {"forecast": "https://nws.test/f"}

    async def text(url):
        return [{"name": "Tonight", "start": "2026-12-23T18:00:00-05:00", "text": "Cloudy, low around 38."},
                {"name": "Thursday", "start": "2026-12-24T06:00:00-05:00", "text": "Windy with snow."}]

    async def outlook(lat, lon, country):
        return [{"title": "January", "temp": {"tone": "warm", "words": "Leaning warm"}, "precip": {}}]

    for name, fn in (("home", home), ("forecast", forecast), ("nws_point", point), ("nws_text", text),
                     ("outlook", outlook), ("cached_home_alerts", lambda: state["alerts"])):
        monkeypatch.setattr(hub.forecasts, name, fn)

    async def dry():  # the real radar said "Light rain" in here while it rained outside (Dec 27 2026)
        return None

    monkeypatch.setattr(hub.wall_radar, "over_home", dry)
    return state


def _page(ph, id="", tab=None, status=200):
    r = ph.client.get("/v1/wall/page", params={"ref": f"weather:{id}", **({"tab": tab} if tab else {})}, headers=ph.h)
    assert r.status_code == status, r.text
    return check(r.json()) if status == 200 else r.json()


def _opens(page):
    return [r["open"] for sec in page["sections"] for r in (sec.get("card") or {}).get("rows") or [] if r.get("open")]


def test_every_tab_is_a_whole_page(hub, people, house):
    ph = people["phones"]["Dylan"]
    for tab, _ in TABS:
        page = _page(ph, tab)
        assert page["tab"] == tab and page["title"] == "Weather" and page["sub"] == "41° · Cloudy · feels like 35°"
        assert {**_page(ph, "", tab), "ref": page["ref"]} == page   # a pressed tab, or one in the ref
    assert (_page(ph))["tab"] == "hours" and (_page(ph, "wind", "days"))["tab"] == "days"
    assert (_page(ph, "nonsense"))["tab"] == "hours"


def test_the_hours_start_now_and_mark_the_sun(hub, people, house):
    ph = people["phones"]["Dylan"]
    page = _page(ph)
    cols = page["sections"][0]["card"]["columns"]
    assert [c["top"] for c in cols][:2] == ["Now", "9 pm"] and len(cols) == 12
    temps = next(x for x in page["sections"] if x.get("title") == "Temperature")["chart"]
    assert [x["name"] for x in temps["series"]] == ["Temperature", "Feels like"] and temps["unit"] == "°"
    assert temps["from"] == datetime(2026, 12, 23, 20, tzinfo=hub.policy.tz).timestamp()
    assert len(temps["series"][0]["points"]) == 48 and temps["series"][0]["points"][0][1] == 41
    assert [m["label"] for m in temps["marks"]] == ["Sunrise", "Sunset"] * 2
    assert any(x.get("title") == "Tonight" for x in page["sections"]) and "radar:" in _opens(page)


def test_a_day_opens_with_its_own_hours_and_words(hub, people, house):
    ph = people["phones"]["Dylan"]
    days = _page(ph, "days")
    assert _opens(days)[:2] == ["weather:day/2026-12-23", "weather:day/2026-12-24"] and len(_opens(days)) == 10
    assert next(x for x in days["sections"] if x.get("title") == "Weeks ahead")["card"]["rows"][0]["name"] == "January"
    day = _page(ph, "day/2026-12-24")
    assert day["title"] == "Tomorrow" and day["sub"] == "December 24" and [t["title"] for t in day["tabs"]][:3] == [
        "Today", "Tomorrow", "Fri"]
    titles = [x.get("title") for x in day["sections"]]
    assert "Thursday" in titles and "Tonight" not in titles and "Wind" in titles
    assert {"icon": "❄️", "name": "Snow", "value": "1.2 in"} in day["sections"][-1]["card"]["rows"]
    # The last days have hours too, and the days on the bar are its tabs.
    last = _page(ph, "day/2026-12-24", "2027-01-01")
    assert last["tab"] == "2027-01-01" and len(last["sections"][1]["card"]["columns"]) == 12
    _page(ph, "day/2025-01-01", status=404)


def test_rain_and_wind_say_the_worst_first(hub, people, house):
    ph = people["phones"]["Dylan"]
    rain = _page(ph, "rain")
    assert rain["sections"][0]["card"]["big"] == "Dry for now"
    assert rain["sections"][0]["card"]["sub"] == "60% chance around 8 pm tomorrow"
    house["raw"] = _raw(wet=0.05)
    rain = _page(ph, "rain")
    assert rain["sections"][0]["title"] == "The next two hours"
    assert rain["sections"][0]["chart"]["series"][0]["points"][0][1] == 0.2      # an hour's worth
    rows = next(x for x in rain["sections"] if x.get("title") == "The next ten days")["card"]["rows"]
    assert [r["value"] for r in rows] == ["0.3 in", "1.2 in of snow"]
    wind = _page(ph, "wind")
    assert wind["sections"][0]["card"]["sub"] == "Strongest gusts 48 mph, 4 pm tomorrow"
    assert [r["tone"] for r in wind["sections"][2]["card"]["rows"]][:2] == [None, "warn"]


def test_a_warning_is_on_every_tab_and_opens_in_full(hub, people, house):
    house["alerts"] = [ALERT]
    ph = people["phones"]["Dylan"]
    page = _page(ph, "wind")
    assert _opens(page)[0] == f"weather:warning/{ALERT['id']}" and page["tabs"][-1]["title"] == "Warnings (1)"
    full = _page(ph, f"warning/{ALERT['id']}")
    assert full["title"] == "Flood Watch" and [x.get("title") for x in full["sections"]][1:3] == [
        "What to do", "What to expect"]
    house["alerts"] = []
    assert (_page(ph, "warnings"))["sections"][0]["card"]["big"] == "No warnings"
    assert _page(ph, f"warning/{ALERT['id']}", status=404)["message"] == "That warning is over"


def test_a_child_gets_the_forecast_but_no_radar_or_warning_text(hub, people, house):
    house["alerts"] = [ALERT, {**ALERT, "id": "w2", "event": "Tornado Warning", "level": "warning"}]
    ph = people["phones"]["Theo"]
    for tab, _ in TABS:
        page = _page(ph, tab)
        assert not [o for o in _opens(page) if o.startswith(("radar", "weather:warning"))]
        assert "Flood Watch" not in str(page) and "Weeks ahead" not in str(page) and "creek road" not in str(page)
    _page(ph, "warning/w2", status=403)


def test_a_forecast_that_does_not_answer_says_so(hub, people, house, monkeypatch):
    async def broken(lat, lon):
        raise httpx.ConnectTimeout("slow")

    monkeypatch.setattr(hub.forecasts, "forecast", broken)
    assert "didn't answer" in _page(people["phones"]["Dylan"], status=503)["message"]


def test_the_phones_page_does_not_grow(hub):
    fc = F.shape_forecast(_raw())
    assert len(fc["hourly"]) == 48 and len(fc["later"]) == 240 - 20 - 48


# ---------------------------------------------------------------- the radar to move

@pytest.fixture
def ahead(hub, sky, monkeypatch):  # noqa: F811
    """The model run of 22:00Z, seen at 23:25Z."""
    now = datetime(2026, 12, 23, 23, 25, tzinfo=timezone.utc)
    real = hub.forecasts.radar_ahead

    async def at_that_time(_now=None):
        return await real(now)

    monkeypatch.setattr(hub.forecasts, "radar_ahead", at_that_time)
    sky.run = sky.get(F.HRRR_RUN).mock(return_value=httpx.Response(
        200, json={"model_init_utc": "2026-12-23T22:00:00Z"}))
    sky.model = sky.get(url__regex=r".*hrrr::REFD-F\d{4}-\d{12}/.*").mock(return_value=httpx.Response(
        200, content=_picture((200, 0, 0, 255)), headers={"content-type": "image/png"}))
    return sky


def test_the_map_lists_the_past_and_the_hours_ahead(tablet, hub, ahead, monkeypatch):  # noqa: F811
    monkeypatch.setattr(hub.forecasts, "cached_home_alerts", lambda: [ALERT])
    m = tablet.client.get("/v1/wall/radar/map", headers=tablet.h).json()
    kinds = [f["kind"] for f in m["frames"]]
    assert kinds == ["past"] * 10 + ["now"] + ["ahead"] * 12
    ats = [f["at"] for f in m["frames"]]
    assert ats == sorted(ats) and m["frames"][11]["id"] == "f0090-202612232200"      # 23:30Z
    x, y = m["home"]
    lat, lon = R.place(x * 256, y * 256, 0)
    assert abs(lat - HOME[0]) < 0.001 and abs(lon - HOME[1]) < 0.001
    for dx, dy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):       # as far as the tablet lets a hand go, the hub still draws
        assert miles(HOME, R.place((x + dx * m["reach"]) * 256, (y + dy * m["reach"]) * 256, 0)) < R.REACH_MILES
    assert m["shapes"][0]["name"] == "Flood Watch" and abs(m["shapes"][0]["points"][0][0] - x) < 0.001


def test_a_picture_of_the_map_is_drawn_around_any_spot_near_the_house(tablet, hub, ahead):  # noqa: F811
    m = tablet.client.get("/v1/wall/radar/map", headers=tablet.h).json()

    def ask(frame, z=8, dx=0, w=640, h=400):
        x, y = (round(v * 256 * 2 ** z / m["snap"]) for v in m["home"])
        path = m["picture"].format(id=frame, z=z, x=x + dx, y=y, w=w, h=h)
        return tablet.client.get(path, headers=tablet.h)

    past, future = m["frames"][-13]["id"], m["frames"][-1]["id"]
    r = ask(past)
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"]
    im = Image.open(io.BytesIO(r.content))
    assert im.size == (640, 400)
    red, green, _ = im.getpixel((320, 200))
    assert green > red + 60         # rain where the house is: the tablet draws the house itself
    red, green, _ = Image.open(io.BytesIO(ask(future).content)).getpixel((320, 200))
    assert red > green + 60 and ahead.model.call_count
    reads = ahead.radar.call_count, ahead.map.call_count
    assert ask(past).content == r.content and (ahead.radar.call_count, ahead.map.call_count) == reads
    assert ask(past, dx=2).status_code == 200 and ask(past, z=6).status_code == 200
    for bad in (ask("202612231200"), ask("f0090-202001010000"), ask(past, z=11), ask(past, dx=4000), ask(past, w=650)):
        assert bad.status_code == 404


def test_the_map_works_without_the_hours_ahead(tablet, hub, ahead):  # noqa: F811
    ahead.run.mock(return_value=httpx.Response(503))
    m = tablet.client.get("/v1/wall/radar/map", headers=tablet.h).json()
    assert {f["kind"] for f in m["frames"]} == {"past", "now"} and "HRRR" not in m["credit"]


def test_a_child_never_gets_the_map(hub, people, ahead):
    kid = people["phones"]["Theo"]
    assert kid.client.get("/v1/wall/radar/map", headers=kid.h).status_code == 403
    assert kid.client.get("/v1/wall/radar/map/202612232320/8/1/1/640x400.jpg", headers=kid.h).status_code == 403


def test_an_old_model_run_gives_fewer_hours(hub):
    run = datetime(2026, 12, 23, 6, tzinfo=timezone.utc)
    assert len(F.hrrr_frames(run, run + timedelta(hours=1, minutes=10))) == 12
    assert len(F.hrrr_frames(run, run + timedelta(hours=16))) == 4
    assert F.hrrr_frames(run, run + timedelta(days=2)) == []


async def test_the_map_is_ready_before_it_is_opened_again(tablet, hub, ahead, monkeypatch):  # noqa: F811
    hub.db.execute("UPDATE devices SET last_seen_at=?", (time.time(),))
    monkeypatch.setattr(hub.wall_radar, "_sizes", lambda: [(740, 500)])
    assert await hub.wall_radar.warm() == 22        # nobody opened the map: only the tile's pictures
    hub.wall_radar._sizes_asked[(640, 400)] = time.monotonic()
    assert await hub.wall_radar.warm() == 23 and await hub.wall_radar.warm() == 0
