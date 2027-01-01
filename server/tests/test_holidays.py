"""The Christmas season: one switch, two dates, and nothing deleted (hub/holidays.py)."""

from __future__ import annotations

import re
from datetime import date, datetime

import pytest

from hub import ambient_scenes, tvpicks, wallidle
from hub.holidays import HolidayError
from hub.routes import connections_web

from tests.test_tree_lights import tree  # noqa: F401  the fixture
from tests.test_tv_downloads import _sign_in


@pytest.fixture
def clock(hub, monkeypatch):
    """Set the house's day: clock(2027, 1, 1)."""
    hub.holidays.always = None
    real = hub.policy.now

    def go(y, m, d):
        monkeypatch.setattr(hub.policy, "now", lambda: real().replace(year=y, month=m, day=d, hour=12))

    return go


def test_the_dates_decide_every_year(hub, clock):
    hol = hub.holidays
    for day, on in ((date(2026, 10, 31), False), (date(2026, 11, 1), True), (date(2026, 12, 31), True),
                    (date(2027, 1, 1), False), (date(2027, 11, 1), True), (date(2028, 1, 1), False)):
        assert hol.on(day) is on, day
    clock(2027, 1, 1)
    assert hol.status() == {"on": False, "by": "dates", "changes": "2027-11-01", "start": "11-01", "end": "12-31"}


def test_a_button_lasts_until_the_next_date(hub, clock):
    hol = hub.holidays
    clock(2027, 10, 20)
    hol.show(True)
    assert hol.status() == {"on": True, "by": "button", "changes": "2028-01-01", "start": "11-01", "end": "12-31"}
    assert hol.on(date(2027, 11, 5)) and not hol.on(date(2028, 1, 1))
    clock(2027, 12, 20)
    hol.show(False)
    assert not hol.on() and hol.status()["changes"] == "2028-11-01"
    assert hol.on(date(2028, 11, 1)), "hidden this year must not hide next year"
    hol.show(None)
    assert hol.on() and hol.status()["by"] == "dates"


def test_dates_can_run_into_january_and_are_checked(hub, clock):
    clock(2027, 1, 5)
    hub.holidays.dates("2026-11-25", "01-06")
    assert hub.holidays.on() and not hub.holidays.on(date(2027, 1, 7)) and not hub.holidays.on(date(2027, 11, 24))
    for bad in (("", "01-06"), ("13-01", "01-06"), ("12-01", "12-01")):
        with pytest.raises(HolidayError):
            hub.holidays.dates(*bad)
    assert hub.holidays.settings()["start"] == "11-25"


def _home(ph):
    r = ph.client.get("/v1/home", headers=ph.h)
    assert r.status_code == 200, r.text
    return r.json()


def _apps(ph):
    return set(re.findall(r'"id": ?"([a-z0-9-]+)"', ph.client.get("/v1/apps", headers=ph.h).text))


def test_the_phones_lose_the_tree_and_the_show_and_get_them_back(hub, people, clock, tree):  # noqa: F811
    hub.config.show_player.enabled, hub.config.show_player.url = True, "http://show.test"
    hub.show_player.last_error = "cannot reach Holiday lights: ConnectError"
    ph = people["phones"]["Avery"]
    clock(2026, 12, 20)
    assert _home(ph)["seasonal"]["holiday_lights"] and not _home(ph)["features"]["tree"]["hidden"]
    assert {"tree", "holiday"} <= _apps(ph)
    assert ph.client.get("/v1/tree", headers=ph.h).status_code == 200

    clock(2027, 1, 1)
    home = _home(ph)
    assert not home["seasonal"]["holiday_lights"] and home["features"]["tree"]["hidden"]
    assert not {"tree", "holiday", "controllers"} & _apps(ph)
    me = ph.client.get("/v1/me", headers=ph.h).json()
    assert not [c for c in me["capabilities"] if c.startswith("holiday.")]
    for path in ("/v1/tree", "/v1/lights/status"):
        r = ph.client.get(path, headers=ph.h)
        assert r.status_code == 404 and r.json()["error"] == "out_of_season"
    # Boxes in the attic are not a fault, and their set-up is still there.
    assert not [s for s in hub.health() if s["id"] in ("show_player", "tree_lights") and s["enabled"]]
    assert "holiday" not in {c["id"] for c in ph.client.get("/v1/alerts", headers=ph.h).json()["categories"]}

    clock(2027, 11, 1)
    assert {"tree", "holiday"} <= _apps(ph) and hub.show_player.enabled
    assert ph.client.get("/v1/tree", headers=ph.h).status_code == 200


