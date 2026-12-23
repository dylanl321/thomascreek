"""The house's one editor (hub/editor.py): every card, notice and TV row passes through it."""

from __future__ import annotations

from datetime import timedelta

import pytest

from hub import editor as ed
from hub.editor import HOME_MAX, TV_MAX, from_card, from_notice, from_row, hold, item


def set_mode(hub, monkeypatch, mode_id, effects):
    """The house mode a test wants. The real one follows the clock, so every test pins one."""
    real = getattr(hub, "housemode", None)
    if real is None:
        class Mode:
            def current(self, *a, **k):
                return {}
        real = Mode()
        monkeypatch.setattr(hub, "housemode", real, raising=False)
    orig = real.current
    monkeypatch.setattr(real, "current", lambda *a, **k: {**(orig(*a, **k) or {}), "id": mode_id, "effects": effects})


@pytest.fixture(autouse=True)
def _plain_house(hub, monkeypatch):
    set_mode(hub, monkeypatch, None, {})


def _ctx(hub, screen, **kw):
    return hub.editor.ctx(None, screen, owner=kw.pop("owner", "person:test"), **kw)


def _shown(items):
    return [i["id"] for i in items if not i.get("held")]


def test_past_moments_go_and_one_item_per_subject(hub):
    now = hub.policy.now()
    items = [
        item("old", "smart", until=(now - timedelta(minutes=1)).timestamp()),
        item("wx1", "smart", subject="weather", urgency="soon", score=0.7),
        item("wx2", "brain", subject="weather", urgency="fyi", score=0.9),
        item("other", "smart", urgency="fyi"),
    ]
    got = hub.editor.run(items, _ctx(hub, "inbox", now=now))
    assert _shown(got) == ["wx1", "other"]
    kept = next(i for i in got if i["id"] == "wx1")
    assert kept["merged"] == ["wx2"]
    reasons = {i["id"]: i["held"]["by"] for i in got if i.get("held")}
    assert reasons == {"old": "expire", "wx2": "merge"}


def test_safety_is_never_held_dropped_or_lowered(hub):
    def greedy(items, ctx):
        for i in items:
            hold(i, "fix", "testing")
        return [i for i in items if i["id"] != "smoke"]

    def lower(items, ctx):
        for i in items:
            i["urgency"] = "ambient"
            i["where"] = []
        return items

    hub.editor.add_step("fix", greedy, name="test.greedy")
    hub.editor.add_step("learn", lower, name="test.lower")
    items = [item("smoke", "notice", urgency="safety", where=["push", "inbox"]),
             item("leak", "notice", urgency="safety", where=["push"]),
             item("chore", "upkeep", urgency="fyi")]
    got = hub.editor.run(items, _ctx(hub, "push"))
    shown = {i["id"]: i for i in got if not i.get("held")}
    assert set(shown) == {"smoke", "leak"}
    assert all(i["urgency"] == "safety" and "push" in i["where"] for i in shown.values())


def test_a_failing_step_is_skipped(hub):
    def boom(items, ctx):
        raise RuntimeError("no")

    hub.editor.add_step("devices", boom, name="test.boom")
    assert _shown(hub.editor.run([item("a", "smart")], _ctx(hub, "home"))) == ["a"]


def test_home_keeps_one_red_card_and_a_budget(hub):
    cards = [{"id": f"c{n}", "rule": "habit", "priority": 40 + n, "tint": "accent",
              "ref": f"thomascreek://device/light.l{n}"} for n in range(HOME_MAX + 3)]
    cards += [{"id": "bad1", "rule": "heat", "priority": 65, "tint": "bad"},
              {"id": "bad2", "rule": "away_lights", "priority": 90, "tint": "bad"},
              {"id": "oven", "rule": "oven_on", "priority": 100, "tint": "bad"}]
    got = hub.editor.run([from_card(c) for c in cards], _ctx(hub, "home"))
    shown = [i for i in got if not i.get("held")]
    assert shown[0]["id"] == "oven"  # safety first, still red
    reds = [i["id"] for i in shown if i["payload"]["tint"] == "bad"]
    assert reds == ["oven", "bad2"]  # the safety card plus one more red; the next is amber
    assert next(i for i in shown if i["id"] == "bad1")["payload"]["tint"] == "warn"
    assert len(shown) == HOME_MAX


def test_tv_home_drops_repeats_and_keeps_its_best_rows(hub):
    titles = [{"tmdb_id": n, "title": f"T{n}"} for n in range(20)]
    rows = {"tiles": None, "continue": None, "mylist": None,
            "top10": {"id": "top10", "items": titles[:10]},
            "popular": {"id": "popular", "items": titles[2:12]},       # 80 % already in Top 10
            "mine:1": {"id": "mine:1", "items": titles[:5], "mine": True}}
    for n in range(14):
        rows[f"r{n}"] = {"id": f"r{n}", "items": [{"tmdb_id": 100 + n * 10 + k} for k in range(6)]}
    ids = list(rows)
    items = [from_row(rid, pos, len(ids), rows[rid]) for pos, rid in enumerate(ids)]
    got = hub.editor.run(items, _ctx(hub, "tv_home", owner="tv:x"))
    shown = _shown(got)
    assert "popular" not in shown and "mine:1" in shown and "continue" in shown
    assert "mylist" in shown  # the person's own list is never cut for space
    assert len([s for s in shown if s != "tiles"]) == TV_MAX
    held = {i["id"]: i["held"]["reason"] for i in got if i.get("held")}
    assert held["popular"].startswith("Repeats rows above it")


