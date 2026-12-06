"""A TV that can't play says why: busy only when a login is really in use (Dec 6 2026: a play that didn't start
on the living-room Apple TV was retried on the other logins, then called "Every login is busy" with all four free)."""

from __future__ import annotations

import time

from hub import iptvaddr, threadfin
from hub.iptvplay import accounts, note_usage

from tests.test_iptv_play import _ready
from tests.test_tv_api import TV_ID


def _tune(people, canonical):
    dylan = people["phones"]["Dylan"]
    return dylan.client.post("/v1/tv/tune", headers=dylan.h, json={"canonical_id": canonical, "device": TV_ID}).json()


def test_a_title_that_did_not_start_anywhere_is_not_called_busy(hub, people, home_client, monkeypatch):
    canonical, tv_headers = _ready(hub, home_client)

    async def answers(url, username, password, transport=None, on_info=None):
        return True, "answered"
    monkeypatch.setattr(iptvaddr, "check", answers)
    first = _tune(people, canonical)
    nxt = home_client.post("/v1/tv/tune/fail", headers=tv_headers, json={"session": first["session"]}).json()
    assert nxt["ok"] is True
    last = home_client.post("/v1/tv/tune/fail", headers=tv_headers, json={"session": nxt["session"]}).json()
    assert last["ok"] is False and last["reason"] == "failed"
    assert "busy" not in last["message"] and "didn't start" in last["message"]
    # Every login is free again, and a new press tries again.
    assert all(row["slots_left"] == 1 for row in accounts(hub)["logins"])
    assert _tune(people, canonical)["ok"] is True


def test_a_provider_that_does_not_answer_is_skipped_and_named(hub, people, home_client, monkeypatch):
    canonical, tv_headers = _ready(hub, home_client)

    async def alpha_gone(url, username, password, transport=None, on_info=None):
        return (not url.startswith("http://alpha.test"), "couldn't be reached")
    monkeypatch.setattr(iptvaddr, "check", alpha_gone)
    first = _tune(people, canonical)
    assert first["stream"]["ref"] == "vod:alpha:100"
    home_client.get(first["stream"]["url"], headers=tv_headers, follow_redirects=False)
    # One address only, and it doesn't answer: the provider is marked down and the play moves on.
    nxt = home_client.post("/v1/tv/tune/fail", headers=tv_headers, json={"session": first["session"]}).json()
    assert nxt["ok"] is True and nxt["stream"]["ref"] == "vod:beta:55"
    assert iptvaddr.all_down(hub.db, "alpha", "http://alpha.test")
    alpha = next(row for row in accounts(hub)["logins"] if row["provider"] == "alpha")
    assert alpha["status"] == "down"
    budget = threadfin.budget(hub)
    assert budget["total"] == 1  # beta's one login; alpha can't play
    # With beta in use too, the answer is about beta being busy, not alpha.
    other = _tune(people, canonical)
    assert other["ok"] is True  # the same TV: its own lease is replaced
    hub.db.kv_set("iptv.sessions", [])
    note_usage(hub, "beta", "spare", {"max_connections": "1", "active_cons": "1", "status": "Active"}, now=time.time())
    busy = _tune(people, canonical)
    assert busy["ok"] is False and busy["reason"] == "busy" and "in use" in busy["message"]


def test_a_title_only_a_dead_provider_carries_says_so(hub, people, home_client):
    canonical, _tv_headers = _ready(hub, home_client)
    now = time.time()
    iptvaddr.note(hub.db, "alpha", "http://alpha.test", False, "couldn't be reached", now)
    iptvaddr.note(hub.db, "beta", "http://beta.test", False, "couldn't be reached", now)
    out = _tune(people, canonical)
    assert out["ok"] is False and out["reason"] == "down" and "isn't answering" in out["message"]
    # Fifteen minutes on, the providers count again.
    iptvaddr.note(hub.db, "alpha", "http://alpha.test", True, "", now)
    assert _tune(people, canonical)["ok"] is True
