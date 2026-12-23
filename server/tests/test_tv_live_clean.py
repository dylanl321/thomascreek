"""Live TV cleaned by the hub (hub/tvlive.py): genres decided here, copies and foreign versions folded, dead channels
left out, and categories and a starting channel that fit the person watching."""

from __future__ import annotations

import time

from hub import tvlive, upnext

LIVE = [
    {"stream_id": 1, "name": "US| ESPN FHD", "category_id": "2"},
    {"stream_id": 2, "name": "US| ESPN HD", "category_id": "2"},
    {"stream_id": 3, "name": "US| ESPN (BACKUP)", "category_id": "2"},
    {"stream_id": 4, "name": "US| FS1", "category_id": "2"},
    {"stream_id": 10, "name": "US| CNN", "category_id": "6"},
    {"stream_id": 11, "name": "US| FOX NEWS", "category_id": "6"},
    {"stream_id": 12, "name": "US| MSNBC", "category_id": "6"},
    {"stream_id": 20, "name": "US| DISNEY CHANNEL", "category_id": "7"},
    {"stream_id": 21, "name": "US| NICK JR", "category_id": "7"},
    {"stream_id": 30, "name": "FR| DISNEY CHANNEL", "category_id": "8"},
    {"stream_id": 31, "name": "FR| TF1", "category_id": "8"},
    {"stream_id": 40, "name": "US| HBO", "category_id": "9"},
    {"stream_id": 41, "name": "US| CINEMAX", "category_id": "9"},
    {"stream_id": 50, "name": "US| QVC", "category_id": "10"},
]
CATEGORIES = [{"category_id": "2", "category_name": "US| SPORTS"}, {"category_id": "6", "category_name": "US| NEWS"},
              {"category_id": "7", "category_name": "US| KIDS"}, {"category_id": "8", "category_name": "FR| GENERAL"},
              {"category_id": "9", "category_name": "US| PREMIUM"},
              {"category_id": "10", "category_name": "US| SHOPPING"}]


def row(key, name, group, **extra):
    return {"key": key, "name": name, "display_name": None, "group": group, "number": None, **extra}


def test_copies_fold_to_the_best_one_and_foreign_and_dead_go():
    rows = [row("a", "US| ESPN SD", "US| SPORTS"), row("b", "US| ESPN FHD", "US| SPORTS", guide=True),
            row("c", "FR| ESPN", "FR| SPORTS", group_country="FR"),
            row("d", "US| CNN", "US| NEWS", sources=[{"source": "x", "default": False}]),
            row("e", "DE| ZDF", "DE| GENERAL", group_country="DE")]
    kept, stats = tvlive.clean(rows)
    assert [r["key"] for r in kept] == ["b"] and kept[0]["copies"] == 2
    assert stats == {"copies": 1, "foreign": 2, "dead": 1}


def test_genres_from_category_and_name():
    assert tvlive.genre_of(row("1", "US| ESPN", "US| ENTERTAINMENT")) == "sports"
    assert tvlive.genre_of(row("1", "US| WXYZ", "US| LOCALS")) == "locals"
    assert tvlive.genre_of(row("1", "US| QVC", "US| SHOPPING")) is None
    assert tvlive.genre_of(row("1", "US| QVC", "US| SHOPPING"), {"qvc": "entertainment"}) == "entertainment"
    assert tvlive.fold_name("US| ESPN HD East") == tvlive.fold_name("ESPN (Backup)") == "espn"


def test_a_childs_page_starts_with_kids_and_a_grownups_follows_the_hour():
    rows = [row(f"s{i}", f"US| SPORT {i}", "US| SPORTS") for i in range(3)] + \
           [row(f"n{i}", f"US| NEWS {i}", "US| NEWS") for i in range(3)] + \
           [row(f"k{i}", f"US| KIDS {i}", "US| KIDS", kids=True) for i in range(3)]
    child = tvlive.plan(rows, history={}, favorites=[], kids=True, hour=8)
    assert child["categories"][0]["id"] == "kids"
    morning = tvlive.plan(rows, history={}, favorites=[], kids=False, hour=8)
    evening = tvlive.plan(rows, history={}, favorites=[], kids=False, hour=20)
    assert morning["categories"][0]["id"] == "news" and evening["categories"][0]["id"] == "sports"
    assert len(evening["categories"]) <= tvlive.MAX_CATEGORIES


