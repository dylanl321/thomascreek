"""Old test TVs clear themselves, and approved TVs have no limit (Dec 13 2026: new TVs were refused as "too many")."""

from __future__ import annotations

import time

from hub.tvapp_common import MAX_PENDING_TVS
from hub.tvapp_enrol import STALE_PENDING_S, STALE_TEST_S

from tests.test_tv_api import Key

DAY = 24 * 3600


def _fill(hub, rows: dict[str, dict]) -> None:
    tvs = hub.tv_app.tvs()
    tvs.update(rows)
    hub.tv_app._save_tvs(tvs)


def _pair(home_client, install_id: str):
    return home_client.post("/v1/tv/pair", json={"install_id": install_id, "name": "Workshop TV", "model": "onn 4K",
                                                 "app_version": "1.5.0", "public_key": Key().pub})


def test_many_approved_tvs_do_not_stop_a_new_one(hub, home_client):
    now = time.time()
    _fill(hub, {f"tv_real_{i:016d}": {"public_key": Key().pub, "status": "approved", "name": f"TV {i}",
                                      "last_seen_at": now - 400 * DAY} for i in range(60)})
    asked = _pair(home_client, "tv_new_workshop_0001")
    assert asked.status_code == 200, asked.text
    assert asked.json()["status"] == "pending"
    # A person's TV stays however long it is off
    assert len([tv for tv in hub.tv_app.tvs().values() if tv["status"] == "approved"]) == 60


def test_test_tvs_emulators_and_old_requests_are_forgotten(hub):
    now = time.time()
    old = now - STALE_TEST_S - DAY
    _fill(hub, {
        "tv_agent_test_00000001": {"status": "approved", "approved_by": "agent:al_1", "last_seen_at": old},
        "tv_emulator_000000001": {"status": "approved", "approved_by": "admin", "model": "sdk_google_atv_x86",
                                  "last_seen_at": old},
        "tv_old_request_000001": {"status": "pending", "created_at": now - STALE_PENDING_S - 60,
                                  "last_seen_at": now - STALE_PENDING_S - 60},
        "tv_fresh_agent_000001": {"status": "approved", "approved_by": "agent:al_1", "last_seen_at": now - DAY},
        "tv_fresh_request_0001": {"status": "pending", "created_at": now, "last_seen_at": now},
        "tv_living_room_000001": {"status": "approved", "approved_by": "admin", "model": "SHIELD Android TV",
                                  "last_seen_at": old},
    })
    assert hub.tv_app.make_room(now) == 3
    left = set(hub.tv_app.tvs())
    assert {"tv_fresh_agent_000001", "tv_fresh_request_0001", "tv_living_room_000001"} <= left
    assert not {"tv_agent_test_00000001", "tv_emulator_000000001", "tv_old_request_000001"} & left


def test_only_a_flood_of_waiting_tvs_is_refused(hub, home_client):
    now = time.time()
    _fill(hub, {f"tv_wait_{i:016d}": {"public_key": Key().pub, "status": "pending", "created_at": now,
                                      "last_seen_at": now} for i in range(MAX_PENDING_TVS)})
    refused = _pair(home_client, "tv_one_more_000000001")
    assert refused.status_code == 429
    # Once the old requests age out, the next TV gets in
    tvs = hub.tv_app.tvs()
    for tv in tvs.values():
        if tv["status"] == "pending":
            tv["created_at"] = tv["last_seen_at"] = now - STALE_PENDING_S - 60
    hub.tv_app._save_tvs(tvs)
    assert _pair(home_client, "tv_one_more_000000001").status_code == 200
