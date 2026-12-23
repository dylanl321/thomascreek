"""GET /v1/places and hub/places.py: one line per room, ranked, limited by who is asking."""

from __future__ import annotations

from hub.places import room_line


def _d(kind, name="Thing", **state):
    return {"kind": kind, "name": name, "state": state}


def test_room_line_orders_facts_and_ranks_open_first():
    line, rank, tone = room_line([_d("light", on=True), _d("garage", "Garage door", open=True),
                                  _d("climate", current_temp=69.6)])
    assert line == "Garage open, 1 light on, 70°"
    assert tone == "warn" and rank > 30


def test_room_line_all_off_keeps_temperature():
    line, rank, tone = room_line([_d("light", on=False), _d("climate", current_temp=67.2)])
    assert line == "All off, 67°" and rank == 0 and tone == "off"


def test_room_line_playing_and_lights():
    line, rank, tone = room_line([_d("media", "Living room TV", playing=True, source="Plex"),
                                  _d("light", on=True), _d("light", on=True)])
    assert line == "Living room TV playing Plex, 2 lights on"
    assert tone == "on" and rank == 20 + 10 + 2


def test_unlocked_lock_named():
    line, _, tone = room_line([_d("lock", "Front door", locked=False)])
    assert line == "Front door unlocked" and tone == "warn"


def test_admin_gets_ranked_rooms(people, home_client):
    r = home_client.get("/v1/places", headers=people["phones"]["Dylan"].h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rooms"], body
    ranks = [x["rank"] for x in body["rooms"]]
    assert ranks == sorted(ranks, reverse=True)
    for room in body["rooms"]:
        assert room["line"] and room["tone"] in ("warn", "on", "off")
    assert {f["id"] for f in body["floors"]} <= {x["floor_id"] for x in body["rooms"]}


def test_child_sees_only_their_rooms(people, home_client):
    admin = {x["id"] for x in home_client.get("/v1/places", headers=people["phones"]["Dylan"].h).json()["rooms"]}
    kid = home_client.get("/v1/places", headers=people["phones"]["Theo"].h)
    assert kid.status_code == 200, kid.text
    mine = {x["id"] for x in kid.json()["rooms"]}
    assert mine <= admin and mine != admin


def test_search_finds_new_screens(people, home_client):
    body = home_client.get("/v1/search", params={"q": "guide"}, headers=people["phones"]["Dylan"].h).json()
    links = {i.get("deep_link") for g in body["groups"] for i in g["items"]}
    assert "thomascreek://guide" in links
    kid = home_client.get("/v1/search", params={"q": "upkeep"}, headers=people["phones"]["Theo"].h).json()
    assert "thomascreek://upkeep" not in {i.get("deep_link") for g in kid["groups"] for i in g["items"]}
