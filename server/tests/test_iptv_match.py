"""Dec 22 2026 matching review: copies of one film or series fold across spellings, languages and providers, and
look-alikes (sequels, remakes, reboots, a provider's wrong TMDB id) stay apart."""

from __future__ import annotations

from hub.iptvcanon import _pair_id, _source, observe, playable, search, unsure
from hub.iptvnorm import loose_key, parse


def _titles(db, q="", kind="movie"):
    return sorted(((item["title"], item["year"], len(item["sources"])) for item in search(db, q, kind)["items"]),
                  key=lambda t: (t[0], t[1] or 0, t[2]))


def _film(provider, sid, name, **more):
    return {"provider": provider, "kind": "movie", "stream_id": sid, "name": name, **more}


def test_loose_spelling_sets_aside_how_providers_write_one_title():
    def key(name: str) -> str:
        return loose_key(parse(name, titles=True).key)

    assert key("Spider-Man: No Way Home") == key("Spiderman No Way Home")
    assert key("Rocky II") == key("Rocky 2") != key("Rocky 3")
    assert key("Fast & Furious") == key("Fast and Furious")
    assert key("The Batman") == key("Batman")
    assert key("Dune: Part Two") == key("Dune Part 2")
    assert key("Carême") == key("Careme")


def test_spellings_fold_across_providers_and_numbers_stay_apart(hub):
    observe(hub.db, [
        _film("thomas-creek", "1", "EN - Spider-Man: No Way Home (2021) 4K"),
        _film("other", "9", "Spiderman No Way Home (2021)"),
        _film("thomas-creek", "2", "Rocky II (1979)"),
        _film("other", "3", "Rocky 2 (1979)"),
        _film("other", "4", "Rocky III (1982)"),
        _film("thomas-creek", "5", "Fast & Furious (2009)"),
        _film("other", "6", "Fast and Furious (2009)"),
    ])
    films = _titles(hub.db)
    assert ("Spider-Man: No Way Home", 2021, 2) in films
    assert ("Rocky II", 1979, 2) in films and ("Rocky III", 1982, 1) in films
    assert len(films) == 4


def test_one_tmdb_id_folds_another_languages_name_and_the_house_name_wins(hub):
    observe(hub.db, [
        _film("thomas-creek", "1", "The Lion King (2019)", tmdb="420818"),
        _film("latino", "2", "ES - El Rey León (2019)", tmdb="420818"),
        _film("other", "3", "Le Roi Lion (2019)", tmdb="420818"),
        _film("other", "4", "The Lion King (1994)", tmdb="8587"),
    ])
    films = _titles(hub.db)
    assert films == [("The Lion King", 1994, 1), ("The Lion King", 2019, 3)]


def test_a_wrong_tmdb_id_from_another_year_never_pours_one_film_into_another(hub):
    observe(hub.db, [
        _film("tc", "1", "The Dark Knight (2008)", tmdb="155"),
        _film("other", "2", "Some Other Film (2015)", tmdb="155"),
    ])
    assert len(_titles(hub.db)) == 2


def test_a_copy_without_a_year_joins_the_only_film_of_its_name(hub):
    observe(hub.db, [_film("tc", "1", "Dune (2021)"), _film("other", "2", "Dune 4K")])
    assert _titles(hub.db) == [("Dune", 2021, 2)]


def test_a_copy_without_a_year_waits_when_the_name_has_two_films(hub):
    observe(hub.db, [_film("tc", "1", "Dune (2021)"), _film("tc", "2", "Dune (1984)"), _film("other", "3", "Dune")])
    assert len(_titles(hub.db)) == 3
    assert unsure(hub.db)["total"] == 2


def test_one_year_apart_waits_for_the_model(hub):
    observe(hub.db, [_film("tc", "1", "Nosferatu (2024)"), _film("other", "2", "Nosferatu (2025)")])
    assert len(_titles(hub.db)) == 2
    assert unsure(hub.db)["total"] == 1


def test_a_series_reboot_with_the_same_name_waits_instead_of_folding(hub):
    observe(hub.db, [
        {"provider": "tc", "kind": "series", "stream_id": "1", "name": "Doctor Who (1963)"},
        {"provider": "other", "kind": "series", "stream_id": "2", "name": "Doctor Who (2005)"},
        {"provider": "other", "kind": "series", "stream_id": "3", "name": "Severance (2022)"},
        {"provider": "tc", "kind": "series", "stream_id": "4", "name": "Severance (2023)"},
    ])
    shows = _titles(hub.db, kind="series")
    assert ("Severance", 2022, 2) in shows
    assert sum(1 for title, _y, _n in shows if title == "Doctor Who") == 2
    assert unsure(hub.db)["total"] == 1


