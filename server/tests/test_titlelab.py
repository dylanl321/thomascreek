"""One title everywhere: the Playlists lab's cross-provider table (Dec 6 2026)."""

from __future__ import annotations

from hub import iptvcanon, iptvplay, titlelab

from .test_admin_page import _sign_in

MAIN = {"movies": [{"id": "vod:thomas-creek:1", "name": "|EN| Gladiator (2000) 4K", "tmdb": "98", "year": "2000",
                    "category": "EN | 4K MOVIES", "cover": "https://img.test/g.jpg"}],
        "series": [], "channels": [{"key": "xc:thomas-creek:7", "name": "US| ESPN HD", "epg_id": "espn.us",
                                    "category": "US| SPORTS", "catchup_days": 3}],
        "guide": {"xc:thomas-creek:7": [{"title": "Game"}, {"title": "News"}]}}
BETA = {"movies": [{"id": "vod:Beta-TV:4", "name": "Gladiator 2000 MULTI", "cat": "9"}], "series": [],
        "channels": [], "categories": {"vod": {"9": "MOVIES | ACTION"}}}
ITEMS = [
    {"id": "m1", "kind": "movie", "title": "Gladiator", "year": 2000, "sources": [
        {"provider": "thomas-creek", "ref": "vod:thomas-creek:1", "name": "|EN| Gladiator (2000) 4K", "quality": "4K",
         "language": "EN"},
        {"provider": "Beta-TV", "ref": "vod:Beta-TV:4", "name": "Gladiator 2000 MULTI", "quality": None,
         "language": None}]},
    {"id": "m2", "kind": "movie", "title": "Gladiator Days", "year": 2019, "sources": [
        {"provider": "Beta-TV", "ref": "vod:Beta-TV:5", "name": "Gladiator Days", "quality": None, "language": None}]},
    {"id": "c1", "kind": "live", "title": "ESPN", "year": None, "sources": [
        {"provider": "thomas-creek", "ref": "xc:thomas-creek:7", "name": "US| ESPN HD", "quality": "HD",
         "language": None}]},
]


def _setup(hub, monkeypatch):
    iptvplay.add_provider(hub, "Main TV", "http://main.test", "mainuser", "pw-main")
    iptvplay.add_provider(hub, "Beta TV", "http://beta.test", "betauser", "pw-beta")
    cat = hub.tv_catalog
    monkeypatch.setattr(cat, "load", lambda: MAIN)
    monkeypatch.setattr(cat, "extra", lambda pid: BETA if pid == "Beta-TV" else {})

    def search(db, q="", kind=None, *, last_built=False):
        assert last_built  # the last index built, never a rebuild on a page view
        return {"items": [i for i in ITEMS
                          if q.casefold() in i["title"].casefold() and (not kind or i["kind"] == kind)]}

    monkeypatch.setattr(iptvcanon, "search", search)


def test_a_title_lists_every_provider_with_what_its_own_row_says(hub, monkeypatch):
    _setup(hub, monkeypatch)
    found = titlelab.find(hub, "gladiator")
    first = found["results"][0]
    assert first["title"] == "Gladiator" and first["carried_by"] == 2 and first["copies"] == 2
    main, beta = first["providers"]
    assert main["main"] and main["copies"][0]["category"] == "EN | 4K MOVIES" and main["copies"][0]["tmdb"] == "98"
    assert main["copies"][0]["art"] == ["poster"]
    assert beta["copies"][0]["category"] == "MOVIES | ACTION" and beta["copies"][0]["tmdb"] is None
    assert found["results"][1]["title"] == "Gladiator Days"
    assert found["results"][1]["providers"][0]["copies"] == []  # Main doesn't carry it, and still has a row
    espn = titlelab.find(hub, "espn", kind="live")["results"][0]
    copy = espn["providers"][0]["copies"][0]
    assert copy["guide_id"] == "espn.us" and copy["programmes"] == 2 and copy["catchup_days"] == 3
    assert titlelab.find(hub, "g")["results"] == []


def test_the_find_tab_draws_the_table_for_a_signed_in_admin_only(hub, people, home_client, monkeypatch):
    _setup(hub, monkeypatch)
    _sign_in(people, home_client)
    page = home_client.get("/admin/playlists?tab=find&q=gladiator").text
    assert "One title everywhere" in page and "carried by 2 of 2 providers" in page
    assert "MOVIES | ACTION" in page and "Not carried" in page and "pw-beta" not in page and "beta.test" not in page
    assert "Lists and guide" in home_client.get("/admin/playlists").text
    home_client.cookies.clear()
    assert "MOVIES | ACTION" not in home_client.get("/admin/playlists?tab=find&q=gladiator").text