def test_tv_explore_lists_only_what_home_shows(hub, people):
    from hub import tvhome

    body = {"rows": [{"id": f"r{n}", "items": [{"tmdb_id": n * 100 + k} for k in range(5)]} for n in range(16)]}
    body["layout"] = tvhome.layout([r["id"] for r in body["rows"]])
    out = tvhome.edit(hub, body, "tv:abc", kids=False)
    assert out["layout_complete"] is True
    assert out["layout"][:2] == ["tiles", "continue"]
    assert len([x for x in out["layout"] if x != "tiles"]) <= TV_MAX
    assert len(out["rows"]) == 16  # every row stays for the Movies and Series pages and Show all


def test_house_mode_effects(hub, monkeypatch):
    set_mode(hub, monkeypatch, "wind_down", {"push": "quiet", "tv": {"calm": True, "rows_first": ["r3"]}})
    ids = ["tiles", "continue", "top10", "r1", "r2", "r3"]
    rows = {rid: {"id": rid, "items": [{"tmdb_id": f"{rid}{k}"} for k in range(4)]} for rid in ids[2:]}
    items = [from_row(rid, pos, len(ids), rows.get(rid)) for pos, rid in enumerate(ids)]
    shown = _shown(hub.editor.run(items, _ctx(hub, "tv_home")))
    assert "top10" not in shown and shown.index("r3") < shown.index("r1")
    quiet = from_notice(inbox_id="n1", cat="servers", level="fyi", title="Backup done", body=None,
                        group_key=None)
    bell = from_notice(inbox_id="n2", cat="doors", level="act_now", title="Doorbell", body=None,
                       group_key="doorbell")
    got = {i["id"]: i for i in hub.editor.run([quiet, bell], _ctx(hub, "push"))}
    assert "push" not in got["n1"]["where"] and "push" in got["n2"]["where"]
    banner = from_notice(inbox_id="n3", cat="requests", level="decision", title="Theo asks", body=None,
                         group_key=None)
    assert hub.editor.edit([banner], _ctx(hub, "tv_banner")) == []


def test_a_repeat_buzzes_once_but_safety_always(hub):
    def run(n, **kw):
        it = from_notice(inbox_id=n, title=kw.pop("title", "Flood Watch"), body=None, **kw)
        return hub.editor.run([it], _ctx(hub, "push"))[0]

    assert "push" in run("a", cat="weather", level="fyi", group_key="wx:flood")["where"]
    assert "push" not in run("b", cat="weather", level="fyi", group_key="wx:flood")["where"]
    assert "push" in run("c", cat="weather", level="fyi", group_key="wx:flood", title="Flood Warning")["where"]
    for n in ("d", "e"):
        assert "push" in run(n, cat="doors", level="act_now", group_key="doorbell", title="Doorbell")["where"]


def test_notices_still_reach_the_inbox_when_quieted(hub, people):
    import asyncio

    pid = people["dylan"]["id"]
    for _ in range(2):
        ids = asyncio.run(hub.notify.send(title="Backup done", body="All good", cat="servers", level="fyi",
                                          person_ids=[pid], sort=False, rollup=False))
        assert len(ids) == 1
    rows = hub.db.all("SELECT id FROM inbox WHERE person_id=? AND title='Backup done'", [pid])
    assert len(rows) == 2


def test_urgency_of_cards_and_notices():
    assert ed.card_urgency({"rule": "garage_open", "priority": 80}) == "safety"
    assert ed.card_urgency({"rule": "wx_alert", "priority": 95, "tint": "bad"}) == "safety"
    assert ed.card_urgency({"rule": "wx_alert", "priority": 70, "tint": "warn"}) == "soon"
    assert ed.notice_urgency("doors", "fyi", None, "doorbell") == "safety"
    assert ed.notice_urgency("house", "act_now", None, None) == "safety"
    assert ed.notice_urgency("servers", "maintenance", None, None) == "ambient"
    assert ed.card_subject({"ref": "thomascreek://weather/alert/x"}) == "weather"
    assert ed.card_subject({"ref": "thomascreek://device/lock.front"}) == "device:lock.front"


def test_explain_is_admin_only(hub, people):
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    hub.editor.run([item("a", "smart")], _ctx(hub, "home", owner="person:x"))
    assert theo.client.get("/v1/smart/explain", headers=theo.h).status_code == 403
    body = dylan.client.get("/v1/smart/explain?owner=person:x", headers=dylan.h).json()
    assert body["edits"][0]["screen"] == "home" and body["edits"][0]["shown"][0]["id"] == "a"