def test_near_spellings_wait_for_the_model_and_fold_on_its_yes(hub):
    rows = [_film("thomas-creek", "1", "Harry Potter and the Sorcerer's Stone (2001)"),
            _film("other", "2", "Harry Potter and the Sorcerer Stone (2001)"),
            _film("tc", "3", "Cars (2006)"), _film("other", "4", "Cats (2019)"),
            _film("tc", "5", "Toy Story 3 (2010)"), _film("other", "6", "Toy Story 4 (2010)")]
    observe(hub.db, rows)
    waiting = unsure(hub.db)["unsure"]
    assert [(row["title"], row["other"]) for row in waiting] == [
        ("Harry Potter and the Sorcerer's Stone", "Harry Potter and the Sorcerer Stone")]
    pair = _pair_id(_source(rows[0]), _source(rows[1]))
    observe(hub.db, [{**rows[0], "name": rows[0]["name"] + " HD"}] + rows[1:], decisions={pair: True})
    assert ("Harry Potter and the Sorcerer's Stone", 2001, 2) in _titles(hub.db)


def test_a_name_shared_by_two_tmdb_ids_stays_two_titles(hub):
    observe(hub.db, [
        _film("tc", "1", "Heat (1995)", tmdb="949"),
        _film("other", "2", "Heat (1995) 4K", tmdb="949"),
        _film("third", "3", "Heat (1995)", tmdb="999"),
        _film("fourth", "4", "Heat (1995) HD"),
    ])
    films = _titles(hub.db)
    assert films == [("Heat", 1995, 1), ("Heat", 1995, 3)]


def test_play_finds_a_title_by_any_spelling(hub):
    observe(hub.db, [_film("thomas-creek", "1", "Spider-Man: No Way Home (2021)")])
    found = playable(hub.db, kind="movie", title="Spiderman No Way Home", year=2021)
    assert found and found["ref"] == "vod:thomas-creek:1"


def test_any_short_provider_tag_in_front_is_set_aside():
    from hub.iptvnorm import strip_tags

    assert strip_tags("AL - The Death of Stalin") == "The Death of Stalin"
    assert strip_tags("4K-AR - AR-SUBS - Aliens (1986)") == "Aliens (1986)"
    assert strip_tags("KU-S - 100% Wolf") == "100% Wolf"
    assert strip_tags("Gr - 1883") == "1883"
    assert strip_tags("[ALL] 10 Days of a Good Man") == "10 Days of a Good Man"
    assert strip_tags("FR: Sanditon") == "Sanditon"
    assert strip_tags("X-Men - Apocalypse") == "X-Men - Apocalypse"
    assert strip_tags("10 - 1979") == "10 - 1979"
    assert strip_tags("Mission: Impossible - Fallout") == "Mission: Impossible - Fallout"


def test_copies_under_different_country_tags_are_one_title(hub):
    observe(hub.db, [_film("thomas-creek", "1", "The Death of Stalin (2017)")] + [
        _film("Strong", str(n), f"{tag} - The Death of Stalin") for n, tag in enumerate(["AL", "GR", "IR", "SC"], 2)])
    assert _titles(hub.db) == [("The Death of Stalin", 2017, 5)]


def test_a_copy_without_a_year_never_bridges_two_reboots(hub):
    observe(hub.db, [
        {"provider": "Strong", "kind": "series", "stream_id": "1", "name": "EN - Doctor Who (1963) (GB)"},
        {"provider": "Strong", "kind": "series", "stream_id": "2", "name": "EN - Doctor Who (2005) (GB)"},
        {"provider": "Strong", "kind": "series", "stream_id": "3", "name": "EN - Doctor Who (2005)"},
        {"provider": "other", "kind": "series", "stream_id": "4", "name": "Doctor Who"},
        {"provider": "Strong", "kind": "series", "stream_id": "5", "name": "NF - The Family (2012) (KR)"},
        {"provider": "Strong", "kind": "series", "stream_id": "6", "name": "EN - The Family (2023) (TR)"},
        {"provider": "Strong", "kind": "series", "stream_id": "7", "name": "EN - The Office (US)"},
        {"provider": "other", "kind": "series", "stream_id": "8", "name": "UK | The Office"},
    ])
    shows = _titles(hub.db, kind="series")
    assert [t for t in shows if t[0] == "Doctor Who"] == [("Doctor Who", 1963, 1), ("Doctor Who", 2005, 3)]
    assert [t for t in shows if t[0] == "The Family"] == [("The Family", 2012, 1), ("The Family", 2023, 1)]
    assert len([t for t in shows if t[0] == "The Office"]) == 2