def test_a_wall_tablet_keeps_its_saved_tree_tile_for_next_year(hub, people, clock):
    ph = people["phones"]["Avery"]
    grown = hub.subject_for(hub.db.device(ph.device_id), True)
    grown.role = "admin"  # may look at any screen by its id
    grid = {"id": "den", "name": "Den", "layout": [{"tile": "clock", "x": 0, "y": 0, "w": 4, "h": 3},
                                                   {"tile": "tree", "x": 4, "y": 0, "w": 4, "h": 3}]}
    hub.wall.save_screen("den", grid)

    def shown():
        return {t["tile"] for t in hub.wall.body(grown, ph.device_id, "den")["screen"]["layout"]}

    clock(2026, 12, 20)
    assert "tree" in shown()
    clock(2027, 1, 1)
    assert "tree" not in shown()
    assert "tree" in {t["tile"] for t in hub.wall.screens()["den"]["layout"]}


def test_christmas_scenes_leave_ambiance_and_are_kept(hub, clock):
    def scene(vid, title):
        return {"id": vid, "title": title, "duration_s": 7200}

    scenes = hub.ambient.scenes
    saved = scenes._saved()
    saved["suggested"] = {"holiday-cabin": {"at": 1, "items": [scene("aaaaaaaaaaa", "Cabin jazz")]},
                          "fireplace": {"at": 1, "items": [scene("bbbbbbbbbbb", "Christmas Fireplace"),
                                                           scene("ccccccccccc", "Crackling fire")]}}
    saved["ai"] = {"by": "ai", "shelves": [{"id": "ai-x", "title": "Christmas by the fire", "query": "fire", "items": [
        scene("ddddddddddd", "Fire")]}]}
    scenes._store(saved)
    favorites = [scene("eeeeeeeeeee", "Santa's workshop"), scene("fffffffffff", "Rain")]
    hub.db.kv_set(ambient_scenes.KV_FAVS, {"p": favorites})

    def ids(moment):
        return {i["id"] for c in scenes.page(None, False, False, moment, owner="p")["categories"] for i in c["items"]}

    clock(2026, 12, 20)
    everything = {ch * 11 for ch in "abcdef"}
    assert ids(hub.policy.now()) == everything
    clock(2027, 1, 1)
    assert ids(hub.policy.now()) == {"c" * 11, "f" * 11}
    assert "christmas" not in {i["id"] for i in hub.ambient.library()["items"]}
    clock(2027, 12, 1)
    assert ids(hub.policy.now()) == everything


def test_the_film_row_and_the_decorated_house_follow_the_switch():
    assert tvpicks.season_of(date(2027, 12, 5)) == "holiday" and tvpicks.season_of(date(2027, 12, 5), False) is None
    day = datetime(2027, 12, 5)
    assert wallidle.season(day) == "christmas" and wallidle.season(day, False) == "winter"


def test_the_hub_page_shows_hides_and_keeps_the_dates(hub, people, home_client, clock):
    _sign_in(home_client, people)
    clock(2027, 1, 1)
    page = home_client.get("/admin/holidays").text
    assert "Christmas is put away" in page and "November 1, 2027" in page and "Show now" in page
    csrf = re.search(r"name=csrf value=([0-9a-f]+)", page)[1]
    assert home_client.post("/admin/holidays", data={"do": "show"}).status_code in (400, 401, 403)
    assert not hub.holidays.on(), "a form without the session's token changes nothing"
    heard = []
    hub.bus.publish = lambda ev, **_k: heard.append(ev["type"])
    page = home_client.post("/admin/holidays", data={"csrf": csrf, "do": "show"}).text
    assert hub.holidays.on() and "Christmas is showing" in page and "Hide now" in page
    assert {"me", "snapshot", "wall_screen"} <= set(heard)
    home_client.post("/admin/holidays", data={"csrf": csrf, "do": "dates", "start": "2027-11-20", "end": "2027-12-28"})
    assert hub.holidays.settings()["start"] == "11-20" and not hub.holidays.on()
    assert "Pick a day" in home_client.post("/admin/holidays", data={"csrf": csrf, "do": "dates", "end": "x"}).text


def test_the_missing_show_key_nags_only_in_season(hub, people, home_client, clock):
    hub.config.show_player.enabled = True
    show = next(c for c in connections_web.CARDS if c.id == "show_player")
    clock(2027, 1, 1)
    assert connections_web.card_state(hub, show, {})["state"] == "optional"
    _sign_in(home_client, people)
    assert "Show player app token" in home_client.get("/admin/holidays").text, "next year's list still has it"
    clock(2027, 12, 1)
    assert connections_web.card_state(hub, show, {})["state"] == "wanted"
