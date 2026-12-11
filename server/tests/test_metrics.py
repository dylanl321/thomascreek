"""App metrics: apps send batches, the hub keeps them scrubbed, rolls them up, and admins read trends and problems."""

from __future__ import annotations

import logging
import time

from hub import metrics
from hub.metrics import Metrics, scrub, signature

from tests.test_tv_api import TV_ID, Clock, Key, _auth, _enroll, _token
from tests.test_tv_downloads import _sign_in

NOW = time.time()


def _tv(hub, home_client, name="Office"):
    key = Key()
    _enroll(home_client, key, TV_ID, name)
    hub.tv_app.set_tv(TV_ID, status="approved", room="office")
    return _auth(_token(home_client, key, Clock())["access_token"])


def test_scrub_cuts_addresses_logins_and_tokens():
    text = ("open http://prov.example:8080/live/user/pass/1.ts failed at 10.0.0.10:8443 for a@b.com "
            "Bearer abcdefghijklmnop ?password=hunter2 /movie/u/p/9.mkv " + "x" * 40)
    out = scrub(text)
    for bad in ("prov.example", "hunter2", "10.0.0.10", "a@b.com", "abcdefghijklmnop", "/movie/u/p/", "x" * 40):
        assert bad not in out


def test_the_same_problem_groups_across_numbers():
    a = signature("tv-android", "crash", "PlayerScreen", "NPE", "index 12 out of 40", "at com.thomascreek.A.b(A.kt:31)")
    b = signature("tv-android", "crash", "PlayerScreen", "NPE", "index 7 out of 9", "at com.thomascreek.A.b(A.kt:31)")
    c = signature("tv-android", "crash", "PlayerScreen", "NPE", "index 7 out of 9", "at com.thomascreek.Z.b(Z.kt:1)")
    assert a == b != c


def test_a_tv_sends_a_batch_and_who_sent_it_comes_from_its_sign_in(hub, people, home_client):
    headers = _tv(hub, home_client)
    r = home_client.post("/v1/metrics", headers=headers, json={
        "app": "tv-android", "version": "tc.40", "build": "640", "os": "Android 12", "model": "Hisense",
        "session": "s1", "events": [
            {"t": int(NOW * 1000), "kind": "start", "name": "app", "ms": 1800},
            {"kind": "screen", "name": "home"},
            {"kind": "play", "name": "live", "ms": 900, "ok": True, "attrs": {"source": "hub", "url": "http://x/y"}},
            {"kind": "play", "name": "live", "ok": False, "code": "timeout", "msg": "no picture after 15 s"},
            {"kind": "anr", "name": "AppContent", "msg": "Input dispatching timed out",
             "stack": "main\n at com.ipvio.ParentalLogic.isAdult(ParentalLogic.kt:40)"},
            {"kind": "nonsense", "name": "x"},
            {"kind": "screen", "name": "<script>"},
        ]})
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "kept": 5, "dropped": 2}
    rows = hub.metrics.events(limit=10)
    assert {row["device"] for row in rows} == {TV_ID}
    assert all(row["version"] == "tc.40 (640)" for row in rows)
    play = next(row for row in rows if row["kind"] == "play" and row["ok"] == 1)
    assert play["attrs"] == {"source": "hub"}  # a value that looks like an address is dropped
    anr = next(row for row in rows if row["kind"] == "anr")
    assert anr["ok"] == 0 and anr["sig"] and "ParentalLogic" in anr["stack"]


def test_an_unknown_app_or_a_caller_without_sign_in_is_refused(hub, people, home_client):
    phone = people["phones"]["Dylan"]
    assert home_client.post("/v1/metrics", headers=phone.h, json={"app": "hub", "events": []}).status_code == 400
    assert home_client.post("/v1/metrics", json={"app": "phone-ios", "events": []}).status_code in (401, 403)


def test_a_childs_events_are_marked_and_kept_on_the_hub(hub, people, home_client):
    phone = people["phones"]["Theo"]
    r = home_client.post("/v1/metrics", headers=phone.h, json={
        "app": "phone-ios", "version": "0.30.0", "events": [{"kind": "screen", "name": "kids"}]})
    assert r.status_code == 200 and r.json()["kept"] == 1
    assert hub.metrics.events(limit=1)[0]["child"] is True


def test_only_an_admin_reads_metrics(hub, people, home_client):
    assert home_client.get("/v1/diagnostics/metrics", headers=people["phones"]["Avery"].h).status_code == 403
    assert home_client.get("/v1/diagnostics/metrics", headers=people["phones"]["Theo"].h).status_code == 403
    r = home_client.get("/v1/diagnostics/metrics", headers=people["phones"]["Dylan"].h)
    assert r.status_code == 200 and "tiles" in r.json() and "digest" in r.json()


