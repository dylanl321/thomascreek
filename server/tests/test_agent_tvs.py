"""An agent login names a TV, says who it is for and which screen it plays on (hub/routes/agenttvs.py)."""

from hub import agentlogins
from tests.test_tvs import TV_ID, _tv

URL = "/v1/agent/tv-setup"


def _h(key):
    return {"Authorization": f"Bearer {key}"}


def test_an_agent_sets_up_a_joined_tv(hub, people, home_client):
    _, key = agentlogins.create(hub.db, "claude-mac")
    _tv(hub, home_client)
    theo = people["theo"]["id"]
    assert [t["id"] for t in home_client.get(URL, headers=_h(key)).json()["tvs"]] == [TV_ID]
    one = home_client.get(f"{URL}/{TV_ID}", headers=_h(key)).json()
    assert theo in {p["id"] for p in one["people"]} and isinstance(one["screens"], list)
    r = home_client.patch(f"{URL}/{TV_ID}", headers=_h(key), json={
        "name": " Playroom  TV ", "profile": "kids", "opens_as": theo, "screen": {"name": "The LG"}})
    assert r.status_code == 200, r.text
    tv = hub.tv_app.tvs()[TV_ID]
    assert (tv["name"], tv["profile"], tv["opens_as"], tv["room"]) == ("Playroom TV", "kids", theo, "living_room")
    assert r.json()["screen"]["name"] == "The LG"
    # null asks who's watching again; what isn't sent stays
    r = home_client.patch(f"{URL}/{TV_ID}", headers=_h(key), json={"opens_as": None})
    assert r.json()["opens_as"] is None and r.json()["profile"] == "kids" and r.json()["name"] == "Playroom TV"
    [first, _] = hub.db.all("SELECT * FROM activity WHERE action='agent.tv_setup' AND outcome='ok' ORDER BY id")
    assert first["source"] == "agent" and first["params"]["agent"] == "claude-mac"
    assert first["params"]["after"]["name"] == "Playroom TV"


def test_a_wrong_value_changes_nothing(hub, people, home_client):
    _, key = agentlogins.create(hub.db, "claude-mac")
    _tv(hub, home_client)
    before = dict(hub.tv_app.tvs()[TV_ID])
    for body in ({}, {"name": "  "}, {"profile": None}, {"profile": "guest"}, {"opens_as": "nobody"},
                 {"name": "X", "screen": {"entity_id": "media_player.nope"}},
                 {"profile": "kids", "opens_as": people["dylan"]["id"]}, {"name": "X", "room": "kitchen"},
                 {"status": "revoked"}):
        r = home_client.patch(f"{URL}/{TV_ID}", headers=_h(key), json=body)
        assert r.status_code in (400, 422), body
    after = hub.tv_app.tvs()[TV_ID]
    assert {k: after.get(k) for k in ("name", "profile", "opens_as", "room", "status", "screen")} == \
        {k: before.get(k) for k in ("name", "profile", "opens_as", "room", "status", "screen")}


def test_it_needs_the_scope_the_home_network_and_a_joined_tv(hub, people, home_client, away_client):
    _, key = agentlogins.create(hub.db, "claude-mac")
    _, pair = agentlogins.create(hub.db, "pair-only", scopes=("test.pair",))
    _tv(hub, home_client)
    one = f"{URL}/{TV_ID}"
    assert home_client.patch(one, json={"name": "X"}).status_code == 401
    assert home_client.patch(one, headers=_h(pair), json={"name": "X"}).status_code == 401
    assert away_client.patch(one, headers=_h(key), json={"name": "X"}).status_code in (401, 403, 404)
    assert home_client.patch(f"{URL}/tv_none", headers=_h(key), json={"name": "X"}).status_code == 404
    hub.tv_app.set_tv(TV_ID, status="pending")
    assert home_client.patch(one, headers=_h(key), json={"name": "X"}).status_code == 404
    assert home_client.get(URL, headers=_h(key)).json()["tvs"] == []
    assert hub.tv_app.tvs()[TV_ID]["name"] != "X"
