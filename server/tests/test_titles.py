"""Universal title search: one card per film, across Plex, IPTV and Jellyseerr."""

from __future__ import annotations

import pytest

from hub.titles import merge, request_title


def _plex_on(hub, rows):
    hub.plex.cfg.enabled = True
    hub.plex.cfg.url = "http://plex.test"

    async def search_with_ids(q, limit=20):
        return rows

    hub.plex.search_with_ids = search_with_ids


def _seerr_on(hub, rows, details=None, submitted=None):
    hub.jellyseerr.cfg.enabled = True
    hub.jellyseerr.cfg.url = "http://seerr.test"

    async def search_raw(q):
        return rows

    async def fake_details(kind, tmdb, fresh=False):
        return details or {
            "title": "The Matrix", "posterPath": "/m.jpg",
            "releases": {"results": [{"iso_3166_1": "US", "release_dates": [{"certification": "PG"}]}]},
        }

    async def submit(kind, tmdb, seasons):
        if submitted is not None:
            submitted.append((kind, tmdb))
        return {"id": 44}

    hub.jellyseerr.search_raw = search_raw
    hub.jellyseerr.details = fake_details
    hub.jellyseerr.submit = submit


def _iptv(hub):
    hub.tv_app.set_kids_categories(["Kids"])
    hub.tv_catalog.ingest(
        live=[{"stream_id": 7, "name": "ESPN", "num": 8, "category_id": "1", "stream_icon": "https://img.example/espn.png",
               "epg_channel_id": "espn.us", "tv_archive": 1, "tv_archive_duration": 4},
              {"stream_id": 8, "name": "Cartoon Network", "num": 9, "category_id": "2",
               "stream_icon": "http://user:s3cret-tv@img.example/cn.png", "epg_channel_id": "cn.us"}],
        live_categories=[{"category_id": "1", "category_name": "Sports"}, {"category_id": "2", "category_name": "Kids"}],
        vod=[{"stream_id": 100, "name": "The Matrix", "year": "1999", "category_id": "3",
              "stream_icon": "https://img.example/matrix.png"}],
        vod_categories=[{"category_id": "3", "category_name": "Movies"}],
        series=[], series_categories=[],
        xmltv=_guide(),
    )


def _guide() -> bytes:
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    def stamp(delta):
        return (now + delta).strftime("%Y%m%d%H%M%S +0000")
    soon = stamp(timedelta(hours=5))
    later = stamp(timedelta(hours=6))
    past = stamp(timedelta(hours=-2))
    past_end = stamp(timedelta(hours=-1))
    return f"""<?xml version="1.0"?><tv>
      <programme start="{soon}" stop="{later}" channel="espn.us"><title>The Matrix</title></programme>
      <programme start="{past}" stop="{past_end}" channel="espn.us"><title>ESPN Tonight</title></programme>
    </tv>""".encode()


@pytest.mark.asyncio
async def test_one_card_merges_plex_iptv_and_tmdb(hub, people):
    _plex_on(hub, [{
        "id": "555", "title": "The Matrix", "year": 1999, "kind": "movie", "rating": "R",
        "poster_url": "/v1/media/art?path=%2Flibrary%2F1", "summary": "A film",
        "tmdb": "603", "imdb": "tt0133093", "tvdb": None, "resolution": "4k",
    }])
    _seerr_on(hub, [{
        "id": 603, "mediaType": "movie", "title": "The Matrix", "releaseDate": "1999-03-31",
        "posterPath": "/m.jpg", "overview": "A film",
        "mediaInfo": {"status": 5, "ratingKey": "555"},
    }])
    _iptv(hub)
    dylan = people["phones"]["Dylan"]
    page = dylan.client.get("/v1/titles/search", headers=dylan.h, params={"q": "matrix"}).json()
    cards = [c for c in page["titles"] if c["title"] == "The Matrix"]
    assert len(cards) == 1, page
    card = cards[0]
    assert card["id"] == "tmdb:movie:603"
    assert card["ids"]["imdb"] == "tt0133093"
    labels = [o["label"] for o in card["offers"]]
    assert "In Plex (4K)" in labels
    assert "IPTV VOD" in labels
    assert any(label.startswith("Airs ") and "ESPN" in label for label in labels)
    plex = next(o for o in card["offers"] if o["source"] == "plex")
    assert plex["plex_id"] == "555" and plex["play_on_phone"] is True
    vod = next(o for o in card["offers"] if o["label"] == "IPTV VOD")
    assert vod["params"]["movie_id"] == "vod:thomas-creek:100"
    assert card["request"]["status"] == "available" and card["request"]["can_request"] is False
    assert "s3cret-tv" not in str(page)


