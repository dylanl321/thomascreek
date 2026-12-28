"""A film that starts slowly (Dec 27 2026): 47 s on a login that sent nothing, 27 s on a login that was just used."""

from __future__ import annotations

import logging
import time

from hub import iptvaddr
from hub.iptvcanon import observe
from hub.iptvplay import _failed, held_by, note_usage, release_tv, tune
from hub.routes.fleet_web import _week_html
from hub.tvweek import week

from tests.test_iptv_play import EXP, _ready
from tests.test_tv_api import TV_ID

FILM = "vod:alpha:100"


def _count(hub, login, streams):
    note_usage(hub, "alpha", login, {"max_connections": "1", "active_cons": str(streams), "exp_date": EXP,
                                     "status": "Active"})


def _four(hub, home_client):
    """One provider, four logins, every one of them free."""
    _canonical, tv_headers = _ready(hub, home_client)
    rows = []
    for name in ("a", "b", "c", "d"):
        hub.vault.set(f"iptv.alpha.{name}.password", f"secret-{name}")
        rows.append({"provider": "alpha", "login": name, "server": "http://alpha.test", "username": f"user-{name}",
                     "password_secret": f"iptv.alpha.{name}.password"})
    hub.db.kv_set("iptv.logins", rows)
    for name in ("a", "b", "c", "d"):
        _count(hub, name, 0)
    return tv_headers


def _login(hub):
    return held_by(hub, TV_ID)["login"]


def test_a_login_just_let_go_waits_until_the_rested_ones_are_used(hub, home_client):
    _four(hub, home_client)
    now = time.time()
    used = []
    for i in range(4):  # a film, closed, the next film: the provider may still count the one before
        assert tune(hub, FILM, TV_ID, now=now + i * 10)["ok"]
        used.append(_login(hub))
        release_tv(hub, TV_ID)
        hub._iptv_let_go[f"alpha|{used[-1]}"] = now + i * 10 + 5
    assert used == ["a", "b", "c", "d"]
    # None is rested now: the one let go longest ago, not a refusal.
    assert tune(hub, FILM, TV_ID, now=now + 40)["ok"] and _login(hub) == "a"
    release_tv(hub, TV_ID)
    hub._iptv_let_go.clear()
    assert tune(hub, FILM, TV_ID, now=now + 200)["ok"] and _login(hub) == "a"


def _post(home_client, headers, session, **more):
    return home_client.post("/v1/tv/tune/fail", headers=headers, json={"session": session, **more}).json()


def test_a_silent_stream_moves_to_a_free_login_and_is_not_called_failed_for_long(hub, home_client, monkeypatch):
    headers = _four(hub, home_client)

    async def answers(url, username, password, transport=None, on_info=None):
        return True, "answered"
    monkeypatch.setattr(iptvaddr, "check", answers)
    first = tune(hub, FILM, TV_ID)
    out = _post(home_client, headers, first["session"], silent=True)
    assert out["ok"] is True and out["session"] != first["session"] and _login(hub) == "b"
    now = time.time()
    assert _failed(hub, now) == {f"alpha|a|{FILM}"}
    assert not _failed(hub, now + 61)
    # An ordinary failure still sets the copy aside for ten minutes.
    assert _post(home_client, headers, out["session"])["ok"] is True
    assert f"alpha|b|{FILM}" in _failed(hub, now + 500)


def test_a_silent_stream_is_kept_when_no_other_login_is_free(hub, home_client):
    headers = _four(hub, home_client)
    first = tune(hub, FILM, TV_ID)
    for name in ("b", "c", "d"):
        _count(hub, name, 1)
    out = _post(home_client, headers, first["session"], silent=True)
    assert out["ok"] is False and out["waiting"] is True
    assert held_by(hub, TV_ID)["session"] == first["session"]
    assert not _failed(hub, time.time())


def test_the_log_says_which_login_was_taken_and_why_without_naming_it(hub, home_client, caplog):
    headers = _four(hub, home_client)
    caplog.set_level(logging.INFO, logger="hub.iptvplay")
    first = tune(hub, FILM, TV_ID)
    _post(home_client, headers, first["session"], silent=True)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "takes login alpha 1" in text and "takes login alpha 2" in text
    assert "alpha 1 in use here (2160p), failed or silent lately" in text
    for secret in ("user-", "secret-", "alpha.test"):
        assert secret not in text
    row = hub.db.one("SELECT outcome, params FROM activity WHERE action='tv.tune_fail'")
    assert row["outcome"] == "ok"
    assert (row["params"]["login"], row["params"]["next"]) == ("alpha 1", "alpha 2")
    # The TV's page on the hub says the same, so nobody needs the log for it.
    event = next(ev for ev in week(hub, TV_ID)["events"] if ev["kind"] == "tune_fail")
    assert event["silent"] is True and event["problem"] is False
    page = _week_html(hub, TV_ID)
    assert "A film sent nothing at first" in page and "login alpha 1 · after 0 s · then login alpha 2" in page


def test_the_log_says_when_a_free_login_has_no_copy_or_a_lesser_one(hub, home_client, caplog):
    canonical, _headers = _ready(hub, home_client)
    caplog.set_level(logging.INFO, logger="hub.iptvplay")
    now = time.time()
    tune(hub, canonical, TV_ID, now=now)
    release_tv(hub, TV_ID)
    tune(hub, canonical, TV_ID, now=now + 1)
    said = [r.getMessage() for r in caplog.records]
    # The better copy goes first even on a login just let go, and the line shows both.
    assert "takes login alpha 1" in said[1] and "alpha 1 free (2160p), let go" in said[1] and "beta 1 free (" in said[1]
    observe(hub.db, [{"provider": "alpha", "kind": "movie", "stream_id": "300", "tmdb": "999", "year": 2001,
                      "name": "Only Once HD"}])
    tune(hub, "vod:alpha:300", TV_ID, now=now + 3)
    assert "beta 1 has no copy of it" in caplog.records[-1].getMessage()
