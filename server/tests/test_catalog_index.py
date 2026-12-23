"""Films, series and guide search read a SQLite copy of the snapshot (hub rebuild phase 3). It must give the same
pages as the old in-memory path, keep kids to kids' categories, and answer 304 for an unchanged page."""

from __future__ import annotations

import json
import random

from hub import catalogdb, tvcatalog


def _doc(n: int = 300) -> dict:
    rng = random.Random(7)
    cats = ["Kids", "Drama", "Comedy", None]
    words = ["Star", "Office", "Night", "Ocean", "Blue", "Zoo", "Apple"]
    movies, series = [], []
    for i in range(n):
        name = f"{rng.choice(['EN - ', '', 'US| '])}{rng.choice(words)} {rng.choice(words)} {i % 37}"
        if i % 5 == 0:
            name += f" ({1990 + i % 30})"
        row = {"id": f"vod:thomas-creek:{i}", "name": name, "category": rng.choice(cats),
               "year": str(1990 + rng.randrange(30)) if i % 3 else None, "added": rng.choice([None, 1.7e9 + i]),
               "rating": ["7.4", "", "N/A", 8, "6,5", None, "9.1/10", "PG-13"][i % 8]}
        movies.append(row)
        series.append({**row, "id": f"series:thomas-creek:{i}"})
    channels = [{"key": f"xc:{i}", "name": f"Channel {i}", "number": i + 1, "category": "Kids" if i % 2 else "News"}
                for i in range(6)]
    guide = {f"xc:{i}": [{"title": f"{words[(i + j) % len(words)]} Hour", "subtitle": "", "start_ts": 1000 + j,
                          "end_ts": 2000 + j} for j in range(10)] for i in range(6)}
    return {"fetched_at": 1.0, "guide_format": tvcatalog.GUIDE_FORMAT, "channels": channels, "movies": movies,
            "series": series, "guide": guide, "categories": {}}


def _both(cat, monkeypatch, **kw):
    fast = cat._list(**kw)
    monkeypatch.setattr(cat, "index_ready", lambda: False)
    slow = cat._list(**kw)
    monkeypatch.undo()
    return fast, slow


def test_index_pages_match_the_snapshot_path(hub, monkeypatch):
    cat = hub.tv_catalog
    cat.kids_categories = lambda: ["Kids"]
    cat._write(_doc())
    assert cat.index_ready()
    for kind in ("movies", "series"):
        for sort in ("name", "year", "added", "rating"):
            for q in (None, "star", "office 1"):
                for kids in (False, True):
                    for category in (None, "drama"):
                        for offset in (0, 40):
                            kw = dict(kind=kind, q=q, category=category, kids_only=kids, limit=25, offset=offset,
                                      sort=sort)
                            fast, slow = _both(cat, monkeypatch, **kw)
                            assert fast == slow, kw


def test_kids_never_get_other_categories(hub):
    cat = hub.tv_catalog
    cat.kids_categories = lambda: ["Kids"]
    cat._write(_doc())
    page = cat.movies(q=None, category=None, kids_only=True, limit=100, sort="name")
    assert page["movies"] and all(row["kids"] for row in page["movies"])
    cat.kids_categories = lambda: ["Not A Category Here"]
    cat._kid_memo = None
    doc = _doc()
    for row in doc["movies"]:
        row["category"] = "Drama" if row["category"] == "Kids" else row["category"]
    cat._write(doc)
    # No saved kids' category is in the lists and none is named for children: nothing, never adult titles.
    assert cat.movies(q=None, category=None, kids_only=True, limit=100)["movies"] == []


def test_kids_fall_back_to_child_named_categories_when_the_saved_ones_are_gone(hub):
    """The saved kids' categories no longer match the provider's names (Nov 19 2026: every child's page and
    search came back empty). Children then get the categories named for them, and nothing else."""
    cat = hub.tv_catalog
    doc = _doc()
    names = ["|EN| CHILDREN/FAMILY", "DISNEY+ KIDS", "|EN| CLASSIC CARTOONS", "|EN| ACTION", "Kidnapped Thrillers"]
    for i, row in enumerate(doc["movies"]):
        row["category"] = names[i % len(names)]
    cat._write(doc)
    for saved in ([], ["Kids (old name)"]):
        cat.kids_categories = lambda saved=saved: saved
        cat._kid_memo = None
        page = cat.movies(q=None, category=None, kids_only=True, limit=500, sort="name")
        assert page["movies"]
        assert {row["category"] for row in page["movies"]} == set(names[:3])
    cat.kids_categories = lambda: ["|EN| CLASSIC CARTOONS"]  # a saved name that matches wins
    cat._kid_memo = None
    page = cat.movies(q=None, category=None, kids_only=True, limit=500, sort="name")
    assert {row["category"] for row in page["movies"]} == {"|EN| CLASSIC CARTOONS"}


