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

    def find_titles(db, q, kind=None):
        return [i for i in ITEMS if q.casefold() in i["title"].casefold() and (not kind or i["kind"] == kind)]

    monkeypatch.setattr(iptvcanon, "find_titles", find_titles)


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
    assert "Find and test" in page and "in 2 of 2 sources" in page
    assert "MOVIES | ACTION" in page and "Not in Main TV" in page and "pw-beta" not in page and "beta.test" not in page
    assert "Lists and guide" in home_client.get("/admin/playlists").text
    home_client.cookies.clear()
    assert "MOVIES | ACTION" not in home_client.get("/admin/playlists?tab=find&q=gladiator").text


# -- every source, copies summed up, titles that look like one (Dec 23 2026) -----------------------------------------

TWINS = [
    {"id": "t1", "kind": "movie", "title": "Spider-Man", "year": 2002, "sources": [
        {"provider": "thomas-creek", "ref": "vod:thomas-creek:1", "stream_id": "1", "name": "|EN| Spider-Man 4K",
         "quality": "4K", "language": "EN"},
        {"provider": "thomas-creek", "ref": "vod:thomas-creek:2", "stream_id": "2", "name": "|EN| Spider-Man FHD",
         "quality": "FHD", "language": "EN"}]},
    {"id": "t2", "kind": "movie", "title": "Spiderman", "year": 2002, "sources": [
        {"provider": "Beta-TV", "ref": "vod:Beta-TV:4", "stream_id": "4", "name": "Spiderman (2002)",
         "quality": None, "language": "FR"}]},
    {"id": "t3", "kind": "movie", "title": "Spider-Man", "year": 2017, "sources": [
        {"provider": "Beta-TV", "ref": "vod:Beta-TV:9", "stream_id": "9", "name": "Spider-Man 2017",
         "quality": None, "language": None}]},
]


def _twins(hub, monkeypatch):
    _setup(hub, monkeypatch)

    monkeypatch.setattr(iptvcanon, "find_titles",
                        lambda db, q, kind=None: [i for i in TWINS if not kind or i["kind"] == kind])


def test_a_source_s_copies_sum_up_and_look_alike_titles_pair_but_not_another_year(hub, monkeypatch):
    _twins(hub, monkeypatch)
    found = titlelab.pair_twins(titlelab.find(hub, "spider"))
    by = {r["id"]: r for r in found["results"]}
    assert by["t1"]["twins"] == ["t2"] and by["t2"]["twins"] == ["t1"]
    assert by["t3"]["twins"] == []  # the 2017 film is another film with the same name
    main = by["t1"]["providers"][0]
    assert titlelab.summary(main["copies"]) == {"count": 2, "qualities": ["4K", "FHD"], "languages": ["EN"]}


def test_two_tmdb_ids_are_never_one_title():
    one = {"kind": "movie", "title": "Leo", "year": 2023, "providers": [{"copies": [{"tmdb": "1075794"}]}]}
    two = {"kind": "movie", "title": "Leo", "year": 2023, "providers": [{"copies": [{"tmdb": "1003596"}]}]}
    same = {"kind": "movie", "title": "Leo (Tamil)", "year": None, "providers": [{"copies": [{"tmdb": "1003596"}]}]}
    assert not titlelab._same(one, two) and titlelab._same(two, same)


def test_plex_joins_the_matching_title_or_stands_on_its_own(hub, monkeypatch):
    _twins(hub, monkeypatch)
    found = titlelab.find(hub, "spider")
    titlelab.add_plex(found, [
        {"id": "501", "kind": "movie", "title": "Spider-Man", "year": 2002, "tmdb": None, "resolution": "1080"},
        {"id": "502", "kind": "show", "title": "Spidey and Friends", "year": 2021, "tmdb": "1", "resolution": "sd"},
        {"id": "503", "kind": "episode", "title": "Spider-Man: Pilot", "year": 2002},
    ])
    by = {r["id"]: r for r in found["results"]}
    plex = [p for p in by["t1"]["providers"] if p["id"] == "plex"][0]
    assert plex["copies"][0]["quality"] == "1080P" and by["t1"]["carried_by"] == 2 and by["t1"]["copies"] == 3
    assert by["plex:502"]["kind"] == "series" and by["plex:502"]["carried_by"] == 1
    assert "plex:503" not in by  # episodes aren't titles
    assert all(any(p["id"] == "plex" for p in r["providers"]) for r in found["results"])
    assert titlelab.add_plex({"results": []}, None) == {"results": []}  # Plex off: nothing said


