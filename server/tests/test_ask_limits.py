"""Ask keeps to what the words rule out (Dec 23 2026 live walk: "funny movies from the 90s" came back with Shrek,
Paddington 2 and two 2026 series, two of them blank cards). Movie or series, a decade or years and a length hold for
the plain answer, the model's picks, the titles it names and a remembered answer; a copy without a picture borrows
its twin's."""

from __future__ import annotations

from hub import tvask
from tests.test_ask_rows import _brain, _titles
from tests.test_tv_api import _library


def test_limits_read_from_the_words():
    assert tvask.limits("funny movies from the 90s") == {"kind": "movie", "years": (1990, 1999)}
    assert tvask.limits("a '80s cartoon show")["years"] == (1980, 1989)
    assert tvask.limits("90's comedies")["years"] == (1990, 1999)
    assert tvask.limits("films from the nineties")["years"] == (1990, 1999)
    assert tvask.limits("1960s westerns")["years"] == (1960, 1969)
    assert tvask.limits("sitcoms from 1995 to 1999") == {"kind": "series", "years": (1995, 1999)}
    assert tvask.limits("movies before 1980")["years"] == (1900, 1979)
    assert tvask.limits("anything since 2020")["years"] == (2020, 2100)
    assert tvask.limits("films from 1994")["years"] == (1994, 1994)
    assert tvask.limits("something funny under 90 minutes") == {"max_s": 5400}
    assert tvask.limits("movies or shows about space") == {}
    assert tvask.limits("the one where the guy ages backwards") == {}


def _cards():
    def card(title, kind, year, genre="Comedy", art=True, minutes=None):
        out = {"title": title, "kind": kind, "year": year, "genres": [genre], "_art": art,
               "_title": title.casefold(), "_genre": genre.casefold(), "movie_id" if kind == "movie" else
               "series_id": title}
        if minutes:
            out["duration_s"] = minutes * 60
        return out

    return [card("Groundhog Day", "movie", 1993), card("Home Alone", "movie", 1990, minutes=103),
            card("Shrek", "movie", 2001), card("Seinfeld", "series", 1990), card("Paddington 2", "movie", 2017),
            card("Heat", "movie", 1995, genre="Crime"), card("No Year Comedy", "movie", None)]


def test_plain_answer_keeps_to_the_decade_and_kind():
    found = _titles(tvask.plain_match(_cards(), "funny movies from the 90s"))
    assert found == ["Groundhog Day", "Home Alone"]
    assert _titles(tvask.plain_match(_cards(), "90s sitcoms")) == ["Seinfeld"]


def test_the_models_picks_and_names_keep_to_the_limits(hub, people, monkeypatch):
    _library(hub)
    dylan = people["phones"]["Dylan"]
    monkeypatch.setattr(tvask, "_cards_cached", lambda h, kids: _cards())
    calls: list = []
    # The model names one fit and two misses, and picks every candidate it was given.
    monkeypatch.setattr(hub, "brain", _brain({"picks": list(range(20)), "named": ["Shrek", "Home Alone", "Seinfeld"],
                                              "reply": "Comedies from the 90s"}, calls), raising=False)
    body = dylan.client.post("/v1/tv/ask", headers=dylan.h, json={"text": "funny movies from the 90s"}).json()
    assert body.get("by") == "ai", body
    titles = _titles(body["items"])
    assert titles[0] == "Home Alone" and set(titles) <= {"Home Alone", "Groundhog Day", "Heat"}
    # The model was only offered titles inside the limits.
    offered = {c["title"] for c in calls[0]["payload"]["candidates"]}
    assert offered == {"Home Alone", "Groundhog Day", "Heat"}
    assert "_art" not in body["items"][0]


