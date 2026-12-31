"""Exercise shared timer delivery with local devices and a synthetic player."""
import asyncio
import time

import pytest

from hub.policy import Subject
from hub.routes.home import shape_event
from hub.walltimers import RING_S, WallTimers

from .test_tv_api import Key, _enroll
from .test_wall_family import _act
from .test_wall_screens import _tablet

TV = "tv_test_room_player_01"
OTHER = "tv_test_room_player_02"


@pytest.fixture
def setup_timer(hub, people, home_client, monkeypatch):
    hub.config.hub.dry_run = False
    monkeypatch.setattr(hub.home_alerts, "quiet", lambda now: False)
    for tv in (TV, OTHER):
        _enroll(home_client, Key(), tv, "Player")
        hub.tv_app.set_tv(tv, status="approved")
    records = hub.tv_app.tvs()
    for tv in (TV, OTHER):
        records[tv].update(room="kitchen", caps=["room_alert_v1"], foreground=True)
    hub.tv_app._save_tvs(records)
    hub.wall.save_screen("test", {"layout": [{"tile": "media", "x": 0, "y": 0, "w": 12, "h": 8,
                                             "params": {"player": TV}}]})
    wall = _tablet(hub, home_client, "Wall", "android-wall")
    hub.wall.assign(wall.device_id, "test")
    s = hub.subject_for(hub.db.device(wall.device_id), True)
    clock = [time.time()]
    monkeypatch.setattr("hub.walltimers.time.time", lambda: clock[0])
    assert _act(wall, "timer.start", seconds=30, title="Test text").status_code == 200
    timer = hub.wall_timers.view(s)[0]["id"]
    clock[0] += 31
    return wall, timer, clock


def test_delivery_reconnect_clear_and_more(hub, setup_timer):
    wall, timer, clock = setup_timer
    adult = hub.db.add_person("Cook", "adult")
    for p in [adult, hub.db.add_person("Kid", "child"), hub.db.add_person("Visitor", "guest")]:
        hub.notify.set_prefs(p["id"], {"wall_timer": True}, by_admin=True)

    def subscribe(tv):
        s = Subject(None, "adult", tv=True, tv_id=tv)
        return hub.bus.subscribe(lambda ev: shape_event(hub, s, ev), None, f"tv:{tv}", tv=True).queue

    here, there = subscribe(TV), subscribe(OTHER)
    asyncio.run(hub.wall_timers.reconcile())
    alert = here.get_nowait()
    assert alert["type"] == "home_alert" and alert["data"]["silent"]
    assert there.empty() and "Test text" not in str(alert)
    restarted = WallTimers(hub)
    asyncio.run(restarted.reconcile())
    assert here.empty() and restarted.player_alerts(TV) == [alert]
    assert not restarted.player_alerts(OTHER)
    (row,) = hub.db.all("SELECT * FROM inbox WHERE cat='wall_timer'")
    assert row["person_id"] == adult["id"] and row["group_key"] == alert["data"]["id"]
    hub.db.execute("UPDATE inbox SET acked_at=? WHERE id=?", [clock[0], row["id"]])
    assert restarted.player_alerts(TV)
    assert _act(wall, "timer.more", timer, minutes=1).status_code == 200
    asyncio.run(restarted.reconcile())
    assert here.get_nowait()["type"] == "home_alert_end" and not restarted.player_alerts(TV)
    clock[0] += 61
    asyncio.run(restarted.reconcile())
    second = here.get_nowait()["data"]["id"]
    assert second != alert["data"]["id"]
    assert _act(wall, "timer.stop", timer).status_code == 200
    asyncio.run(restarted.reconcile())
    assert here.get_nowait()["data"]["id"] == second and there.empty()
    assert not hub.db.one("SELECT * FROM inbox WHERE cat='wall_timer' AND acked_at IS NULL")


def test_no_replay_after_expiry_and_no_alert_on_a_reassigned_or_quiet_player(hub, setup_timer, monkeypatch):
    wall, _, clock = setup_timer
    timers = hub.wall_timers
    assert timers.player_alerts(TV)
    records = hub.tv_app.tvs()
    for key, value in [("caps", []), ("foreground", False), ("profile", "kids")]:
        old = records[TV].get(key)
        records[TV][key] = value
        hub.tv_app._save_tvs(records)
        assert not timers.player_alerts(TV)
        records[TV][key] = old
    hub.tv_app._save_tvs(records)
    monkeypatch.setattr(hub.home_alerts, "quiet", lambda now: True)
    assert not timers.player_alerts(TV)
    monkeypatch.setattr(hub.home_alerts, "quiet", lambda now: False)
    hub.db.update("devices", "id", wall.device_id, {"status": "revoked"})
    assert not timers.player_alerts(TV)
    clock[0] += RING_S
    asyncio.run(timers.reconcile())
    assert not timers.player_alerts(TV) and not hub.db.one("SELECT * FROM inbox WHERE cat='wall_timer'")


