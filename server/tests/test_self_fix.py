"""Fix problems before showing them (hub/selffix.py): the hub tries its safe fixes and looks again before anyone is
told, says what it fixed, and keeps chores off Home in a House upkeep list with a Sunday reminder."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from hub import needsyou, selffix


def _down(key="service:mealie", title="Recipes is down"):
    return {"kind": "service", "key": key, "level": "bad", "title": title, "why": "ConnectError", "link": "#services",
            "action": "Open", "ref": "thomascreek://systems", "short": "Broken", "name": title}


def _chore(key="key:plex:warn", title="Plex key expires in 9 days"):
    return {"kind": "key_check", "key": key, "level": "warn", "title": title, "why": "Renew it", "link": "/admin",
            "action": "Open", "ref": "thomascreek://hubweb", "short": "Check soon", "name": title}


@pytest.fixture
def world(hub, monkeypatch):
    """A Needs you list the test controls, and one fake safe fix that 'works' when told to."""
    state = {"items": [], "fixes": 0, "works": True, "settle": 0.0}

    async def run(h, item):
        state["fixes"] += 1
        if state["works"]:
            state["items"] = [i for i in state["items"] if i["key"] != item["key"]]
        return True, "Started recipes on the NAS."

    def offer(h, item):
        return item["kind"] == "service"

    monkeypatch.setattr(needsyou, "items", lambda h, now=None: list(state["items"]))
    monkeypatch.setitem(selffix.ACTIONS, "recheck", selffix.Action(
        "recheck", "Check every service again", "", run, offer=offer, done_words="Checked it again"))
    for other in ("nas_start", "key_retest", "downloads_recheck", "frigate_restart"):
        monkeypatch.delitem(selffix.ACTIONS, other, raising=False)

    def settle(seconds):
        a = selffix.ACTIONS["recheck"]
        monkeypatch.setitem(selffix.ACTIONS, "recheck", selffix.Action(
            a.id, a.label, a.detail, a.run, offer=a.offer, settle_s=seconds, done_words=a.done_words))

    state["settle_fn"] = settle
    return state


def _inbox(hub, pid, group="needs_you"):
    return hub.db.all("SELECT * FROM inbox WHERE person_id=? AND (group_key=? OR group_key LIKE ?) ORDER BY ts",
                      [pid, group, group + ":%"])


async def test_a_fix_that_works_is_logged_and_nobody_is_told(hub, people, world):
    world["items"] = [_down()]
    t0 = hub.started_at + needsyou.STARTUP_GRACE_S + 1
    assert await hub.needs_you.check(t0) == []                   # just seen: a blip gets a chance to clear
    assert world["fixes"] == 0
    await hub.needs_you.check(t0 + selffix.HEAL_AFTER_S + 1)     # lasted: the hub fixes it and looks again
    assert world["fixes"] == 1 and hub.needs_you.current() == []
    await hub.needs_you.check(t0 + needsyou.BAD_FOR_S + 60)
    assert _inbox(hub, people["dylan"]["id"]) == []              # never pushed
    fixed = selffix.recent(hub)
    assert len(fixed) == 1 and fixed[0]["ok"] and fixed[0]["by"] == "hub" and fixed[0]["title"] == "Recipes is down"
    body = hub.self_fix.body(hub.needs_you.everything())
    assert body["fixed_by_itself"] == 1 and "fixed 1 thing by itself" in body["summary"]


async def test_a_fix_that_didnt_help_is_told_at_once_with_what_was_tried(hub, people, world):
    world["items"], world["works"] = [_down()], False
    t0 = hub.started_at + needsyou.STARTUP_GRACE_S + 1
    await hub.needs_you.check(t0)
    sent = await hub.needs_you.check(t0 + selffix.HEAL_AFTER_S + 1)  # tried, still down: no five-minute wait
    assert [i["key"] for i in sent] == ["service:mealie"] or sent == []
    # services are told by the house brain's health watch (TOLD_ELSEWHERE); the card says what was tried
    card = hub.needs_you.current()
    assert card and card[0]["tried"] == "Checked it again. It didn't help."
    log = selffix.recent(hub)
    assert log[0]["ok"] is False and world["fixes"] == 1
    await hub.needs_you.check(t0 + 3600)
    assert world["fixes"] == 1                                   # once per incident


async def test_a_tv_problem_that_wasnt_fixed_is_pushed_with_what_was_tried(hub, people, world, monkeypatch):
    tv = {"kind": "tv", "key": "tv:1:home screen differs", "level": "bad", "title": "Den: home screen differs",
          "why": "Netflix is missing.", "ref": "thomascreek://tvs/1", "short": "Home screen differs", "name": "Den",
          "link": "/admin/devices/1"}

    async def nudge(h, item):
        return True, "Sent the home screen again."

    monkeypatch.setitem(selffix.ACTIONS, "tv_nudge", selffix.Action(
        "tv_nudge", "Send the home screen again", "", nudge, offer=lambda h, i: i["kind"] == "tv",
        done_words="Sent the home screen again"))
    world["items"] = [tv]
    t0 = hub.started_at + needsyou.STARTUP_GRACE_S + 1
    await hub.needs_you.check(t0)
    sent = await hub.needs_you.check(t0 + selffix.HEAL_AFTER_S + 1)
    assert [i["key"] for i in sent] == [tv["key"]]
    push = _inbox(hub, people["dylan"]["id"])
    assert len(push) == 1 and "The hub tried first: Sent the home screen again. It didn't help." in push[0]["body"]


async def test_a_fix_that_needs_time_holds_the_problem_off_home_until_judged(hub, people, world):
    world["settle_fn"](300.0)
    world["works"] = False
    world["items"] = [_down()]
    t0 = hub.started_at + needsyou.STARTUP_GRACE_S + 1
    await hub.needs_you.check(t0)
    await hub.needs_you.check(t0 + selffix.HEAL_AFTER_S + 1)
    assert hub.self_fix.held() == {"service:mealie"} and hub.needs_you.current() == []
    assert hub.self_fix.body(hub.needs_you.everything())["fixing"][0]["label"] == "Check every service again"
    world["items"] = []                                          # it came back while settling
    await hub.needs_you.check(t0 + 200)
    assert hub.self_fix.held() == set() and selffix.recent(hub)[0]["ok"]


async def test_chores_leave_home_for_house_upkeep_and_media_fix_items_are_left_alone(hub, people, world):
    mf = {**_down("media_fix:seedbox", "Seedbox cleanup didn't work"), "kind": "media_fix"}
    world["items"] = [_chore(), mf]
    t0 = hub.started_at + needsyou.STARTUP_GRACE_S + 1
    await hub.needs_you.check(t0)
    await hub.needs_you.check(t0 + 3600)
    assert world["fixes"] == 0                                   # the pipeline fixer already tried that one
    assert [i["key"] for i in hub.needs_you.current()] == ["media_fix:seedbox"]
    jobs = hub.self_fix.body(hub.needs_you.everything())["jobs"]
    assert [j["key"] for j in jobs] == ["key:plex:warn"] and jobs[0]["why_ref"].startswith("thomascreek://hubweb")


def test_other_parts_of_the_hub_add_chores_and_the_shared_log_takes_media_runs(hub, monkeypatch):
    monkeypatch.setattr(selffix, "_SOURCES", {})
    selffix.add_upkeep_source("Smart home devices", lambda h, now: [
        {"key": "devices:ge_home", "title": "GE Home is gone from Home Assistant", "why": "Add it back"},
        {"bad": "no key"}])
    selffix.add_upkeep_source("Broken", lambda h, now: 1 / 0)
    jobs = hub.self_fix.jobs([])
    assert [(j["group"], j["key"]) for j in jobs] == [("Smart home devices", "devices:ge_home")]
    row = selffix.log(hub, key="media:seedbox", area="media", action="seedbox_clean", by="admin:Dylan", ok=True,
                      words="Removed 12 finished torrents (40 GB).")
    assert row["ok"] and selffix.recent(hub, area="media")[0]["words"].startswith("Removed 12")
    assert selffix.recent(hub, area="house") == []


async def test_sunday_reminder_goes_once_a_week_to_admins(hub, people, world, monkeypatch):
    monkeypatch.setattr(selffix, "_SOURCES", {})
    selffix.add_upkeep_source("IT outlook", lambda h, now: [
        {"key": "itoutlook:line", "title": "The NAS fills up around March"}])
    tz = ZoneInfo(hub.config.hub.timezone)
    sat = datetime(2026, 12, 26, 12, 0, tzinfo=tz).timestamp()
    sun_early = datetime(2026, 12, 27, 8, 0, tzinfo=tz).timestamp()
    sun = datetime(2026, 12, 27, 10, 5, tzinfo=tz).timestamp()
    found = [_chore(), _chore("tv:2:update waiting", "Den: update waiting")]
    selffix.log(hub, key="service:x", area="house", action="recheck", by="hub", ok=True, words="ok", now=sun - 3600)
    assert not await hub.self_fix.sunday(found, sat)
    assert not await hub.self_fix.sunday(found, sun_early)
    assert await hub.self_fix.sunday(found, sun)
    assert not await hub.self_fix.sunday(found, sun + 3600)
    push = _inbox(hub, people["dylan"]["id"], "upkeep.sunday")
    assert len(push) == 1 and push[0]["title"] == "House upkeep: 2 jobs this week"
    assert "Plex key expires in 9 days" in push[0]["body"] and "The NAS fills up around March." in push[0]["body"]
    assert "The hub fixed 1 thing by itself." in push[0]["body"]
    assert _inbox(hub, people["avery"]["id"], "upkeep.sunday") == []
    assert selffix.next_sunday(hub, sat).isoformat().startswith("2026-12-27T10:00")


def test_routes_are_admin_only(hub, people, world):
    dylan, avery = people["phones"]["Dylan"], people["phones"]["Avery"]
    assert avery.client.get("/v1/upkeep", headers=avery.h).status_code == 403
    assert avery.client.get("/v1/fixes", headers=avery.h).status_code == 403
    world["items"] = [_chore()]
    hub.needs_you.checked_at = None
    r = dylan.client.get("/v1/upkeep", headers=dylan.h)
    assert r.status_code == 200 and r.json()["jobs"][0]["title"] == "Plex key expires in 9 days"
    assert set(r.json()) >= {"jobs", "fixing", "fixed", "fixed_by_itself", "next_reminder", "summary"}
    assert dylan.client.get("/v1/fixes?area=media", headers=dylan.h).json() == {"fixes": []}
    r = dylan.client.post("/v1/upkeep/fix", json={"key": "service:gone", "fix": "recheck"}, headers=dylan.h)
    assert r.status_code == 200 and "fixed" in r.json()["message"]


def test_only_safe_fixes_may_run_alone_and_protected_nas_apps_are_never_picked(hub):
    async def run(h, i):
        return True, ""

    with pytest.raises(ValueError):
        selffix.register(selffix.Action("wipe", "Delete it", "", run, safe=False, auto=True))
    assert all(a.safe for a in selffix.ACTIONS.values() if a.auto)
    item = _down("service:nginx-proxy-manager", "Proxy is down")
    apps = [{"name": "nginx-proxy-manager", "state": "CRASHED", "protected": "remote", "links": {}}]
    assert selffix.nas_app_for(hub, item, apps) is None
    apps = [{"name": "mealie", "state": "CRASHED", "protected": None, "links": {}}]
    assert selffix.nas_app_for(hub, _down(), apps)["name"] == "mealie"


def test_editor_step_holds_what_is_being_fixed_and_moves_chores(hub):
    hub.self_fix._loaded = True
    hub.self_fix.attempts["service:frigate"] = selffix.Attempt(action="recheck", at=1.0, settle_until=9e9,
                                                               title="Camera feeds is down")

    class Ctx:
        pass

    ctx = Ctx()
    ctx.hub = hub  # type: ignore[attr-defined]
    items = [
        {"id": "a", "source": "alert", "subject": "service:frigate", "urgency": "act", "payload": {}},
        {"id": "b", "source": "alert", "subject": "service:frigate", "urgency": "safety", "payload": {}},
        {"id": "c", "source": "needs_you", "subject": "key:plex", "urgency": "soon", "where": ["home"],
         "payload": _chore()},
    ]
    out = selffix.fix_step(items, ctx)
    assert out[0]["held"]["by"] == "fix" and "held" not in out[1]
    assert out[2]["where"] == ["upkeep"]


async def test_when_looking_again_doesnt_help_the_next_safe_fix_is_tried(hub, people, world, monkeypatch):
    world["works"] = False
    started = []

    async def start(h, item):
        started.append(item["key"])
        world["items"] = []
        return True, "Started mealie on the NAS; it had stopped."

    monkeypatch.setitem(selffix.ACTIONS, "nas_start", selffix.Action(
        "nas_start", "Start its app on the NAS", "", start, settle_s=90.0, offer=lambda h, i: True,
        done_words="Started its app on the NAS"))
    world["items"] = [_down()]
    t0 = hub.started_at + needsyou.STARTUP_GRACE_S + 1
    await hub.needs_you.check(t0)
    await hub.needs_you.check(t0 + selffix.HEAL_AFTER_S + 1)
    assert world["fixes"] == 1 and started == ["service:mealie"]   # looked again, then started the app
    await hub.needs_you.check(t0 + 300)
    log = selffix.recent(hub)
    assert [r["action"] for r in log] == ["nas_start", "recheck"] and log[0]["ok"] and not log[1]["ok"]
    assert hub.needs_you.current() == [] and _inbox(hub, people["dylan"]["id"]) == []


def test_the_web_overview_says_what_the_hub_fixed_by_itself(hub, people, home_client):
    from tests.test_tv_downloads import _sign_in

    selffix.log(hub, key="service:mealie", area="house", action="recheck", by="hub", ok=True,
                words="Checked again: it answers now.", title="Recipes is down")
    _sign_in(home_client, people)
    page = home_client.get("/admin").text
    assert "Fixed by itself this week" in page and "Recipes is down" in page


def test_live_fixes_dec23_plain_names_counts_and_macs():
    from hub import tvstate

    assert selffix.action_label("service_restart") == "Restart the app that stopped"   # the media fixer's own name
    assert selffix.action_label("recheck") == "Check every service again"
    assert selffix.action_label("made_up_fix") == "Made up fix"
    a, b = _down(), _down("service:plex", "Plex is down")
    assert needsyou.count_words([a, b]) == "2 things are broken"
    assert needsyou.count_words([a, _chore()]) == "2 things need you, 1 broken"
    mac = {"name": "Dylan's MacBook Pro", "model": "MacBookPro18,3", "platform": ""}
    assert tvstate.is_mac(mac, {}) and tvstate.is_apple(mac, {})
    assert not tvstate.is_mac({"name": "Den", "model": "SHIELD Android TV"}, {})


async def test_a_dark_cameras_start_survives_a_hub_restart(hub):
    from hub.frigatewatch import FrigateWatch

    seen = {"cameras": {"140_fronthouse": 0.0, "140_driveway": 5.0}}
    w = FrigateWatch(hub)
    hub.notify.send = _quiet  # type: ignore[method-assign]
    await w._cameras(seen, 1000.0)
    again = FrigateWatch(hub)                     # the hub restarted
    await again._cameras(seen, 9000.0)
    assert again.dead_since == {"140_fronthouse": 1000.0}


async def _quiet(**kw):
    return None
def test_a_sources_summary_line_sits_over_its_group_and_is_not_a_chore(hub, people, world, monkeypatch):
    monkeypatch.setattr(selffix, "_SOURCES", {})
    selffix.add_upkeep_source("IT outlook", lambda h, now: [
        {"key": "itoutlook:line", "level": "info", "title": "Storage is fine until May; one disk is wearing."},
        {"key": "itoutlook:disk:sda", "level": "warn", "title": "Disk sda is wearing", "ref": "thomascreek://nas"}])
    body = hub.self_fix.body([])
    assert [j["key"] for j in body["jobs"]] == ["itoutlook:disk:sda"]
    assert body["notes"] == [{"group": "IT outlook", "text": "Storage is fine until May; one disk is wearing."}]
    assert body["summary"].startswith("1 job to do")


def test_a_missing_or_refused_login_is_a_chore_not_a_red_card(hub):
    hub.config.seedsync.enabled = True
    hub.config.seedsync.url = "http://seedsync.test"
    hub.config.seedsync.password_secret = "seedsync.password"
    hub.vault.delete("seedsync.password") if hub.vault.has("seedsync.password") else None
    down = {"kind": "downloads", "key": "downloads:pipeline-seedsync-down", "level": "bad",
            "title": "SeedSync isn't answering", "why": "", "link": "/admin/pipeline", "ref": "x", "short": "Broken",
            "name": "SeedSync"}
    out = selffix.login_chores(hub, [down])
    assert len(out) == 1 and out[0]["level"] == "warn" and out[0]["title"] == "SeedSync needs its login saved"
    assert out[0]["link"] == "/admin/connections#keys" and selffix.is_upkeep(out[0])
    # one chore per service, even when admin_health already listed the missing key
    listed = {"kind": "key_missing", "key": "key_missing:seedsync", "level": "warn", "title": "SeedSync is on but "
              "its key isn't saved", "why": "", "link": "/admin/connections#keys", "ref": "x", "short": "", "name": ""}
    assert [i["key"] for i in selffix.login_chores(hub, [listed, down])] == ["key_missing:seedsync"]
    refused = {"kind": "service", "key": "service:plex", "level": "bad", "title": "Plex is down",
               "why": "Plex answered 401 Unauthorized", "link": "#services", "ref": "x", "short": "", "name": ""}
    if hub.config.plex.token_secret:
        hub.vault.set(hub.config.plex.token_secret, "x" * 20)
    got = selffix.login_chores(hub, [refused])[0]
    assert got["title"] == "Plex refused the hub's login" and got["level"] == "warn"
    really_down = {**refused, "why": "ConnectError: All connection attempts failed"}
    assert selffix.login_chores(hub, [really_down]) == [really_down]
