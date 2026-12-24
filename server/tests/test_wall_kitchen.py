"""The kitchen tablet: tonight's dinner, the recipe to cook from, and the view that comes with the oven."""

from __future__ import annotations

import pytest

from .test_kitchen import UPPER, oven
from .test_wall_cards import _at, _show
from .test_wall_screens import _tablet

RECIPE = {"title": "Lasagna", "servings": "6", "total_time": "1 hour 30 minutes",
          "ingredients": ["12 noodles", "", "1 jar of sauce"],
          "steps": ["Heat  the oven to 375.", "", "Bake 45 minutes."]}


class _Mealie:
    enabled = True

    def __init__(self):
        self.recipes = {"lasagna": RECIPE}

    async def recipe(self, slug):
        return self.recipes[slug]


@pytest.fixture
def tablet(hub, home_client, people, monkeypatch):
    monkeypatch.setattr(hub, "mealie", _Mealie())
    monkeypatch.setattr(hub.housemode, "wall_for", lambda room, screens, own=None: {"screen": own, "light": None})
    hub.home.dinner = {"title": "Lasagna", "slug": "lasagna"}
    hub.home.states[UPPER] = oven(UPPER)
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


STEPS, PARTS = {"tile": "recipe"}, {"tile": "recipe", "params": {"part": "ingredients"}}


def test_tonight_says_when_to_start(tablet, hub, monkeypatch):
    _at(hub, monkeypatch, "2026-12-01T15:00:00")
    card = _show(hub, tablet, {"tile": "tonight"})["tonight"]["card"]
    assert card["big"] == "Lasagna" and card["sub"] == "At 6:15 pm · takes 1 h 30, so start by 4:45 pm"
    _at(hub, monkeypatch, "2026-12-01T17:00:00")
    hub.wall_tiles._last.clear()
    assert _show(hub, tablet, {"tile": "tonight"})["tonight"]["card"]["sub"] == "At 6:15 pm · takes 1 h 30"
    hub.home.dinner = {"title": "Pizza from Sal's", "slug": None}
    assert _show(hub, tablet, {"tile": "tonight"})["tonight"]["card"]["sub"] == "At 6:15 pm"
    hub.home.dinner = None
    assert _show(hub, tablet, {"tile": "tonight"})["tonight"]["line"] == "Nothing planned for tonight"


def test_the_recipe_is_there_to_cook_from(tablet, hub):
    steps = _show(hub, tablet, STEPS)["recipe"]
    assert steps["title"] == "Lasagna" and steps["card"]["text"] == "1. Heat the oven to 375.\n\n2. Bake 45 minutes."
    parts = _show(hub, tablet, PARTS)["recipe"]
    assert parts["line"] == "For 6" and [r["name"] for r in parts["card"]["rows"]] == ["12 noodles", "1 jar of sauce"]
    assert steps["open"] == parts["open"] == "recipe:lasagna", "a tap opens the whole recipe"
    hub.home.dinner = {"title": "Leftovers", "slug": None}
    assert "open" not in _show(hub, tablet, STEPS)["recipe"]
    assert _show(hub, tablet, STEPS)["recipe"]["line"] == "No recipe with tonight's dinner"


def test_an_evening_with_nothing_planned_offers_ideas(tablet, hub, monkeypatch):
    _at(hub, monkeypatch, "2026-12-01T15:00:00")
    hub.home.dinner = None
    hub.smart.dinner_ideas = {"day": "2026-12-01", "items": [{"title": "Lasagna", "slug": "lasagna"},
                                                             {"title": "Tacos", "slug": "tacos"}]}
    rows = _show(hub, tablet, {"tile": "tonight"})["tonight"]["card"]["rows"]
    assert [(r["name"], r["open"]) for r in rows] == [("Lasagna", "recipe:lasagna"), ("Tacos", "recipe:tacos")]
    steps = _show(hub, tablet, STEPS)["recipe"]
    assert steps["title"] == "An idea for tonight: Lasagna" and steps["open"] == "recipe:lasagna"
    assert _show(hub, tablet, PARTS)["recipe"]["card"]["rows"][0]["name"] == "12 noodles"
    hub.home.dinner = {"title": "Pizza from Sal's", "slug": None}
    assert _show(hub, tablet, STEPS)["recipe"]["line"] == "No recipe with tonight's dinner", "a plan ends the ideas"
    hub.home.dinner = None
    hub.smart.dinner_ideas["day"] = "2026-11-30"
    assert _show(hub, tablet, {"tile": "tonight"})["tonight"]["line"] == "Nothing planned for tonight", "yesterday's"


async def test_a_dessert_is_no_idea_for_dinner(tablet, hub, monkeypatch):
    async def recipes(per_page):
        return {"items": [{"title": "Sugar cookies", "slug": "sugar-cookies", "sections": ["Desserts"]},
                          {"title": "Lasagna", "slug": "lasagna", "sections": ["Mains"]},
                          {"title": "Tacos", "slug": "tacos", "sections": []}]}

    monkeypatch.setattr(hub.mealie, "recipes", recipes, raising=False)
    hub.home.dinner = None
    await hub.smart._refresh_dinner()
    assert {i["slug"] for i in hub.smart.dinner_ideas["items"]} == {"lasagna", "tacos"}


def test_the_oven_brings_the_recipe_up_around_dinner_only(tablet, hub, monkeypatch):
    def shown():
        r = tablet.client.get("/v1/wall/screen", headers=tablet.h)
        return r.json()["screen"]["id"]

    _at(hub, monkeypatch, "2026-12-01T17:00:00")
    assert shown() == "kitchen"
    hub.home.states[UPPER] = oven(UPPER, "Bake", current=200, target=375)
    assert shown() == "kitchen_cooking"
    picked = tablet.client.get("/v1/wall/screen", headers=tablet.h).json()["picked"]
    assert picked["why"] == "Tonight: Lasagna" and picked["by"] == "activity"
    data = tablet.client.get("/v1/wall/data", headers=tablet.h).json()["tiles"]
    assert {k.split("@")[0] for k in data} >= {"ovens", "recipe", "timers", "shopping", "ask"}
    hub.home.states[UPPER] = oven(UPPER, "unavailable")
    assert shown() == "kitchen_cooking", "it dropped out for a moment"
    hub.wall_activity._was_on.clear()
    assert shown() == "kitchen"
    hub.home.states[UPPER] = oven(UPPER, "Bake", current=200, target=375)
    _at(hub, monkeypatch, "2026-12-01T10:00:00")
    assert shown() == "kitchen", "a cake in the morning isn't tonight's dinner"
    _at(hub, monkeypatch, "2026-12-01T17:00:00")
    hub.home.dinner = {"title": "Leftovers", "slug": None}
    assert shown() == "kitchen", "nothing to cook from"
