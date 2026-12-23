"""House mode: the hub works out which part of the day the house is in, says why, lets a grown-up change it, and
follows a manual mode named for one. It changes what screens show, never a device."""

from __future__ import annotations

import time
from datetime import datetime

from hub import housemode
from hub.config import ModeConfig
from hub.settings import HOME_SECTIONS
from hub.tvhome import LAYOUT


def _at(hub, y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=hub.policy.tz)


def _everyone_home(hub, monkeypatch):
    monkeypatch.setattr(hub.alerts, "nobody_home", lambda: False)
    monkeypatch.setattr(hub.kitchen, "_everyone_away", lambda: False)


def test_a_school_day_by_the_clock(hub, people, monkeypatch):
    _everyone_home(hub, monkeypatch)
    hm = hub.housemode
    wed = (2027, 3, 10)  # a Wednesday far from any usual break
    want = [((6, 30), "bedtime"), ((7, 10), "morning_rush"), ((10, 0), "school_day"), ((16, 0), "home_day"),
            ((18, 10), "dinner"), ((19, 45), "wind_down"), ((22, 0), "bedtime"), ((2, 0), "bedtime")]
    for (h, m), mode in want:
        got = hm.current(_at(hub, *wed, h, m))
        assert got["id"] == mode, (h, m, got)
        assert got["why"] and got["source"] == "auto"
    wind = hm.current(_at(hub, *wed, 19, 45))
    assert wind["why"] == "Theo's bedtime is 8:30 PM"   # the child's own bedtime, one rule with the kids' screens
    assert hm.current(_at(hub, *wed, 7, 10))["why"] == "School day: out the door by 8:15 AM"


def test_weekends_breaks_and_the_board(hub, people, monkeypatch):
    _everyone_home(hub, monkeypatch)
    hm = hub.housemode
    sat = hm.current(_at(hub, 2027, 3, 13, 10))
    assert sat["id"] == "home_day" and sat["why"] == "Saturday"
    assert hm.current(_at(hub, 2027, 12, 23, 7, 30))["id"] == "home_day"   # winter break: no morning rush
    hub.config.house_mode.no_school = ["2027-03-08..2027-03-12"]
    assert hm.school_day(datetime(2027, 3, 10).date()) == (False, "No school today")
    hub.config.house_mode.no_school = []
    monkeypatch.setattr(hub.policy, "now", lambda: _at(hub, 2027, 3, 10, 9))
    hub.home.calendar = [{"title": "Teacher workday", "start": "2027-03-10", "all_day": True}]
    assert hm.school_day(datetime(2027, 3, 10).date()) == (False, "No school: Teacher workday")


def test_the_model_settles_an_unclear_day_once(hub, people, monkeypatch):
    """Only when the board is unclear; the answer is kept for the day; with the model off the rule stands."""
    import asyncio

    hm = hub.housemode
    day = _at(hub, 2027, 3, 10, 9)
    monkeypatch.setattr(hub.policy, "now", lambda: day)
    hub.home.calendar = [{"title": "Spirit week", "start": "2027-03-10", "all_day": True}]
    assert hm._unclear(day.date())
    assert hm.school_day(day.date()) == (True, "School day")   # the plain rule until the model answers
    asked = []

    class Thought:
        data = {"school": False, "why": "Spirit week has no classes"}

    async def think(**kw):
        asked.append(kw)
        return Thought()

    brain = hub.brain
    monkeypatch.setattr(brain, "has_key", lambda: True)
    monkeypatch.setattr(brain.router, "think", think)
    brain.cfg.enabled = True
    asyncio.run(hm._maybe_ask_school(day))
    asyncio.run(hm._maybe_ask_school(day))
    assert len(asked) == 1 and asked[0]["feature"] == housemode.JOB
    assert "Spirit week" in str(asked[0]["payload"])
    assert hm.school_day(day.date()) == (False, "Spirit week has no classes")
    # A plain day asks nothing.
    hub.home.calendar = []
    assert not hm._unclear(_at(hub, 2027, 3, 10, 9).date())


def test_presence_guests_and_dinner_call_win_over_the_clock(hub, people, monkeypatch):
    hm = hub.housemode
    noon = _at(hub, 2027, 3, 10, 12)
    monkeypatch.setattr(hub.alerts, "nobody_home", lambda: True)
    assert hm.current(noon)["id"] == "away" and hm.current(noon)["why"] == "Everyone's out"
    hub.smart.kids_online = True   # a child's tablet is on the home Wi-Fi: not away
    assert hm.current(noon)["id"] == "school_day"
    hub.smart.kids_online = False
    _everyone_home(hub, monkeypatch)
    now = noon.timestamp()
    hub.db.insert("guest_passes", {"id": "g1", "token": "t", "token_hash": "h1", "name": "Morgan", "created_at": now,
                                   "starts_at": now - 60, "expires_at": now + 3 * 3600, "show_wifi": 1})
    g = hm.current(noon)
    assert g["id"] == "guests" and g["why"] == "Guest pass for Morgan until 3:00 PM"
    hub.db.update("guest_passes", "id", "g1", {"revoked_at": now})
    hub.db.kv_set("dinner.call", {"at": now - 120, "by_name": "Avery"})
    assert hm.current(noon)["why"] == "Avery called everyone to dinner"


