"""The kitchen's overview (plans, dinner and the week beside the house) and its standby page, through a day."""

from __future__ import annotations

from datetime import datetime

import pytest

from hub import wallscreens as ws
from hub.adapters.base import Unreachable

from .test_wall_family import RECIPE, _event
from .test_wall_screens import _tablet

DAY, NEXT = "2026-12-02", "2026-12-03"      # a Wednesday with school
pytestmark = pytest.mark.usefixtures("ordinary_day")
OVERVIEW = {"plans", "dinners", "week"}


def _events(kid, adult):
    return [_event(DAY, "Dentist", "09:30", "10:15", adult), _event(DAY, "Swim lesson", "16:00", "17:00", kid),
            _event(DAY, "Parent night", "19:00", "20:30", "Whole family", description="the alarm code"),
            _event(NEXT, "Field trip", "09:00", "14:00", kid)]


@pytest.fixture
def tablet(hub, home_client, people, monkeypatch):
    hub.config.hub.dry_run = False
    kid, adult = people["theo"]["name"], "Pat"
    hub.away = False

    async def calendar(days, tz):
        if hub.away:
            raise Unreachable("away")
        return {"events": _events(kid, adult)}

    async def week():
        if hub.away:
            raise Unreachable("away")
        return [{"date": DAY, "meal": "dinner", "title": "Chili", "slug": "chili", "total_time": "1 hour",
                 "image_url": "/v1/meals/image/r1"}, {"date": NEXT, "meal": "dinner", "title": "Leftovers"}]

    async def recipe(slug):
        return RECIPE

    async def nothing():
        raise Unreachable("away")

    for cfg, url in ((hub.config.family_board, "http://fcc.test"), (hub.config.mealie, "http://mealie.test")):
        cfg.enabled, cfg.url = True, url
    monkeypatch.setattr(hub.family_board, "calendar", calendar)
    monkeypatch.setattr(hub.mealie, "week", week)
    monkeypatch.setattr(hub.mealie, "recipe", recipe)
    monkeypatch.setattr(hub.forecasts, "home", nothing)
    monkeypatch.setattr(hub.wall, "mode", lambda: hub.house)
    hub.house = "home_day"
    hub.smart.chores[people["theo"]["id"]] = {"points": 3, "streak": 2, "items": [
        {"id": "a", "title": "Feed the cats", "done": False, "waiting": False}]}
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


def _screen(ph, app="0.9.13", query=""):
    return ph.client.get(f"/v1/wall/screen?app={app}{query}", headers=ph.h).json()["screen"]


def _tiles(hub, monkeypatch, ph, at, day=DAY, query=""):
    now = datetime.fromisoformat(f"{day}T{at}:00").replace(tzinfo=hub.policy.tz)
    monkeypatch.setattr(hub.policy, "now", lambda: now)
    hub.wall_tiles._last.clear()
    got = ph.client.get(f"/v1/wall/data?app=0.9.13{query}", headers=ph.h)
    return {k.split("@")[0]: v for k, v in got.json()["tiles"].items()}


def _cards(tiles):
    return {c["kind"]: c for c in tiles["day_board"]["board"]["cards"]}


def test_a_press_finds_the_whole_day_beside_the_house(tablet, hub, monkeypatch):
    layout = _screen(tablet)["layout"]
    assert OVERVIEW | {"clock", "coming_up", "floor"} == {t["tile"] for t in layout}
    floor = next(t for t in layout if t["tile"] == "floor")
    assert floor["h"] == 8 and all(t["x"] + t["w"] <= floor["x"] for t in layout if t is not floor), "at the side"
    got = _tiles(hub, monkeypatch, tablet, "12:30")
    assert {k: got[k]["open"] for k in OVERVIEW} == {"plans": "family:", "dinners": "meals:", "week": "calendar:"}
    plans = got["plans"]["family"]
    assert [e["title"] for e in plans["today"]["events"]] == ["Swim lesson", "Parent night"], "what is over is gone"
    assert plans["chores"][0]["items"] and got["dinners"]["family"]["today"]["dinner"]["open"] == "recipe:chili"
    assert len(got["week"]["family"]["calendar"]["days"]) == 7
    assert "alarm code" not in str(got), "an entry's own notes stay off the wall"


@pytest.mark.parametrize("mode", ["morning_rush", "dinner", "wind_down", "away"])
def test_the_overview_stays_through_every_mode(tablet, hub, mode):
    hub.house = mode
    now = _screen(tablet)
    assert OVERVIEW <= {t["tile"] for t in now["layout"]} and "moment_pages" not in now
    first = now["pages"][0]["name"]
    assert (first == "Get ready") == (mode == "morning_rush"), "the school lists are one page over, only then"