def test_search_programmes_come_from_the_index_in_guide_order(hub, monkeypatch):
    cat = hub.tv_catalog
    cat.kids_categories = lambda: ["Kids"]
    cat._write(_doc())
    fast = cat.search("ocean", kids_only=False, now=1500)
    monkeypatch.setattr(cat, "index_ready", lambda: False)
    slow = cat.search("ocean", kids_only=False, now=1500)
    assert fast["programmes"] and fast == slow


def test_a_stale_index_is_rebuilt_once_and_the_snapshot_serves_meanwhile(hub, monkeypatch):
    cat = hub.tv_catalog
    cat._write(_doc(20))
    cat.index.path.unlink()
    started = []
    monkeypatch.setattr(cat, "_start_rebuild", lambda stamp: started.append((stamp,)))
    assert not cat.index_ready() and not cat.index_ready()
    assert len(started) == 1
    assert cat.movies(q=None, category=None, kids_only=False, limit=5)["total"] == 20  # served from the snapshot
    cat._rebuild_index(*started[0])
    assert cat.index_ready()


def test_reader_without_a_file_says_so(tmp_path):
    reader = catalogdb.Reader(tmp_path / "none.db")
    assert reader.stamp() is None


def test_unchanged_pages_answer_304(hub, people):
    from tests.test_tv_api import _library  # the same library as the TV API tests

    _library(hub)
    dylan = people["phones"]["Dylan"]
    first = dylan.client.get("/v1/tv/movies", headers=dylan.h, params={"limit": 5})
    tag = first.headers["etag"]
    again = dylan.client.get("/v1/tv/movies", headers={**dylan.h, "If-None-Match": tag}, params={"limit": 5})
    assert again.status_code == 304 and again.content == b""
    other = dylan.client.get("/v1/tv/movies", headers={**dylan.h, "If-None-Match": tag}, params={"limit": 6})
    assert other.status_code == 200 and other.headers["etag"] != tag


def test_a_page_says_where_its_time_went(hub, people):
    from tests.test_tv_api import _library

    _library(hub)
    dylan = people["phones"]["Dylan"]
    timing = dylan.client.get("/v1/tv/movies", headers=dylan.h, params={"limit": 5}).headers["server-timing"]
    steps = {part.split(";")[0].strip() for part in timing.split(",")}
    assert {"ready", "tag", "page", "json", "total"} <= steps


def test_channels_carry_a_readable_name_and_keep_the_providers(hub):
    cat = hub.tv_catalog
    doc = _doc(5)
    doc["channels"][0]["name"] = "US| THE OFFICE FHD"
    cat._write(doc)
    row = next(r for r in cat.lineup(kids_only=False)["channels"] if r["key"] == "xc:0")
    assert row["name"] == "US| THE OFFICE FHD"
    assert row["display_name"] and row["display_name"] != row["name"]
    found = cat.search("office", kids_only=False)
    card = next(c for c in found["channels"] if c["key"] == "xc:0")
    assert card["display_name"] == row["display_name"]


def test_search_shows_one_card_for_a_channel_the_provider_lists_several_times(hub):
    """Three feeds of one channel in one category came back as three "Bein Sport 01" cards (Nov 21 2026)."""
    cat = hub.tv_catalog
    doc = _doc(5)
    for i, name in enumerate(["FR| BEIN SPORT 01 FHD", "FR| BEIN SPORT 01 HD", "FR| BEIN SPORT 01 SD"]):
        doc["channels"][i].update(name=name, category="France")
    doc["channels"][3].update(name="AR| BEIN SPORT 01 HD", category="Arabic")
    doc["channels"][4].update(name="FR| BEIN SPORT 02 HD", category="France")
    cat._write(doc)
    cards = cat.search("bein", kids_only=False)["channels"]
    assert [(c["key"], c["group"]) for c in cards] == [("xc:0", "France"), ("xc:3", "Arabic"), ("xc:4", "France")]
    assert cards[0]["copies"] == [{"key": "xc:1", "name": "FR| BEIN SPORT 01 HD"},
                                  {"key": "xc:2", "name": "FR| BEIN SPORT 01 SD"}]
    assert "copies" not in cards[1] and "copies" not in cards[2]
    # The lineup itself is untouched: every feed is still a channel there.
    assert len(cat.lineup(kids_only=False)["channels"]) == len(doc["channels"])


