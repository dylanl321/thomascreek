"""The hero says only what is true (Dec 22 2026, "we need to not lie"): hub/tvhero.py and the lists behind it."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from hub import tvhero
from hub.tvexplore import build_feed, publish, remember_plex, tmdb_lists
from hub.tvpicks import with_fact

NOW = datetime(2026, 12, 22, 20, 0, tzinfo=timezone.utc)


def _tmdb(ident, title, released, kind="movie", media_type=None):
    row = {"id": ident, ("title" if kind == "movie" else "name"): title, "overview": "x", "genre_ids": [],
           "poster_path": "/p.jpg", "backdrop_path": "/b.jpg"}
    row["release_date" if kind == "movie" else "first_air_date"] = released
    if media_type:
        row["media_type"] = media_type
    return row


def _film(ident, title, year, *, added=None, plex=False, episode=False, backdrop=True):
    key = f"vod:plex:{ident}" if plex else f"vod:thomas-creek:{ident}"
    row = {"kind": "series" if episode else "movie", "title": title, "year": year, "overview": None, "tagline": None,
           "poster_url": f"/v1/art/poster/{key}", "backdrop_url": f"/v1/art/backdrop/{key}" if backdrop else None,
           "logo_url": None, "rating": "PG", "genres": [], "availability": "play", "kids": False, "tmdb_id": None,
           "added": added, ("series_id" if episode else "movie_id"): key.replace("vod:", "series:") if episode else key}
    if plex:
        row["plex_added"] = True
        row["plex_id"] = str(ident)
    if episode:
        row["new_episode"] = True
    return row


def test_an_old_trending_title_is_popular_never_new():
    week = [_tmdb(1, "Home Alone", "1990-11-16"), _tmdb(2, "Fresh Film", "2026-12-12"),
            {"id": 9, "name": "Some Actor", "media_type": "person"},
            _tmdb(3, "New Show", "2026-12-01", kind="tv", media_type="tv")]
    lists = tmdb_lists(week, [], [_tmdb(4, "In Theaters", "2026-11-28")], [], today="2026-12-22")
    assert [c["title"] for c in lists["new"]] == ["In Theaters", "Fresh Film", "New Show"]
    ranked = [(c["title"], c["trend_rank"]) for c in lists["popular"]]
    assert ranked == [("Home Alone", 1), ("Fresh Film", 2), ("New Show", 3)]
    assert all(c["title"] != "Some Actor" for c in lists["popular"])
    # Not out yet is not new either.
    assert tmdb_lists([], [], [_tmdb(5, "Next Week", "2026-12-29")], [], today="2026-12-22")["new"] == []


def test_a_new_film_never_plays_an_old_one_with_the_same_name():
    library = [_film(100, "The Odyssey", 1997)]
    lists = {"new": [{"tmdb_id": 77, "kind": "movie", "title": "The Odyssey", "year": 2026, "released": "2026-12-10",
                      "backdrop_path": "/b.jpg"}], "popular": [], "acclaimed": []}
    feed, _ = build_feed(library, lists, can_request=False, kids=False, allowed=set(), now=NOW)
    titles = [(c["title"], c.get("movie_id")) for row in feed["rows"] for c in row["items"]]
    assert ("The Odyssey", "vod:thomas-creek:100") not in titles
    assert all(h.get("reason") != "Released Dec 10" for h in feed.get("heroes") or [])
    # The same film dated a year apart still matches.
    library = [_film(100, "The Odyssey", 2025)]
    feed, _ = build_feed(library, lists, can_request=False, kids=False, allowed=set(), now=NOW)
    assert feed["heroes"][0]["title"] == "The Odyssey" and feed["heroes"][0]["reason"] == "Released Dec 10"


def test_every_line_is_a_date_or_a_rank_and_the_kinds_take_turns():
    day = 86400
    t = NOW.timestamp()
    library = [
        _film(1, "Plex Film", 2019, added=t - day, plex=True),
        _film(2, "Plex Show", 2020, added=t - 3 * 3600, plex=True, episode=True),
        _film(3, "Old Plex Add", 2018, added=t - 30 * day, plex=True),
        _film(4, "Provider New", 2026, added=t - 2 * day),
        _film(5, "Provider Old Film", 1984, added=t - day),  # an old film the provider just added: not featured
        _film(6, "Trending Film", 2010),
        _film(7, "Fresh Film", 2026),
        _film(8, "No Picture", 2026, added=t, plex=True, backdrop=False),
    ]
    lists = {
        "new": [{"tmdb_id": 70, "kind": "movie", "title": "Fresh Film", "year": 2026, "released": "2026-12-12",
                 "backdrop_path": "/b.jpg"}],
        "popular": [{"tmdb_id": 60, "kind": "movie", "title": "Trending Film", "year": 2010, "trend_rank": 4,
                     "backdrop_path": "/b.jpg"},
                    {"tmdb_id": 61, "kind": "movie", "title": "Only Requestable", "year": 2026, "trend_rank": 1,
                     "backdrop_path": "/b.jpg"}],
        "acclaimed": [],
    }
    feed, _ = build_feed(library, lists, can_request=True, kids=False, allowed=set(), now=NOW)
    lines = [(h["title"], h["reason"]) for h in feed["heroes"]]
    assert lines == [
        ("Trending Film", "#4 trending this week"),
        ("Plex Show", "New episode on Plex"),
        ("Fresh Film", "Released Dec 12"),
        ("Provider New", "Added on Sunday"),
        ("Plex Film", "Added to Plex yesterday"),
    ]
    assert feed["hero"]["title"] == "Trending Film"
    assert all(h["availability"] == "play" and h["backdrop_url"] for h in feed["heroes"])
    # Nothing private leaves the hub.
    assert not {"added", "plex_added", "new_episode"} & set(feed["heroes"][0])


def test_the_words():
    t = NOW.timestamp()
    assert tvhero.plex_line(t - 600, NOW) == "Added to Plex today"
    assert tvhero.plex_line(t - 5 * 86400, NOW) == "Added to Plex on Thursday"
    assert tvhero.plex_line(t - 10 * 86400, NOW) == "Added to Plex Dec 12"
    assert tvhero.plex_line(t - 15 * 86400, NOW) is None
    assert tvhero.plex_line(t + 86400 * 2, NOW) is None
    assert tvhero.plex_line(t - 4 * 86400, NOW, episode=True) == "New episode on Plex on Friday"
    assert tvhero.released_line("2026-12-22", NOW) == "Released today"
    assert tvhero.released_line("2026-09-01", NOW) == "Released Sep 1"
    assert tvhero.released_line("2026-12-01", NOW - timedelta(days=400)) is None
    assert tvhero.released_line("2027-01-05", NOW) is None
    assert tvhero.released_line(None, NOW) is None


def test_the_models_words_follow_the_fact():
    hero = {"reason": "Added to Plex yesterday"}
    assert with_fact(hero, "A cosy one for tonight") == "Added to Plex yesterday · A cosy one for tonight"
    assert with_fact(hero, "") == "Added to Plex yesterday"
    assert with_fact(hero, "x" * 80) == "Added to Plex yesterday"


def test_plex_episodes_count_once_for_their_show(hub):
    hub.plex.cfg.enabled = True
    hub.plex.cfg.url = "http://plex.test"
    added = int(NOW.timestamp())

    async def recently_added(limit=20):
        return [
            {"id": "901", "kind": "episode", "title": "Show: Two", "show": "The Show", "show_id": "90",
             "subtitle": "S2 E2 · Two", "added_at": added, "thumb_path": "/library/metadata/90/thumb/1"},
            {"id": "900", "kind": "episode", "title": "Show: One", "show": "The Show", "show_id": "90",
             "subtitle": "S2 E1 · One", "added_at": added - 60},
            {"id": "42", "kind": "movie", "title": "WALL-E", "year": 2008, "rating": "G", "added_at": added - 120,
             "thumb_path": "/library/metadata/42/thumb/1", "art_path": "/library/metadata/42/art/1"},
        ]

    hub.plex.recently_added = recently_added
    asyncio.run(remember_plex(hub))
    stored = hub.db.kv_get("tv.plex.recent")
    assert [(s["title"], s["kind"]) for s in stored] == [("The Show", "series"), ("WALL-E", "movie")]
    assert stored[0]["series_id"] == "series:plex:90" and stored[0]["new_episode"] and stored[0]["added"] == added
    assert stored[0]["episode_line"] == "S2 E2 · Two"


def test_a_kids_hero_only_has_kids_titles(hub, people):
    hub.tv_app.set_kids_categories(["Kids"])
    hub.tv_catalog.ingest(vod=[
        {"stream_id": 1, "name": "Grown Up Film", "year": "2026", "category_id": "1", "rating": "R", "tmdb": "501"},
        {"stream_id": 2, "name": "Kids Film", "year": "2026", "category_id": "4", "rating": "G", "tmdb": "502"},
    ], vod_categories=[{"category_id": "1", "category_name": "Films"}, {"category_id": "4", "category_name": "Kids"}])
    lists = {"new": [], "acclaimed": [], "popular": [
        {"tmdb_id": 501, "kind": "movie", "title": "Grown Up Film", "year": 2026, "trend_rank": 1, "rating": "R",
         "backdrop_path": "/b.jpg"},
        {"tmdb_id": 502, "kind": "movie", "title": "Kids Film", "year": 2026, "trend_rank": 2, "rating": "G",
         "backdrop_path": "/b.jpg"}]}
    built = publish(hub, lists, can_request=False)
    assert [h["title"] for h in built["kids"]["heroes"]][:1] == ["Kids Film"]
    assert "Grown Up Film" not in [h["title"] for h in built["kids"]["heroes"]]
    assert built["adult"]["heroes"][0]["reason"] == "#1 trending this week"