def test_effects_use_ids_the_editor_knows():
    for spec in housemode.MODES.values():
        fx = spec["effects"]
        assert fx["push"] in ("normal", "quiet", "away")
        assert set(fx["hide"]) <= set(HOME_SECTIONS) and set(fx["first"]) <= set(HOME_SECTIONS)
        assert not set(fx["hide"]) & set(fx["first"])
        assert set(fx["tv"]["rows_first"]) <= set(LAYOUT) and set(fx["tv"]["rows_hide"]) <= set(LAYOUT)


def test_a_grown_up_picks_a_mode_and_puts_it_back(hub, home_client, people, monkeypatch):
    _everyone_home(hub, monkeypatch)
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    r = home_client.get("/v1/house/mode", headers=dylan.h)
    assert r.status_code == 200, r.text
    mode = r.json()["house_mode"]
    assert mode["can_set"] and [c["id"] for c in mode["choices"]] == list(housemode.MODES)
    assert home_client.post("/v1/house/mode", json={"mode": "guests"}, headers=theo.h).status_code == 403
    assert home_client.post("/v1/house/mode", json={"mode": "party"}, headers=dylan.h).status_code == 400
    r = home_client.post("/v1/house/mode", json={"mode": "guests", "hours": 2}, headers=dylan.h)
    assert r.status_code == 200, r.text
    body = r.json()["house_mode"]
    assert body["id"] == "guests" and body["source"] == "set" and body["why"] == "Dylan picked Guests over"
    assert body["until"]
    kid = home_client.get("/v1/house/mode", headers=theo.h).json()["house_mode"]
    assert kid["id"] == "guests" and "choices" not in kid   # a child sees it, can't change it
    assert hub.calls == []   # screens only: nothing in the house was touched
    snap = home_client.get("/v1/home", headers=dylan.h).json()
    assert snap["house_mode"]["id"] == "guests"
    r = home_client.post("/v1/house/mode", json={"mode": "auto"}, headers=dylan.h)
    assert r.json()["house_mode"]["source"] == "auto"
    hist = home_client.get("/v1/house/mode/history", headers=dylan.h).json()["history"]
    assert hist and hist[0]["source"] == "auto"
    assert home_client.get("/v1/house/mode/history", headers=theo.h).status_code == 403


def test_a_pick_runs_out(hub, people, monkeypatch):
    _everyone_home(hub, monkeypatch)
    hm = hub.housemode
    hm.set(people_subject(hub, people["dylan"]), "dinner", 1, who="Dylan")
    later = datetime.fromtimestamp(time.time() + 2 * 3600, hub.policy.tz)
    assert hm.current(later)["source"] == "auto"


def people_subject(hub, person):
    from hub.policy import Subject

    return Subject(person_id=person["id"], role=person["role"], device_id=None)


def test_a_manual_mode_moves_the_house_mode(hub, home_client, people, monkeypatch):
    """Running "Goodnight" puts the house in bedtime until the morning; the mode is marked active on Home. Both
    directions: bedtime suggests Goodnight to a grown-up and never runs it."""
    _everyone_home(hub, monkeypatch)
    hub.config.modes = [ModeConfig(id="goodnight", name="Goodnight", symbol="moon", steps=[
        {"action": "light.set", "target": "light.kitchen", "params": {"on": False}}])]
    assert housemode.manual_kind("goodnight", "Goodnight") == "bedtime"
    assert housemode.manual_kind("workout", "Workout") is None
    hub.config.house_mode.bedtime = "00:00"  # keep the clock out of bedtime for this check
    hub.db.kv_set(housemode.OVERRIDE_KV, {"mode": "bedtime", "at": time.time(), "until": time.time() + 600,
                                          "source": "set", "by": "Dylan", "why": "Dylan picked Bedtime"})
    dylan = people["phones"]["Dylan"]
    hub.housemode._cache = None
    sug = home_client.get("/v1/house/mode", headers=dylan.h).json()["house_mode"]["suggest"]
    assert sug["mode_id"] == "goodnight" and hub.calls == []
    hub.db.kv_set(housemode.OVERRIDE_KV, None)
    r = home_client.post("/v1/actions", json={"action": "mode.run", "target": "goodnight"}, headers=dylan.h)
    if r.status_code == 428:
        r = dylan.secure_post("/v1/actions", {"action": "mode.run", "target": "goodnight"})
    assert r.status_code == 200, r.text
    cur = hub.housemode.current()
    assert cur["id"] == "bedtime" and cur["source"] == "mode" and cur["why"] == "Dylan ran Goodnight"
    assert cur["until"]   # until the morning
    snap = home_client.get("/v1/home", headers=dylan.h).json()
    assert [m["active"] for m in snap["modes"]] == [True]
    assert "suggest" not in snap["house_mode"]   # it already ran


