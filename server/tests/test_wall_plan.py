"""The tablets' calm main page: the time, the house, one line when it matters, and what an older app gets instead."""

from __future__ import annotations

from typing import Any

import pytest

from hub import wallscreens as ws

from .test_wall_cards import _at, _show
from .test_wall_kitchen import _Mealie
from .test_wall_screens import _tablet

MAIN = ("kitchen", "basement", "master", "master_upright", "default")


class _Board:
    enabled = True

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def calendar(self, days, tz):
        return {"events": self.events}


@pytest.fixture
def tablet(hub, home_client, people, monkeypatch):
    monkeypatch.setattr(hub, "mealie", _Mealie())
    monkeypatch.setattr(hub, "family_board", _Board())
    monkeypatch.setattr(hub.housemode, "wall_for", lambda room, screens, own=None: {"screen": own, "light": None})
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


def _line(hub, tablet):
    hub.wall_tiles._last.clear()
    got = _show(hub, tablet, {"tile": "coming_up"})["coming_up"]
    assert len(got["card"]["rows"]) == (0 if got.get("hide") else 1), "one thing at a time"
    return None if got.get("hide") else got["card"]["rows"][0]


def test_dinner_is_said_only_when_it_is_nearly_time(tablet, hub, monkeypatch):
    hub.home.dinner = {"title": "Lasagna", "slug": "lasagna"}
    _at(hub, monkeypatch, "2026-12-01T13:00:00")
    assert _line(hub, tablet) is None
    _at(hub, monkeypatch, "2026-12-01T16:00:00")
    row = _line(hub, tablet)
    assert (row["name"], row["open"]) == ("Start dinner at 4:45 pm: Lasagna", "recipe:lasagna")
    _at(hub, monkeypatch, "2026-12-01T17:30:00")
    assert _line(hub, tablet)["name"] == "Lasagna at 6:15 pm"
    _at(hub, monkeypatch, "2026-12-01T18:30:00")
    assert _line(hub, tablet) is None


def test_an_event_is_said_when_it_is_close(tablet, hub, monkeypatch):
    hub.home.dinner = None
    hub.family_board.events = [{"title": "Practice", "start": "2026-12-01T09:00:00"},
                               {"title": "Movie night", "start": "2026-12-01T19:00:00"}]
    _at(hub, monkeypatch, "2026-12-01T15:00:00")
    assert _line(hub, tablet) is None
    _at(hub, monkeypatch, "2026-12-01T18:00:00")
    assert _line(hub, tablet) == {"name": "Movie night at 7 pm", "open": "calendar:"}


def test_a_timer_beats_dinner(tablet, hub, monkeypatch):
    hub.home.dinner = {"title": "Lasagna", "slug": "lasagna"}
    hub.wall_timers.run(hub.subject_for(hub.db.device(tablet.device_id), True), "timer.start", None,
                        {"minutes": 10, "title": "Pasta"})
    row = _line(hub, tablet)
    assert row["name"] == "Pasta" and row["at"] and row["open"] == "timers:"


def test_a_door_left_open_is_said_before_dinner(tablet, hub, monkeypatch):
    hub.home.dinner = {"title": "Lasagna", "slug": "lasagna"}
    _at(hub, monkeypatch, "2026-12-01T16:00:00")
    monkeypatch.setattr(hub.wall_tiles.cards, "heads_up", lambda s, t: {"card": {"rows": [
        {"name": "Garage is open", "tone": "warn", "open": "devices:"}]}})
    assert _line(hub, tablet) == {"name": "Garage is open", "tone": "warn", "open": "devices:"}


def test_a_calendar_that_does_not_answer_says_nothing(tablet, hub, monkeypatch):
    _at(hub, monkeypatch, "2026-12-01T15:00:00")
    hub.home.dinner = None

    async def down(days, tz):
        raise RuntimeError("down")

    monkeypatch.setattr(hub.family_board, "calendar", down)
    assert _line(hub, tablet) is None


@pytest.mark.parametrize("sid", MAIN)
def test_no_page_holds_more_than_four_things(sid):
    screen = ws.STARTERS[sid]
    for page in (screen, *screen["pages"]):
        # The kitchen's overview is asked for as one page with all of the day on it, beside the house.
        most = 6 if sid == "kitchen" and page is screen else 4
        assert len(page["layout"]) <= most, page.get("name")


