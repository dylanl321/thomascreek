"""Each person's taste profile (hub/taste.py): learned from watching, steered by the person, private."""

from __future__ import annotations

import asyncio

import pytest

from hub import taste, tvpicks
from hub.tvexplore import publish

from tests.test_brain import FakeProvider
from tests.test_tv_api import TV_ID, Clock, Key, _auth, _enroll, _token
from tests.test_tv_picks import EVENING, FILMS, LISTS, _library, _rows, _titles, _watch

THRILLERS = {name for _sid, name, _y, genre, _c in FILMS if "Thriller" in genre}


@pytest.fixture
def house(hub, people, monkeypatch):
    """The household and library of test_tv_picks, on the same November evening."""
    monkeypatch.setattr(hub.policy, "now", lambda: EVENING.replace(tzinfo=hub.policy.tz))
    _library(hub)
    publish(hub, LISTS, can_request=False)
    return people


def _crime_fan(hub, person):
    _watch(hub, person, 200, "Heat", n=3)
    _watch(hub, person, 201, "Collateral", n=2)
    _watch(hub, person, 204, "Zodiac", n=1)


def _shown(body, *row_ids):
    rows = _rows(body)
    return {t for rid in row_ids if rid in rows for t in _titles(rows[rid])}


def test_the_profile_is_learned_from_watching_and_explained_plainly(hub, house):
    _crime_fan(hub, house["dylan"])
    dylan = house["phones"]["Dylan"]
    body = dylan.client.get("/v1/me/taste", headers=dylan.h).json()
    assert body["learning"] is True and body["paused"] is False
    assert body["genres"][0]["genre"] == "crime" and body["genres"][0]["share"] > 30
    assert {t["title"] for t in body["titles"]} == {"Heat", "Collateral", "Zodiac"}
    assert body["films_share"] == 100 and body["when"] in tvpicks.MOMENTS["adult"]
    assert body["summary"].startswith("You watch a lot of crime") and "mostly films" in body["summary"]
    assert body["curated_by"] == "rules"
    # Someone new gets an honest empty page, not a guess.
    avery = house["phones"]["Avery"]
    empty = avery.client.get("/v1/me/taste", headers=avery.h).json()
    assert empty["learning"] is False and empty["titles"] == [] and "Watch a few more" in empty["summary"]


def test_grown_ups_see_only_their_own_and_parents_see_the_kids(hub, house, home_client):
    dylan, avery, theo = (house["phones"][n] for n in ("Dylan", "Avery", "Theo"))
    ids = {n: house[n.lower()]["id"] for n in ("Dylan", "Avery", "Theo")}
    get = home_client.get
    assert get(f"/v1/people/{ids['Dylan']}/taste", headers=avery.h).json()["error"] == "private"
    assert get(f"/v1/people/{ids['Avery']}/taste", headers=dylan.h).status_code == 403  # admin too
    assert get(f"/v1/people/{ids['Theo']}/taste", headers=avery.h).status_code == 200
    assert get(f"/v1/people/{ids['Theo']}/taste", headers=dylan.h).status_code == 200
    assert get("/v1/me/taste", headers=theo.h).status_code == 200
    assert get(f"/v1/people/{ids['Dylan']}/taste", headers=theo.h).status_code == 403
    # View as never opens another grown-up's, and changes nothing.
    assert get("/v1/me/taste", headers={**dylan.h, "X-TC-View-As": ids["Avery"]}).status_code == 403
    assert get("/v1/me/taste", headers={**dylan.h, "X-TC-View-As": ids["Theo"]}).status_code == 200
    r = home_client.patch("/v1/me/taste", headers={**dylan.h, "X-TC-View-As": ids["Theo"]}, json={"paused": True})
    assert r.status_code == 403
    # A parent's change to a child's profile is in the activity log; a TV has no profile page.
    assert home_client.patch(f"/v1/people/{ids['Theo']}/taste", headers=avery.h,
                             json={"less": ["Animation"]}).json()["less"] == [{"genre": "animation",
                                                                              "label": "Animation"}]
    assert hub.db.one("SELECT * FROM activity WHERE action='taste.edit'")["target"] == ids["Theo"]
    key = Key()
    _enroll(home_client, key, TV_ID, "Living room")
    hub.tv_app.set_tv(TV_ID, status="approved", room="living_room")
    tv = _auth(_token(home_client, key, Clock())["access_token"])
    assert get("/v1/me/taste", headers=tv).status_code == 403
    assert get(f"/v1/people/{ids['Theo']}/taste", headers=tv).status_code == 403