def test_todays_plans_turn_into_tomorrows_when_today_is_done(tablet, hub, monkeypatch):
    got = _tiles(hub, monkeypatch, tablet, "21:00")["plans"]
    assert got["title"] == "Tomorrow" and got["family"]["today"]["events"][0]["title"] == "Field trip"


def test_the_standby_page_starts_with_the_childrens_day(tablet, hub, monkeypatch, people):
    assert [t["tile"] for t in _screen(tablet)["idle"]["layout"]] == ["heads_up", "clock", "weather", "day_board"]
    got = _tiles(hub, monkeypatch, tablet, "07:20")
    board, cards = got["day_board"]["board"], _cards(got)
    assert board["title"] == "Good morning" and board["line"].startswith("Out the door at")
    kid = next(c for c in board["cards"] if c["title"] == people["theo"]["name"].split()[0])
    assert "School" in kid["line"] and [r["name"] for r in kid["rows"]] == ["Swim lesson", "1 job to do"]
    assert [r["name"] for r in cards["plans"]["rows"]] == ["Dentist", "Parent night"], "not the child's again"
    assert cards["dinner"]["line"] == "Chili" and len(board["cards"]) <= 4


def test_a_day_without_school_says_so(tablet, hub, monkeypatch):
    got = _tiles(hub, monkeypatch, tablet, "08:00", day="2026-12-05")
    assert "No school" in _cards(got)["person"]["line"]


def test_the_evening_is_dinner_tonight_bedtime_and_tomorrow(tablet, hub, monkeypatch):
    got = _tiles(hub, monkeypatch, tablet, "16:40")
    cards = _cards(got)
    assert got["day_board"]["board"]["title"] == "Good evening"
    assert list(cards)[0] == "dinner" and list(cards)[-1] == "tomorrow" and "person" not in cards
    assert cards["dinner"]["image"] == "/v1/meals/image/r1"
    assert [r["name"] for r in cards["plans"]["rows"]] == ["Swim lesson", "Parent night"]
    assert cards["tomorrow"]["line"] == "School" and cards["tomorrow"]["rows"][0]["name"] == "Field trip"
    late = _cards(_tiles(hub, monkeypatch, tablet, "19:40"))
    assert "dinner" not in late and "tomorrow" in late, "eaten: it makes room"


def test_bedtimes_come_in_order_with_whose_they_are(tablet, hub, monkeypatch):
    rows = [{"person_id": "b", "name": "Kim", "bedtime": "20:30", "label": "8:30 pm", "phase": "day"},
            {"person_id": "a", "name": "Alex", "bedtime": "19:30", "label": "7:30 pm", "phase": "day"},
            {"person_id": "c", "name": "Sam", "bedtime": "18:00", "label": "6 pm", "phase": "bedtime"}]
    monkeypatch.setattr("hub.kidbedtime.kids", lambda *_: rows)
    beds = _cards(_tiles(hub, monkeypatch, tablet, "18:30"))["bed"]["rows"]
    assert [(r["name"], r["time"]) for r in beds] == [("Alex", "7:30 pm"), ("Kim", "8:30 pm")]
    assert [r["who"][0]["name"] for r in beds] == ["Alex", "Kim"]


def test_the_board_stands_with_the_calendar_and_the_recipes_away(tablet, hub, monkeypatch):
    hub.away = True
    for at in ("07:20", "16:40"):
        got = _tiles(hub, monkeypatch, tablet, at)
        assert got["day_board"]["board"]["cards"], at
        assert "A free day" not in str(got["day_board"]), "not known isn't free"


def test_the_standby_page_can_be_looked_at_for_another_hour(tablet, hub, monkeypatch, people):
    phone = people["phones"]["Dylan"]
    got = _tiles(hub, monkeypatch, phone, "16:40", query="&id=kitchen--07")
    assert got["day_board"]["board"]["part"] == "morning"


def test_an_older_app_keeps_the_page_and_the_screensaver_it_can_draw(tablet):
    old = _screen(tablet, "0.9.12")
    assert [t["tile"] for t in old["layout"]] == ["clock", "coming_up", "floor"] and "before_day" not in old
    idle = {t["tile"] for t in old["idle"]["layout"]}
    assert "day_board" not in idle and "clock" in idle


def test_a_child_or_guest_sees_none_of_it(hub, monkeypatch, tablet):
    monkeypatch.setattr(hub.wall_family, "may", lambda s: False)
    got = _tiles(hub, monkeypatch, tablet, "16:40")
    for k in (*OVERVIEW, "day_board"):
        assert got[k].get("hide") and "family" not in got[k] and "board" not in got[k]