@pytest.mark.asyncio
async def test_catchup_and_live_channel_cards(hub, people):
    _iptv(hub)
    dylan = people["phones"]["Dylan"]
    page = dylan.client.get("/v1/titles/search", headers=dylan.h, params={"q": "espn"}).json()
    sports = next(c for c in page["titles"] if c["title"] == "ESPN Tonight")
    assert sports["offers"][0]["label"].startswith("Catch-up until")
    assert sports["offers"][0]["params"]["kind"] == "catchup"
    espn = next(c for c in page["titles"] if c["kind"] == "channel")
    assert espn["title"] == "ESPN" and espn["offers"][0]["params"]["channel_key"] == "xc:thomas-creek:7"


@pytest.mark.asyncio
async def test_kids_only_see_allowed_ratings_and_ask_a_parent(hub, people):
    _plex_on(hub, [
        {"id": "1", "title": "Bluey", "year": 2018, "kind": "show", "rating": "TV-Y", "tmdb": "82728",
         "imdb": None, "tvdb": None, "resolution": "1080", "poster_url": None, "summary": None},
        {"id": "2", "title": "The Matrix", "year": 1999, "kind": "movie", "rating": "R", "tmdb": "603",
         "imdb": None, "tvdb": None, "resolution": "4k", "poster_url": None, "summary": None},
    ])
    _seerr_on(hub, [
        {"id": 82728, "mediaType": "tv", "title": "Bluey", "firstAirDate": "2018-10-01", "posterPath": "/b.jpg",
         "overview": "A pup", "mediaInfo": {}},
        {"id": 603, "mediaType": "movie", "title": "The Matrix", "releaseDate": "1999-03-31", "posterPath": "/m.jpg",
         "overview": "Nope", "mediaInfo": {}},
    ], details={
        "title": "Bluey",
        "contentRatings": {"results": [{"iso_3166_1": "US", "rating": "TV-Y"}]},
    })

    async def details(kind, tmdb, fresh=False):
        if int(tmdb) == 603:
            return {"title": "The Matrix", "releases": {"results": [
                {"iso_3166_1": "US", "release_dates": [{"certification": "R"}]}]}}
        return {"title": "Bluey", "contentRatings": {"results": [{"iso_3166_1": "US", "rating": "TV-Y"}]}}

    hub.jellyseerr.details = details
    theo = people["phones"]["Theo"]
    page = theo.client.get("/v1/titles/search", headers=theo.h, params={"q": "blue"}).json()
    assert [c["title"] for c in page["titles"]] == ["Bluey"]
    assert page["titles"][0]["request"]["status"] == "available"
    assert page["titles"][0]["request"]["can_request"] is False
    grown = theo.client.post("/v1/titles/request", headers=theo.h, json={"media_id": "movie:603"})
    assert grown.status_code == 403 and grown.json()["ask_parent"] is True
    asked = theo.client.post("/v1/titles/request", headers=theo.h, json={"media_id": "tv:82728"})
    assert asked.status_code == 200, asked.text
    assert asked.json()["status"] == "waiting"
    row = hub.db.one("SELECT status FROM requests WHERE kind='media' ORDER BY created_at DESC")
    assert row["status"] == "waiting"
    note = hub.db.one("SELECT title FROM inbox WHERE cat='requests' ORDER BY ts DESC")
    assert "Bluey" in note["title"]


