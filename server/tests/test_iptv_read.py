"""Refresh now on the hub web page, and the per-step progress of every provider read (Dec 6 2026)."""

from __future__ import annotations

import asyncio
import time

import httpx

from hub import catalogread, iptvaddr, iptvplay
from hub.tvapp import TvAppError

from .test_admin_page import _sign_in

REQ = httpx.Request("GET", "https://a/player_api.php")
ANSWERS = {
    "get_live_streams": [{"stream_id": 2, "name": "US: CNN", "category_id": "3"},
                         {"stream_id": 3, "name": "US: ESPN", "category_id": "3"}],
    "get_vod_streams": [{"stream_id": 4, "name": "EN - Heat (1995)", "tmdb": "949", "category_id": "8"}],
    "get_series": [],
    "get_live_categories": [{"category_id": "3", "category_name": "US | NEWS"}],
    "get_vod_categories": [{"category_id": "8", "category_name": "EN | FILMS"}],
    "get_series_categories": [],
}


def _two_providers(hub, monkeypatch):
    cat = hub.tv_catalog
    monkeypatch.setattr(cat, "_extra_logins", lambda: {
        "beta": {"username": "u", "password": "p", "servers": ["https://a"]},
        "eagle": {"username": "u", "password": "p", "servers": ["https://gone.example"]}})
    monkeypatch.setattr(cat, "fold", lambda doc=None: None)
    monkeypatch.setattr(cat, "write_playlist_report", lambda: {})

    async def api(pid, servers, params, wait_s=45):
        if pid == "eagle":
            iptvaddr.note(hub.db, pid, servers[0], False, iptvaddr.DNS_WHY)
            raise TvAppError(502, "bad_provider", "The TV provider didn't answer")
        return servers[0], httpx.Response(200, json=ANSWERS[params["action"]], request=REQ)

    monkeypatch.setattr(cat, "_api", api)
    return cat


def test_each_step_of_a_read_is_written_with_counts_and_a_dns_failure_says_so(hub, monkeypatch):
    cat = _two_providers(hub, monkeypatch)
    result = asyncio.run(cat.refresh_extras(why="manual"))
    assert result["beta"] == "2 channels, 1 films, 0 series"
    assert result["eagle"].startswith("not read: doesn't resolve (DNS)")
    doc = catalogread.read(hub.db)
    assert doc["run"]["state"] == "done" and doc["run"]["why"] == "manual" and doc["run"]["what"] == "extras"
    beta, eagle = doc["providers"]["beta"], doc["providers"]["eagle"]
    assert beta["state"] == "done" and beta["last_counts"] == {"channels": 2, "films": 1, "series": 0}
    assert beta["steps"]["channels"] == {"state": "ok", "n": 2, "why": None}
    assert beta["steps"]["categories"]["n"] == 2 and beta["steps"]["saving"]["state"] == "ok"
    # One address that doesn't resolve: the films and series reads aren't waited for again.
    assert eagle["state"] == "failed" and eagle["why"] == "doesn't resolve (DNS)"
    assert {s["state"] for s in eagle["steps"].values()} == {"failed"} and len(eagle["steps"]) == 3
    # Nothing secret in the record.
    assert "gone.example" not in str(doc) and "'p'" not in str(doc)


def test_one_provider_read_leaves_the_others_status_alone(hub, monkeypatch):
    cat = _two_providers(hub, monkeypatch)
    asyncio.run(cat.refresh_extras())
    eagle_fails = cat._extra_fails().get("eagle")
    got = asyncio.run(cat.refresh_extras(only="beta", why="manual"))
    assert got["beta"].startswith("2 channels") and got["eagle"].startswith("not read")
    assert cat._extra_fails().get("eagle") == eagle_fails
    assert catalogread.read(hub.db)["run"]["what"] == "beta"


def test_read_now_starts_once_and_says_why_not(hub, monkeypatch):
    cat = hub.tv_catalog
    monkeypatch.setattr(cat, "_extra_logins", lambda: {"beta": {"username": "u", "password": "p", "servers": ["x"]}})
    monkeypatch.setattr(cat, "configured", lambda: False)
    gate = {}

    async def slow(**kw):
        gate["kw"] = kw
        await asyncio.sleep(0.05)
        return {}

    monkeypatch.setattr(cat, "refresh_extras", slow)

    async def go():
        first = cat.read_now("beta")
        second = cat.read_now("all")
        await cat._manual_task
        third = cat.read_now("nobody")
        return first, second, third

    first, second, third = asyncio.run(go())
    assert first[0] and gate["kw"] == {"only": "beta", "why": "manual"}
    assert not second[0] and "already running" in second[1]
    assert not third[0]


def test_a_run_cut_short_by_a_restart_is_not_shown_as_running(hub):
    catalogread.begin_run(hub.db, "all", "manual", now=time.time() - 120)
    catalogread.begin(hub.db, "beta")
    catalogread.step(hub.db, "beta", "films")
    view = catalogread.view(hub.db, busy=False)
    assert not view["running"] and view["run"]["state"] == "stopped"
    assert view["providers"]["beta"]["state"] == "failed" and "restarted" in view["providers"]["beta"]["why"]
    assert catalogread.view(hub.db, busy=True)["running"]


def test_dns_failures_are_told_apart():
    err = httpx.ConnectError("[Errno -2] Name or service not known")
    assert iptvaddr.is_dns(err) and iptvaddr.reason(err) == iptvaddr.DNS_WHY
    assert not iptvaddr.is_dns(httpx.ConnectError("[Errno 111] Connection refused"))


def test_the_page_has_refresh_buttons_and_follows_a_read(hub, people, home_client, monkeypatch):
    iptvplay.add_provider(hub, "Main TV", "http://main.test", "mainuser", "pw-main")
    iptvplay.add_provider(hub, "Beta TV", "http://beta.test", "betauser", "pw-beta")
    csrf = _sign_in(people, home_client)
    cat = hub.tv_catalog
    started = []
    monkeypatch.setattr(cat, "read_now",
                        lambda what="all": (started.append(what), (True, "Reading that provider's lists now."))[1])
    page = home_client.get("/admin/playlists").text  # on the Playlists page since Dec 23 2026, not Watching
    assert "Lists and guide" in page and "Refresh all now" in page and page.count(">Refresh now<") == 2
    r = home_client.post("/admin/iptv/read", data={"csrf": csrf, "what": "Beta-TV"},
                         headers={"referer": "http://testserver/admin/playlists"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/admin/playlists?m=Reading")
    assert started == ["Beta-TV"]
    # A running read: the card says which step, and the page polls the card.
    monkeypatch.setattr(cat, "busy", lambda: True)
    catalogread.begin_run(hub.db, "all", "manual")
    catalogread.begin(hub.db, "Beta-TV")
    catalogread.step(hub.db, "Beta-TV", "channels", "ok", 1234)
    catalogread.step(hub.db, "Beta-TV", "films")
    card = home_client.get("/admin/iptv/read").text
    assert "Reading films" in card and "1,234" in card and "data-running=1" in card and "Waiting" in card
    assert "pw-beta" not in card and "betauser" not in card
    assert "fetch('/admin/iptv/read" in home_client.get("/admin/playlists").text
    # Without a session the card is refused, and a form without the csrf does nothing.
    home_client.cookies.clear()
    assert home_client.get("/admin/iptv/read").status_code == 401
    assert home_client.post("/admin/iptv/read", data={"what": "all"}, follow_redirects=False).status_code in (401, 403)
    assert started == ["Beta-TV"]