def test_search_keeps_two_countries_channels_of_one_name_apart(hub):
    """ "CL| ESPN 2" and "ESPN 2" in one category were folded into one card, and the American one was gone
    (Nov 21 2026). The provider's marker in front of the name tells them apart; feeds behind one marker still fold."""
    cat = hub.tv_catalog
    doc = _doc(5)
    for i, name in enumerate(["ESPN 2", "CL| ESPN 2", "CL| ESPN 2 HD", "US: ESPN 2", "ESPN 2 FHD"]):
        doc["channels"][i].update(name=name, category="Sports")
    cat._write(doc)
    cards = cat.search("espn", kids_only=False)["channels"]
    assert [c["key"] for c in cards] == ["xc:0", "xc:1", "xc:3"]
    assert [x["key"] for x in cards[0]["copies"]] == ["xc:4"]
    assert [x["key"] for x in cards[1]["copies"]] == ["xc:2"]
    assert "copies" not in cards[2]


def test_grown_up_cartoon_channels_in_a_kids_category_are_not_for_kids(hub):
    """Providers file "Adult Swim" with the kids' channels. The lineup, the guide and search keep it from a child;
    a grown-up's own kids switch on a channel still wins."""
    cat = hub.tv_catalog
    cat.kids_categories = lambda: ["Kids"]
    doc = _doc()
    doc["channels"] = [{"key": "xc:1", "name": "US| CARTOON NETWORK", "number": 1, "category": "Kids"},
                       {"key": "xc:2", "name": "US| ADULT SWIM FHD", "number": 2, "category": "Kids"}]
    doc["guide"] = {}
    cat._write(doc)
    kids = {row["key"] for row in cat.lineup(kids_only=True)["channels"]}
    assert kids == {"xc:1"}
    everyone = {row["key"]: row["kids"] for row in cat.lineup(kids_only=False)["channels"]}
    assert everyone == {"xc:1": True, "xc:2": False}
    assert not cat.channel("xc:2")["kids"]


def test_skipped_titles_leave_the_page_and_the_total(hub, monkeypatch):
    """A child's level leaves titles out before paging, so a page stays full and `total` counts what is left."""
    cat = hub.tv_catalog
    cat.kids_categories = lambda: ["Kids"]
    cat._write(_doc())
    full = cat.movies(q=None, category=None, kids_only=True, limit=500, sort="name")
    ids = [row["id"] for row in full["movies"]]
    skip = set(ids[::3])
    for kw in (dict(kind="movies", q=None, category=None, kids_only=True, limit=10, offset=0, sort="name"),
               dict(kind="movies", q="star", category=None, kids_only=True, limit=10, offset=5, sort="year")):
        fast, slow = _both(cat, monkeypatch, skip=skip, **kw)
        assert fast == slow, kw
        assert not {row["id"] for row in fast["movies"]} & skip
    page = cat.movies(q=None, category=None, kids_only=True, limit=10, sort="name", skip=skip)
    assert page["total"] == len(ids) - len(skip)
    assert len(page["movies"]) == 10


def test_search_can_leave_whole_categories_out_before_the_top_twenty(hub, monkeypatch):
    """A grown-up's "friends" search came back with no films: the top 20 were all from the provider's grown-up
    section, which the route then hid. Leaving the section out before the cut keeps the real matches."""
    import re

    cat = hub.tv_catalog
    cat.kids_categories = lambda: ["Kids"]
    doc = _doc(0)
    doc["movies"] = ([{"id": f"vod:thomas-creek:{i}", "name": f"Friends {i:02d}", "category": "|EN| FOR ADULTS"}
                      for i in range(30)]
                     + [{"id": "vod:thomas-creek:900", "name": "Friends With Benefits", "category": "Comedy"},
                        {"id": "vod:thomas-creek:901", "name": "Friends Forever", "category": None}])
    cat._write(doc)
    hide = cat.categories_matching(re.compile(r"\bfor adults\b"))
    assert hide == {"|en| for adults"}
    for ready in (True, False):
        monkeypatch.setattr(cat, "index_ready", lambda ready=ready: ready)
        films = cat.search("friends", kids_only=False, skip_categories=hide)["movies"]
        assert sorted(row["id"] for row in films) == ["vod:thomas-creek:900", "vod:thomas-creek:901"], ready
        assert len(cat.search("friends", kids_only=False)["movies"]) == 20