def test_one_providers_copies_under_many_tags_are_one_film(hub):
    tags = ["AL", "BG", "DUB", "EX", "GR", "HDR", "IR", "KU", "LA", "PL", "SC", "SE", "SO-IN"]
    observe(hub.db, [_film("Strong", str(n), f"{tag} - Kung Fu Panda 3 (2016)") for n, tag in enumerate(tags)])
    assert _titles(hub.db) == [("Kung Fu Panda 3", 2016, 13)]


def test_sports_events_of_one_year_stay_apart_and_films_with_vs_still_fold(hub):
    """Dec 23 2026 biggest-groups check: 26 boxing fights of 2019 were one "Boxing (2019)"."""
    observe(hub.db, [
        _film("Strong", "1", "SPT - Boxing (2019) 11 09 KSI Vs Logan Paul"),
        _film("Strong", "2", "SPT - Boxing (2019) 12 07 Andy Ruiz Jr Vs Anthony Joshua"),
        _film("thomas-creek", "3", "Kramer vs. Kramer (1979)"),
        _film("Strong", "4", "EN - Kramer vs. Kramer (1979) DUSTIN HOFFMAN"),
    ])
    films = _titles(hub.db)
    assert sum(1 for title, _y, _n in films if title.startswith("Boxing")) == 2
    assert ("Kramer vs. Kramer", 1979, 2) in films


def test_a_leading_the_alone_waits_for_the_model(hub):
    """"Strays" and "The Strays" (2023) are two films; so are "Twisters" and The Asylum's "The Twisters"."""
    observe(hub.db, [
        _film("thomas-creek", "1", "Strays (2023)"),
        _film("Strong", "2", "EN - Strays (2023)"),
        _film("Strong", "3", "EN - The Strays (2023)"),
    ])
    films = _titles(hub.db)
    assert ("Strays", 2023, 2) in films and ("The Strays", 2023, 1) in films
    assert unsure(hub.db)["total"] == 1


def test_series_two_years_apart_split_unless_one_tmdb_id_holds_them(hub):
    observe(hub.db, [
        {"provider": "Strong", "kind": "series", "stream_id": "1", "name": "EN - What If...? (2021)"},
        {"provider": "Strong", "kind": "series", "stream_id": "2", "name": "EN - WHAT / IF (2019)"},
        {"provider": "Strong", "kind": "series", "stream_id": "3", "name": "WHAT / IF"},
        {"provider": "Strong", "kind": "series", "stream_id": "4", "name": "Beat Bugs (2016)", "tmdb": "7"},
        {"provider": "other", "kind": "series", "stream_id": "5", "name": "Beat Bugs (2018)", "tmdb": "7"},
    ])
    shows = _titles(hub.db, kind="series")
    assert sum(1 for title, _y, _n in shows if title.lower().startswith("what")) == 2
    assert sum(1 for title, _y, _n in shows if title == "Beat Bugs") == 1


def test_a_title_that_looks_like_a_tag_keeps_its_name_and_one_tmdb_id_never_holds_two_film_years(hub):
    """Dec 23 2026, live: "Tau - 2018" and "[REC]" were shown as a bare year and folded with other films of that year;
    a wrong TMDB id kept Abigail 2019 inside Abigail 2024."""
    from hub.iptvnorm import strip_tags

    assert strip_tags("Tau - 2018") == "Tau - 2018"
    assert strip_tags("[REC] (2007)") == "[REC] (2007)"
    assert strip_tags("[US] Ana - 2020") == "Ana - 2020"
    assert strip_tags("Gr - 1883") == "1883"
    observe(hub.db, [
        _film("Strong", "1", "Tau - 2018"),
        _film("Strong", "2", "AR-SUBS - [Cargo] (2018)"),
        _film("thomas-creek", "3", "Abigail (2024)", tmdb="1"),
        _film("Strong", "4", "EN - Abigail (2024)", tmdb="1"),
        _film("Strong", "5", "EN - Abigail (2019)", tmdb="1"),
    ])
    films = _titles(hub.db)
    assert sum(1 for _t, year, _n in films if year == 2018) == 2
    assert ("Abigail", 2024, 2) in films and ("Abigail", 2019, 1) in films
