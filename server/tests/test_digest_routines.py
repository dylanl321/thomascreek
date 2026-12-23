"""Daily digests, the quiet-notice roll-up and suggested routines (hub/digest.py, hub/routines.py)."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta
from typing import Any

import pytest

from hub.brain.models import Completion

pytestmark = pytest.mark.usefixtures("ordinary_day")


class FakeProvider:
    def __init__(self, answer: Any):
        self.answer = answer
        self.requests: list[dict[str, Any]] = []

    async def complete(self, **kw: Any) -> Completion:
        self.requests.append(kw)
        a = self.answer(kw) if callable(self.answer) else self.answer
        return Completion(text=json.dumps(a), model=kw["model"], tokens_in=400, tokens_out=80)


def run(coro):
    return asyncio.run(coro)


def local(hub, y=2026, mo=12, d=16, h=22, mi=30) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=hub.policy.tz)


def seed_habit(hub, eid: str, state: str, *, end: datetime, days: int = 28, hh: int = 22, mm: int = 30):
    for i in range(1, days + 1):
        day = end - timedelta(days=i)
        ts = day.replace(hour=hh, minute=mm + (i % 7) - 3).timestamp()
        hub.db.execute("INSERT INTO habit_log (ts, entity_id, state, ha_user) VALUES (?,?,?,?)",
                       [ts, eid, state, None])


@pytest.fixture
def keyed(hub):
    hub.vault.set("anthropic.api_key", "sk-ant-test")
    hub.config.brain.layout_enabled = False
    return hub


# -- routines -------------------------------------------------------------------------------------------------------
def test_wall_switch_habit_becomes_one_daily_suggestion(hub):
    end = local(hub)
    seed_habit(hub, "light.kitchen", "off", end=end)
    seed_habit(hub, "light.living_room", "off", end=end, mm=35)
    cands = hub.routines.candidates(end.timestamp())
    assert len(cands) == 1
    c = cands[0]
    assert c["on"] is False and c["days"] == "daily"
    assert c["entity_ids"] == ["light.kitchen", "light.living_room"]
    assert 22 * 60 + 20 <= c["minute"] <= 22 * 60 + 40


def test_unsafe_devices_are_never_suggested(hub):
    hub.home.states["switch.oven_outlet"] = {"entity_id": "switch.oven_outlet", "state": "on",
                                             "attributes": {"friendly_name": "Oven outlet"}}
    hub.home.states["switch.porch_plug"] = {"entity_id": "switch.porch_plug", "state": "on",
                                            "attributes": {"friendly_name": "Garage door opener"}}
    end = local(hub)
    for eid in ("lock.front_door", "cover.large_garage", "switch.oven_outlet", "switch.porch_plug"):
        seed_habit(hub, eid, "off", end=end)
    assert hub.routines.candidates(end.timestamp()) == []


def test_rare_habits_are_not_suggested(hub):
    end = local(hub)
    seed_habit(hub, "light.kitchen", "off", end=end, days=5)
    assert hub.routines.candidates(end.timestamp()) == []


def test_habit_log_skips_automations_and_the_hubs_own_taps(hub):
    r = hub.routines
    old = {"state": "on"}
    r.on_state("light.kitchen", old, {"state": "off", "context": {"parent_id": "automation-run"}})
    r.on_state("lock.front_door", {"state": "locked"}, {"state": "unlocked", "context": {}})
    hub.db.log("light.set", "ok", target="light.theo_room", source="app")
    r.on_state("light.theo_room", old, {"state": "off", "context": {}})
    assert hub.db.all("SELECT * FROM habit_log") == []
    r.on_state("light.kitchen", old, {"state": "off", "context": {"user_id": None, "parent_id": None}})
    rows = hub.db.all("SELECT entity_id, state FROM habit_log")
    assert rows == [{"entity_id": "light.kitchen", "state": "off"}]


def test_suggest_accept_run_pause_remove(keyed, people, home_client, monkeypatch):
    hub = keyed
    end = local(hub)
    seed_habit(hub, "light.kitchen", "off", end=end)
    fake = FakeProvider({"title": "Kitchen lights off at 10:30 pm?",
                         "detail": "You do it most nights. Nothing changes until you say yes.", "unsure": False})
    hub.brain.router.provider = fake
    sugs = run(hub.routines.learn(end.timestamp()))
    assert len(sugs) == 1 and sugs[0]["title"] == "Kitchen lights off at 10:30 pm?"
    # The model saw only the device names, the time and the counts.
    prompt = json.loads(fake.requests[0]["prompt"])
    assert prompt["devices"] == ["Kitchen"] and prompt["turn"] == "off"
    assert hub.db.one("SELECT job, cost_usd FROM ai_runs WHERE job='routines'")["cost_usd"] > 0

    avery, theo = people["phones"]["Avery"], people["phones"]["Theo"]
    # A grown-up sees the offer on Home; a child never does, and can't list or accept routines.
    cards = home_client.get("/v1/smart", headers=avery.h).json()["cards"]
    offer = [c for c in cards if c["rule"] == "routine"]
    assert len(offer) == 1 and offer[0]["buttons"][0]["kind"] == "call"
    kid_cards = home_client.get("/v1/smart", headers=theo.h).json()["cards"]
    assert not [c for c in kid_cards if c["rule"] == "routine"]
    assert home_client.get("/v1/routines", headers=theo.h).status_code == 403
    sid = sugs[0]["id"]
    assert home_client.post(f"/v1/routines/suggestions/{sid}/accept", headers=theo.h).status_code == 403

    # Nothing runs before someone accepts.
    hub.home.states["light.kitchen"]["state"] = "on"
    hub.home.states["light.kitchen"]["last_changed"] = "2026-12-16T12:00:00+00:00"
    assert run(hub.routines.run_due(end.timestamp())) == []

    r = home_client.post(f"/v1/routines/suggestions/{sid}/accept", headers=avery.h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["suggestions"] == []
    rt = body["routines"][0]
    assert rt["enabled"] is True and rt["accepted_by_name"] == "Avery" and rt["devices"][0]["name"] == "Kitchen"

    hub.calls.clear()
    t = end.replace(hour=int(rt["time"][:2]), minute=int(rt["time"][3:]))
    hub.config.hub.dry_run = False
    ran = run(hub.routines.run_due(t.timestamp() + 60))
    assert ran == [rt["id"]]
    assert ("light", "turn_off", {"entity_id": "light.kitchen"}) in hub.calls
    assert hub.db.one("SELECT source FROM activity WHERE action='light.set'")["source"] == "routine"
    # Once a day.
    assert run(hub.routines.run_due(t.timestamp() + 120)) == []

    # Pause, then remove.
    r = home_client.patch(f"/v1/routines/{rt['id']}", json={"enabled": False}, headers=avery.h)
    assert r.json()["routines"][0]["enabled"] is False
    r = home_client.delete(f"/v1/routines/{rt['id']}", headers=people["phones"]["Dylan"].h)
    assert r.status_code == 200 and r.json()["routines"] == []
    row = hub.db.one("SELECT person_id FROM activity WHERE action='routine.remove'")
    assert row["person_id"] == people["dylan"]["id"]


def test_routine_leaves_alone_what_someone_just_changed(hub, people):
    hub.config.hub.dry_run = False
    end = local(hub)
    hub.db.kv_set("routines.list", [{"id": "rtn_1", "title": "Turn off Kitchen", "on": False, "days": "daily",
                                     "minute": 22 * 60 + 30, "entity_ids": ["light.kitchen"], "enabled": True,
                                     "accepted_by": people["avery"]["id"]}])
    hub.home.states["light.kitchen"]["state"] = "on"
    just_now = datetime.fromtimestamp(end.timestamp() - 120).astimezone().isoformat()
    hub.home.states["light.kitchen"]["last_changed"] = just_now
    hub.calls.clear()
    run(hub.routines.run_due(end.timestamp() + 30))
    assert hub.calls == []
    assert "left alone" in hub.routines.routines()[0]["last_result"]


def test_routine_owned_by_someone_no_longer_a_grownup_pauses(hub, people):
    end = local(hub)
    hub.db.kv_set("routines.list", [{"id": "rtn_1", "title": "Turn off Kitchen", "on": False, "days": "daily",
                                     "minute": 22 * 60 + 30, "entity_ids": ["light.kitchen"], "enabled": True,
                                     "accepted_by": people["theo"]["id"]}])
    run(hub.routines.run_due(end.timestamp() + 30))
    r = hub.routines.routines()[0]
    assert r["enabled"] is False and r["paused_reason"]


def test_no_thanks_is_never_offered_again(hub, people, home_client):
    end = local(hub)
    seed_habit(hub, "light.kitchen", "off", end=end)
    sugs = run(hub.routines.learn(end.timestamp()))
    r = home_client.post(f"/v1/routines/suggestions/{sugs[0]['id']}/dismiss", headers=people["phones"]["Avery"].h)
    assert r.status_code == 200
    assert run(hub.routines.learn(end.timestamp() + 7 * 3600)) == []


def test_template_wording_without_a_key(hub):
    end = local(hub)
    seed_habit(hub, "light.kitchen", "off", end=end)
    sugs = run(hub.routines.learn(end.timestamp()))
    assert sugs[0]["title"].startswith("Turn off Kitchen at ")
    assert "Nothing changes" in sugs[0]["detail"]
    assert hub.db.one("SELECT model, outcome FROM ai_runs WHERE job='routines'") == {"model": "template",
                                                                                   "outcome": "template"}


# -- digest ---------------------------------------------------------------------------------------------------------
def test_digest_only_has_what_each_person_may_see(keyed, people, home_client):
    hub = keyed
    now = time.time()
    dylan, avery, theo = people["dylan"], people["avery"], people["theo"]
    hub.alerts.record("camera", "Someone at the front door", "Front door camera", [dylan, avery], now=now - 600)
    hub.alerts.record("weather", "Wind advisory tonight", None, [dylan, avery, theo], now=now - 300)
    when = hub.policy.now()
    kid = hub.digests.facts(theo, when)
    grown = hub.digests.facts(avery, when)
    kid_alerts = next(i for i in kid if i["key"] == "alerts")["kinds"]
    assert [k["kind"] for k in kid_alerts] == ["weather"]
    grown_alerts = next(i for i in grown if i["key"] == "alerts")["kinds"]
    assert {k["kind"] for k in grown_alerts} == {"camera", "weather"}
    # The camera alert keeps its own words (written by the camera alert code, not by the digest).
    assert any(k["latest"] == "Someone at the front door" for k in grown_alerts)
    assert not any(i["key"] == "house" for i in kid)

    fake = FakeProvider(lambda kw: {"title": "Windy night ahead", "detail": "",
                                    "items": [{"title": "Alerts", "value": "Wind advisory"}], "unsure": False})
    hub.brain.router.provider = fake
    hub.smart.weather.data = {"temp": 41, "tonight_low": 30, "condition": "Cloudy"}
    d = run(hub.digests.build(theo))
    assert d["title"] == "Windy night ahead"
    sent = json.loads(fake.requests[-1]["prompt"])
    assert "camera" not in json.dumps(sent).lower() and "front door" not in json.dumps(sent).lower()
    assert hub.db.one("SELECT COUNT(*) AS n FROM ai_runs WHERE job='digest'")["n"] == 1

    r = home_client.get("/v1/digest", headers=people["phones"]["Theo"].h)
    assert r.status_code == 200 and r.json()["digest"]["title"] == "Windy night ahead"
    cards = home_client.get("/v1/smart", headers=people["phones"]["Theo"].h).json()["cards"]
    assert any(c["rule"] == "digest" for c in cards)
    # Someone else's digest isn't on your Home.
    cards = home_client.get("/v1/smart", headers=people["phones"]["Avery"].h).json()["cards"]
    assert not any(c["rule"] == "digest" for c in cards)


def test_digest_template_without_a_key(hub, people):
    hub.alerts.record("weather", "Wind advisory tonight", None, [people["avery"]], now=time.time() - 60)
    hub.smart.weather.data = {"temp": 41, "condition": "Cloudy"}
    d = run(hub.digests.build(people["avery"]))
    assert d["worded_by"] == "template"
    assert {r["title"] for r in d["items"]} >= {"Alerts", "Tonight"}


def test_digest_runs_once_at_its_time(hub, people, monkeypatch):
    seen = []

    async def fake_all(local=None):
        seen.append(local)
        return []
    monkeypatch.setattr(hub.digests, "run_all", fake_all)
    t = datetime(2026, 12, 16, 19, 31, tzinfo=hub.policy.tz)
    assert "digest" in run(hub.digests.tick(t))
    assert "digest" not in run(hub.digests.tick(t + timedelta(minutes=2)))
    assert len(seen) == 1


# -- roll-up --------------------------------------------------------------------------------------------------------
def test_quiet_notices_wait_and_go_out_together(hub, people, monkeypatch):
    pushes: list[tuple[str, str, str | None]] = []

    async def push_person(pid, title, body, **kw):
        pushes.append((pid, title, body))
    monkeypatch.setattr(hub.notify, "_push_person", push_person)
    dylan = people["dylan"]
    run(hub.notify.send(title="NAS scrub finished", body=None, cat="systems", level="fyi", roles=["admin"],
                        sort=False))
    run(hub.notify.send(title="New phone joined", body="Avery's iPad", cat="devices", level="fyi", roles=["admin"],
                        sort=False))
    # Never held: the doorbell, anything urgent, a camera.
    run(hub.notify.send(title="Doorbell", body=None, cat="cameras", level="act_now", roles=["admin"],
                        group_key="doorbell", sort=False))
    run(hub.notify.send(title="Leak in the basement", body=None, cat="house", level="act_now", roles=["admin"],
                        sort=False))
    assert [p[1] for p in pushes] == ["Doorbell", "Leak in the basement"]
    # Both quiet ones are in the inbox already.
    titles = {r["title"] for r in hub.db.all("SELECT title FROM inbox WHERE person_id=?", [dylan["id"]])}
    assert {"NAS scrub finished", "New phone joined"} <= titles
    assert [h["title"] for h in hub.digests.held(dylan["id"])][-2:] == ["NAS scrub finished", "New phone joined"]
    hub.db.kv_set("rollup.held." + dylan["id"], hub.digests.held(dylan["id"])[-2:])
    n = run(hub.digests.flush(dylan["id"]))
    assert n == 2 and pushes[-1][1] == "2 updates"
    assert "NAS scrub finished" in (pushes[-1][2] or "")
    assert hub.digests.held(dylan["id"]) == []


def test_rollup_off_sends_at_once_and_kids_never_wait(hub, people, monkeypatch):
    pushes: list[str] = []

    async def push_person(pid, title, body, **kw):
        pushes.append(title)
    monkeypatch.setattr(hub.notify, "_push_person", push_person)
    hub.digests.set_settings(people["dylan"]["id"], {"rollup": False})
    run(hub.notify.send(title="NAS scrub finished", body=None, cat="systems", level="fyi", roles=["admin"],
                        sort=False))
    assert pushes == ["NAS scrub finished"]
    assert hub.digests.settings(people["theo"])["rollup"] is False


def test_read_notices_are_not_pushed_later(hub, people, monkeypatch):
    pushes: list[str] = []

    async def push_person(pid, title, body, **kw):
        pushes.append(title)
    monkeypatch.setattr(hub.notify, "_push_person", push_person)
    ids = run(hub.notify.send(title="NAS scrub finished", body=None, cat="systems", level="fyi", roles=["admin"],
                              sort=False))
    hub.db.execute("UPDATE inbox SET acked_at=? WHERE id=?", [time.time(), ids[0]])
    assert run(hub.digests.flush(people["dylan"]["id"])) == 0
    assert pushes == []


def test_digest_settings_route(people, home_client):
    r = home_client.post("/v1/digest/settings", json={"digest_push": True, "rollup": True},
                         headers=people["phones"]["Theo"].h)
    assert r.status_code == 200
    s = r.json()["settings"]
    assert s["digest_push"] is True and s["rollup"] is False  # a child's notices always come at once
