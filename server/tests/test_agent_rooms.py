"""Agent logins put lights, switches and fans into the app's rooms (routes/agentrooms.py, Dylan, Dec 6 2026)."""

from __future__ import annotations

import json

from hub import agentlogins


def _h(key):
    return {"authorization": f"Bearer {key}"}


def _log(hub):
    return [dict(r) for r in hub.db.execute("SELECT * FROM activity").fetchall()]


def _loose_light(hub):
    hub.home.states["light.closet"] = {"entity_id": "light.closet", "state": "off",
                                       "attributes": {"friendly_name": "Basement Bedroom Closet"}}
    hub.home.recompute()


def test_an_agent_lists_rooms_and_every_light_even_one_with_no_room(hub, home_client):
    _loose_light(hub)
    _, key = agentlogins.create(hub.db, "claude-mac")
    r = home_client.get("/v1/agent/rooms", headers=_h(key))
    assert r.status_code == 200, r.text
    body = r.json()
    assert {"kitchen", "living_room"} <= {x["id"] for x in body["rooms"]}
    by = {e["id"]: e for e in body["entities"]}
    assert by["light.kitchen"]["room_id"] == "kitchen" and by["light.kitchen"]["ha_room_id"] == "kitchen"
    assert by["light.closet"]["room_id"] is None and by["light.closet"]["name"] == "Basement Bedroom Closet"
    assert all(e.split(".")[0] in ("light", "switch", "fan") for e in by)


def test_an_agent_moves_a_light_in_and_out_and_it_is_logged(hub, home_client, people):
    _loose_light(hub)
    _, key = agentlogins.create(hub.db, "claude-mac")
    r = home_client.put("/v1/agent/rooms/living_room", headers=_h(key), json={"add": ["light.closet"]})
    assert r.status_code == 200, r.text
    assert "light.closet" in [e["id"] for e in r.json()["entities"]]
    assert hub.home.layout.moves["light.closet"] == "living_room"
    dylan = people["phones"]["Dylan"]
    room = dylan.client.get("/v1/rooms/living_room/layout", headers=dylan.h).json()
    assert next(d for d in room["devices"] if d["id"] == "light.closet")["moved_in"] is True
    entry = next(e for e in _log(hub) if e["action"] == "agent.room_layout")
    assert entry["source"] == "agent" and json.loads(entry["params"])["add"] == ["light.closet"]
    home_client.put("/v1/agent/rooms/living_room", headers=_h(key), json={"remove": ["light.closet"]})
    assert "light.closet" not in hub.home.layout.moves


def test_only_lights_switches_and_fans_only_real_rooms_only_with_the_scope_and_at_home(hub, home_client, away_client,
                                                                                    people):
    _, key = agentlogins.create(hub.db, "claude-mac")
    put = home_client.put
    assert put("/v1/agent/rooms/kitchen", headers=_h(key), json={"add": ["lock.front_door"]}).status_code == 403
    assert put("/v1/agent/rooms/nowhere", headers=_h(key), json={"add": ["light.kitchen"]}).status_code == 404
    assert put("/v1/agent/rooms/kitchen", headers=_h(key), json={"add": ["light.nope"]}).status_code == 404
    assert put("/v1/agent/rooms/kitchen", headers=_h(key), json={"name": "x"}).status_code == 400
    _, other = agentlogins.create(hub.db, "pairing only", scopes=("test.pair",))
    assert home_client.get("/v1/agent/rooms", headers=_h(other)).status_code == 401
    assert home_client.get("/v1/agent/rooms").status_code == 401
    assert away_client.get("/v1/agent/rooms", headers=_h(key)).status_code == 403
    assert hub.home.layout.moves == {}