def test_a_kids_page_from_the_index_never_parses_the_snapshot(hub, monkeypatch):
    """A child's first films page after a start paid 1.4 s to parse the whole snapshot for its category names
    (Nov 19 2026). With the index ready, the kids' categories come from the index."""
    cat = hub.tv_catalog
    cat.kids_categories = lambda: ["Kids"]
    cat._write(_doc())
    assert cat.index_ready()
    cat.__dict__.pop("_loaded", None)
    cat._kid_memo = None
    monkeypatch.setattr(cat, "load", lambda: (_ for _ in ()).throw(AssertionError("parsed the snapshot")))
    page = cat.movies(q=None, category=None, kids_only=True, limit=40, sort="name")
    assert page["movies"] and all(row["kids"] for row in page["movies"])


def test_the_first_page_after_a_start_does_not_wait_for_the_snapshot(hub, people, monkeypatch):
    """The first films page after a start waited 1.1 s in `ready` for the snapshot's first parse (Nov 19 2026).
    With catalog.db matching the snapshot, the page answers from it and the freshness check runs behind it."""
    from tests.test_tv_api import _library

    _library(hub)
    cat = hub.tv_catalog
    assert cat.index_ready()
    cat.__dict__.pop("_loaded", None)
    assert not cat.parsed()
    checked = []

    async def ensure():
        checked.append(True)
        return {}

    monkeypatch.setattr(cat, "load", lambda: (_ for _ in ()).throw(AssertionError("parsed the snapshot")))
    monkeypatch.setattr(cat, "ensure", ensure)
    monkeypatch.setattr("hub.routes.tvguide.ENSURE_AFTER_PAGE_S", 0.0)  # live, it waits until the page is out
    dylan = people["phones"]["Dylan"]
    got = dylan.client.get("/v1/tv/movies", headers=dylan.h, params={"limit": 5})
    assert got.status_code == 200 and got.json()["movies"]
    assert checked  # the check still ran, in the background


