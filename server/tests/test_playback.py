"""Synthetic state transitions at the TV command and state boundaries."""
from types import SimpleNamespace

import pytest

from hub import playback
from tests.test_tv_handoff import BED, TV_ID, _two_tvs

A = {"movie_id": "vod:example:11", "title": "Sample"}
B = {"movie_id": "vod:example:12", "title": "Sample"}


@pytest.fixture
def app(hub, home_client):
    _two_tvs(hub, home_client)
    return hub.tv_app


def phase(app):
    return playback.snapshot(app, TV_ID)["phase"]


def play(app, item):
    return app.enqueue_command(TV_ID, {"action": "play", **item})["id"]


def test_repeat_requires_observation_even_after_delivery(app):
    app.record_state(TV_ID, {"playing": A})
    old = play(app, A)
    latest = play(app, A)
    assert playback.snapshot(app, TV_ID)["superseded"] == old
    assert app.ack_commands(TV_ID, [old]) == 0
    assert app.ack_commands(BED, [latest]) == 0
    assert phase(app) == "sent"
    assert app.ack_commands(TV_ID, [latest]) == 1
    for cid in (old, latest, latest):
        app.record_state(TV_ID, {"playing": A, "command_id": cid, "command_ok": True, "command_observed": False})
    app.record_state(TV_ID, {"playing": A})
    assert phase(app) == "received"
    app.record_state(TV_ID, {"playing": A, "command_id": latest, "command_ok": True, "command_observed": True})
    app.record_state(TV_ID, {"command_id": old, "command_ok": False, "command_observed": False, "playing": None})
    assert phase(app) == "started"
    assert app.watch_event(TV_ID)["playing"]["movie_id"] == A["movie_id"]


def test_superseded_and_delivery_only_reports(app):
    first = play(app, A)
    play(app, B)
    latest = play(app, A)
    assert [c["id"] for c in app.pending_commands(TV_ID)] == [latest]
    app.ack_commands(TV_ID, [latest])
    app.record_state(TV_ID, {"command_id": first, "command_ok": True, "command_observed": True, "playing": A})
    app.record_state(TV_ID, {"playing": A})
    assert phase(app) == "received"
    app.record_state(TV_ID, {"command_id": latest, "command_ok": False, "command_observed": False})
    assert phase(app) == "failed"


def test_expiry_is_durable_and_new_binding_cannot_collect(app, monkeypatch):
    cid = play(app, A)
    deadline = playback.current(app, TV_ID)["deadline"]
    monkeypatch.setattr(playback, "time", SimpleNamespace(time=lambda: deadline + 1))
    assert app.ack_commands(TV_ID, [cid]) == 0
    assert not app.pending_commands(TV_ID)
    assert phase(app) == "timed_out"
    app.record_state(TV_ID, {"command_id": cid, "command_ok": True, "command_observed": True, "playing": A})
    assert phase(app) == "timed_out"
    stale = play(app, B)
    app.set_tv(TV_ID, status="approved", room="other", profile="kids")
    assert app.ack_commands(TV_ID, [stale]) == 0
    app.record_state(TV_ID, {"playing": A})
    app.record_state(TV_ID, {"command_id": stale, "command_ok": True, "command_observed": True, "playing": B})
    assert app.watch_event(TV_ID)["playing"]["movie_id"] == A["movie_id"]
    assert not app.pending_commands(TV_ID)
    assert playback.snapshot(app, TV_ID) is None


def test_stop_requires_explicit_idle(app):
    app.record_state(TV_ID, {"playing": A})
    cid = app.enqueue_command(TV_ID, {"action": "stop"})["id"]
    app.ack_commands(TV_ID, [cid])
    app.record_state(TV_ID, {"command_id": cid, "command_ok": True, "command_observed": False, "playing": None})
    assert app.watch_event(TV_ID)["playing"]
    app.record_state(TV_ID, {})
    assert phase(app) == "received"
    app.record_state(TV_ID, {"playing": None})
    assert phase(app) == "stopped"