def test_combine_and_separate_save_overrides_from_the_find_tab(hub, people, home_client, monkeypatch):
    _twins(hub, monkeypatch)
    _sign_in(people, home_client)
    page = home_client.get("/admin/playlists?tab=find&q=spider").text
    assert "Might be the same film as" in page and "Combine into one" in page and "2 copies" in page
    assert page.count("Combine into one") == 1  # each pair once
    calls = []
    monkeypatch.setattr(iptvcanon, "merge", lambda db, ids: calls.append(("merge", ids)) or {"ok": True})
    monkeypatch.setattr(iptvcanon, "split", lambda db, i, p, s: calls.append(("split", i, p, s)) or {"ok": True})
    csrf = page.split("name=csrf value='")[1].split("'")[0]
    got = home_client.post("/admin/playlists/combine", data={"csrf": csrf, "keep": "t1", "other": "t2",
                                                              "q": "spider", "kind": ""}, follow_redirects=False)
    assert got.status_code == 303 and "tab=find" in got.headers["location"] and "q=spider" in got.headers["location"]
    got = home_client.post("/admin/playlists/separate", data={"csrf": csrf, "id": "t1", "provider": "thomas-creek",
                                                               "stream_id": "2", "q": "spider"},
                           follow_redirects=False)
    assert got.status_code == 303
    assert calls == [("merge", ["t1", "t2"]), ("split", "t1", "thomas-creek", "2")]
    assert home_client.post("/admin/playlists/combine", data={"keep": "t1", "other": "t2"},
                            follow_redirects=False).status_code in (401, 403)


def test_plex_comes_from_the_kept_library_with_its_tmdb_id(hub, people, home_client, monkeypatch):
    _twins(hub, monkeypatch)
    doc = {"movies": [{"id": "7", "kind": "movie", "title": "Spider-Man", "year": 2002, "tmdb": "557",
                       "resolution": "2160p"}, {"id": "8", "kind": "movie", "title": "Gladiator", "year": 2000}],
           "shows": [{"id": "9", "kind": "series", "title": "Spider City", "year": 2020, "tmdb": "5"}]}
    assert [r["id"] for r in titlelab.plex_rows(doc, "spiderman")] == ["7"]

    async def load():
        return doc

    monkeypatch.setattr(type(hub.plex), "enabled", True, raising=False)
    monkeypatch.setattr(hub.plex_library, "load", load)
    _sign_in(people, home_client)
    page = home_client.get("/admin/playlists?tab=find&q=spider").text
    assert "557" in page and "Spider City" in page and "Gladiator (2000)" not in page


def test_a_plex_film_past_the_limit_keeps_its_providers_and_a_broad_word_stays_short(hub, monkeypatch):
    _twins(hub, monkeypatch)
    found = titlelab.find(hub, "spider", limit=1)
    assert [r["id"] for r in found["results"]] == ["t2"] and found["more"] == 2
    rows = [{"id": "7", "kind": "movie", "title": "Spider-Man", "year": 2017}]
    rows += [{"id": f"x{i}", "kind": "movie", "title": f"Spider Film {i}", "year": 1990} for i in range(40)]
    titlelab.add_plex(found, rows, limit=5)
    by = {r["id"]: r for r in found["results"]}
    assert "plex:7" not in by and by["t3"]["carried_by"] == 2  # past the limit, still shown with its provider
    assert len(found["results"]) == 6 and found["more"] == 1 + 36
