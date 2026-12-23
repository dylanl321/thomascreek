"""Screens learn from use (hub/uselog.py): one per-person tap log, learned order, ignored things sink, quiet offers."""

from __future__ import annotations

import time
from types import SimpleNamespace

from hub import uselog
from hub.uselog import UseLog

from tests.test_tv_api import TV_ID, Clock, Key, _auth, _enroll, _token

DAY = 86400.0
NOW = 1_800_000_000.0


def _log(hub) -> UseLog:
    return UseLog(hub)


def _press(use, owner, key, n, *, at=NOW, gap=3600.0):
    for i in range(n):
        assert use.record(owner, key, "press", now=at - i * gap)


def _shown_daily(use, owner, key, days, per_day=2):
    for d in range(days):
        for _ in range(per_day):
            use.record(owner, key, "shown", now=NOW - d * DAY)


def test_most_used_comes_first_and_hand_pins_still_win(hub):
    use = _log(hub)
    me = "person:p1"
    _press(use, me, "device:light.kitchen", 6)
    _press(use, me, "device:light.porch", 3)
    _press(use, me, "device:light.attic", 1)      # once is not "used"
    assert use.top(me, "device", 5, NOW) == ["light.kitchen", "light.porch"]
    assert use.weight(me, "device", "light.kitchen", NOW) == 1.0
    assert 0 < use.weight(me, "device", "light.porch", NOW) < 1
    assert use.weight(me, "device", "light.attic", NOW) == 0.0
    ids = ["light.attic", "light.porch", "light.office", "light.kitchen"]
    assert use.order(me, "device", ids, now=NOW) == ["light.kitchen", "light.porch", "light.attic", "light.office"]
    assert use.order(me, "device", ids, pins=["light.office"], now=NOW)[0] == "light.office"
    # Someone else's taps are theirs.
    assert use.top("person:p2", "device", 5, NOW) == []


def test_old_taps_fade(hub):
    use = _log(hub)
    me = "person:p1"
    _press(use, me, "room:garage", 8, at=NOW - 90 * DAY)
    _press(use, me, "room:kitchen", 3)
    assert use.top(me, "room", 5, NOW) == ["kitchen"]


def test_shown_again_and_again_and_never_pressed_sinks(hub):
    use = _log(hub)
    tv = f"tv:{TV_ID}"
    _shown_daily(use, tv, "tv_row:acclaimed", 6)
    _shown_daily(use, tv, "tv_row:because", 6)
    _press(use, tv, "tv_row:because", 2)
    _shown_daily(use, tv, "tv_row:new", 2)          # too new to judge
    for i in range(3):
        use.record(tv, "tv_row:rewatch", "dismiss", now=NOW - i * DAY)
    got = use.ignored(tv, "tv_row", NOW)
    assert set(got) == {"acclaimed", "rewatch"}
    assert "never opened" in got["acclaimed"] and "Waved away" in got["rewatch"]
    # A press brings it back at once.
    use.record(tv, "tv_row:acclaimed", "press", now=NOW)
    assert "acclaimed" not in use.ignored(tv, "tv_row", NOW)


def test_the_learn_step_lifts_used_sinks_ignored_and_holds_quieted(hub):
    use = hub.uselog
    me = "person:p1"
    _press(use, me, "card:left_on", 5)
    _shown_daily(use, me, "card:wx_banner", 6)
    use.answer(me, "card:digest", True, now=NOW)
    items = [{"id": "a", "use_key": "card:left_on", "score": 0.5, "urgency": "fyi"},
             {"id": "b", "use_key": "card:wx_banner", "score": 0.8, "urgency": "fyi"},
             {"id": "c", "use_key": "card:digest", "score": 0.6, "urgency": "fyi"},
             {"id": "d", "score": 0.4}]
    ctx = SimpleNamespace(hub=hub, owner=me, now=None, screen="home")
    import hub.uselog as mod
    real = mod.time.time
    mod.time.time = lambda: NOW
    try:
        out = uselog.learn_step(items, ctx)
    finally:
        mod.time.time = real
    by = {i["id"]: i for i in out}
    assert by["a"]["score"] > 0.5
    assert by["b"]["score"] == 0.2 and "never opened" in by["b"]["learn"]
    assert by["c"]["held"]["by"] == "learn"
    assert by["d"] == {"id": "d", "score": 0.4}
    # No owner (nobody signed in): nothing changes.
    assert uselog.learn_step([{"use_key": "card:left_on", "score": 0.5}], SimpleNamespace(hub=hub, owner=None)) \
        == [{"use_key": "card:left_on", "score": 0.5}]