def test_tvs_get_the_mode_and_guests_dont(hub, home_client, people, monkeypatch):
    from tests.test_tvs import _drain, _screen, _tv

    _everyone_home(hub, monkeypatch)
    _key, hdr = _tv(hub, home_client)
    r = home_client.get("/v1/house/mode", headers=hdr)
    assert r.status_code == 200, r.text
    assert "choices" not in r.json()["house_mode"]   # a TV shows the mode; changing it is a phone's job
    screen = _screen(hub).queue
    hub.housemode.set(people_subject(hub, people["dylan"]), "guests", 1, who="Dylan")
    events = [e for e in _drain(screen) if e.get("type") == "house_mode"]
    assert events and events[-1]["data"]["id"] == "guests" and "effects" not in events[-1]["data"]
    from hub.policy import Subject

    assert hub.housemode.public(Subject(person_id=None, role="guest", device_id=None)) is None


def test_away_picked_by_hand_ends_when_someone_is_home(hub, people, monkeypatch):
    hm = hub.housemode
    monkeypatch.setattr(hub.alerts, "nobody_home", lambda: True)
    hm.set(people_subject(hub, people["dylan"]), "away", who="Dylan")
    assert hm.current()["id"] == "away" and hm.current()["until"] is None
    hub.db.kv_set(housemode.OVERRIDE_KV, {**hub.db.kv_get(housemode.OVERRIDE_KV), "at": time.time() - 1800})
    monkeypatch.setattr(hub.alerts, "nobody_home", lambda: False)
    monkeypatch.setattr(hub.kitchen, "_everyone_away", lambda: False)
    hm._cache = None
    assert hm.current()["source"] == "auto"


SCREENS = [{"id": "kitchen", "name": "Kitchen", "room": "kitchen", "tiles": ["clock", "weather"]},
           {"id": "master", "name": "Master", "room": "master", "tiles": ["clock"]},
           {"id": "family_day", "name": "Family day", "room": None, "tiles": ["today", "chores", "dinner", "people"]}]


def test_wall_tablets_switch_screens_with_the_mode(hub, people, monkeypatch):
    """School mornings and dinner put the family's day on the kitchen tablet; the bedroom keeps its own; the rest of
    the day each tablet shows its room's screen. The tablet's own light follows; no house device is touched."""
    _everyone_home(hub, monkeypatch)
    hm = hub.housemode
    monkeypatch.setattr(hm, "current", lambda now=None: hm._compute(_at(hub, 2027, 3, 10, 7, 20)))
    k = hm.wall_for("kitchen", SCREENS)
    assert k["screen"] == "family_day" and k["by"] == "rules" and k["light"]["color"]
    assert k["house_mode"]["id"] == "morning_rush"
    assert hm.wall_for("master", SCREENS)["screen"] == "master"
    monkeypatch.setattr(hm, "current", lambda now=None: hm._compute(_at(hub, 2027, 3, 10, 10)))
    assert hm.wall_for("kitchen", SCREENS)["screen"] == "kitchen"
    assert hm.wall_for("kitchen", SCREENS[:2])["screen"] == "kitchen"   # no family screen saved: its own
    assert hub.calls == []


def test_the_model_picks_wall_screens_once_per_mode(hub, people, monkeypatch):
    import asyncio

    _everyone_home(hub, monkeypatch)
    hm = hub.housemode
    monkeypatch.setattr(hm, "current", lambda now=None: hm._compute(_at(hub, 2027, 3, 10, 18, 10)))
    asked = []

    class Thought:
        data = {"rooms": [{"room": "kitchen", "screen": "family_day", "why": "Dinner plans and chores"},
                          {"room": "master", "screen": "nope", "why": "x"}]}

    async def think(**kw):
        asked.append(kw)
        return Thought()

    monkeypatch.setattr(hub.brain, "has_key", lambda: True)
    monkeypatch.setattr(hub.brain.router, "think", think)
    hub.brain.cfg.enabled = True
    cur = hm.current()
    key = hm._wall_key(cur, SCREENS)
    asyncio.run(hm._wall_ask(key, cur, SCREENS))
    k = hm.wall_for("kitchen", SCREENS)
    assert k == {**k, "screen": "family_day", "why": "Dinner plans and chores", "by": "ai"}
    assert hm.wall_for("master", SCREENS)["screen"] == "master"   # an unknown pick is ignored
    assert len(asked) == 1 and asked[0]["feature"] == housemode.WALL_JOB


def test_times_are_in_the_house_time_zone(hub, people, monkeypatch):
    _everyone_home(hub, monkeypatch)
    hub.housemode.set(people_subject(hub, people["dylan"]), "guests", 1, who="Dylan")
    cur = hub.housemode.current()
    want = datetime.now(hub.policy.tz).strftime("%z")
    want = f"{want[:3]}:{want[3:]}"
    assert cur["until"].endswith(want)
    assert hub.housemode.history()[0]["at"].endswith(want)
