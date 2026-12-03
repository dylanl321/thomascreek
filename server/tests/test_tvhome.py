"""The TV Home rows the TVs used to build themselves, and the page order, come from the hub (tvhome)."""

from __future__ import annotations

from hub import tvhome


def _row(i: int, title: str, kind: str = "movie", *, genres: str = "Comedy", rating: str | None = None,
         added: int = 0, year: int = 2020, category: str = "Films") -> dict:
    ident = f"{'vod' if kind == 'movie' else 'series'}:p:{i}"
    return {"kind": kind, "title": title, "year": year, "genres": [genres], "rating": rating, "added": added,
            "category": category, "availability": "play", "poster_url": f"/v1/art/poster/{ident}",
            "backdrop_url": f"/v1/art/backdrop/{ident}", "art_known": True,
            ("movie_id" if kind == "movie" else "series_id"): ident}


def test_new_top_and_genre_rows_from_the_library():
    films = [_row(i, f"Film {i}", genres="Comedy" if i % 2 else "Action, Thriller", rating=str(5 + i % 5),
                  added=1000 + i) for i in range(30)]
    shows = [_row(100 + i, f"Show {i}", "series", genres="Drama, Mystery", added=2000 + i) for i in range(5)]
    odd = [_row(200, "UFC 300: Pereira vs Hill", added=9999), _row(201, "Match of the Day", category="Sports | Replays",
                                                                    added=9998),
           _row(202, "AR - Film Arabi", added=9997), {**_row(203, "No Picture", added=9996), "art_known": False}]
    rows = {row["id"]: row for row in tvhome.build_shelves(films + shows + odd)}

    new = rows["new_movies"]
    assert new["opens"] == "movies" and new["reason"] and len(new["items"]) == tvhome.SHELF_LIMIT
    # Newest first; sports events, foreign titles and titles without a picture stay out.
    assert new["items"][0]["title"] == "Film 29"
    assert not {"UFC 300: Pereira vs Hill", "Match of the Day", "AR - Film Arabi", "No Picture"} & {
        c["title"] for c in new["items"]}
    assert rows["new_series"]["opens"] == "series" and rows["new_series"]["items"][0]["title"] == "Show 4"
    # Top rated: a score of 7 or more, best first, only when there are enough.
    top = rows["top_movies"]["items"]
    assert len(top) >= tvhome.TOP_MIN and all(float(c["rating"]) >= 7 for c in top)
    assert top[0]["rating"] == "9"
    assert "top_series" not in rows  # no scores on the shows
    # The commonest genres get a row each; drama is too broad for one.
    assert {"genre_movies:comedy", "genre_movies:action", "genre_movies:thriller"} <= set(rows)
    assert "genre_series:mystery" in rows and "genre_series:drama" not in rows
    # A genre row's "Show all" lists its own titles, not the whole Movies or Series page.
    assert "opens" not in rows["genre_movies:comedy"] and "opens" not in rows["genre_series:mystery"]
    assert rows["genre_movies:comedy"]["title"] == "Comedy movies"


def test_a_kids_library_only_makes_rows_from_what_it_holds():
    kids = [_row(i, f"Cartoon {i}", genres="Animation, Family", added=i) for i in range(6)]
    rows = tvhome.build_shelves(kids)
    titles = {c["title"] for row in rows for c in row["items"]}
    assert titles <= {f"Cartoon {i}" for i in range(6)}
    assert {row["id"] for row in rows} == {"new_movies", "genre_movies:animation"}


def test_layout_places_every_row_and_the_tv_blocks():
    order = tvhome.layout(["top10", "new", "because", "rewatch", "genre_movies:comedy", "new_movies",
                           "something_new", "library"])
    assert order[:4] == ["tiles", "continue", "top10", "because"]
    assert order.index("chnow") < order.index("new") < order.index("library") < order.index("new_movies")
    assert order.index("genre_movies:comedy") < order.index("something_new") < order.index("rewatch")
    assert order[-1] == "history"
    assert "picks" not in order  # a row the feed doesn't have isn't named


def test_scores_and_events():
    assert tvhome.score("7.4") == 7.4 and tvhome.score("PG-13") is None and tvhome.score("0") is None
    assert tvhome.event("NFL: Bills vs Jets", None) and tvhome.event("EN - UFC 300", None)
    assert tvhome.event("The Final", "Sports Replays") and not tvhome.event("Heat", "Films")
