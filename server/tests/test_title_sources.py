"""A title's page lists every source that carries it: one line per provider with its copies folded under it, and
Plex when the house has it (Dec 23 2026). Names only, never an address; children get only what their level allows."""

from __future__ import annotations

from hub.iptvcanon import observe
from hub.tvexplore import PLEX_INDEX

from tests.test_tv_api import _library

PATH = "/v1/tv/catalog/sources"


def _two_providers(hub):
    _library(hub)
    hub.tv_catalog.ingest(
        vod=[{"stream_id": 100, "name": "Drama Movie 4K", "category_id": "3"},
             {"stream_id": 102, "name": "Drama Movie", "category_id": "3"},
             {"stream_id": 101, "name": "Kids Movie", "category_id": "4"}],
        vod_categories=[{"category_id": "3", "category_name": "Drama"}, {"category_id": "4", "category_name": "Kids"}])
    observe(hub.db, [
        {"provider": "thomas-creek", "kind": "movie", "stream_id": "100", "tmdb": "77", "year": 2020,
         "name": "Drama Movie 4K"},
        {"provider": "thomas-creek", "kind": "movie", "stream_id": "102", "tmdb": "77", "year": 2020,
         "name": "Drama Movie"},
        {"provider": "beta", "kind": "movie", "stream_id": "55", "tmdb": "77", "year": 2020,
         "name": "ES| Drama Movie"},
        {"provider": "thomas-creek", "kind": "movie", "stream_id": "101", "tmdb": "88", "year": 2020,
         "name": "Kids Movie"},
    ])
    hub.db.kv_set("iptv.provider_names", {"thomas-creek": "Alpha TV", "beta": "Beta TV"})
    hub.db.kv_set(PLEX_INDEX, [{"kind": "movie", "id": "9", "title": "Drama Movie", "year": 2020, "tmdb": 77,
                                "rating": "R"},
                               {"kind": "movie", "id": "10", "title": "Kids Movie", "year": 2020, "tmdb": 88,
                                "rating": "G"}])


def test_every_source_with_copies_folded_under_each(hub, people):
    _two_providers(hub)
    dylan = people["phones"]["Dylan"]
    got = dylan.client.get(PATH, headers=dylan.h, params={"movie_id": "vod:thomas-creek:102"})
    assert got.status_code == 200, got.text
    body = got.json()
    assert [line["kind"] for line in body["lines"]] == ["plex", "iptv", "iptv"]
    plex, main, other = body["lines"]
    assert plex["versions"][0]["ref"] == "vod:plex:9"
    assert main["main"] is True and main["summary"] == "2 versions · up to 4K"
    assert [v["ref"] for v in main["versions"]] == ["vod:thomas-creek:100", "vod:thomas-creek:102"]
    assert main["versions"][0]["label"] == "4K"
    assert other["versions"][0]["label"] == "Spanish"
    assert body["copies"] == 4 and body["line"] == "In 3 sources · 4 versions"
    assert "http" not in got.text and "password" not in got.text


def test_a_plex_page_finds_the_providers_copies(hub, people):
    _two_providers(hub)
    dylan = people["phones"]["Dylan"]
    body = dylan.client.get(PATH, headers=dylan.h, params={"movie_id": "vod:plex:9"}).json()
    assert [line["kind"] for line in body["lines"]] == ["plex", "iptv", "iptv"]


def test_a_child_gets_only_what_their_level_allows(hub, people):
    _two_providers(hub)
    theo = people["phones"]["Theo"]
    assert theo.client.get(PATH, headers=theo.h, params={"movie_id": "vod:thomas-creek:102"}).status_code == 404
    assert theo.client.get(PATH, headers=theo.h, params={"movie_id": "vod:plex:9"}).status_code == 404
    kid = theo.client.get(PATH, headers=theo.h, params={"movie_id": "vod:thomas-creek:101"})
    assert kid.status_code == 200, kid.text
    assert [line["kind"] for line in kid.json()["lines"]] == ["plex", "iptv"]
    # The whole folded catalog is grown-up only.
    assert theo.client.get("/v1/tv/catalog", headers=theo.h).json() == {"items": []}


def test_missing_and_wrong_ids_say_so(hub, people):
    _two_providers(hub)
    dylan = people["phones"]["Dylan"]
    assert dylan.client.get(PATH, headers=dylan.h).status_code == 400
    assert dylan.client.get(PATH, headers=dylan.h, params={"movie_id": "series:thomas-creek:50"}).status_code == 400
    assert dylan.client.get(PATH, headers=dylan.h, params={"movie_id": "vod:thomas-creek:nope"}).status_code == 404


def test_plex_never_claims_another_film_of_the_same_name(hub, people):
    from hub.titlesources import _plex_match

    rows = [{"kind": "movie", "id": "1", "title": "Dune", "year": 1984, "tmdb": 841},
            {"kind": "movie", "id": "2", "title": "Dune", "year": 2021, "tmdb": None},
            {"kind": "movie", "id": "3", "title": "Spider-Man", "year": 2002, "tmdb": 557}]
    hub.db.kv_set(PLEX_INDEX, rows)

    def match(title, year, tmdb=None):
        return (_plex_match(hub, "movie", title, year, tmdb) or {}).get("id")

    assert match("Dune", 2021) == "2" and match("Dune", 1984) == "1"
    assert match("Dune", 1984, "9999") is None  # its own TMDB id says it is a different film
    assert match("Dune", None) is None  # no year: two films carry the name, so neither is claimed
    assert match("Dune", 2000) is None
    assert match("Spiderman", 2002) == "3" and match("Spiderman", None) == "3"
    hub.db.kv_set(PLEX_INDEX, rows[:1])  # a new index is read, not the one held
    assert match("Spiderman", 2002) is None