@pytest.mark.asyncio
async def test_adult_request_goes_to_jellyseerr(hub, people):
    sent = []
    _seerr_on(hub, [], submitted=sent)
    hub.config.hub.live_actions = ["media.approve"]
    dylan = people["phones"]["Dylan"]
    body = dylan.client.post("/v1/titles/request", headers=dylan.h, json={"media_id": "movie:603"})
    assert body.status_code == 200, body.text
    assert body.json()["status"] == "requested" and sent == [("movie", 603)]


def _programme(title, hours, channel="TBS", key="xc:thomas-creek:9"):
    from datetime import datetime, timedelta, timezone
    at = datetime.fromtimestamp(1_800_000_000, timezone.utc) + timedelta(hours=hours)
    return {"title": title, "start": at.isoformat(), "channel_name": channel, "channel_key": key}


def _found(hub, q, tv=True, **sources):
    from hub.policy import Subject
    subject = Subject(person_id="p", role="admin", tv=tv, tv_id="tv" if tv else None)
    iptv = {"movies": [], "series": [], "programmes": [], "channels": [], **sources.pop("iptv", {})}
    return merge(hub, subject, q, plex=sources.pop("plex", []), seerr=sources.pop("seerr", []), iptv=iptv,
                 waiting={}, now=1_800_000_000)


SEINFELD = {"id": "70", "title": "Seinfeld", "year": 1989, "kind": "show", "rating": "TV-PG", "tmdb": "1400",
            "imdb": None, "tvdb": None}


def test_the_show_comes_before_its_airings(hub):
    """Dec 26 2026: "seinf" on the TV listed 13 airings above the show in Plex."""
    airings = [_programme("Seinfeld", h) for h in range(-1, 12)] + [_programme("Seinfeld Reunion", 3)]
    page = _found(hub, "seinf", plex=[SEINFELD],
                  iptv={"programmes": airings, "series": [{"id": "series:thomas-creek:5", "name": "Seinfeld"}]})
    assert page["groups"] == ["plex", "shows", "live", "later"]
    card = page["titles"][0]
    assert card["title"] == "Seinfeld" and card["offers"][0]["group"] == "plex"
    assert next(o for o in card["offers"] if o.get("series_id"))["group"] == "shows"
    assert {o["group"] for o in card["offers"] if o["source"] == "guide"} == {"live", "later"}
    assert page["titles"][1]["title"] == "Seinfeld Reunion"


def test_a_channel_by_its_name_comes_first(hub):
    espn = {"key": "xc:thomas-creek:7", "name": "US: ESPN HD", "display_name": "ESPN"}
    film = {"id": "vod:thomas-creek:3", "name": "ESPN Films: The Decision"}
    page = _found(hub, "espn", iptv={"channels": [espn], "movies": [film]})
    assert page["groups"] == ["live", "movies"]
    # A film that fits as well as the channel does keeps its place in front.
    fox = {"key": "xc:thomas-creek:8", "name": "FOX 5", "display_name": "FOX 5"}
    page = _found(hub, "fox", iptv={"channels": [fox], "movies": [{"id": "vod:thomas-creek:4", "name": "Fox Trap"}]})
    assert page["groups"] == ["movies", "live"]


def test_airings_do_not_push_titles_off_the_page(hub):
    airings = [_programme(f"Star Night {i}", i + 1) for i in range(15)]
    film = {"id": "vod:thomas-creek:6", "name": "A Star Is Born"}
    page = _found(hub, "star", iptv={"programmes": airings, "movies": [film]})
    assert len(page["titles"]) == 12 and page["titles"][0]["title"] == "A Star Is Born"


