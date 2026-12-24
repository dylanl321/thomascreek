"""Watching together: two or more people picked on one TV get a page for the group (hub/together.py)."""

from __future__ import annotations

import time

from hub import kidratings, taste, together, tvwho
from hub.upnext import remember, who_key

from tests.test_tv_api import TV_ID, _library
from tests.test_tv_picks import house  # noqa: F401 - the films and lists fixture
from tests.test_tv_who import _continue, _tv


def _pick(home_client, headers, person, with_ids):
    return home_client.post("/v1/tv/watching", headers=headers, json={"person_id": person, "with": with_ids})


def _play(home_client, headers, person, movie_id, title, position_s=600):
    return home_client.post("/v1/tv/state", headers=headers, json={
        "person_id": person,
        "playing": {"movie_id": movie_id, "title": title, "kind": "movie", "position_s": position_s}})


def test_the_picker_names_a_group_and_plays_count_for_each_and_for_the_group(hub, home_client, people):
    _library(hub)
    headers = _tv(hub, home_client)
    dylan, avery = people["dylan"]["id"], people["avery"]["id"]
    picked = _pick(home_client, headers, dylan, [avery])
    assert picked.status_code == 200, picked.text
    shown = picked.json()["watching"]
    assert shown["person_id"] == dylan and [p["name"] for p in shown["with"]] == ["Avery"]
    assert shown["line"] == "Avery and Dylan are watching together"
    # The phones' TV list says so too.
    row = people["phones"]["Avery"].client.get("/v1/tvs", headers=people["phones"]["Avery"].h).json()["tvs"][0]
    assert [p["id"] for p in row["watching"]["with"]] == [avery]

    _play(home_client, headers, dylan, "vod:thomas-creek:100", "Drama Movie")
    group = who_key(group=[avery, dylan])
    assert group == who_key(group=[dylan, avery]) and group.startswith("group:")
    for bucket in (who_key(person=dylan), who_key(person=avery), group):
        assert [i["movie_id"] for i in _continue(hub, bucket)] == ["vod:thomas-creek:100"], bucket
    assert [p["id"] for p in tvwho.group(hub, TV_ID, dylan)] == [dylan, avery]

    # A heartbeat naming Avery (one of the group) keeps it; a new pick of just Avery ends it.
    _play(home_client, headers, avery, "vod:thomas-creek:100", "Drama Movie")
    assert [p["id"] for p in tvwho.group(hub, TV_ID, avery)] == [dylan, avery]
    _pick(home_client, headers, avery, [])
    assert tvwho.current(hub, TV_ID)["with"] == [] and tvwho.group(hub, TV_ID, avery) == []


def test_a_phone_sending_a_show_keeps_the_group_and_a_new_pick_can_drop_it(hub, home_client, people):
    headers = _tv(hub, home_client)
    dylan, avery = people["dylan"]["id"], people["avery"]["id"]
    _pick(home_client, headers, dylan, [avery])
    tvwho.claim_for_play(hub, TV_ID, dylan, "admin")
    assert [p["id"] for p in tvwho.current(hub, TV_ID)["with"]] == [avery]
    # The picker sends who is together every time: [] is just Dylan again.
    _pick(home_client, headers, dylan, [])
    assert tvwho.current(hub, TV_ID)["with"] == []
    # The group fades with the claim.
    _pick(home_client, headers, dylan, [avery])
    assert tvwho.group(hub, TV_ID, dylan, time.time() + tvwho.CLAIM_S + 60) == []