def test_the_log_survives_a_restart_and_drops_bad_keys(hub):
    use = _log(hub)
    assert not use.record("person:p1", "password:hunter2", "press")
    assert not use.record("person:p1", "device:light.x", "explode")
    assert not use.record(None, "device:light.x", "press")
    _press(use, "person:p1", "scene:movie_night", 3)
    assert use.flush() == 1
    again = _log(hub)
    assert again.top("person:p1", "scene", 3, NOW) == ["movie_night"]


def test_paused_learns_nothing_and_forget_clears(hub):
    use = _log(hub)
    me = "person:p1"
    _press(use, me, "camera:front_door", 3)
    use.pause(me, True)
    assert not use.record(me, "camera:garage", "press")
    use.pause(me, False)
    use.forget(me, "camera:front_door")
    assert use.top(me, "camera", 3, NOW) == []


# -- through the hub's own routes ---------------------------------------------------------------------------------
def test_using_a_light_or_a_camera_teaches_the_hub_with_no_app_change(hub, people, home_client):
    hub.config.hub.dry_run = False
    dylan = people["phones"]["Dylan"]
    for i in range(3):
        r = home_client.post("/v1/actions", json={"action": "light.set", "target": "light.living_room",
                                                  "params": {"on": bool(i % 2)}}, headers=dylan.h)
        assert r.status_code == 200, r.text
    owner = f"person:{people['dylan']['id']}"
    assert hub.uselog.top(owner, "device", 3) == ["light.living_room"]
    page = home_client.get("/v1/me/use", headers=dylan.h).json()
    assert page["learned"][0]["use_key"] == "device:light.living_room"
    assert page["paused"] is False and page["offers"] == []


def test_apps_send_use_events_in_their_metrics_batch(hub, people, home_client):
    avery = people["phones"]["Avery"]
    t = int(time.time() * 1000)
    events = [{"t": t, "kind": "use", "name": "room:kitchen", "attrs": {"ev": "press", "label": "Kitchen"}}] * 3
    events.append({"t": t, "kind": "screen", "name": "tab.home"})
    r = home_client.post("/v1/metrics", json={"app": "house-ios", "version": "2.0", "events": events},
                         headers=avery.h)
    assert r.status_code == 200 and r.json()["kept"] == 4
    owner = f"person:{people['avery']['id']}"
    assert hub.uselog.top(owner, "room", 3) == ["kitchen"]
    # The use events are the person's: none of them land in the app metrics.
    hub.metrics.flush()
    assert hub.metrics.events(q="kitchen") == []


def test_a_tv_logs_for_who_is_watching_or_for_itself(hub, people, home_client):
    key, clock = Key(), Clock()
    _enroll(home_client, key, TV_ID, "Living room")
    hub.tv_app.set_tv(TV_ID, status="approved", room="living_room")
    token = _token(home_client, key, clock)["access_token"]
    t = int(time.time() * 1000)
    avery = people["avery"]["id"]
    events = [{"t": t, "kind": "use", "name": "tv_row:because", "attrs": {"ev": "press", "screen": "tv_home"}},
              {"t": t, "kind": "use", "name": "tv_row:picks", "attrs": {"ev": "press", "person": avery}}] * 2
    r = home_client.post("/v1/metrics", json={"app": "tv-android", "version": "tc.40", "events": events},
                         headers=_auth(token))
    assert r.status_code == 200, r.text
    assert hub.uselog.top(f"tv:{TV_ID}", "tv_row", 3) == ["because"]
    assert hub.uselog.top(f"person:{avery}", "tv_row", 3) == ["picks"]
    # A TV has no page of its own.
    assert home_client.get("/v1/me/use", headers=_auth(token)).status_code == 403


