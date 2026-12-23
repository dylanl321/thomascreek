"""The Playlists page's health view and menu badge (hub/playlistsview.py): counts, states and host names only."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from hub import catalogread, iptvaddr, iptvplay, playlistsview, streamtest

from .test_playlists import MAIN, OTHER


def _stamp(days: int) -> str:
    return str(int((datetime.now(timezone.utc) + timedelta(days=days)).timestamp()))


def _setup(hub, monkeypatch):
    iptvplay.add_provider(hub, "Main TV", "http://user1:secret1@main.test:8080/get.php?password=pw", "u1", "pw-main")
    iptvplay.add_provider_login(hub, "thomas-creek", "u2", "pw-two")
    cat = hub.tv_catalog
    monkeypatch.setattr(cat, "_report_docs", lambda: [("thomas-creek", MAIN), ("beta", OTHER)])
    cat.write_playlist_report()
    return [lg for lg in iptvplay.providers(hub)[0]["logins"]]  # in page order: Login 1, Login 2


def test_host_never_carries_a_login_a_path_or_a_query():
    assert playlistsview.host("http://u:p@prov.test:8080/get.php?username=u&password=p") == "prov.test:8080"
    assert playlistsview.host("https://prov.test/live/u/p/1.ts") == "prov.test"
    assert playlistsview.host("not a url") == ""


def test_health_counts_slots_expiry_and_what_needs_someone(hub, monkeypatch):
    logins = _setup(hub, monkeypatch)
    now = time.time()
    iptvplay.note_usage(hub, "thomas-creek", logins[0]["login"],
                        {"max_connections": 2, "active_cons": 1, "exp_date": _stamp(5), "status": "Active"}, now=now)
    iptvplay.note_usage(hub, "thomas-creek", logins[1]["login"],
                        {"max_connections": 1, "active_cons": 0, "exp_date": _stamp(-2), "status": "Active"}, now=now)
    hub.db.kv_set(iptvplay.KV_SESSIONS, [{"tv": "phone:none", "provider": "thomas-creek",
                                          "login": logins[0]["login"], "since": now, "seen": now}])
    catalogread.finish(hub.db, "thomas-creek", "failed", "the provider refused the login")
    hub.db.kv_set(streamtest.KV_HISTORY, {"thomas-creek": [
        {"at": now - 3600, "kind": "movie", "ok": True, "first_ms": 1000, "height": 1080, "stalls": 0}] * 4})

    view = playlistsview.health(hub, now=now)
    main = next(p for p in view["providers"] if p["id"] == "thomas-creek")
    assert main["slots"] == 3 and main["slots_used"] == 1
    assert [lg["label"] for lg in main["logins"]] == ["Login 1", "Login 2"]
    assert main["logins"][1]["status"] == "expired"
    assert main["count"]["films"] == 3 and main["coverage"]["guide"] == 0.25
    assert main["grade"] == "A" and main["trend"][-1] is not None and len(main["trend"]) == playlistsview.TREND_DAYS
    texts = " ".join(a["text"] for a in view["attention"])
    assert "login 2 has expired" in texts and "runs out in" in texts and "refused the login" in texts
    assert view["attention"][0]["level"] == "bad"
    assert view["totals"]["next_expiry"]["login"] == "Login 1"
    row = view["playing"][0]
    assert len(view["playing"]) == 1 and row["who"] == "A phone" and row["kind"] == "phone"
    assert row["provider"] == "Main TV" and row["login"] == "Login 1" and row["login_ref"] == "login:thomas-creek/main"
    assert view["level"] == "bad" and view["plays_trend"][-1] == 4
    assert abs(row["since"] - now) < 2
    flat = repr(view)
    for secret in ("pw-main", "pw-two", "secret1", "user1", "password=", "u1", "u2"):
        assert secret not in flat, secret


def test_a_provider_with_every_address_down_is_bad_in_the_view_and_the_badge(hub, monkeypatch):
    _setup(hub, monkeypatch)
    assert playlistsview.badge(hub) is None
    now = time.time()
    server = iptvaddr.clean(iptvplay.providers(hub)[0]["server"])
    hub.db.kv_set(iptvaddr.KV_HEALTH,
                  {"thomas-creek": {server: {"state": "down", "down_until": now + 600, "why": "DNS", "since": now}}})
    view = playlistsview.health(hub, now=now)
    assert view["totals"]["answering"] == 0
    assert "doesn't answer on any address" in view["attention"][0]["text"]
    assert playlistsview.badge(hub) == (1, "bad")


def test_trend_is_none_until_there_are_enough_plays():
    now = time.time()
    rows = [{"at": now - 2 * 86400, "kind": "movie", "ok": True, "first_ms": 900, "height": 1080, "stalls": 0}] * 3
    out = playlistsview.trend(rows, now=now, days=5)
    assert out[0] is None and out[1] is None and out[-1] is not None


def test_xxx_with_a_long_dash_is_adult_and_the_film_xxx_is_not():
    from hub import adultcontent

    assert adultcontent.title("XXX – Studio Night") and adultcontent.title("XXX — Studio Night")
    assert not adultcontent.title("xXx: Return of Xander Cage") and not adultcontent.title("xXx (2002)")
