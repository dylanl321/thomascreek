"""Provider grades and the pipeline view of the Playlists lab (Dec 6 2026)."""

from __future__ import annotations

import time

from hub import iptvcanon, iptvplay, pipeline, playlists, provgrade, streamtest

from .test_admin_page import _sign_in
from .test_playlists import MAIN, OTHER


def _plays(ok: int, failed: int, first_ms: int, height: int, *, kind: str = "movie", label: str | None = None):
    now = time.time()
    return ([{"at": now, "kind": kind, "ok": True, "first_ms": first_ms, "height": height, "stalls": 0,
              "label": label}] * ok + [{"at": now, "kind": kind, "ok": False}] * failed)


def test_grades_reward_plays_fast_starts_and_honest_labels():
    good = provgrade.grade(_plays(6, 0, 1200, 1080))
    slow = provgrade.grade(_plays(4, 2, 4500, 720, label="says HD, plays 576p"))
    assert good["grade"] == "A" and good["median_start_ms"] == 1200 and good["hd_share"] == 1.0
    assert slow["grade"] in ("D", "F") and slow["mislabelled"] == 4
    assert provgrade.grade(_plays(1, 0, 900, 1080))["grade"] is None  # too few plays for a letter
    assert provgrade.grade(_plays(6, 0, 900, 1080), reachable=False)["grade"] == "F"
    old = [{**r, "at": time.time() - provgrade.WINDOW_S - 60} for r in _plays(6, 0, 900, 1080)]
    assert provgrade.grade(old)["plays"] == 0


def test_the_sample_takes_titles_several_providers_carry(hub, monkeypatch):
    iptvplay.add_provider(hub, "Main TV", "http://main.test", "u", "p1")
    iptvplay.add_provider(hub, "Beta TV", "http://beta.test", "u", "p2")
    two = [{"provider": "thomas-creek"}, {"provider": "Beta-TV"}]

    class Found:
        items = [{"id": "c1", "kind": "live", "title": "ESPN", "sources": two},
                 {"id": "c2", "kind": "live", "title": "Solo", "sources": two[:1]},
                 {"id": "m1", "kind": "movie", "title": "Heat", "sources": two},
                 {"id": "e1", "kind": "series", "title": "Ep", "season": 1, "sources": two}]

    monkeypatch.setattr(iptvcanon, "recent", lambda db: Found)
    assert provgrade.sample(hub) == ["c1", "m1"]


def test_pipeline_counts_each_step(hub, monkeypatch):
    report = playlists.build([("thomas-creek", MAIN), ("beta", OTHER)], now=5.0)

    class Found:
        items = [{"id": "m1", "kind": "movie", "sources": [{"provider": "thomas-creek"}, {"provider": "beta"}]},
                 {"id": "m2", "kind": "movie", "sources": [{"provider": "thomas-creek"}]},
                 {"id": "m3", "kind": "movie", "sources": [{"provider": "thomas-creek"}, {"provider": "thomas-creek"}]}]

    monkeypatch.setattr(iptvcanon, "recent", lambda db: Found)
    main = pipeline.view(hub.db, report)[0]
    films = next(k for k in main["kinds"] if k["kind"] == "films")
    assert films["read"] == 3 and films["matched"] == 2 and films["folded"] == 3
    assert films["folded_note"] == "1 shared, 2 only here"
    assert films["cleaned"] == 2 and films["cleaned_note"] == "0 names still tagged"


def test_the_grades_and_pipeline_tabs_draw(hub, people, home_client, monkeypatch):
    iptvplay.add_provider(hub, "Main TV", "http://main.test", "u", "pw-main")
    hub.db.kv_set(streamtest.KV_HISTORY, {"thomas-creek": _plays(5, 0, 1100, 1080)})
    cat = hub.tv_catalog
    monkeypatch.setattr(cat, "_report_docs", lambda: [("thomas-creek", MAIN), ("beta", OTHER)])
    cat.write_playlist_report()
    _sign_in(people, home_client)
    grades = home_client.get("/admin/playlists?tab=grades").text
    assert "Run a sample check now" in grades and ">A<" in grades and "1.1 s" in grades and "pw-main" not in grades
    assert "Names cleaned" in home_client.get("/admin/playlists?tab=pipeline").text
