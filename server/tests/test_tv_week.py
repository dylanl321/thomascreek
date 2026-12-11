"""A TV's past week on the hub: heartbeats, Android's exit history, updates and failed plays (hub/tvweek.py)."""

from __future__ import annotations

import time

from hub import tvweek

from tests.test_tv_api import TV_ID, Clock, Key, _auth, _enroll, _token
from tests.test_tv_downloads import _sign_in


def _tv(hub, home_client):
    key = Key()
    _enroll(home_client, key, TV_ID, "Office TV")
    hub.tv_app.set_tv(TV_ID, status="approved", room="living_room")
    return _auth(_token(home_client, key, Clock())["access_token"])


def test_exits_are_kept_once_and_problems_show_in_the_week(hub, home_client, people):
    headers = _tv(hub, home_client)
    now = time.time()
    exits = [
        {"at": now - 3600, "reason": "anr", "description": "Input dispatching timed out http://x.example/a",
         "pss_mb": 484, "foreground": True},
        {"at": now - 7200, "reason": "package_updated"},
        {"at": "soon", "reason": "crash"},
        {"at": now - 60, "reason": "made_up"},
    ]
    for _ in range(2):  # the TV sends its whole list every time; each exit is logged once
        sent = home_client.post("/v1/tv/state", headers=headers, json={
            "playing": {"channel_key": "xc:thomas-creek:10", "name": "CNN"},
            "health": {"app_version": "1.4.1-tc.39", "exits": exits}})
        assert sent.status_code == 200, sent.text
    rows = hub.db.all("SELECT outcome, params FROM activity WHERE action = 'tv.exit' ORDER BY ts")
    assert len(rows) == 3
    assert [r["outcome"] for r in rows] == ["ok", "error", "ok"]
    assert rows[1]["params"]["description"] == "Input dispatching timed out [url]"
    assert "exits" not in hub.tv_app.tvs()[TV_ID]["health"]

    home_client.post("/v1/tv/state", headers=headers, json={"playing": None, "health": {"app_version": "1.4.1-tc.40"}})
    week = tvweek.week(hub, TV_ID)
    assert week["days"][0]["playing_min"] == 1 and week["days"][0]["played"][0]["key"] == "xc:thomas-creek:10"
    kinds = [e["kind"] for e in week["events"]]
    assert kinds.count("exit") == 3 and "version" in kinds
    froze = next(e for e in week["events"] if e.get("reason") == "anr")
    assert froze["problem"] is True and froze["pss_mb"] == 484
    assert any(e.get("reason") == "other" for e in week["events"])

    dylan = people["phones"]["Dylan"]
    got = dylan.client.get(f"/v1/diagnostics/tv-week/{TV_ID}", headers=dylan.h)
    assert got.status_code == 200 and got.json()["install_id"] == TV_ID
    avery = people["phones"]["Avery"]
    assert avery.client.get(f"/v1/diagnostics/tv-week/{TV_ID}", headers=avery.h).status_code == 403
    assert dylan.client.get("/v1/diagnostics/tv-week/tv_nope", headers=dylan.h).status_code == 404

    _sign_in(home_client, people)
    page = home_client.get(f"/admin/devices/{TV_ID}?tab=week").text
    assert "Froze (not responding)" in page and "Updated to 1.4.1-tc.40" in page and "484 MB" in page


def test_unknown_reason_is_other_and_bad_rows_are_dropped():
    out = tvweek.clean_exits([{"at": 5, "reason": "WHAT"}, {"at": True}, "x", {"at": 6, "pss_mb": -1}])
    assert out == [{"at": 5.0, "reason": "other"}, {"at": 6.0, "reason": "unknown"}]
    assert tvweek.clean_exits("nope") == []


def test_room_is_picked_from_the_house_rooms(hub, home_client, people):
    _tv(hub, home_client)
    csrf = _sign_in(home_client, people)
    page = home_client.get(f"/admin/devices/{TV_ID}").text
    assert "Set room" in page and "<option value='kitchen'>Kitchen</option>" in page
    moved = home_client.post(f"/admin/devices/{TV_ID}/room", data={"csrf": csrf, "room": "kitchen"},
                             follow_redirects=False)
    assert moved.status_code == 303 and "Kitchen" in moved.headers["location"]
    assert hub.tv_app.tvs()[TV_ID]["room"] == "kitchen"
    bad = home_client.post(f"/admin/devices/{TV_ID}/room", data={"csrf": csrf, "room": "moon"}, follow_redirects=False)
    assert "isn" in bad.headers["location"] and hub.tv_app.tvs()[TV_ID]["room"] == "kitchen"


def test_a_tv_in_the_background_gets_no_camera_alert(hub, home_client):
    from hub.routes.home import shape_event

    _tv(hub, home_client)
    subject = hub.tv_app.subject_for(hub.tv_app.tvs()[TV_ID], TV_ID, None)
    alert = {"type": "home_alert", "data": {"id": "a1", "kind": "person", "title": "Front door"}}
    hub.tv_app.record_state(TV_ID, {"playing": None, "foreground": True})
    assert shape_event(hub, subject, alert) == alert
    hub.tv_app.record_state(TV_ID, {"playing": None, "foreground": False})
    assert shape_event(hub, subject, alert) is None
