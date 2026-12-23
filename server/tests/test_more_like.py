""""More like this" on title pages (hub/morelike.py) and one-press Pick for me on a TV."""

from __future__ import annotations

import pytest

from hub.tvexplore import publish

from tests.test_tv_api import TV_ID, Clock, Key, _auth, _enroll, _token
from tests.test_tv_picks import EVENING, FILMS, LISTS, _library, _watch

ADULT = {name for _sid, name, _y, _g, cat in FILMS if cat == "1"}


@pytest.fixture
def house(hub, people, monkeypatch):
    monkeypatch.setattr(hub.policy, "now", lambda: EVENING.replace(tzinfo=hub.policy.tz))
    _library(hub)
    publish(hub, LISTS, can_request=False)
    return people


def _titles(body):
    return [item["title"] for item in body["items"]]


def test_more_like_a_film_shares_its_genres_and_skips_itself(hub, house):
    dylan = house["phones"]["Dylan"]
    body = dylan.client.get("/v1/tv/like", headers=dylan.h, params={"movie_id": "vod:thomas-creek:200"}).json()
    assert body["id"] == "like" and body["title"] == "More like this"
    assert body["reason"] == "More crime and thriller, like Heat" and body["source_title"] == "Heat"
    titles = _titles(body)
    assert "Heat" not in titles and len(titles) >= 3
    assert set(titles[:3]) <= {"Collateral", "Sicario", "Prisoners", "Zodiac", "Ronin", "Hell or High Water"}
    assert all(item["reason"] == body["reason"] for item in body["items"])
    # By title alone too (a screen that only knows the name), and a sci-fi film gets sci-fi.
    by_name = dylan.client.get("/v1/tv/like", headers=dylan.h, params={"title": "EN - Arrival (2016)"}).json()
    assert set(_titles(by_name)[:3]) <= {"Interstellar", "Gravity", "The Martian", "Moon", "Contact"}
    assert dylan.client.get("/v1/tv/like", headers=dylan.h).status_code == 400
    unknown = dylan.client.get("/v1/tv/like", headers=dylan.h, params={"title": "Nothing Like It"}).json()
    assert unknown["items"] == [] and unknown["reason"]


def test_not_for_me_and_less_of_stay_out(hub, house):
    dylan = house["phones"]["Dylan"]
    dylan.client.post("/v1/me/taste/hide", headers=dylan.h, json={"key": "9201", "title": "Collateral"})
    body = dylan.client.get("/v1/tv/like", headers=dylan.h, params={"movie_id": "vod:thomas-creek:200"}).json()
    assert "Collateral" not in _titles(body)


def test_a_child_gets_only_kids_titles(hub, house):
    theo = house["phones"]["Theo"]
    body = theo.client.get("/v1/tv/like", headers=theo.h, params={"title": "Heat"}).json()
    assert not set(_titles(body)) & ADULT
    kids = theo.client.get("/v1/tv/like", headers=theo.h, params={"movie_id": "vod:thomas-creek:220"}).json()
    assert _titles(kids) and not set(_titles(kids)) & ADULT


def test_a_tv_follows_the_person_picked_for_like_and_pick(hub, house, home_client):
    key = Key()
    _enroll(home_client, key, TV_ID, "Living room")
    hub.tv_app.set_tv(TV_ID, status="approved", room="living_room")
    tv = _auth(_token(home_client, key, Clock())["access_token"])
    _watch(hub, house["avery"], 210, "Arrival", n=2)
    theo = house["theo"]["id"]
    child = home_client.get("/v1/tv/like", headers=tv, params={"title": "Heat", "person": theo}).json()
    assert not set(_titles(child)) & ADULT
    # One press: the person named on the TV gets their own pick, a named child the kids' one.
    mine = home_client.get("/v1/tv/pick", headers=tv, params={"person": house["avery"]["id"]}).json()
    assert mine["item"]["title"] == "The Martian"
    kid = home_client.get("/v1/tv/pick", headers=tv, params={"person": theo}).json()
    assert kid["item"] is None or kid["item"]["title"] not in ADULT