def test_expiry_clears_opted_in_inbox_after_restart(hub, setup_timer, monkeypatch):
    _, _, clock = setup_timer
    adult = hub.db.add_person("Subscriber", "adult")
    hub.notify.set_prefs(adult["id"], {"wall_timer": True}, by_admin=False)
    sent = []

    async def capture(person, title, body, **kwargs):
        sent.append((person, kwargs))

    monkeypatch.setattr(hub.notify, "_push_person", capture)
    asyncio.run(WallTimers(hub).reconcile())
    (push,) = sent
    assert push[0] == adult["id"] and push[1]["silent"]
    assert push[1]["extra"]["expires"] == int(clock[0] + RING_S - 1)
    clock[0] += 15
    assert not hub.wall_timers.player_alerts(TV)
    clock[0] += RING_S
    asyncio.run(WallTimers(hub).reconcile())
    assert hub.db.one("SELECT acked_at FROM inbox WHERE cat='wall_timer'")["acked_at"]
    assert len(sent) == 1


async def test_worker_recovers_ringing_timer_then_wakes_on_stop(hub, setup_timer):
    wall, timer, _ = setup_timer
    s = hub.subject_for(hub.db.device(wall.device_id), True)
    queue = hub.bus.subscribe(lambda ev: ev if ev["type"].startswith("home_alert") else None,
                              None, f"tv:{TV}", tv=True).queue
    worker = WallTimers(hub)
    worker.start()
    try:
        alert = await asyncio.wait_for(queue.get(), timeout=2)
        worker.run(s, "timer.stop", timer, {})
        closed = await asyncio.wait_for(queue.get(), timeout=2)
        assert closed["type"] == "home_alert_end" and closed["data"]["id"] == alert["data"]["id"]
    finally:
        await worker.stop()


def test_two_players_in_one_room_need_a_binding_and_reassignment_never_moves_an_alert(hub, setup_timer):
    wall, _, _ = setup_timer
    timers = hub.wall_timers
    assert timers.player_alerts(TV) and not timers.player_alerts(OTHER)
    for params in ({}, {"player": OTHER}):
        hub.wall.save_screen("test", {"layout": [{"tile": "media", "x": 0, "y": 0, "w": 12, "h": 8,
                                                  "params": params}]})
        assert not timers.player_alerts(TV) and not timers.player_alerts(OTHER)
        if not params:
            assert timers._player(hub.subject_for(hub.db.device(wall.device_id), True)) is None


def _watch_name(hub, wall, name):
    hub.wall.save_screen("test", {"layout": [{"tile": "media", "x": 0, "y": 0, "w": 12, "h": 8,
                                             "params": {"player": name}}]})
    return hub.subject_for(hub.db.device(wall.device_id), True)


@pytest.mark.parametrize("change", ["rename", "move", "reapprove", "duplicate"])
def test_named_watch_pins_the_same_installation_until_the_pair_changes(hub, setup_timer, change):
    wall, timer, clock = setup_timer
    assert _act(wall, "timer.stop", timer).status_code == 200
    hub.tv_app.set_tv(TV, name="Studio Screen")
    hub.tv_app.record_state(TV, {"foreground": True})
    subject = _watch_name(hub, wall, "studio SCREEN")
    params = hub.wall_media.params(subject, wall.device_id, None)
    assert hub.wall_media.screen(subject, params).tv_id == TV
    assert _act(wall, "timer.start", seconds=30).status_code == 200
    assert hub.wall_timers._rows()[0]["player"] == TV
    clock[0] += 31
    restored = WallTimers(hub)
    assert restored.player_alerts(TV) and not restored.player_alerts(OTHER)
    if change == "move":
        hub.tv_app.set_tv(TV, room="other")
    elif change == "reapprove":
        hub.tv_app.set_tv(TV, status="revoked")
        hub.tv_app.set_tv(TV, status="approved")
    else:
        if change == "rename":
            hub.tv_app.set_tv(TV, name="Another screen")
        hub.tv_app.set_tv(OTHER, name="Studio Screen")
        hub.tv_app.record_state(OTHER, {"foreground": True})
    assert not restored.player_alerts(TV) and not restored.player_alerts(OTHER)


def test_watch_name_requires_a_unique_current_allowed_player(hub, setup_timer):
    wall, _, clock = setup_timer
    timers = hub.wall_timers
    hub.tv_app.set_tv(TV, name="Studio Screen", room="")
    hub.tv_app.record_state(TV, {"foreground": True})
    assert timers._player(_watch_name(hub, wall, "Missing")) is None
    subject = _watch_name(hub, wall, "Studio Screen")
    assert timers._player(subject) == TV
    subject.denies.append({"action": "tv.play"})
    assert timers._player(subject) is None
    subject.denies.clear()
    clock[0] += 30 * 86400
    assert timers._player(subject) is None