def test_less_of_a_genre_and_not_for_me_shape_rows_and_hero(hub, house):
    _crime_fan(hub, house["dylan"])
    dylan = house["phones"]["Dylan"]
    before = dylan.client.get("/v1/tv/explore", headers=dylan.h).json()
    assert before["hero"]["title"] == "Sicario"
    assert _shown(before, "because", "picks") & THRILLERS
    # A few titles learned: their own rows sit right under Top 10.
    order = [row["id"] for row in before["rows"]]
    assert order.index("because") < order.index("new")

    dylan.client.patch("/v1/me/taste", headers=dylan.h, json={"less": ["Thriller"]})
    after = dylan.client.get("/v1/tv/explore", headers=dylan.h).json()
    assert not _shown(after, "because", "picks", "moment", "anniversary") & THRILLERS
    assert after["hero"]["title"] == "The Martian"

    dylan.client.patch("/v1/me/taste", headers=dylan.h, json={"less": []})
    r = dylan.client.post("/v1/me/taste/hide", headers=dylan.h, json={"key": "9203", "title": "Sicario"})
    assert r.json()["hidden"] == [{"key": "9203", "title": "Sicario"}]
    hidden = dylan.client.get("/v1/tv/explore", headers=dylan.h).json()
    everywhere = {item["title"] for row in hidden["rows"] for item in row["items"]}
    assert "Sicario" not in everywhere and hidden["hero"]["title"] != "Sicario"
    assert all(step["title"] != "Sicario" for step in hidden.get("heroes") or [])
    # Only for Dylan: Avery still gets it.
    avery = house["phones"]["Avery"]
    theirs = avery.client.get("/v1/tv/explore", headers=avery.h).json()
    assert theirs["hero"]["title"] == "Sicario"


def test_more_of_a_genre_brings_it_into_picked_for_you(hub, house):
    _crime_fan(hub, house["dylan"])
    dylan = house["phones"]["Dylan"]
    dylan.client.patch("/v1/me/taste", headers=dylan.h, json={"more": ["Sci-Fi"]})
    body = dylan.client.get("/v1/tv/explore", headers=dylan.h).json()
    scifi = {name for _sid, name, _y, genre, _c in FILMS if "Science Fiction" in genre or "Sci-Fi" in genre}
    assert _shown(body, "picks") & scifi
    page = dylan.client.get("/v1/me/taste", headers=dylan.h).json()
    assert page["more"] == [{"genre": "science fiction", "label": "Science Fiction"}]
    # A genre can't be both: asking for less of it takes it out of More.
    page = dylan.client.patch("/v1/me/taste", headers=dylan.h, json={"less": ["science fiction"]}).json()
    assert page["more"] == [] and page["less"][0]["genre"] == "science fiction"


def test_forget_and_pause(hub, house):
    _crime_fan(hub, house["dylan"])
    dylan = house["phones"]["Dylan"]
    page = dylan.client.post("/v1/me/taste/forget", headers=dylan.h, json={"key": "vod:thomas-creek:200"}).json()
    assert {t["title"] for t in page["titles"]} == {"Collateral", "Zodiac"} and page["learning"] is False
    body = dylan.client.get("/v1/tv/explore", headers=dylan.h).json()
    assert _rows(body)["because"]["title"] != "Because you watched Heat"
    # Continue watching is a different thing: forgetting a taste keeps the history.
    assert hub.db.watch_bucket(f"person:{house['dylan']['id']}")["movies"]["vod:thomas-creek:200"]["n"] >= 1

    page = dylan.client.post("/v1/me/taste/forget", headers=dylan.h, json={}).json()
    assert page["titles"] == []
    assert "because" not in _rows(dylan.client.get("/v1/tv/explore", headers=dylan.h).json())

    assert dylan.client.patch("/v1/me/taste", headers=dylan.h, json={"paused": True}).json()["paused"] is True
    _watch(hub, house["dylan"], 210, "Arrival", n=2)
    assert dylan.client.get("/v1/me/taste", headers=dylan.h).json()["titles"] == []
    page = dylan.client.patch("/v1/me/taste", headers=dylan.h, json={"paused": False}).json()
    assert page["paused"] is False and page["titles"] == []  # what was watched while paused stays out
    taste_now = taste.prefs(hub.db, house["dylan"]["id"])
    during = hub.db.watch_bucket(f"person:{house['dylan']['id']}")["movies"]["vod:thomas-creek:210"]["n"]
    assert taste.effective(during, "vod:thomas-creek:210", taste_now) == 0
    assert taste.effective(during + 2, "vod:thomas-creek:210", taste_now) == 2  # later plays count again


