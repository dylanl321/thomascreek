"""Porn from the IPTV providers never fills a row the hub builds, for anyone (Dylan, Dec 6 2026: it showed in the
living room's New movies row). A grown-up still finds it by asking: the category itself, or a search for it."""

from __future__ import annotations

from hub import adultcontent, tvhome
from hub.tvexplore import publish


def test_adult_categories_and_marks():
    for name in ("For Adults", "XXX", "VOD | ADULTS", "Adult 18+", "18+ Movies", "Adults Only", "EN| ADULT",
                 "Porn", "Erotic Films", "XXX | Hot", "+18"):
        assert adultcontent.category(name), name
    for name in ("Action", "Adult Swim", "Young Adult", "Kids", "Movies 2018", "Family", "Adult Animation", None, ""):
        assert not adultcontent.category(name), name
    for name in ("[XXX] Hot Night", "XXX - Hot Night", "18+ | Night", "Night (18+)", "Brazzers Exxtra",
                 "|ADULT| Something",
                 "[X][Private] Something 4", "[PurePleasures] Something 3", "[BangBros] Elf Special", "Night Out XXX"):
        assert adultcontent.title(name), name
    # Ordinary titles with a word in common stay.
    for name in ("xXx", "xXx: Return of Xander Cage", "Sex Education", "Adult Beginners", "The Adults",
                 "EN - The Matrix (1999)", "Fifty Shades of Grey"):
        assert not adultcontent.title(name), name
    assert adultcontent.row({"name": "Night", "category": "For Adults"})
    assert adultcontent.row({"title": "Night", "genres": ["Adult"]})
    assert adultcontent.row({"title": "Night", "rating": "XXX"})
    assert not adultcontent.row({"title": "Night", "genres": ["Drama"], "rating": "R", "category": "Movies"})


def _shelf_row(i: int, title: str, category: str, added: int) -> dict:
    ident = f"vod:p:{i}"
    return {"kind": "movie", "title": title, "year": 2026, "genres": ["Drama"], "rating": None, "added": added,
            "category": category, "availability": "play", "poster_url": f"/v1/art/poster/{ident}",
            "backdrop_url": f"/v1/art/backdrop/{ident}", "art_known": True, "movie_id": ident}


def test_new_movies_shelf_leaves_porn_out_even_when_it_is_newest():
    films = [_shelf_row(i, f"Film {i}", "Movies", 1000 + i) for i in range(10)]
    porn = [_shelf_row(100 + i, f"Hot {i}", "For Adults", 9000 + i) for i in range(10)]
    tagged = [_shelf_row(200, "[XXX] Tagged", "Movies", 9999)]
    rows = {row["id"]: row for row in tvhome.build_shelves(films + porn + tagged)}
    titles = [card["title"] for card in rows["new_movies"]["items"]]
    assert titles[0] == "Film 9" and not any("Hot" in t or "Tagged" in t for t in titles)


def _catalog(hub) -> None:
    hub.tv_app.set_kids_categories(["Kids"])
    hub.tv_catalog.ingest(vod=[
        {"stream_id": 1, "name": "Good Film", "year": "2026", "category_id": "1", "stream_icon": "http://art.test/a.jpg",
         "added": "1700000000"},
        {"stream_id": 2, "name": "Other Film", "year": "2025", "category_id": "1", "stream_icon": "http://art.test/b.jpg",
         "added": "1700000100"},
        {"stream_id": 3, "name": "Third Film", "year": "2024", "category_id": "1", "stream_icon": "http://art.test/c.jpg",
         "added": "1700000200"},
        {"stream_id": 4, "name": "Hot Night", "year": "2026", "category_id": "6", "stream_icon": "http://art.test/x.jpg",
         "added": "1800000000"},
        {"stream_id": 5, "name": "[XXX] Tagged", "year": "2026", "category_id": "1", "stream_icon": "http://art.test/y.jpg",
         "added": "1800000100"},
        {"stream_id": 6, "name": "Cartoon", "year": "2026", "category_id": "4", "stream_icon": "http://art.test/k.jpg",
         "rating": "G", "added": "1700000300"},
    ], vod_categories=[{"category_id": "1", "category_name": "Movies"},
                       {"category_id": "6", "category_name": "For Adults"},
                       {"category_id": "4", "category_name": "Kids"}])


def _titles(body: dict) -> set[str]:
    out = set()
    for card in [body.get("hero") or {}, *(body.get("heroes") or [])]:
        out.add(card.get("title"))
    for row in body.get("rows") or []:
        out |= {card.get("title") for card in row.get("items") or []}
    return out


def test_no_explore_row_or_hero_carries_porn(hub, people):
    _catalog(hub)
    publish(hub, None, can_request=False)
    for who in ("Dylan", "Theo"):
        phone = people["phones"][who]
        for profile in ("adult", "kids"):
            body = phone.client.get(f"/v1/tv/explore?profile={profile}", headers=phone.h).json()
            titles = _titles(body)
            assert not {"Hot Night", "[XXX] Tagged", "Tagged"} & titles, (who, profile, titles)
    dylan = people["phones"]["Dylan"]
    body = dylan.client.get("/v1/tv/explore", headers=dylan.h).json()
    assert "Good Film" in _titles(body)


def test_all_films_page_hides_the_adult_category_unless_asked(hub, people):
    _catalog(hub)
    dylan = people["phones"]["Dylan"]
    page = dylan.client.get("/v1/tv/movies", headers=dylan.h, params={"limit": 50, "sort": "added"}).json()
    names = {row["name"] for row in page["movies"]}
    assert "Hot Night" not in names and "Good Film" in names
    # A grown-up who picks the category still gets it.
    page = dylan.client.get("/v1/tv/movies", headers=dylan.h, params={"limit": 50, "category": "For Adults"}).json()
    assert {row["name"] for row in page["movies"]} == {"Hot Night"}
    # So does a search that asks.
    found = dylan.client.get("/v1/tv/library/search", headers=dylan.h, params={"q": "adult hot"}).json()
    assert found is not None
    plain = dylan.client.get("/v1/tv/library/search", headers=dylan.h, params={"q": "hot night"}).json()
    assert "Hot Night" not in {card.get("name") for card in plain.get("movies") or []}