def test_what_you_watch_now_leads_and_the_guide_starts_there():
    now = time.time()
    hour = str(time.gmtime(now).tm_hour)
    rows = [row(f"s{i}", f"US| SPORT {i}", "US| SPORTS") for i in range(3)] + \
           [row(f"n{i}", f"US| NEWS {i}", "US| NEWS") for i in range(3)] + \
           [row("fr", "FR| NEWS 1", "FR| NEWS", group_country="FR")]
    history = {"channels": {"n2": {"n": 6, "last": now, "hrs": {hour: 5}}, "s0": {"n": 2, "last": now},
                            "s1": {"n": 1, "last": now}}}
    page = tvlive.plan(rows, history=history, favorites=[], kids=False, hour=20, now=now)
    ids = [c["id"] for c in page["categories"]]
    assert ids[0] == "yours" and ids[1] == "news"
    assert page["categories"][0]["keys"][0] == "n2"
    assert page["start"] == {"category": "yours", "key": "n2", "why": "What you usually watch about now"}
    assert all("fr" not in c["keys"] for c in page["categories"])


def test_counted_plays_remember_the_hour():
    bucket: dict = {}
    now = 1_800_000_000.0
    first = upnext._add(bucket, {"channel_key": "xc:a:1"}, now)
    again = upnext._add(first, {"channel_key": "xc:a:1"}, now + 60)  # progress, not a new play
    row = again["channels"]["xc:a:1"]
    assert row["n"] == 1 and row["hrs"] == {str(time.gmtime(now).tm_hour): 1}


def test_live_route_for_a_phone_and_genres_on_the_lineup(hub, people):
    hub.tv_catalog.ingest(live=LIVE, live_categories=CATEGORIES)
    dylan = people["phones"]["Dylan"]
    r = dylan.client.get("/v1/tv/live", headers=dylan.h)
    assert r.status_code == 200, r.text
    body = r.json()
    ids = [c["id"] for c in body["categories"]]
    assert {"sports", "news", "movies"} <= set(ids) and "yours" not in ids
    sports = next(c for c in body["categories"] if c["id"] == "sports")
    assert len(sports["keys"]) == 2  # three ESPN copies are one channel, plus FS1
    assert body["hidden"]["foreign"] == 2 and body["hidden"]["copies"] == 2  # FR Disney folded, TF1 alone
    assert body["start"]["category"] == ids[0]
    lineup = dylan.client.get("/v1/tv/lineup", headers=dylan.h).json()["channels"]
    genres = {c["name"]: c.get("genre") for c in lineup}
    assert genres["US| ESPN FHD"] == "sports" and genres["US| CNN"] == "news" and genres["US| QVC"] is None


async def test_channels_the_rules_cant_place_are_labelled_once(hub, monkeypatch):
    asked: list = []

    class Thought:
        model, tier, tokens_in, tokens_out, cached, cost_usd, latency_ms, error = "m", "cheap", 1, 1, 0, 0.0, 1, None

        def __init__(self, names):
            self.data = {"genres": {n: ("entertainment" if n == "qvc" else "nonsense") for n in names}}

    class Router:
        async def think(self, **kw):
            asked.append(kw["payload"]["names"])
            assert kw["feature"] == "live_genres"
            return Thought(kw["payload"]["names"])

    class Brain:
        on, router = True, Router()

        def has_key(self):
            return True

        def capped(self):
            return False

        def log_run(self, **kw):
            pass

    monkeypatch.setattr(hub, "brain", Brain(), raising=False)
    rows = [row("q", "US| QVC", "US| SHOPPING"), row("h", "US| HSN", "US| SHOPPING"),
            row("e", "US| ESPN", "US| SPORTS"), row("f", "FR| TF1", "FR| GENERAL", group_country="FR")]
    names = tvlive.unknown(rows, {})
    assert names == ["hsn", "qvc"]
    assert await tvlive.label(hub, names) == 2
    have = tvlive.learned(hub.db)
    assert have == {"qvc": "entertainment", "hsn": "other"}
    assert tvlive.unknown(rows, have) == []
    assert tvlive.genre_of(rows[0], have) == "entertainment" and tvlive.genre_of(rows[1], have) is None
