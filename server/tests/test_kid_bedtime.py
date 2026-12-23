"""One bedtime rule for every kids' screen (kidbedtime): wind-down, the TV Home that only shows what ends in
time, the phone's countdown and the kids' TV lock following the child picked on it."""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from hub import kidbedtime, tvexplore
from hub.routes.home import shape_event

from tests.test_tv_api import KID_TV, Key, _enroll

TZ = ZoneInfo("America/New_York")


def _at(hour: int, minute: int, day: int = 14) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=TZ)


def _theo(hub):
    return next(p for p in hub.db.people_with_role("child") if p["name"] == "Theo")


def _adeline(hub):
    return hub.db.add_person("Adeline", "child", ui_style="little")


def test_a_child_winds_down_for_half_an_hour_then_sleeps(hub, people):
    theo = _theo(hub)  # 20:30 from smart.bedtimes
    assert kidbedtime.phase(hub, theo, _at(15, 0))["phase"] == "day"
    row = kidbedtime.phase(hub, theo, _at(20, 0))
    assert row["phase"] == "wind_down" and row["minutes_left"] == 30 and row["bedtime"] == "20:30"
    assert kidbedtime.line(row) == "Bedtime in 30 minutes · only shows that finish in time"
    assert kidbedtime.phase(hub, theo, _at(19, 59))["phase"] == "day"
    night = kidbedtime.phase(hub, theo, _at(20, 30))
    assert night["phase"] == "bedtime" and kidbedtime.line(night) == "Bedtime. See you at 7 am"
    assert kidbedtime.phase(hub, theo, _at(6, 59, day=15))["phase"] == "bedtime"
    assert kidbedtime.phase(hub, theo, _at(7, 0, day=15))["phase"] == "day"


def test_the_bedtime_a_parent_set_on_the_phone_is_the_one_used(hub, people):
    theo = _theo(hub)
    hub.household.set_bedtime(theo["id"], time_="20:00", wake=None, enabled=None)
    assert kidbedtime.phase(hub, theo, _at(19, 45))["minutes_left"] == 15
    hub.household.set_bedtime(theo["id"], time_=None, wake=None, enabled=False)
    assert kidbedtime.phase(hub, theo, _at(21, 0)) is None


def test_nobody_named_follows_the_strictest_child(hub, people):
    adeline = _adeline(hub)  # 19:30 from smart.bedtimes
    row = kidbedtime.strictest(hub, _at(19, 10))
    assert row["person_id"] == adeline["id"] and row["phase"] == "wind_down" and row["minutes_left"] == 20
    later = kidbedtime.house(hub, _at(20, 10))
    assert later["person_id"] == adeline["id"] and later["phase"] == "bedtime"
    assert {k["name"]: k["phase"] for k in later["kids"]} == {"Theo": "wind_down", "Adeline": "bedtime"}


def test_wind_down_keeps_only_what_ends_before_bedtime():
    body = {
        "hero": {"title": "Long film", "kind": "movie", "duration_s": 5400},
        "heroes": [{"title": "Long film", "kind": "movie", "duration_s": 5400},
                   {"title": "Bluey", "kind": "series"}],
        "rows": [
            {"id": "acclaimed", "items": [{"title": "Long film", "kind": "movie", "duration_s": 5400},
                                          {"title": "Unknown film", "kind": "movie"},
                                          {"title": "Short film", "kind": "movie", "duration_s": 1200}]},
            {"id": "new_movies", "items": [{"title": "Another film", "kind": "movie", "duration_s": 6000}]},
            {"id": "kids_series", "items": [{"title": "Bluey", "kind": "series"},
                                            {"title": "Long episodes", "kind": "series", "episode_s": 2700}]},
            {"id": "live_kids", "items": [{"title": "Cartoon channel", "kind": "live"}]},
        ],
        "layout": ["continue", "acclaimed", "new_movies", "kids_series", "live_kids", "live_tv"],
    }
    row = {"phase": "wind_down", "minutes_left": 25, "bedtime": "20:30", "wake": "07:00", "label": "8:30 pm",
           "wake_label": "7 am", "person_id": "p1", "name": "Theo"}
    out = kidbedtime.fit(body, row)
    assert [r["id"] for r in out["rows"]] == ["acclaimed", "kids_series"]
    assert [c["title"] for c in out["rows"][0]["items"]] == ["Short film"]
    assert [c["title"] for c in out["rows"][1]["items"]] == ["Bluey"]
    assert out["hero"]["title"] == "Bluey" and [c["title"] for c in out["heroes"]] == ["Bluey"]
    assert out["layout"] == ["continue", "acclaimed", "kids_series", "live_tv"]  # the TV's own blocks stay
    assert out["bedtime"]["phase"] == "wind_down" and out["bedtime"]["minutes_left"] == 25

    tight = kidbedtime.fit({"hero": None, "rows": [{"id": "x", "items": [{"title": "Bluey", "kind": "series"}]}]},
                           {**row, "minutes_left": 5})
    assert tight["rows"] == [] and tight["bedtime"]["line"] == "Bedtime in 5 minutes · no time for another show"

    day = kidbedtime.fit({"hero": None, "rows": [{"id": "x", "items": [{"kind": "movie"}]}]}, {**row, "phase": "day"})
    assert day["rows"][0]["items"] and day["bedtime"]["line"] is None


