"""Photo to draft (board, shopping, recipe) and Plan our dinners (hub/familyread.py). Nothing here saves to the
family's board, plan or list: drafts are checked, and the save route runs against a fake Mealie."""

from __future__ import annotations

import base64
import json
from datetime import date, datetime, timedelta

import pytest

from hub import familyread
from hub.brain.models import Completion, user_content
from tests.test_kitchen import FakeMealie

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 200


class Fake:
    """Answers each call with the next JSON; keeps what it was asked."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[dict] = []

    async def complete(self, **kw):
        self.calls.append(kw)
        a = self.answers.pop(0) if self.answers else {"picks": [], "unsure": False}
        return Completion(text=json.dumps(a), model=kw["model"], tokens_in=1500, tokens_out=300)


@pytest.fixture
def ai(hub):
    hub.vault.set("anthropic.api_key", "sk-ant-test")
    familyread._reads.clear()

    def use(*answers):
        fake = Fake(*answers)
        hub.brain.router.provider = fake
        return fake
    hub.use_ai = use  # type: ignore[attr-defined]
    return hub


def _today(hub) -> date:
    return hub.policy.now().date()


def _flyer(hub) -> dict:
    d = _today(hub) + timedelta(days=5)
    return {"kind": "board", "summary": "School December newsletter",
            "events": [{"title": "Winter concert", "date": d.isoformat(), "end_date": "", "time": "18:30",
                        "kind": "activity", "people": ["theo"], "notes": "Wear white"},
                       {"title": "Made-up year", "date": "2031-01-01", "end_date": "", "time": "", "kind": "alert",
                        "people": [], "notes": ""},
                       {"title": "Field trip forms due", "date": d.isoformat(), "end_date": "", "time": "25:00",
                        "kind": "alert", "people": ["Somebody Else"], "notes": ""}],
            "chores": [{"title": "Feed the cat", "people": ["Theo"], "repeat": "weekly",
                        "weekdays": ["monday", "funday"], "points": 5, "notes": ""}],
            "shopping": ["2 gal milk", "2 GAL MILK", "eggs"], "recipe": None, "unsure_words": ["Wnter"],
            "unsure": False}


def _post(client, who, body):
    return client.post("/v1/family/read", json=body, headers=who.h)


def test_user_content_puts_the_picture_first():
    assert user_content("hi", None) == "hi"
    c = user_content("hi", [("image/jpeg", b"abc")])
    assert c[0]["type"] == "image" and c[0]["source"]["data"] == base64.b64encode(b"abc").decode()
    assert c[-1] == {"type": "text", "text": "hi"}


def test_a_flyer_becomes_a_checked_draft_and_nothing_is_saved(ai, people, home_client):
    fake = ai.use_ai(_flyer(ai))
    dylan = people["phones"]["Dylan"]
    r = _post(home_client, dylan, {"image": base64.b64encode(JPEG).decode(), "text": "Winter concert", "hint": "board"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["by"] == "ai" and d["kind"] == "mixed" and d["may"]["events"]
    assert {"Dylan", "Theo"} <= set(d["family"])
    # The picture went to the model once, with the phone's text and the family's names.
    call = fake.calls[0]
    assert call["images"] == [("image/jpeg", JPEG)]
    assert "Theo" in call["prompt"] and "Winter concert" in call["prompt"]
    # Bad dates, times and unknown people are dropped, not guessed.
    titles = [e["title"] for e in d["events"]]
    assert titles == ["Winter concert", "Field trip forms due"]
    assert d["events"][0]["people"] == ["Theo"] and d["events"][0]["time"] == "18:30"
    assert "time" not in d["events"][1] and d["events"][1]["people"] == []
    assert d["chores"] == [{"title": "Feed the cat", "repeat": "weekly", "people": ["Theo"], "weekdays": ["monday"],
                            "points": 5}]
    assert d["shopping"] == ["2 gal milk", "eggs"]
    # The run is costed under its own job; the picture and its words are not in the log.
    run = ai.db.one("SELECT * FROM ai_runs WHERE job=?", [familyread.JOB])
    assert run and run["cost_usd"] > 0 and "Winter" not in (run["input_summary"] or "")
    assert not ai.db.one("SELECT * FROM activity WHERE action LIKE 'family.item%'")


def test_a_child_gets_only_the_shopping_part(ai, people, home_client):
    ai.use_ai(_flyer(ai))
    theo = people["phones"]["Theo"]
    d = _post(home_client, theo, {"image": base64.b64encode(JPEG).decode(), "hint": "auto"}).json()
    assert d["events"] == [] and d["chores"] == [] and d["recipe"] is None
    assert d["shopping"] == ["2 gal milk", "eggs"] and d["kind"] == "shopping"


def test_without_the_model_the_phones_text_still_gives_a_draft(hub, people, home_client):
    dylan = people["phones"]["Dylan"]
    nxt = _today(hub) + timedelta(days=3)
    text = f"- Pajama day {nxt.month}/{nxt.day}\n• Concert {nxt.strftime('%b')} {nxt.day} 6:30 pm\nClean room"
    r = _post(home_client, dylan, {"image": base64.b64encode(JPEG).decode(), "text": text, "hint": "board"})
    d = r.json()
    assert d["by"] == "plain" and "No Claude key" in d["note"]
    assert [e["title"] for e in d["events"]] == ["Pajama day", "Concert"]
    assert d["events"][1]["time"] == "18:30" and d["events"][0]["date"] == nxt.isoformat()
    assert d["chores"][0]["title"] == "Clean room"
    shop = _post(home_client, dylan, {"text": "milk\n[ ] eggs\nmilk", "hint": "shopping"}).json()
    assert shop["shopping"] == ["milk", "eggs"]
    rec = _post(home_client, dylan, {"text": "Toast\nIngredients\n1 slice bread\nDirections\n1. Toast it.",
                                     "hint": "recipe"}).json()
    assert rec["recipe"]["title"] == "Toast" and rec["kind"] == "recipe"


def test_a_recipe_page_becomes_a_recipe_draft(ai, people, home_client):
    ai.use_ai({"kind": "recipe", "summary": "Lemon chicken", "events": [], "chores": [], "shopping": ["chicken"],
               "recipe": {"title": "Lemon chicken", "description": "", "servings": "4", "prep_time": "10 min",
                          "cook_time": "25 min", "total_time": "35 min", "ingredients": ["4 chicken thighs", "1 lemon"],
                          "steps": ["Preheat the oven to 425°F.", "Roast 25 minutes."], "tags": ["chicken", "quick"]},
               "unsure_words": [], "unsure": False})
    d = _post(home_client, people["phones"]["Dylan"],
              {"image": base64.b64encode(JPEG).decode(), "hint": "recipe"}).json()
    assert d["recipe"]["title"] == "Lemon chicken" and d["recipe"]["servings"] == "4"
    assert d["recipe"]["oven"]["temp"] == 425 and "description" not in d["recipe"]


def test_bad_pictures_and_the_hourly_limit(ai, people, home_client, monkeypatch):
    dylan = people["phones"]["Dylan"]
    assert _post(home_client, dylan, {"image": "not base64!!"}).status_code == 400
    assert _post(home_client, dylan, {"image": "QUJD", "media_type": "image/tiff"}).status_code == 400
    assert _post(home_client, dylan, {}).status_code == 400
    assert _post(home_client, dylan, {"text": "x", "hint": "nope"}).status_code == 400
    monkeypatch.setattr(familyread, "MAX_IMAGE_BYTES", 10)
    assert _post(home_client, dylan, {"image": base64.b64encode(JPEG).decode()}).status_code == 413
    monkeypatch.setattr(familyread, "MAX_IMAGE_BYTES", 5_000_000)
    monkeypatch.setattr(familyread, "READS_PER_HOUR", 1)
    fake = ai.use_ai(_flyer(ai), _flyer(ai))
    body = {"image": base64.b64encode(JPEG).decode(), "text": "milk", "hint": "shopping"}
    assert _post(home_client, dylan, body).json()["by"] == "ai"
    assert _post(home_client, dylan, body).json()["by"] == "plain"   # past the limit: no second model call
    assert len(fake.calls) == 1


def test_a_paused_brain_never_calls_the_model(ai, people, home_client):
    fake = ai.use_ai(_flyer(ai))
    ai.brain.set_paused(True)
    d = _post(home_client, people["phones"]["Dylan"],
              {"image": base64.b64encode(JPEG).decode(), "text": "eggs", "hint": "shopping"}).json()
    assert d["by"] == "plain" and fake.calls == []


# ---- dinners -----------------------------------------------------------------------------------------------------

def _library(hub) -> FakeMealie:
    m = FakeMealie()
    m.recipes_db = {}
    rows = [("tacos", "Tacos", ["Dinner", "Quick"], "25 minutes", None, True),
            ("lasagna", "Lasagna", ["Dinner"], "1 hour 30 minutes", "2026-10-01T00:00:00", False),
            ("soup", "Soup", ["Dinner"], "45 min", "2026-12-20T00:00:00", False),
            ("pancakes", "Pancakes", ["Breakfast"], "20 min", None, False),
            ("chili", "Chili", ["Dinner", "Slow cooker"], "PT6H", "2026-11-01T00:00:00", False)]
    for i, (slug, title, tags, t, last, fav) in enumerate(rows):
        m.recipes_db[slug] = {"id": f"{i:032d}", "slug": slug, "title": title, "tags": tags, "favorite": fav,
                              "last_made": last, "total_time": t, "ingredients": ["x"], "image_url": None}
    m.shopped: list[tuple[str, str]] = []  # type: ignore[attr-defined]

    async def first_list():
        return "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"

    async def add_recipe_to_list(list_id, rid):
        m.shopped.append((list_id, rid))  # type: ignore[attr-defined]
    m.first_list = first_list  # type: ignore[attr-defined]
    m.add_recipe_to_list = add_recipe_to_list  # type: ignore[attr-defined]
    hub.mealie = m
    hub.config.hub.dry_run = False
    return m


def test_minutes_reads_mealie_times():
    assert familyread.minutes("1 hour 15 minutes") == 75
    assert familyread.minutes("45 min") == 45
    assert familyread.minutes("PT30M") == 30 and familyread.minutes("PT6H") == 360
    assert familyread.minutes("40") == 40 and familyread.minutes("") is None


def test_busy_evenings_reads_the_calendar():
    cal = {"events": [{"title": "Soccer practice", "start": "2026-12-23T17:30:00"},
                      {"title": "Dentist", "start": "2026-12-23T09:00:00"},
                      {"title": "Holiday", "start": "2026-12-24", "all_day": True}]}
    assert familyread.busy_evenings(cal, ["2026-12-23", "2026-12-24"]) == {"2026-12-23": ["17:30 Soccer practice"]}
    assert familyread.busy_evenings(None, ["2026-12-23"]) == {}


def test_plain_picks_keep_quick_ones_for_busy_nights():
    now = datetime(2026, 12, 22, 12)
    pool = [{"slug": "lasagna", "title": "Lasagna", "total_time": "1 hour 30 minutes", "last_made": None},
            {"slug": "tacos", "title": "Tacos", "total_time": "25 min", "last_made": "2026-12-01T00:00:00"}]
    out = familyread.plain_picks(pool, ["2026-12-23", "2026-12-24"], {"2026-12-23": ["17:30 Soccer"]}, now)
    assert [(o["date"], o["recipe"]["slug"], o["why"]) for o in out] == [
        ("2026-12-23", "tacos", "Quick on a busy night"), ("2026-12-24", "lasagna", "Not made in a while")]


def test_ideas_from_the_model_fill_every_empty_night_and_save_nothing(ai, people, home_client):
    m = _library(ai)
    today = _today(ai)
    m.planned[today.isoformat()] = "soup"
    nights = [(today + timedelta(days=i)).isoformat() for i in range(1, 4)]

    fake = ai.use_ai({"picks": [{"date": nights[0], "n": 0, "why": "Quick before soccer"},
                                {"date": nights[0], "n": 1, "why": "dup night"},
                                {"date": nights[1], "n": 99, "why": "bad number"},
                                {"date": "1999-01-01", "n": 2, "why": "bad night"}], "unsure": False})
    dylan = people["phones"]["Dylan"]
    r = home_client.post("/v1/meals/plan/ideas", json={"days": 4, "note": "no fish"}, headers=dylan.h)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["by"] == "ai" and [n["date"] for n in d["nights"]] == nights
    slugs = [n["slug"] for n in d["nights"]]
    assert len(set(slugs)) == 3 and "pancakes" not in slugs and "soup" not in slugs  # breakfast, already planned
    first = d["nights"][0]
    payload = json.loads(fake.calls[0]["prompt"])
    assert payload["family's note"] == "no fish" and "images" not in fake.calls[0]
    assert first["why"] == "Quick before soccer" and first["slug"] == payload["recipes"][0]["title"].lower()
    assert m.planned == {today.isoformat(): "soup"}  # suggestions only
    assert ai.db.one("SELECT * FROM ai_runs WHERE job=?", [familyread.PLAN_JOB])
    # A child may not plan.
    assert home_client.post("/v1/meals/plan/ideas", json={}, headers=people["phones"]["Theo"].h).status_code == 403


def test_ideas_without_the_model_are_plain_picks(hub, people, home_client):
    _library(hub)
    d = home_client.post("/v1/meals/plan/ideas", json={"days": 3}, headers=people["phones"]["Dylan"].h).json()
    assert d["by"] == "plain" and len(d["nights"]) == 3 and "No Claude key" in d["note"]
    assert d["nights"][0]["why"] in ("A favorite", "Not made in a while", "Quick on a busy night")


def test_save_plans_the_kept_nights_and_shops_once_per_recipe(hub, people, home_client):
    m = _library(hub)
    today = _today(hub)
    d1, d2, d3 = [(today + timedelta(days=i)).isoformat() for i in range(3)]
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    body = {"nights": [{"date": d1, "slug": "tacos"}, {"date": d2, "title": "Leftovers"},
                       {"date": d3, "slug": "tacos"}], "shop": True}
    assert home_client.post("/v1/meals/plan/save", json=body, headers=theo.h).status_code == 403
    r = home_client.post("/v1/meals/plan/save", json=body, headers=dylan.h)
    assert r.status_code == 200, r.text
    assert r.json()["planned"] == 3 and r.json()["shopped"] == 1
    assert m.planned[d1] == "tacos" and m.planned[d2] == "Leftovers"
    assert m.shopped == [("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", m.recipes_db["tacos"]["id"])]
    bad = {"nights": [{"date": d1, "slug": "../etc"}]}
    assert home_client.post("/v1/meals/plan/save", json=bad, headers=dylan.h).status_code == 404
    assert home_client.post("/v1/meals/plan/save", json={"nights": [{"date": d1}]}, headers=dylan.h).status_code == 400