def test_a_copy_without_a_picture_borrows_its_twins(hub, people):
    hub.tv_catalog.ingest(
        live=[], live_categories=[],
        vod=[{"stream_id": 300, "name": "Shrek", "year": "2001", "category_id": "7"},
             {"stream_id": 301, "name": "Shrek", "year": "2001", "category_id": "8",
              "stream_icon": "https://img.example/shrek.png"},
             {"stream_id": 302, "name": "Lonely Film", "category_id": "7"},
             {"stream_id": 303, "name": "Paddington 2", "year": "2017", "category_id": "8",
              "stream_icon": "https://img.example/p2.png"},
             {"stream_id": 304, "name": "Paddington 2", "category_id": "7"}],
        vod_categories=[{"category_id": "7", "category_name": "Comedy"}, {"category_id": "8", "category_name": "Kids"}],
        series=[], series_categories=[], xmltv=b"<tv/>")
    cards = tvask._cards(hub, False)
    by_id = {c["movie_id"].rsplit(":", 1)[-1]: c for c in cards}
    # Two copies of one title and year: the one with a picture is the card.
    assert "301" in by_id and "300" not in by_id and by_id["301"]["_art"] is True
    # A copy with no year shows its named twin's picture.
    assert by_id["304"]["_art"] is True and by_id["304"]["poster_url"] == by_id["303"]["poster_url"]
    assert by_id["302"]["_art"] is False


def test_a_mood_the_library_cannot_see_still_answers_within_the_limits():
    """Dec 23 2026 live ask: provider titles carry no genre, so "funny movies from the 90s" found nothing at all.
    The genre-less titles inside the limits stand in (the model picks the comedies among them)."""
    cards = [c for c in _cards() if c["title"] != "Heat"]
    for card in cards:
        card["_genre"], card["genres"] = "", []
    cards.append({"title": "Labelled Drama", "kind": "movie", "year": 1996, "genres": ["Drama"], "_art": True,
                  "_title": "labelled drama", "_genre": "drama", "movie_id": "d"})
    assert tvask.plain_match(cards, "funny movies from the 90s") == []
    loose = _titles(tvask.loose_match(cards, "funny movies from the 90s"))
    assert set(loose) == {"Groundhog Day", "Home Alone"}  # films, 1990s, saying nothing of their genre
    assert tvask.loose_match(cards, "groundhog movies from the 90s") == []  # title words: no stand-ins
    assert tvask.loose_match(cards, "funny movies") == []  # no limit: no stand-ins


def test_the_plain_answer_says_more_is_coming_rather_than_nothing_fits():
    assert "Looking" in tvask._plain_reply("x", [], pending=True)
    assert "Nothing" in tvask._plain_reply("x", [])


def test_podcasts_are_not_films_and_folded_titles_get_a_picture(hub, people):
    hub.tv_catalog.ingest(
        live=[], live_categories=[],
        vod=[{"stream_id": 400, "name": "Only Murders in the Building Official Podcast", "year": "2025",
              "category_id": "7"},
             {"stream_id": 401, "name": "Real Film", "year": "2025", "category_id": "7"}],
        vod_categories=[{"category_id": "7", "category_name": "Comedy"}],
        series=[], series_categories=[], xmltv=b"<tv/>")
    titles = [c["title"] for c in tvask._cards(hub, False)]
    assert "Real Film" in titles and not any("Podcast" in t for t in titles)
    # A card with no picture (a folded title from another provider) gets the hub's art address, noted by name.
    card = {"title": "EN - Groundhog Day (1993)", "kind": "movie", "year": 1993, "movie_id": "vod:other-1:77"}
    tvask._picture(hub, card)
    assert card["poster_url"] == "/v1/art/poster/vod:other-1:77"
    assert hub.artwork.note("vod:other-1:77")["title"] == "Groundhog Day"


def test_a_provider_id_with_capitals_still_gets_a_picture(hub):
    """Dec 23 2026 live probe: every Ask card from the provider "Strong" (vod:Strong:149954) came back without a
    poster, because the art key refused capitals."""
    card = {"title": "Groundhog Day", "kind": "movie", "year": 1993, "movie_id": "vod:Strong:149954"}
    tvask._picture(hub, card)
    assert card["poster_url"] == "/v1/art/poster/vod:Strong:149954"


def test_one_card_per_title_in_the_houses_language_first():
    cards = [{"title": "A Bug's Life (GR AUDIO)", "kind": "movie", "year": 1998},
             {"title": "A Bug's Life حياة حشرة", "kind": "movie", "year": 1998},
             {"title": "A Close Shave", "kind": "movie", "year": 1995},
             {"title": "A Close Shave", "kind": "movie", "year": 1996},
             {"title": "Men in Black (Hombres de negro)", "kind": "movie", "year": 1997},
             {"title": "A Bug's Life", "kind": "movie", "year": 1998}]
    assert _titles(tvask._tidy(cards)) == ["A Bug's Life", "A Close Shave", "Men in Black (Hombres de negro)"]