def test_the_sentence_comes_from_the_model_for_grown_ups_only(hub, house):
    hub.vault.set("anthropic.api_key", "sk-ant-test")
    hub.explore_curator.maybe_ask = lambda *a: None  # type: ignore[method-assign]
    asked: list[str] = []
    real = taste._maybe_ask
    taste._maybe_ask = lambda h, pid, body: asked.append(pid)  # type: ignore[assignment]
    try:
        _crime_fan(hub, house["dylan"])
        _watch(hub, house["theo"], 221, "Paw Patrol", n=2, profile="kids")
        _watch(hub, house["theo"], 223, "Toy Story", n=2, profile="kids")
        _watch(hub, house["theo"], 220, "Moana", n=2, profile="kids")
        dylan, theo = house["phones"]["Dylan"], house["phones"]["Theo"]
        page = dylan.client.get("/v1/me/taste", headers=dylan.h).json()
        assert asked == [house["dylan"]["id"]]
        kid = theo.client.get("/v1/me/taste", headers=theo.h).json()
        assert kid["learning"] is True and asked == [house["dylan"]["id"]]  # a child's profile never goes out
    finally:
        taste._maybe_ask = real  # type: ignore[assignment]

    fake = FakeProvider({"summary": "You like tense, clever crime stories, mostly films at night.", "unsure": False})
    hub.brain.router.provider = fake
    line = asyncio.run(taste.ask(hub, house["dylan"]["id"], page))
    assert line and "crime" in line
    sent = fake.requests[0]["prompt"]
    assert "Dylan" not in sent and "Heat" in sent
    again = dylan.client.get("/v1/me/taste", headers=dylan.h).json()
    assert again["curated_by"] == "ai" and again["summary"] == line
    run = hub.db.one("SELECT * FROM ai_runs WHERE job='taste'")
    assert run and run["cost_usd"] > 0 and run["model"] == "claude-haiku-5-5"
    # Changing More or Less makes the sentence stale at once.
    changed = dylan.client.patch("/v1/me/taste", headers=dylan.h, json={"more": ["comedy"]}).json()
    assert changed["curated_by"] == "rules"


def test_a_tv_says_not_for_me_for_the_person_picked(hub, house, home_client):
    key = Key()
    _enroll(home_client, key, TV_ID, "Living room")
    hub.tv_app.set_tv(TV_ID, status="approved", room="living_room")
    tv = _auth(_token(home_client, key, Clock())["access_token"])
    avery = house["avery"]["id"]
    r = home_client.post("/v1/tv/taste/hide", headers=tv, json={"person": avery, "key": "9213", "title": "The Martian"})
    assert r.json() == {"ok": True, "hidden": True}
    named = home_client.get("/v1/tv/explore", headers=tv, params={"person": avery}).json()
    assert "The Martian" not in {item["title"] for row in named["rows"] for item in row["items"]}
    nobody = home_client.post("/v1/tv/taste/hide", headers=tv, json={"person": "per_nobody", "key": "1"})
    assert nobody.status_code == 404
    phone = house["phones"]["Avery"]
    r = home_client.post("/v1/tv/taste/hide", headers=phone.h, json={"person": avery, "key": "1"})
    assert r.status_code == 403


def test_a_tv_may_send_a_provider_name_or_a_find_key(hub, house, home_client):
    key = Key()
    _enroll(home_client, key, TV_ID, "Living room")
    hub.tv_app.set_tv(TV_ID, status="approved", room="living_room")
    tv = _auth(_token(home_client, key, Clock())["access_token"])
    avery = house["avery"]["id"]
    home_client.post("/v1/tv/taste/hide", headers=tv,
                     json={"person": avery, "key": "movie_id:vod:other:77", "title": "EN - Sicario (2015)"})
    stored = taste.prefs(hub.db, avery)["hidden"]
    assert stored == {"vod:other:77": "Sicario"}
    named = home_client.get("/v1/tv/explore", headers=tv, params={"person": avery}).json()
    assert named["hero"]["title"] != "Sicario"
    assert "Sicario" not in {item["title"] for row in named["rows"] for item in row["items"]}