def test_summary_trend_problems_and_slow_steps(hub, people, home_client):
    m = hub.metrics
    base = dict(version="tc.40", person=None, child=False)
    m.ingest(app="tv-android", device="tv1", events=[
        {"kind": "start", "name": "app", "ms": 1500}, {"kind": "start", "name": "app", "ms": 2500},
        {"kind": "start", "name": "app", "ms": 3500},
        *[{"kind": "play", "name": "live", "ok": True, "ms": 800} for _ in range(8)],
        {"kind": "play", "name": "live", "ok": False, "code": "busy"},
        {"kind": "crash", "name": "Player", "code": "IllegalStateException", "msg": "released",
         "stack": "java.lang.IllegalStateException\n at com.thomascreek.tv.Player.go(Player.kt:9)"},
    ], **base)
    m.ingest(app="tv-apple", device="atv1", events=[{"kind": "error", "name": "hub.home", "code": "timeout"}], **base)
    m.tick()
    s = m.summary(7)
    t = s["tiles"]
    assert t["devices"] == 2 and t["plays"] == 9 and t["play_fails"] == 1 and t["crashes"] == 1 and t["errors"] == 1
    assert t["play_fail_pct"] == 11.1 and t["start_p50_ms"] == 2500
    assert s["trend"][-1]["plays"] == 9 and len(s["trend"]) == 30
    kinds = [p["kind"] for p in s["problems"]]
    assert kinds[0] == "crash" and set(kinds) == {"crash", "play", "error"}
    assert all(p["new"] for p in s["problems"])
    assert s["slow"][0]["name"] == "app" and s["slow"][0]["p95"] == 3500
    daily = m.store.all("SELECT * FROM daily WHERE kind='play'")
    assert daily[0]["n"] == 9 and daily[0]["fails"] == 1 and daily[0]["ms_p50"] == 800
    # The AI never gets device names or people.
    assert "devices" not in m.summary(7, names=False)
    plain = m.plain_digest(s)
    assert "9 plays" in plain and "New crash on Android TV: Player" in plain


def test_a_crash_today_needs_the_admin_once(hub, people, home_client):
    hub.metrics.ingest(app="tv-android", version="tc.40", device="tv1", person=None, child=False,
                       events=[{"kind": "crash", "name": "Guide", "msg": "boom"}])
    from hub.routes import admin_health

    items = [i for i in admin_health.attention_items(hub) if i["kind"] == "app_crash"]
    assert len(items) == 1 and "Android TV crashed 1 time today in Guide" in items[0]["text"]
    assert items[0]["link"] == "/admin/metrics"


def test_old_events_go_and_crashes_stay_longer(hub):
    m = hub.metrics
    old = NOW - 40 * 86400
    m.ingest(app="tv-android", version="1", device="d", person=None, child=False, now=old,
             events=[{"kind": "screen", "name": "home", "t": old}, {"kind": "crash", "name": "x", "t": old}])
    assert m.prune() == 1
    assert [r["kind"] for r in m.events()] == ["crash"]


def test_a_tv_clock_far_off_is_replaced_by_the_hubs(hub):
    hub.metrics.ingest(app="tv-android", version="1", device="d", person=None, child=False,
                       events=[{"kind": "screen", "name": "home", "t": 1_850_000_000_000}])
    assert abs(hub.metrics.events()[0]["ts"] - time.time()) < 60


def test_a_stuck_device_is_capped_but_crashes_still_get_through(hub, monkeypatch):
    monkeypatch.setattr(metrics, "DEVICE_DAY_CAP", 3)
    got = hub.metrics.ingest(app="tv-android", version="1", device="d", person=None, child=False,
                             events=[{"kind": "screen", "name": "home"}] * 5 + [{"kind": "crash", "name": "x"}])
    assert got == {"kept": 4, "dropped": 2}


def test_hub_warnings_and_route_times_become_hub_events(hub, home_client):
    handler = hub.metrics.log_handler()
    logging.getLogger("hub.test").addHandler(handler)
    try:
        logging.getLogger("hub.test").warning("provider at 10.1.2.3:8080 refused")
    finally:
        logging.getLogger("hub.test").removeHandler(handler)
    home_client.get("/v1/hello")
    hub.metrics.snapshot_timings()
    hub.metrics.flush()
    rows = hub.metrics.events(app="hub")
    err = next(r for r in rows if r["kind"] == "error")
    assert err["name"] == "hub.test" and "10.1.2.3" not in err["msg"]
    assert any(r["kind"] == "timing" and r["name"] == "GET /v1/hello" for r in rows)


def test_the_admin_page_shows_trends_and_one_problem(hub, people, home_client):
    hub.metrics.ingest(app="phone-android", version="0.30.0", device="p1", person=None, child=False, events=[
        {"kind": "crash", "name": "Cast", "code": "NullPointerException", "msg": "route was null",
         "stack": "java.lang.NullPointerException\n at com.thomascreek.phone.Cast.go(Cast.kt:3)"}])
    _sign_in(home_client, people)
    page = home_client.get("/admin/metrics").text
    assert "App metrics" in page and "Android phone · Cast" in page and "Crashes and freezes" in page
    assert "href=/admin/metrics class=on" in page
    sig = hub.metrics.events()[0]["sig"]
    one = home_client.get(f"/admin/metrics?sig={sig}").text
    assert "Cast.kt:3" in one


async def test_the_digest_falls_back_to_plain_words_without_a_key(hub):
    hub.metrics.ingest(app="tv-apple", version="1", device="d", person=None, child=False,
                       events=[{"kind": "play", "name": "film", "ok": True, "ms": 500}])
    d = await hub.metrics.maybe_digest(force=True)
    assert d["ai"] is None and "1 plays" in d["plain"]
    again = await hub.metrics.maybe_digest()
    assert again["at"] == d["at"]


def test_metrics_live_in_their_own_file(tmp_path, hub):
    m = Metrics(hub, tmp_path / "m" / "metrics.db")
    m.ingest(app="house-ios", version="2.0", device="x", person=None, child=False,
             events=[{"kind": "screen", "name": "home"}])
    assert (tmp_path / "m" / "metrics.db").exists()