def test_a_plex_episode_leads_to_its_show(hub):
    episode = {"id": "7012", "title": "Seinfeld: The Contest", "kind": "episode", "show": "Seinfeld", "show_id": "70",
               "year": 1992}
    alone = _found(hub, "contest", plex=[episode])["titles"][0]["offers"][0]
    assert alone["plex_id"] == "7012" and alone["plex_show_id"] == "70"
    both = _found(hub, "seinf", plex=[SEINFELD, {**episode, "year": None}])["titles"]
    assert [o["plex_id"] for o in both[0]["offers"]] == ["70"]


def _episode(show, name, show_id, year, ident="7012", **more):
    return {"id": ident, "title": f"{show}: {name}", "kind": "episode", "show": show, "show_id": show_id, "year": year,
            "episode_title": name, "subtitle": f"S2 E5 \u00b7 {name}", "tmdb": "55", "imdb": None, "tvdb": None, **more}


def test_a_show_and_its_episodes_are_one_card(hub):
    """Dec 28 2026: "friends" listed Friends twice: the show of 1994 and an episode's year, 1999."""
    show = {"id": "80", "title": "Friends", "year": 1994, "kind": "show", "tmdb": "1668", "imdb": None, "tvdb": None}
    episode = _episode("Friends", "The One with the Friends", "80", 1999)
    for rows in ([show, episode], [episode, show]):
        cards = _found(hub, "friends", plex=rows)["titles"]
        assert [(c["title"], c["year"], c["ids"]["tmdb"]) for c in cards] == [("Friends", 1994, "1668")]
        assert {o["plex_show_id"] for o in cards[0]["offers"]} == {"80"}


def test_plex_hits_fit_the_words_and_the_best_name_leads(hub):
    """Dec 28 2026: "digger" put Modern Family and Ultraviolet, from Plex, above the film Digger."""
    plex = [{"id": "1", "title": "Ultraviolet", "year": 2006, "kind": "movie"},
            _episode("Modern Family", "The Gold Digger", "90", 2012)]
    page = _found(hub, "digger", plex=plex, iptv={"movies": [_vod(1, "EN - Digger (2026)")]})
    assert page["groups"] == ["movies", "plex"]
    assert [c["title"] for c in page["titles"]] == ["Digger", "Modern Family"]
    assert page["titles"][1]["offers"][0]["label"] == "In Plex: S2 E5 \u00b7 The Gold Digger"
    # A small typo and a title's original name still find it.
    assert _found(hub, "seinfield", plex=[SEINFELD])["titles"]
    heist = {"id": "3", "title": "Money Heist", "kind": "show", "year": 2017, "original_title": "La casa de papel"}
    assert _found(hub, "casa de papel", plex=[heist])["titles"]


def test_only_a_title_nobody_has_is_a_request(hub):
    row = {"id": 9, "mediaType": "movie", "title": "Seinfeld the Movie", "mediaInfo": {}}
    assert _found(hub, "seinf", tv=False, seerr=[row])["groups"] == ["request"]
    # A TV can't ask for it: nothing it could draw, so it takes no place there.
    assert _found(hub, "seinf", seerr=[row]) == {"query": "seinf", "groups": [], "titles": []}


def _tmdb(*titles, year=2020):
    return [{"id": 900 + i, "mediaType": "movie", "title": t, "releaseDate": f"{year}-01-01", "mediaInfo": {}}
            for i, t in enumerate(titles)]


def _vod(ident, name, year=None):
    return {"id": f"vod:thomas-creek:{ident}", "name": name, "year": year}


def _movie_ids(page):
    return {o["params"]["movie_id"] for c in page["titles"] for o in c["offers"] if o.get("group") == "movies"}


