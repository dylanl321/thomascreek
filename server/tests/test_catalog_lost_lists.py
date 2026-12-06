"""A provider that sends an empty list for a moment never empties the library (Dec 6 2026: Series went blank)."""

from __future__ import annotations

from hub import tvcatalog


def _shows(n: int) -> list[dict]:
    return [{"series_id": i, "name": f"Show {i}", "category_id": "1", "cover": ""} for i in range(1, n + 1)]


def _films(n: int) -> list[dict]:
    return [{"stream_id": i, "name": f"Film {i}", "category_id": "2", "stream_icon": ""} for i in range(1, n + 1)]


CATS = {"series_categories": [{"category_id": "1", "category_name": "Drama"}],
        "vod_categories": [{"category_id": "2", "category_name": "Movies"}]}


def test_an_empty_series_answer_keeps_the_last_series(hub):
    cat = hub.tv_catalog
    cat.ingest(vod=_films(60), series=_shows(60), **CATS)
    doc = cat.ingest(vod=_films(61), series=[], **CATS)
    assert len(doc["series"]) == 60 and doc["categories"]["series"] == ["Drama"]
    assert len(doc["movies"]) == 61  # what did come is still taken
    assert len(cat.load()["series"]) == 60


def test_a_small_list_or_a_list_never_asked_for_is_taken_as_sent(hub):
    cat = hub.tv_catalog
    cat.ingest(vod=_films(10), series=_shows(10), **CATS)
    assert cat.ingest(vod=_films(10), series=[], **CATS)["series"] == []  # too short to call lost
    cat.ingest(vod=_films(60), series=_shows(60), **CATS)
    assert cat.ingest(vod=_films(60), **CATS)["series"] == []  # None: not read, as before


def test_the_guard_reads_the_last_snapshot_only_when_a_list_came_back_empty(hub, monkeypatch):
    cat = hub.tv_catalog
    cat.ingest(vod=_films(60), series=_shows(60), **CATS)
    monkeypatch.setattr(tvcatalog.TvCatalog, "load", lambda self: (_ for _ in ()).throw(AssertionError("loaded")))
    cat.ingest(vod=_films(60), series=_shows(61), **CATS)
