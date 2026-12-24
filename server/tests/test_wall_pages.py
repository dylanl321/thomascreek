"""Subpages of the wall tablets: what a tile opens, and one thing in full (hub/wallpages)."""

from __future__ import annotations

import pytest

from hub.routes.home import shape_event
from hub.wallpages import TILE_OPENS, Ask, PageError, check
from hub.wallscreens import TILES

from .test_wall_screens import _tablet

pytestmark = pytest.mark.usefixtures("ordinary_day")


@pytest.fixture
def tablet(hub, home_client, people):
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


@pytest.fixture
def lamp(hub, monkeypatch):
    asked = []

    async def page(s, ident, ask):
        if ident == "gone":
            raise PageError(404, "not_found", "That lamp isn't in the house any more")
        if ident == "broken":
            raise RuntimeError("no")
        asked.append((ident, ask))
        return {"title": "Lamp", "sections": [{"line": "On"}]}

    monkeypatch.setitem(hub.wall_pages.kinds, "lamp", page)
    page.asked = asked
    return page


def _get(ph, ref, **q):
    return ph.client.get("/v1/wall/page", params={"ref": ref, **q}, headers=ph.h)


def test_a_page_comes_with_its_ref_and_what_was_asked(tablet, lamp):
    r = _get(tablet, "lamp:light.sofa:left", tab="history", range="7d")
    assert r.status_code == 200, r.text
    b = check(r.json())
    assert b["ref"] == "lamp:light.sofa:left" and b["refresh_s"] == 30 and b["hold_s"] == 0
    assert lamp.asked == [("light.sofa:left", Ask("history", "7d"))]


@pytest.mark.parametrize("ref,status", [("lamp:gone", 404), ("lamp:broken", 502), ("nothing:x", 404), ("page:1", 404),
                                        ("Lamp", 400), ("../x:1", 400)])
def test_what_cannot_be_opened_says_so_in_plain_words(tablet, lamp, ref, status):
    r = _get(tablet, ref)
    assert r.status_code == status and r.json()["message"]


def test_a_tile_offers_only_a_page_that_is_there_and_allowed(tablet, hub, lamp, monkeypatch):
    monkeypatch.setitem(TILE_OPENS, "clock", "lamp:light.sofa")
    monkeypatch.setitem(TILE_OPENS, "bins", "unheard_of:")
    layout = [{"tile": "clock", "x": 0, "y": 0, "w": 4, "h": 2}, {"tile": "bins", "x": 4, "y": 0, "w": 4, "h": 2}]
    hub.wall.save_screen("test", {"layout": layout, "idle": {"layout": layout[:1]}})
    hub.wall.assign(tablet.device_id, "test")
    body = tablet.client.get("/v1/wall/screen", headers=tablet.h).json()
    assert "lamp" in body["opens"] and "unheard_of" not in body["opens"]
    screen = body["screen"]
    assert [t.get("open") for t in screen["layout"]] == ["lamp:light.sofa", None]
    assert screen["idle"]["layout"][0]["open"] == "lamp:light.sofa"


def test_a_child_is_neither_offered_nor_given_a_grown_ups_page(hub, people, lamp, monkeypatch):
    def role(ph):
        return hub.db.person(hub.db.device(ph.device_id)["person_id"])["role"]

    child = next(p for p in people["phones"].values() if role(p) == "child")
    subject = hub.subject_for(hub.db.device(child.device_id), True)
    r = _get(child, "lamp:x")
    assert r.status_code == 403 and "grown-ups" in r.json()["message"]
    assert not hub.wall_pages.may_open(subject, "lamp:x")
    # Nor is it told which one changed.
    told = {"type": "wall_page", "data": {"ref": "lamp:x"}}
    assert shape_event(hub, subject, told) is None
    assert shape_event(hub, hub.subject_for(hub.db.device(people["phones"]["Dylan"].device_id), True), told) == told


    # A module that says so opens it for them.
    monkeypatch.setattr(hub.wall_pages, "children", {"lamp"})
    assert _get(child, "lamp:x").status_code == 200 and hub.wall_pages.may_open(subject, "lamp:x")


def test_what_a_child_may_open_is_named_one_by_one(hub):
    # A new page is for the grown-ups until somebody has checked what a child would see on it.
    assert hub.wall_pages.children == {"page", "screen", "ask", "device", "room", "devices", "weather"}
    assert hub.wall_pages.children == {"page", "screen", "ask", "notes"}
    assert hub.wall_pages.children == {"page", "screen", "ask", "kid_day", "kid_stars"}


def test_every_tile_that_opens_something_is_a_tile_or_on_its_way():
    assert set(TILE_OPENS) - {"timers", "notes"} <= set(TILES)


@pytest.mark.parametrize("bad", [
    {"card": {}, "chart": {"from": 0, "to": 1}}, {}, {"controls": [{"kind": "knob", "id": "x"}]},
    {"chart": {"from": 5, "to": 5}},
    {"chart": {"from": 0, "to": 9, "series": [{"name": "a", "points": [[2, 1], [1, 1]]}]}},
    {"chart": {"from": 0, "to": 9, "series": [{"name": "a", "kind": "band", "points": [[1, 1]]}]}},
    {"picture": {"path": "https://x/y.jpg", "w": 1, "h": 1}}])
def test_the_check_finds_what_the_app_could_not_draw(bad):
    with pytest.raises((ValueError, KeyError)):
        check({"title": "T", "sections": [bad]})