def test_the_snapshot_is_parsed_once_however_many_ask_at_once(hub, monkeypatch):
    import threading

    cat = hub.tv_catalog
    cat._write(_doc())
    cat.__dict__.pop("_loaded", None)
    real, calls = json.loads, []

    def slow_loads(text, *a, **k):
        calls.append(1)
        threading.Event().wait(0.2)
        return real(text, *a, **k)

    monkeypatch.setattr("hub.tvcatalog.gentlejson.loads", slow_loads)
    workers = [threading.Thread(target=cat.load) for _ in range(4)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    assert len(calls) == 1 and cat.parsed()


def test_a_list_shows_each_title_once(hub, monkeypatch):
    """Nov 23 2026: the 4K films showed "Dept. Q 4K" twice side by side, two provider rows of one title with
    different posters. A page now holds one card per title (cleaned name and year), the first in the provider's
    order, and `total` counts titles. A remake (another year) stays, and so do two same-named titles without a year
    in different categories. The index and the snapshot path agree."""
    cat = hub.tv_catalog
    cat.kids_categories = lambda: ["Kids"]
    doc = _doc(0)
    rows = [
        ("EN - Dept. Q 4K (2025)", "4K", "2025"),
        ("Dept. Q 4K", "4K", "2025"),
        ("|EN| Murderbot 4K", "4K", "2025"),
        ("Murderbot 4K (2025)", "4K", None),
        ("Dune (1984)", "4K", None),
        ("Dune (2021)", "4K", None),
        ("The Office", "Comedy", None),
        ("The Office", "British", None),
        ("The Office", "Comedy", None),
        ("Dept. Q", "Drama", "2025"),
        ("Happy Endings (2011-2020)", "4K", "2011"),  # one copy carries its run of years, the other not
        ("Happy Endings", "4K", "2011"),
    ]
    doc["movies"] = [{"id": f"vod:thomas-creek:{i}", "name": n, "category": c, "year": y} for i, (n, c, y) in
                     enumerate(rows)]
    cat._write(doc)
    assert cat.index_ready()
    for sort in ("name", "year", "added"):
        kw = dict(kind="movies", q=None, category="4K", kids_only=False, limit=50, offset=0, sort=sort)
        fast, slow = _both(cat, monkeypatch, **kw)
        assert fast == slow
        assert fast["total"] == 5
        assert sorted(row["id"].rsplit(":", 1)[1] for row in fast["movies"]) == ["0", "10", "2", "4", "5"]
    every = cat.movies(q=None, category=None, kids_only=False, limit=50, sort="name")
    ids = {row["id"].rsplit(":", 1)[1] for row in every["movies"]}
    # Dept. Q in Drama is the 4K copy's twin; the Offices by category.
    assert ids == {"0", "2", "4", "5", "6", "7", "10"}
    assert every["total"] == 7
    page = cat.movies(q=None, category=None, kids_only=False, limit=2, offset=4, sort="name")
    assert len(page["movies"]) == 2 and page["total"] == 7


def test_a_search_reads_the_wide_rows_for_its_page_only(tmp_path):
    # Nov 24 2026: a search scanned the films table three times with every match's JSON (1.1 s on the live hub).
    path = tmp_path / "catalog.db"
    catalogdb.build(path, _doc(), "s1")
    reader = catalogdb.Reader(path)
    seen: list[str] = []
    reader._conn().set_trace_callback(seen.append)
    rows, total, names = reader.titles("movies", needle="star", category=None, kids=None, limit=5, offset=0,
                                       sort="name", skip={"vod:thomas-creek:0"}, skip_categories={"comedy"})
    assert len(rows) == 5 and total > 5 and "Comedy" not in names
    assert all("star" in row["name"].casefold() and row["id"] != "vod:thomas-creek:0" for row in rows)
    wide = [sql for sql in seen if "FROM titles" in sql]
    assert len(wide) == 1 and "ord IN" in wide[0]  # the page's rows, by their place
    assert sum("FROM tscan" in sql for sql in seen) == 1  # one pass finds the matches


def test_all_films_without_a_category_walks_the_picked_copies_not_every_title(tmp_path):
    # Dec 6 2026: leaving the porn section out of "All films" sent the whole list through the filtered path, which
    # fetched every title into Python to pick copies again: 6 to 29 s on the live hub.
    path = tmp_path / "catalog.db"
    doc = _doc()
    catalogdb.build(path, doc, "s1")
    reader = catalogdb.Reader(path)
    seen: list[str] = []
    reader._conn().set_trace_callback(seen.append)
    for sort in ("name", "year", "added"):
        rows, total, names = reader.titles("movies", needle="", category=None, kids=None, limit=500, offset=0,
                                           sort=sort, skip_categories={"comedy"})
        assert rows and all((row.get("category") or "").casefold() != "comedy" for row in rows)
        assert "Comedy" not in names
        # Same page and total as the filtered path, which picks copies itself.
        full, full_total, full_names = reader.titles("movies", needle="", category=None, kids=None, limit=500,
                                                     offset=0, sort=sort, skip={"none"}, skip_categories={"comedy"})
        assert total == full_total == len(rows) and names == full_names
        assert [row["id"] for row in rows] == [row["id"] for row in full]
    plain = [sql for sql in seen if "FROM tscan" in sql]
    assert len(plain) == 3  # only the comparison calls scanned
    whole, whole_total, _ = reader.titles("movies", needle="", category=None, kids=None, limit=500, offset=0,
                                          sort="name")
    assert whole_total > total and any((row.get("category") or "").casefold() == "comedy" for row in whole)


def test_search_looks_words_up_in_the_word_index_and_finds_the_same_as_reading_every_row(tmp_path, monkeypatch):
    # Dec 6 2026: reading every programme's and title's words took 1.2 s and 0.9 s of each search on the live hub.
    path = tmp_path / "catalog.db"
    doc = _doc()
    doc["movies"].append({"id": "vod:thomas-creek:q", "name": 'Say "Hi" – Ünïcode Straße', "category": "Drama"})
    doc["guide"]["xc:0"].append({"title": 'News "Live"', "subtitle": "Ünïcode Straße", "start_ts": 1, "end_ts": 2})
    catalogdb.build(path, doc, "s1")
    reader = catalogdb.Reader(path)
    needles = ["star", "office 1", "o", "oc", "oce", "zzz", 'say "hi"', '"', "ünï", "strasse", "hour", "ocean hour",
               "r h", "e 1"]
    fast = {}
    seen: list[str] = []
    reader._conn().set_trace_callback(seen.append)
    for needle in needles:
        for kind in ("movies", "series"):
            fast[kind, needle] = reader.titles(kind, needle=needle, category=None, kids=None, limit=500, offset=0,
                                               sort="name")
        fast["guide", needle] = reader.programmes(needle)
    reader._conn().set_trace_callback(None)
    assert any("tfts MATCH" in sql for sql in seen) and any("pfts MATCH" in sql for sql in seen)
    monkeypatch.setattr(catalogdb, "fts_query", lambda needle: None)  # read every row, as before
    for needle in needles:
        for kind in ("movies", "series"):
            slow = reader.titles(kind, needle=needle, category=None, kids=None, limit=500, offset=0, sort="name")
            assert fast[kind, needle] == slow, (kind, needle)
        assert fast["guide", needle] == reader.programmes(needle), needle
    assert fast["movies", 'say "hi"'][1] == 1 and fast["guide", "strasse"]
    assert fast["guide", "ocean hour"] and all("ocean hour" in item["title"].casefold()
                                               for _key, item in fast["guide", "ocean hour"])


def test_categories_come_in_the_providers_order(hub, monkeypatch):
    """Movies and Series pages draw the first categories as rows (Apple TV, Dec 23 2026): the list keeps the
    provider's own order, as Android TV shows it, with names it does not list after it, A to Z. Kids still get
    only theirs."""
    cat = hub.tv_catalog
    cat.kids_categories = lambda: ["Kids"]
    doc = _doc()
    doc["categories"] = {"vod": ["Kids", "Drama", "Comedy"], "series": ["Comedy", "Kids"]}
    cat._write(doc)
    for ready in (True, False):
        monkeypatch.setattr(cat, "index_ready", lambda ready=ready: ready)
        assert cat.movies(q=None, category=None, kids_only=False, limit=1)["categories"] == ["Kids", "Drama", "Comedy"]
        assert cat.series(q=None, category=None, kids_only=False, limit=1)["categories"] == ["Comedy", "Kids", "Drama"]
        assert cat.movies(q=None, category=None, kids_only=True, limit=1)["categories"] == ["Kids"]
    monkeypatch.undo()


def test_rating_sort_puts_the_best_rated_first_and_unrated_last(hub, people):
    """Apple TV's Top rated row and grid read `sort=rating` instead of sorting the few cards Home sent (Dec 23 2026)."""
    cat = hub.tv_catalog
    cat.kids_categories = lambda: []
    rows = [{"id": f"vod:thomas-creek:{i}", "name": name, "category": "Drama", "rating": rating}
            for i, (name, rating) in enumerate([("Low", "5.2"), ("None", ""), ("Top", "9.1"), ("Odd", "PG-13"),
                                                ("Mid", "7")])]
    cat._write({**_doc(0), "movies": rows})
    assert cat.index_ready()
    dylan = people["phones"]["Dylan"]
    got = dylan.client.get("/v1/tv/movies", headers=dylan.h, params={"sort": "rating", "limit": 10})
    assert got.status_code == 200, got.text
    names = [r["name"] for r in got.json()["movies"]]
    assert names[:3] == ["Top", "Mid", "Low"]
    assert set(names[3:]) == {"None", "Odd"}
    assert dylan.client.get("/v1/tv/movies", headers=dylan.h, params={"sort": "stars"}).status_code == 400


def test_a_rating_reads_as_a_number_out_of_ten():
    assert catalogdb.score("7.4") == 7.4
    assert catalogdb.score(8) == 8.0
    assert catalogdb.score("6,5") == 6.5
    assert catalogdb.score("9.1/10") == 9.1
    for junk in ("", None, "N/A", "PG-13", "0", "11", "7.4 stars"):
        assert catalogdb.score(junk) == 0.0, junk