def test_explore_for_a_child_in_wind_down_drops_long_films(hub, people, monkeypatch):
    raw = {"kids": {"hero": None, "rows": [{"id": "acclaimed", "title": "Must watch", "items": [
        {"title": "Little film", "kind": "movie", "rating": "G", "duration_s": 5000},
        {"title": "Bluey", "kind": "series", "rating": "TV-Y"}]}]}}
    hub.db.kv_set(tvexplore.KV, raw)
    theo = people["phones"]["Theo"]
    titles = lambda body: [c["title"] for r in body["rows"] for c in r.get("items") or []]  # noqa: E731
    monkeypatch.setattr(hub.policy, "now", lambda: _at(15, 0))
    body = theo.client.get("/v1/tv/explore", headers=theo.h).json()
    assert "Little film" in titles(body) and body["bedtime"]["phase"] == "day"
    monkeypatch.setattr(hub.policy, "now", lambda: _at(20, 10))
    body = theo.client.get("/v1/tv/explore", headers=theo.h).json()
    assert titles(body) == ["Bluey"] and body["bedtime"]["minutes_left"] == 20
    # A grown-up's own Home is never touched.
    dylan = people["phones"]["Dylan"]
    assert "bedtime" not in dylan.client.get("/v1/tv/explore", headers=dylan.h).json()


def test_the_childs_phone_counts_down_in_today(hub, people, monkeypatch):
    theo = people["phones"]["Theo"]
    monkeypatch.setattr(hub.policy, "now", lambda: _at(20, 12))
    bed = theo.client.get("/v1/today", headers=theo.h).json()["bedtime"]
    assert bed["phase"] == "wind_down" and bed["countdown"] == 18
    assert bed["line"].startswith("Bedtime in 18 minutes")


def _kids_tv(hub, home_client, picked=None):
    _enroll(home_client, Key(), KID_TV, "Kids' TV")
    hub.tv_app.set_tv(KID_TV, status="approved", profile="kids", room="theo_room")
    tvs = hub.tv_app.tvs()
    tvs[KID_TV]["picked"] = picked
    hub.tv_app._save_tvs(tvs)


def test_a_kids_tv_locks_at_the_picked_childs_bedtime(hub, home_client, people):
    adeline = _adeline(hub)
    theo = _theo(hub)
    _kids_tv(hub, home_client, picked=theo["id"])
    # Theo picked: 19:45 is still his evening, though Adeline is asleep.
    mine = hub.tv_bedtime.status("kids", _at(19, 45), KID_TV)
    assert mine["state"] == "unlocked" and mine["from"] == "20:30" and mine["person_id"] == theo["id"]
    # Nobody picked: the strictest child (Adeline, 19:30).
    tvs = hub.tv_app.tvs()
    tvs[KID_TV]["picked"] = None
    hub.tv_app._save_tvs(tvs)
    shared = hub.tv_bedtime.status("kids", _at(19, 45), KID_TV)
    assert shared["state"] == "locked" and shared["from"] == "19:30" and shared["person_id"] == adeline["id"]


def test_a_kids_tv_hears_its_own_state_change(hub, home_client, people):
    _adeline(hub)
    theo = _theo(hub)
    _kids_tv(hub, home_client, picked=theo["id"])
    asyncio.run(hub.tv_bedtime.tick(_at(15, 0)))
    sent = asyncio.run(hub.tv_bedtime.tick(_at(20, 25)))
    own = [e for e in sent if e.get("install_id") == KID_TV]
    assert own and own[0]["state"] == "warning" and own[0]["minutes_left"] == 5

    # The stream gives the TV its own state, whatever the house's profile says; phones skip the TV's own event.
    dylan = people["phones"]["Dylan"]
    phone = hub.subject_for(hub.db.device(dylan.device_id), True)
    assert shape_event(hub, phone, {"type": "bedtime", "data": own[0]}) is None
    tv = SimpleNamespace(tv=True, is_child_like=True, tv_id=KID_TV, role="child")
    other = SimpleNamespace(tv=True, is_child_like=True, tv_id="tv-other", role="child")
    assert shape_event(hub, other, {"type": "bedtime", "data": own[0]}) is None
    shaped = shape_event(hub, tv, {"type": "bedtime", "data": {"state": "locked", "profile": "kids"}})
    assert shaped["data"]["profile"] == "kids" and shaped["data"]["state"] in ("warning", "unlocked", "locked")


def test_a_parents_extra_time_for_the_child_reaches_the_tv(hub, home_client, people, monkeypatch):
    theo = _theo(hub)
    _kids_tv(hub, home_client, picked=theo["id"])
    hub.db.kv_set(f"bedtime_extend.{theo['id']}", {"until": _at(20, 50).timestamp()})
    mine = hub.tv_bedtime.status("kids", _at(20, 35), KID_TV)
    assert mine["state"] == "unlocked"
    assert kidbedtime.phase(hub, theo, _at(20, 35))["phase"] == "wind_down"
