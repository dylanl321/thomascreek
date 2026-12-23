"""A Home row's "Show all" lists more than the row: the hub pages the row's long list (rowmore, GET /v1/tv/row)."""

from __future__ import annotations

import pytest

from hub import rewatch, rowmore, tvpicks
from hub.tvexplore import publish

from tests.test_tv_picks import EVENING, FILMS, LISTS, _library, _rows, _watch

SHOWS = list(rewatch.CLASSICS[:45]) + ["Bluey", "Paw Patrol: The Mighty Pups"]
KIDS = ("Bluey", "Paw Patrol: The Mighty Pups")


def _series(hub):
    """45 grown-up comfort shows on the classics list and two kids' ones, each with a picture."""
    hub.tv_catalog.ingest(
        vod=[{"stream_id": sid, "name": name, "year": str(year), "category_id": cat, "genre": genre,
              "tmdb": str(9000 + sid), **({"rating": "G"} if cat == "4" else {"rating": "R"})}
             for sid, name, year, genre, cat in FILMS],
        vod_categories=[{"category_id": "1", "category_name": "Films"}, {"category_id": "4", "category_name": "Kids"}],
        series=[{"series_id": 500 + n, "name": name, "category_id": "4" if name in KIDS else "2",
                 "genre": "Animation, Kids" if name in KIDS else "Comedy",
                 "cover": f"http://img.invalid/{n}.jpg", "rating": "TV-Y" if n >= 45 else "TV-14"}
                for n, name in enumerate(SHOWS)],
        series_categories=[{"category_id": "2", "category_name": "Shows"},
                           {"category_id": "4", "category_name": "Kids"}],
    )


@pytest.fixture
def house(hub, people, monkeypatch):
    rowmore.forget()
    monkeypatch.setattr(hub.policy, "now", lambda: EVENING.replace(tzinfo=hub.policy.tz))
    _library(hub)
    _series(hub)
    publish(hub, LISTS, can_request=False)
    yield people
    rowmore.forget()


def _all(phone, row_id, **params):
    """Every page of a row's Show all, as the apps walk it."""
    got, offset, seen_total = [], 0, None
    while offset is not None:
        body = phone.client.get("/v1/tv/row", headers=phone.h,
                                params={"id": row_id, "offset": offset, "limit": 10, **params}).json()
        seen_total = body["total"]
        got += body["items"]
        offset = body["next"]
    return got, seen_total


def test_shuffle_row_show_all_lists_every_classic_the_house_has(hub, house):
    dylan = house["phones"]["Dylan"]
    home = dylan.client.get("/v1/tv/explore", headers=dylan.h).json()
    row = _rows(home)["rewatch"]
    assert row["more"] is True and len(row["items"]) == rewatch.ROW_LIMIT  # 30 of the house's 46 classics

    items, total = _all(dylan, "rewatch")
    titles = [item["title"] for item in items]
    assert total == len(items) == 46  # 45 grown-up classics and Bluey
    assert titles[:30] == [item["title"] for item in row["items"]]  # the row first, in its own order
    assert len(set(titles)) == len(titles)
    assert all(item["play"] == "shuffle" for item in items)


def test_a_child_gets_only_kids_classics_in_show_all(hub, house):
    theo = house["phones"]["Theo"]
    items, total = _all(theo, "rewatch")
    assert {item["title"] for item in items} <= set(KIDS)
    assert total == len(items)
    adult = {name for _sid, name, _y, _g, cat in FILMS if cat == "1"}
    for row_id in ("season", "moment", "library"):
        got, _total = _all(theo, row_id) if theo.client.get(
            "/v1/tv/row", headers=theo.h, params={"id": row_id}).status_code == 200 else ([], 0)
        assert not {item["title"] for item in got} & adult


def test_personal_and_genre_rows_go_past_the_row(hub, house, monkeypatch):
    monkeypatch.setattr(tvpicks, "ROW_LIMIT", 3)
    _watch(hub, house["dylan"], 200, "Heat", n=3)
    dylan = house["phones"]["Dylan"]
    home = dylan.client.get("/v1/tv/explore", headers=dylan.h).json()
    rows = _rows(home)
    because = rows["because"]
    assert because["more"] is True and len(because["items"]) == 3
    items, total = _all(dylan, "because")
    assert [i["title"] for i in items[:3]] == [i["title"] for i in because["items"]]
    assert total > 3 and "Heat" not in {i["title"] for i in items}
    assert all(i["reason"] == because["reason"] for i in items)

    # Rows with a page of their own keep it, and say nothing new.
    for row in home["rows"]:
        if row.get("opens") or row["id"] in ("top10", "new", "popular", "acclaimed"):
            assert "more" not in row


def test_a_genre_row_lists_its_whole_genre(hub, house, monkeypatch):
    from hub import tvhome

    monkeypatch.setattr(tvhome, "SHELF_LIMIT", 5)
    rowmore.forget()
    library = rowmore._library(hub, "adult")
    comedy = tvhome.genre_titles(library, "genre_series:comedy", 500)
    assert len(comedy) >= 40
    assert tvhome.genre_titles(library, "genre_series:nope", 500) == []
    assert tvhome.genre_titles(library, "new_movies", 500) == []


def test_an_unknown_row_says_what_to_do(hub, house):
    dylan = house["phones"]["Dylan"]
    got = dylan.client.get("/v1/tv/row", headers=dylan.h, params={"id": "nope"})
    assert got.status_code == 404
    assert "Home" in got.json()["message"]