@pytest.mark.parametrize("tv", [True, False])
def test_titles_nobody_has_do_not_push_the_providers_films_off(hub, tv):
    """Dec 28 2026: "digger" on the TV as a grown-up found nothing. TMDB's twelve filled the page, a TV draws none of
    them, and the provider's film was cut. A child's TMDB rows are filtered, so a child did find it."""
    others = _tmdb(*[f"Digger {i}" for i in range(12)])
    films = [_vod(1, "EN - Digger (2026)"), _vod(2, "EN - Gold Digger (2019)")]
    page = _found(hub, "digger", tv=tv, seerr=others, iptv={"movies": films})
    assert _movie_ids(page) == {"vod:thomas-creek:1", "vod:thomas-creek:2"}
    assert (page["titles"][0]["title"], page["titles"][0]["year"]) == ("Digger", 2026)
    assert len(page["titles"]) == (2 if tv else 12)


def test_a_providers_name_joins_the_same_films_card(hub):
    page = _found(hub, "digger", tv=False, seerr=_tmdb("Digger", year=2026),
                  iptv={"movies": [_vod(1, "EN - Digger (2026)"), _vod(2, "EN - Digger (1993)")]})
    assert [(c["title"], c["year"], c["id"]) for c in page["titles"]] == [
        ("Digger", 2026, "tmdb:movie:900"), ("Digger", 1993, "name:movie:digger:1993")]
    ids = [c["offers"][0]["params"]["movie_id"] for c in page["titles"]]
    assert ids == ["vod:thomas-creek:1", "vod:thomas-creek:2"]


def test_the_for_adults_section_stays_out_unless_asked_and_a_childs_level_counts(hub, people):
    hub.tv_app.set_kids_categories(["Kids"])
    names = {1: ("Night Movie", "9"), 2: ("Night Drama", "3"), 3: ("[XXX] Night", "3"), 4: ("Night Owls", "2"),
             5: ("Night Train", "2")}
    hub.tv_catalog.ingest(live=[], live_categories=[], series=[], series_categories=[], xmltv=b"<tv></tv>",
                          vod=[{"stream_id": i, "name": n, "category_id": c, "rating": "R" if i == 4 else None}
                               for i, (n, c) in names.items()],
                          vod_categories=[{"category_id": "2", "category_name": "Kids"},
                                          {"category_id": "3", "category_name": "Drama"},
                                          {"category_id": "9", "category_name": "|EN| FOR ADULTS"}])

    def found(who, q):
        phone = people["phones"][who]
        answer = phone.client.get("/v1/titles/search", headers=phone.h, params={"q": q}).json()
        return {i.rsplit(":", 1)[1] for i in _movie_ids(answer)}

    assert found("Dylan", "night") == {"2", "4", "5"}
    assert found("Theo", "night") == {"5"}  # the other kids' title is rated above the child's level


@pytest.mark.parametrize("indexed", [True, False])
def test_the_best_names_survive_the_cut_of_a_long_list(hub, monkeypatch, indexed):
    """The first 20 A to Z were kept: "Digger" fell behind thirty "A Prodigy ..." films."""
    names = [f"A Prodigy {i:02d}" for i in range(30)] + ["EN - Digger (2026)", "EN - Dig (2022)"]
    hub.tv_catalog.ingest(live=[], live_categories=[], series=[], series_categories=[], xmltv=b"<tv></tv>",
                          vod=[{"stream_id": i, "name": n, "category_id": "3"} for i, n in enumerate(names)],
                          vod_categories=[{"category_id": "3", "category_name": "Movies"}])
    if indexed:
        assert hub.tv_catalog.index_ready()
    else:
        monkeypatch.setattr(hub.tv_catalog, "index_ready", lambda: False)
    films = hub.tv_catalog.search("dig", kids_only=False)["movies"]
    assert [f["display_name"] for f in films[:2]] == ["Dig", "Digger"] and len(films) == 20


def test_external_ids_from_plex_guids():
    from hub.adapters.media import _external_ids
    tmdb, imdb, tvdb = _external_ids({
        "guid": "plex://movie/abc",
        "Guid": [{"id": "imdb://tt0133093"}, {"id": "tmdb://603"}, {"id": "com.plexapp.agents.thetvdb://169?lang=en"}],
    })
    assert (tmdb, imdb, tvdb) == ("603", "tt0133093", "169")
