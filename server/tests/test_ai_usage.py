"""The AI page: features register, each has a switch and its month's cost, and one limit stops every model call."""

from __future__ import annotations

import re
from datetime import datetime

from hub import aiusage
from tests.test_brain import FakeProvider, brain, word_all, washer_cycle  # noqa: F401  (fixture)
from tests.test_tv_downloads import _sign_in

SCHEMA = {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"], "additionalProperties": False}


async def test_a_feature_through_the_router_is_costed_under_its_own_name(hub, brain):  # noqa: F811
    aiusage.register("test_feature", "Test feature", "Only for this test.", area="family")
    fake = brain.use({"x": "hi"}, tokens=(1_000_000, 0))
    t = await brain.router.think(system="s", payload={"a": 1}, schema=SCHEMA, escalate=False, feature="test_feature",
                                 trigger="unit")
    assert t.data == {"x": "hi"} and len(fake.requests) == 1
    row = hub.db.one("SELECT * FROM ai_runs WHERE job='test_feature'")
    assert row and row["cost_usd"] > 0 and row["trigger"] == "unit"
    item = next(f for f in aiusage.summary(hub)["features"] if f["id"] == "test_feature")
    assert item["runs"] == 1 and item["cost_usd"] == round(row["cost_usd"], 4) and item["area_title"] == "Family"


async def test_a_switched_off_feature_sends_nothing_and_its_caller_falls_back(hub, brain):  # noqa: F811
    fake = brain.use({"x": "hi"})
    aiusage.set_on(hub, "notify_sort", False)
    t = await brain.router.think(system="s", payload={}, schema=SCHEMA, feature="notify_sort")
    assert t.data is None and t.error == "off" and fake.requests == []
    aiusage.set_on(hub, "notify_sort", True)
    assert (await brain.router.think(system="s", payload={}, schema=SCHEMA, feature="notify_sort")).data == {"x": "hi"}


async def test_the_monthly_limit_counts_every_ai_cost_and_stops_every_call(hub, brain, people):  # noqa: F811
    fake = brain.use({"x": "hi"}, word_all())
    brain.log_run(job="assistant", trigger="ask", cost_usd=3.0)       # Ask counts toward the limit too
    brain.log_run(job="someone_elses_job", trigger="x", cost_usd=2.5)  # and spend nobody registered
    aiusage.set_cap(hub, 5.0)
    assert aiusage.capped(hub) and brain.capped()
    t = await brain.router.think(system="s", payload={}, schema=SCHEMA)  # even a call that names no feature
    assert t.error == "capped" and fake.requests == []
    washer_cycle(hub)
    assert await brain.run("plain_cards") == "observed"  # house-brain jobs only watch
    s = aiusage.summary(hub)
    assert s["status"] == "capped" and s["left_usd"] == 0
    other = next(f for f in s["features"] if f["id"] == "someone_elses_job")
    assert other["unregistered"] and other["cost_usd"] == 2.5
    aiusage.set_cap(hub, None)
    assert not aiusage.capped(hub)


async def test_admins_are_told_at_80_percent_and_at_the_limit_once_each(hub, brain, people):  # noqa: F811
    aiusage.set_cap(hub, 10.0)
    brain.log_run(job="x", trigger="x", cost_usd=8.5)
    assert await aiusage.check_limit(hub) == "80"
    assert await aiusage.check_limit(hub) is None
    brain.log_run(job="x", trigger="x", cost_usd=2.0)
    assert await aiusage.check_limit(hub) == "100"
    assert await aiusage.check_limit(hub) is None
    told = hub.db.all("SELECT * FROM inbox WHERE group_key='ai.cap'")
    assert told and all(r["person_id"] == people["dylan"]["id"] for r in told)


async def test_the_assistant_says_why_when_the_limit_is_reached(hub, brain, people):  # noqa: F811
    hub.config.assistant.enabled = True
    aiusage.set_cap(hub, 1.0)
    brain.log_run(job="assistant", trigger="ask", cost_usd=1.5)
    r = people["phones"]["Dylan"]

    resp = r.client.post("/v1/assistant", json={"text": "hello"}, headers=r.h)
    assert resp.status_code == 503 and resp.json()["error"] == "ai_capped"


def test_suggested_limit_comes_from_real_use(hub):
    now = datetime(2026, 12, 22, 12, 0)
    start = aiusage.month_start(hub, now)
    hub.brain.log_run(job="layout", trigger="x", cost_usd=6.0)
    hub.db.execute("UPDATE ai_runs SET ts=?", [start + 86400])
    s = aiusage.suggest_cap(hub, now)
    assert s["this_month_usd"] == 6.0 and s["pace_usd"] > 6.0
    assert s["usd"] % 5 == 0 and s["usd"] >= s["pace_usd"] * 1.5 - 5
    assert aiusage.suggest_cap(hub, now)["why"].startswith("Last 30 days") or "week" in s["why"]


def test_brain_jobs_show_with_their_own_switch(hub):
    s = aiusage.summary(hub)
    job = next(f for f in s["features"] if f["brain_job"])
    aiusage.set_on(hub, job["id"], False)
    assert hub.brain.settings(hub.brain.jobs[job["id"]]).enabled is False
    assert not aiusage.is_on(hub, job["id"])


def test_api_is_admin_only_and_sets_the_limit_and_switches(hub, people):
    dylan, avery = people["phones"]["Dylan"], people["phones"]["Avery"]
    assert avery.client.get("/v1/ai", headers=avery.h).status_code == 403
    body = dylan.client.get("/v1/ai", headers=dylan.h).json()
    assert body["cap_usd"] is None and body["suggested"]["usd"] >= 5
    assert any(f["id"] == "why_broken" for f in body["features"])
    r = dylan.client.post("/v1/ai/cap", json={"usd": 25}, headers=dylan.h).json()
    assert r["cap_usd"] == 25.0
    r = dylan.client.post("/v1/ai/features/tv_find", json={"on": False}, headers=dylan.h).json()
    assert next(f for f in r["features"] if f["id"] == "tv_find")["on"] is False
    assert dylan.client.post("/v1/ai/features/nope", json={"on": False}, headers=dylan.h).status_code == 404


def test_web_ai_page_shows_spend_and_saves_the_limit(hub, people, home_client):
    csrf = _sign_in(home_client, people)
    page = home_client.get("/admin/ai").text
    assert "AI spending" in page and "Suggested limit" in page and "Why is this broken?" in page
    r = home_client.post("/admin/ai/cap", data={"csrf": csrf, "usd": "30"}, headers={"referer": "/admin/ai"},
                         follow_redirects=False)
    assert r.status_code == 303 and aiusage.cap(hub) == 30.0
    home_client.post("/admin/ai/feature", data={"csrf": csrf, "id": "rewatch", "on": "0"},
                     headers={"referer": "/admin/ai"})
    assert not aiusage.is_on(hub, "rewatch")
    assert re.search(r"\$0\.00 of \$30\.00", home_client.get("/admin/ai").text)