@pytest.mark.parametrize("key,phase_name", [("pause", "paused"), ("play", "resumed"), ("seek", "seeked")])
def test_remote_requires_matching_item(app, key, phase_name):
    app.record_state(TV_ID, {"playing": dict(A, paused=key == "play")})
    playback.begin(app, TV_ID, {"id": "press", "command": key, "position_s": 40})
    observed = {"paused": key == "pause", "position_s": 41}
    app.record_state(TV_ID, {"playing": dict(B, **observed)})
    assert phase(app) == "sent"
    app.record_state(TV_ID, {"playing": dict(A, **observed)})
    assert phase(app) == phase_name


def test_an_app_from_before_observation_is_still_heard(app, monkeypatch):
    """The installed Android app repeats its last command's result in every heartbeat (review of #798)."""
    now = [1_800_000_000.0]
    monkeypatch.setattr("time.time", lambda: now[0])
    app.record_state(TV_ID, {"playing": A})
    cid = play(app, A)      # the same film again: its first word may be the old picture
    app.ack_commands(TV_ID, [cid])
    beat = {"command_id": cid, "command_ok": True}
    app.record_state(TV_ID, {**beat, "playing": dict(A, position_s=900)})
    assert phase(app) == "received"
    for position in (1, 16, 31, 46):
        now[0] += 15
        app.record_state(TV_ID, {**beat, "playing": dict(A, position_s=position)})
        tv = app.tvs()[TV_ID]
        assert tv["playing"]["position_s"] == position and tv["state_at"] == now[0]
        assert phase(app) == "started"
    stop = app.enqueue_command(TV_ID, {"action": "stop"})["id"]
    app.ack_commands(TV_ID, [stop])
    for _ in range(2):
        app.record_state(TV_ID, {"command_id": stop, "command_ok": True})
    assert phase(app) == "stopped" and app.tvs()[TV_ID]["playing"] is None
    bad = play(app, B)
    for _ in range(2):
        app.record_state(TV_ID, {"command_id": bad, "command_ok": False, "command_error": "no stream", "playing": A})
    assert phase(app) == "failed" and app.tvs()[TV_ID]["playing"]["movie_id"] == A["movie_id"]
    assert app.tvs()[TV_ID]["last_command"]["error"] == "no stream"


def test_a_newer_apps_failure_is_kept_for_the_fleet_page(app):
    cid = play(app, A)
    app.record_state(TV_ID, {"command_id": cid, "command_ok": False, "command_observed": False, "command_error": "no"})
    assert app.tvs()[TV_ID]["last_command"] == {"id": cid, "ok": False, "error": "no"}


def test_a_sleeping_tv_gets_its_title_for_two_minutes_and_then_35_seconds(app, monkeypatch):
    now = [1_800_000_000.0]
    monkeypatch.setattr("time.time", lambda: now[0])
    cid = play(app, A)
    now[0] += 110
    assert [c["id"] for c in app.pending_commands(TV_ID)] == [cid]
    assert app.ack_commands(TV_ID, [cid]) == 1
    now[0] += 34
    assert phase(app) == "received"
    now[0] += 2
    assert phase(app) == "timed_out"
    play(app, B)
    now[0] += 121
    assert not app.pending_commands(TV_ID) and phase(app) == "timed_out"


def test_a_request_that_ran_out_is_named_by_the_one_after_it(app, monkeypatch):
    """The phone that followed the first said "No confirmation" while the next film was starting (Dec 28 2026)."""
    first = play(app, A)
    deadline = playback.current(app, TV_ID)["deadline"]
    monkeypatch.setattr(playback, "time", SimpleNamespace(time=lambda: deadline + 1))
    assert phase(app) == "timed_out"
    play(app, B)
    assert playback.snapshot(app, TV_ID)["superseded"] == first