def test_a_screen_someone_changed_stays_and_may_have_its_own_moment_page(tablet, hub):
    mine = [{"tile": "clock", "x": 0, "y": 0, "w": 12, "h": 8}]
    hub.wall.save_screen("kitchen", {**ws.STARTERS["kitchen"], "layout": mine, "before_day": None, "moment_pages": {}})
    hub.house = "morning_rush"
    now = _screen(tablet)
    assert [t["tile"] for t in now["layout"]] == ["clock"] and now["pages"][0]["name"] != "Get ready"
    with pytest.raises(ws.WallError):
        ws.check_screen("x", {**ws.STARTERS["kitchen"], "moment_pages": ["family_day"]})


def _routine(kid):
    return [e for d in ("2026-12-21", "2026-12-22", "2026-12-23") for e in (
        _event(d, "Wake up", "06:00", "06:15", kid), _event(d, "Morning bus", "06:58", "07:10", kid),
        _event(d, "Afternoon bus home", "15:09", "15:30", kid), _event(d, f"{kid}'s bedtime", "19:45", "20:00", kid),
        _event(d, "Swim lesson", "16:00", "17:00", kid))]


@pytest.fixture
def routine(tablet, hub, people, monkeypatch):
    """A calendar that repeats the same school day for ever, holidays or not."""
    async def calendar(days, tz):
        return {"events": _routine(people["theo"]["name"].split()[0])}

    monkeypatch.setattr(hub.family_board, "calendar", calendar)
    hub.no_school = {"2026-12-22", "2026-12-23"}
    monkeypatch.setattr(hub.housemode, "school_day", lambda d: (d.isoformat() not in hub.no_school, "Winter break"))
    monkeypatch.setattr("hub.kidbedtime.kids", lambda *_: [
        {"person_id": people["theo"]["id"], "name": people["theo"]["name"].split()[0], "bedtime": "19:30",
         "label": "7:30 pm", "phase": "day"}])
    return tablet


def test_a_holiday_has_no_bus_and_no_getting_up(routine, hub, monkeypatch):
    got = _tiles(hub, monkeypatch, routine, "16:30", day="2026-12-21")
    tomorrow = _cards(got)["tomorrow"]
    assert tomorrow["line"] == "No school" and [r["name"] for r in tomorrow["rows"]] == ["Swim lesson"]
    got = _tiles(hub, monkeypatch, routine, "14:30", day="2026-12-22")
    assert [e["title"] for e in got["plans"]["family"]["today"]["events"]] == ["Swim lesson"]
    assert "bus" not in str(got["coming_up"]).lower() and "bus" not in str(got["day_board"]).lower()
    school = _tiles(hub, monkeypatch, routine, "14:30", day="2026-12-21")
    assert "bus" in str(school["plans"]).lower() and "bus" in str(school["coming_up"]).lower(), "a school day has it"


def test_the_week_says_what_is_special_about_a_day(routine, hub, monkeypatch):
    days = _tiles(hub, monkeypatch, routine, "18:00", day="2026-12-21")["week"]["family"]["calendar"]["days"]
    assert [[e["title"] for e in d["events"]] for d in days[:3]] == [[], ["Swim lesson"], ["Swim lesson"]]
    page = routine.client.get("/v1/wall/page?ref=calendar:", headers=routine.h).json()
    assert len(page["family"]["calendar"]["days"][1]["events"]) == 5, "the calendar itself has everything"


def test_one_bedtime_is_said_and_it_is_the_houses(routine, hub, monkeypatch):
    for at in ("07:20", "18:00"):
        got = _tiles(hub, monkeypatch, routine, at, day="2026-12-21")
        assert "7:45" not in str(got["day_board"]) and "7:45" not in str(got["plans"]), at
    assert "7:30 pm" in str(_cards(got)["bed"])
    monkeypatch.setattr("hub.kidbedtime.kids", lambda *_: [])
    got = _tiles(hub, monkeypatch, routine, "18:00", day="2026-12-21")
    assert "7:45 pm" in str(got["day_board"]), "none set on the hub: the calendar's stands"


def test_a_childs_own_page_says_the_same_as_the_overview(routine, hub, people, monkeypatch):
    _tiles(hub, monkeypatch, routine, "07:20", day="2026-12-21")
    page = routine.client.get(f"/v1/wall/page?ref=person:{people['theo']['id']}", headers=routine.h).json()
    days = {d["date"]: [e["title"] for e in d["events"]] for d in page["family"]["person"]["days"]}
    assert days["2026-12-21"] == ["Wake up", "Morning bus", "Afternoon bus home", "Swim lesson"]
    assert days["2026-12-22"] == ["Swim lesson"], "no bus in the holidays, and the bedtime is the hub's"