def test_a_group_is_checked_like_a_single_pick(hub, home_client, people):
    dylan, avery, theo = people["dylan"]["id"], people["avery"]["id"], people["theo"]["id"]
    headers = _tv(hub, home_client, profile="kids")
    # A kids' TV: only children, together or not.
    assert _pick(home_client, headers, theo, [dylan]).status_code == 403
    assert _pick(home_client, headers, None, [theo]).status_code == 400
    assert home_client.post("/v1/tv/watching", headers=headers,
                            json={"person_id": theo, "with": "everyone"}).status_code == 400
    # A child's phone can't put a group together, even on a grown-up TV.
    hub.tv_app.set_tv(TV_ID, profile="adult")
    kid = people["phones"]["Theo"]
    assert kid.client.post(f"/v1/tvs/{TV_ID}/watching", headers=kid.h,
                           json={"with": [avery]}).status_code == 403
    # A grown-up's phone can.
    mom = people["phones"]["Avery"]
    got = mom.client.post(f"/v1/tvs/{TV_ID}/watching", headers=mom.h, json={"with": [theo]})
    assert got.status_code == 200, got.text
    assert got.json()["line"] == "Avery and Theo are watching together"
    assert got.json()["person_id"] == theo


def test_a_child_in_the_group_narrows_to_the_strictest_childs_level(hub, home_client, people):
    dylan, theo = people["dylan"], people["theo"]
    group = [tvwho.people(hub)[0], *[p for p in tvwho.people(hub) if p["id"] == theo["id"]]]
    assert together.kids(group)
    assert together.allowed(hub, group) == kidratings.for_person(hub, theo["id"])
    grown = [p for p in tvwho.people(hub) if p["role"] != "child"]
    assert not together.kids(grown) and together.allowed(hub, grown) is None
    # Through the routes: the group's Continue watching is the kids' one.
    _library(hub)
    headers = _tv(hub, home_client)
    picked = _pick(home_client, headers, dylan["id"], [theo["id"]]).json()["watching"]
    # The child leads, so the TV signs in as Theo and every screen keeps to his level.
    assert picked["person_id"] == theo["id"] and [p["id"] for p in picked["with"]] == [dylan["id"]]
    assert picked["line"] == "Dylan and Theo are watching together"
    _play(home_client, headers, theo["id"], "vod:thomas-creek:101", "Kids Movie")
    body = home_client.get("/v1/tv/upnext", headers=headers, params={"person": theo["id"]}).json()
    items = next(r for r in body["rows"] if r["id"] == "continue")["items"]
    assert [i["movie_id"] for i in items] == ["vod:thomas-creek:101"]
    # An older TV that keeps naming Dylan still gets the group's page, and its heartbeat doesn't break the group up.
    _play(home_client, headers, dylan["id"], "vod:thomas-creek:101", "Kids Movie", position_s=900)
    assert [p["id"] for p in tvwho.group(hub, TV_ID, dylan["id"])] == [theo["id"], dylan["id"]]
    assert hub.db.watch_bucket(who_key(group=[dylan["id"], theo["id"]]))


def test_the_groups_continue_watching_never_shows_one_persons_own_viewing(hub, home_client, people):
    _library(hub)
    headers = _tv(hub, home_client)
    dylan, avery = people["dylan"]["id"], people["avery"]["id"]
    # Dylan watched a show on his own earlier.
    _pick(home_client, headers, dylan, [])
    _play(home_client, headers, dylan, "vod:thomas-creek:100", "Drama Movie")
    # Then the two of them sit down: their page has nothing yet, and never Dylan's own film.
    _pick(home_client, headers, dylan, [avery])
    body = home_client.get("/v1/tv/upnext", headers=headers, params={"person": dylan}).json()
    shown = [i.get("movie_id") for r in body["rows"] for i in r.get("items") or []]
    assert "vod:thomas-creek:100" not in shown


def _card(n, genres, title=None, rating="7.5"):
    return {"kind": "movie", "movie_id": f"vod:t:{n}", "title": title or f"Film {n}", "genres": genres,
            "rating": rating, "backdrop_url": f"https://img.example/{n}.jpg", "availability": "play"}


