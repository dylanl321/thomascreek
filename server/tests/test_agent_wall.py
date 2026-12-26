"""An agent login lists, moves and removes wall tablets, and nothing else (hub/routes/agentwall.py)."""

from datetime import datetime

from hub import agentlogins
from tests.conftest import Phone

URL = "/v1/agent/wall/tablets"


def _h(key):
    return {"Authorization": f"Bearer {key}"}


def _join(hub, client, name, person=None, **row):
    ph = Phone(client, name)
    ph.enroll()
    hub.db.update("devices", "id", ph.device_id, {"platform": "android-wall", "status": "active",
                                                   "person_id": person, **row})
    return ph


def test_an_agent_moves_a_tablet_to_a_room_and_it_shows_that_room(hub, people, home_client, monkeypatch):
    _, key = agentlogins.create(hub.db, "claude-mac")
    dylan = hub.db.people_with_role("admin")[0]
    ph = _join(hub, home_client, "Test wall", dylan["id"], kind="test", app_version="0.9.3")
    ph.sign_in()
    b = home_client.get(URL, headers=_h(key)).json()
    row = next(t for t in b["tablets"] if t["id"] == ph.device_id)
    assert row["test"] and not row["house"] and row["app_version"] == "0.9.3"
    assert "kitchen" in {r["id"] for r in b["rooms"]}
    assert home_client.post(f"{URL}/{ph.device_id}/move", headers=_h(key), json={"room": "moon"}).status_code == 400
    r = home_client.post(f"{URL}/{ph.device_id}/move", headers=_h(key), json={"room": "kitchen"})
    assert r.status_code == 200
    assert hub.subject_for(hub.db.device(ph.device_id), True).role == "tablet"  # and no longer an admin's device
    # Mid-morning: around dinner time the kitchen's tablet shows the dinner page instead.
    monkeypatch.setattr(hub.policy, "now", lambda: datetime(2026, 12, 1, 10, 0, tzinfo=hub.policy.tz))
    hub.housemode._cache = None
    assert ph.client.get("/v1/wall/screen", headers=ph.h).json()["screen"]["id"] == "kitchen"
    done = hub.db.all("SELECT * FROM activity WHERE action='agent.wall_move' AND outcome='ok'")
    assert len(done) == 1 and done[0]["source"] == "agent" and done[0]["params"]["agent"] == "claude-mac"


def test_an_agent_removes_a_joined_tablet_only(hub, people, home_client):
    _, key = agentlogins.create(hub.db, "claude-mac")
    old = _join(hub, home_client, "Old wall", hub.db.add_person("Old wall", "tablet", areas=["kitchen"])["id"])
    old.sign_in()
    waiting = _join(hub, home_client, "Waiting wall", status="pending")
    phone = people["phones"]["Dylan"]
    for did in (waiting.device_id, phone.device_id, "dev_none"):
        assert home_client.delete(f"{URL}/{did}", headers=_h(key)).status_code == 404
        assert home_client.post(f"{URL}/{did}/move", headers=_h(key), json={"room": "kitchen"}).status_code == 404
    assert hub.db.device(waiting.device_id)["status"] == "pending"
    assert hub.db.device(phone.device_id)["status"] == "active"
    assert home_client.delete(f"{URL}/{old.device_id}", headers=_h(key)).status_code == 200
    assert hub.db.device(old.device_id)["status"] == "revoked"
    assert old.client.get("/v1/wall/screen", headers=old.h).status_code == 401
    assert home_client.get(URL, headers=_h(key)).json()["tablets"] == []


def test_it_needs_the_scope_the_home_network_and_a_login(hub, people, home_client, away_client):
    _, key = agentlogins.create(hub.db, "claude-mac")
    _, pair = agentlogins.create(hub.db, "pair-only", scopes=("test.pair",))
    ph = _join(hub, home_client, "Wall", hub.db.add_person("Wall", "tablet", areas=["kitchen"])["id"])
    one = f"{URL}/{ph.device_id}"
    assert home_client.delete(one).status_code == 401
    assert home_client.delete(one, headers=_h(pair)).status_code == 401
    assert home_client.get(URL, headers=_h(pair)).status_code == 401
    assert away_client.delete(one, headers=_h(key)).status_code in (401, 403, 404)
    assert hub.db.device(ph.device_id)["status"] == "active"