@pytest.mark.parametrize("sid", MAIN)
def test_an_older_app_keeps_the_main_page_it_can_draw(sid, tablet, people):
    dylan = people["phones"]["Dylan"]
    old = ws.STARTERS[sid]["before"]
    assert not {t["tile"] for t in ws.check_screen("x", {**ws.STARTERS[sid], "layout": old})["layout"]} & \
        set(ws.PLAN_TILES)
    body = dylan.client.get(f"/v1/wall/screen?id={sid}", headers=dylan.h).json()["screen"]
    assert {"floor", "coming_up"} <= {t["tile"] for t in body["layout"]} and "before" not in body


def test_the_main_page_follows_the_apps_version(tablet):
    def tiles(app):
        screen = tablet.client.get(f"/v1/wall/screen?app={app}", headers=tablet.h).json()["screen"]
        assert "before" not in screen
        return {t["tile"] for t in screen["layout"]}

    assert "floor" in tiles("0.9.0")
    assert "floor" not in tiles("0.8.2") and "room" in tiles("0.8.2")


def test_a_screen_someone_changed_stays_as_they_left_it(tablet, hub):
    mine = [{"tile": "clock", "x": 0, "y": 0, "w": 12, "h": 8}]
    hub.wall.save_screen("kitchen", {**ws.STARTERS["kitchen"], "layout": mine})
    for app in ("0.8.2", "0.9.0"):
        got = tablet.client.get(f"/v1/wall/screen?app={app}", headers=tablet.h).json()["screen"]["layout"]
        assert [t["tile"] for t in got] == ["clock"]


def _house_page(hub):
    """A tablet with the house as its first page, which the house's moments may swap (the kitchen's overview stays)."""
    hub.wall.save_screen("kitchen", {**ws.STARTERS["default"], "room": "Kitchen", "moments": {}, "moment_pages": {}})


def test_at_dinner_the_house_stays_with_dinner_beside_it(tablet, hub, monkeypatch):
    _house_page(hub)
    monkeypatch.setattr(hub.housemode, "wall_for", lambda room, screens, own=None: {"screen": "dinner", "light": None})

    def screen(app):
        return tablet.client.get(f"/v1/wall/screen?app={app}", headers=tablet.h).json()["screen"]

    own, now = ws.STARTERS["default"], screen("0.9.0")
    assert (now["id"], now["home_screen"]) == ("dinner", "kitchen")
    assert [t["tile"] for t in now["layout"]] == ["clock", "dinner", "chores", "floor"]
    where = {t["tile"]: [t[k] for k in "xywh"] for t in now["layout"]}
    assert all(where[t["tile"]] == [t[k] for k in "xywh"] for t in own["layout"] if t["tile"] in where), \
        "the clock and the house don't move"
    assert [p["name"] for p in now["pages"]] == [p["name"] for p in own["pages"]], "Cook is still one touch away"
    before = [t["tile"] for t in screen("0.8.2")["layout"]]
    assert "floor" not in before and before.count("dinner") == 1, "an older app says dinner once"


def test_a_school_morning_is_two_lists_and_the_time_left(tablet, hub, monkeypatch):
    _house_page(hub)
    monkeypatch.setattr(hub.housemode, "wall_for",
                        lambda room, screens, own=None: {"screen": "family_day", "light": None})

    def screen(app):
        return tablet.client.get(f"/v1/wall/screen?app={app}", headers=tablet.h).json()["screen"]

    now, own = screen("0.9.0"), ws.STARTERS["default"]
    assert [t["tile"] for t in now["layout"]] == ["clock", "countdown", "chores", "chores"]
    assert own["layout"][0].items() <= now["layout"][0].items(), "the clock stays where it is on the main page"
    assert len({t["params"]["person"] for t in now["layout"][2:]}) == 2
    assert [p["name"] for p in now["pages"]] == [p["name"] for p in own["pages"]], "the rest is a touch away"
    assert {"weather", "today"} <= {t["tile"] for t in screen("0.8.2")["layout"]}


def test_wind_down_is_the_time_left_and_the_next_childs_steps():
    screen = ws.STARTERS["wind_down"]
    assert [t["tile"] for t in screen["layout"]] == ["clock", "countdown", "chores", "scenes"]
    assert screen["layout"][0] == ws.STARTERS["default"]["layout"][0], "the clock stays where it always is"
    assert "now_playing" in {t["tile"] for t in screen["before"]}