def test_a_notice_nobody_opens_is_offered_quiet_and_yes_switches_it_off(hub, people, home_client):
    dylan = people["phones"]["Dylan"]
    pid = people["dylan"]["id"]
    owner = f"person:{pid}"
    for d in range(6):
        for _ in range(2):
            hub.uselog.record(owner, "notify:weather", "shown", now=time.time() - d * DAY, label="Weather alerts")
    page = home_client.get("/v1/me/use", headers=dylan.h).json()
    offer = page["offers"][0]
    assert offer["use_key"] == "notify:weather" and "Stop these notices" in offer["ask"]
    assert hub.notify.prefs(pid)["weather"] is True
    after = home_client.post("/v1/me/use/quiet", json={"use_key": "notify:weather", "quiet": True},
                             headers=dylan.h).json()
    assert hub.notify.prefs(pid)["weather"] is False
    assert after["offers"] == [] and after["quieted"][0]["use_key"] == "notify:weather"
    # Changed their mind: back on, and not offered again straight away.
    back = home_client.post("/v1/me/use/quiet", json={"use_key": "notify:weather", "quiet": False},
                            headers=dylan.h).json()
    assert hub.notify.prefs(pid)["weather"] is True and back["offers"] == []
    # Only notices and cards can be quieted.
    assert home_client.post("/v1/me/use/quiet", json={"use_key": "device:light.x", "quiet": True},
                            headers=dylan.h).status_code == 400


def test_not_now_waits_a_month(hub):
    use = _log(hub)
    me = "person:p1"
    _shown_daily(use, me, "card:wx_banner", 6)
    assert use.offers(me, NOW)[0]["use_key"] == "card:wx_banner"
    use.answer(me, "card:wx_banner", False, now=NOW)
    _shown_daily(use, me, "card:wx_banner", 6)
    assert use.offers(me, NOW + DAY) == []


def test_grown_ups_see_only_their_own_and_parents_see_the_kids(hub, people, home_client):
    dylan, avery, theo = (people["phones"][n] for n in ("Dylan", "Avery", "Theo"))
    ids = {n: people[n.lower()]["id"] for n in ("dylan", "avery", "theo")}
    get = home_client.get
    assert get(f"/v1/people/{ids['avery']}/use", headers=dylan.h).status_code == 403   # admin too
    assert get(f"/v1/people/{ids['dylan']}/use", headers=avery.h).status_code == 403
    assert get(f"/v1/people/{ids['theo']}/use", headers=avery.h).status_code == 200
    assert get(f"/v1/people/{ids['dylan']}/use", headers=theo.h).status_code == 403
    r = home_client.post(f"/v1/people/{ids['theo']}/use/forget", json={}, headers=dylan.h)
    assert r.status_code == 200 and r.json()["learned"] == []


def test_auto_favorites_lead_with_the_use_log_and_drop_faded_taps(hub, people, home_client):
    hub.config.favorites = []
    pid = people["dylan"]["id"]
    owner = f"person:{pid}"
    for _ in range(4):   # lots of activity long ago would still count in the 28-day SQL, so seed only recent rows
        hub.db.log("light.set", "ok", person_id=pid, target="light.kitchen", params={"on": True})
    now = time.time()
    for i in range(3):
        hub.uselog.record(owner, "device:light.living_room", "press", now=now - i * 60)
        hub.uselog.record(owner, "scene:movie_night", "press", now=now - i * 60)
    body = home_client.get("/v1/me/settings", headers=people["phones"]["Dylan"].h).json()
    devices = [d["id"] for d in body["favorites_auto"]["device"]]
    assert devices[0] == "light.living_room" and "light.kitchen" in devices


def test_not_now_on_a_home_card_counts_as_waved_away(hub, people, home_client):
    dylan = people["phones"]["Dylan"]
    for _ in range(3):
        home_client.post("/v1/smart/dismiss", json={"id": "wx:1", "rule": "weather_now", "handled": False},
                         headers=dylan.h)
    owner = f"person:{people['dylan']['id']}"
    assert "weather_now" in hub.uselog.ignored(owner, "card")