def test_picks_fit_everyone_skip_what_anyone_saw_or_refused_and_name_nobodys_viewing(hub, people):
    dylan, avery = people["dylan"]["id"], people["avery"]["id"]
    cards = [
        _card(1, ["Comedy", "Action"], "Dylan Action Night"),
        _card(2, ["Comedy", "Romance"], "Avery Romcom"),
        _card(3, ["Comedy"], "Both Laugh", rating="8.1"),
        _card(4, ["Comedy", "Adventure"], "Funny Trip"),
        _card(5, ["Horror"], "Scary"),
        _card(6, ["Comedy", "Family"], "Family Laughs"),
        _card(7, ["Comedy"], "Hidden Comedy"),
        _card(8, ["Action"], "Just Action"),
    ]
    now = time.time()
    for n in (1, 8):
        remember(hub.db, "adult", {"movie_id": f"vod:t:{n}", "title": cards[n - 1]["title"]}, now, person=dylan)
    remember(hub.db, "adult", {"movie_id": "vod:t:2", "title": "Avery Romcom"}, now, person=avery)
    taste.hide(hub.db, avery, "vod:t:7", "Hidden Comedy")
    group = [p for p in tvwho.people(hub) if p["id"] in (dylan, avery)]
    row = together.row(hub, group, cards, watched_together=[], taken=set(), now=now)
    assert row is not None and row["id"] == "together"
    assert row["title"] == "Picks for Avery and Dylan"
    keys = [c["movie_id"] for c in row["items"]]
    # What either of them saw and what Avery refused stay out; what neither leans to comes last.
    assert not {"vod:t:1", "vod:t:2", "vod:t:7", "vod:t:8"} & set(keys)
    assert keys[-1] == "vod:t:5"
    assert keys[0] == "vod:t:3"  # comedy suits both; ties go to the better rated
    # The line says it suits them, never what anyone watched.
    for card in row["items"]:
        assert card["reason"] == "Something you'd both enjoy"
        assert "Dylan Action" not in card["reason"] and "Romcom" not in card["reason"]


def test_a_group_with_no_history_still_gets_picks(hub, people):
    group = [p for p in tvwho.people(hub) if p["role"] != "child"]
    cards = [_card(n, ["Drama"]) for n in range(1, 6)]
    row = together.row(hub, group, cards, watched_together=[], taken=set())
    assert row is not None and len(row["items"]) == 5
    assert together.row(hub, group, cards[:2], watched_together=[], taken=set()) is None


def test_a_group_key_names_its_people_for_the_page(hub, people):
    dylan, avery = people["dylan"]["id"], people["avery"]["id"]
    key = who_key(group=[dylan, avery])
    assert {p["id"] for p in together.members(hub, key)} == {dylan, avery}
    assert together.members(hub, who_key(person=dylan)) == []
    assert who_key(group=[dylan]) == who_key(person=dylan)


def test_the_groups_home_page_has_their_row_and_nobodys_own_viewing(hub, home_client, house, no_bedtime_near):  # noqa: F811
    from tests.test_tv_picks import _rows, _titles, _watch

    _watch(hub, house["dylan"], 200, "Heat", n=3)
    _watch(hub, house["avery"], 210, "Arrival", n=3)
    headers = _tv(hub, home_client)
    dylan, avery, theo = house["dylan"]["id"], house["avery"]["id"], house["theo"]["id"]
    _pick(home_client, headers, dylan, [avery])
    body = home_client.get("/v1/tv/explore", headers=headers, params={"person": dylan}).json()
    rows = _rows(body)
    shared = rows["together"]
    assert shared["title"] == "Picks for Avery and Dylan"
    # A thriller with science fiction suits both, so it leads; what either of them watched alone is not there.
    assert _titles(shared)[0] == "Gravity"
    assert not {"Heat", "Arrival"} & set(_titles(shared))
    # Their row sits right under Continue watching; no row names what one of them watched alone.
    assert body["layout"].index("together") == body["layout"].index("continue") + 1
    for row in body["rows"]:
        assert "Heat" not in row.get("title", "") and "Arrival" not in row.get("title", "")
    assert body["curated_by"] == "rules"

    # Theo joins: the kids' page at his level, and still the group's row.
    _pick(home_client, headers, dylan, [avery, theo])
    kids = home_client.get("/v1/tv/explore", headers=headers, params={"person": theo}).json()
    titles = {item["title"] for row in kids["rows"] for item in row["items"]}
    assert titles and not titles & {"Heat", "Collateral", "Sicario", "Gravity", "Arrival"}
    assert _rows(kids)["together"]["title"] == "Picks for Avery, Dylan and Theo"
