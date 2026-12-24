"""The admin's "Needs you" list reaches admins: one push per new problem, and a Home card on the iPhone.

The case: a kids' TV whose home screen is missing its apps, and keys nobody saved. They sat on the admin
page's Overview, which nobody opens unless something already looks wrong.
"""

from __future__ import annotations

from hub import needsyou
from hub.routes.admin_web import safe_next

from tests.test_admin_suite import _netflix_only
from tests.test_smart import subj
from tests.test_tv_api import TV_ID


def _inbox(hub, person_id):
    return hub.db.all("SELECT * FROM inbox WHERE person_id=? AND group_key LIKE 'needs_you:%' ORDER BY ts", [person_id])


def _tv_only(found):
    return [i for i in found if i["kind"] == "tv"]


def test_a_broken_tv_is_on_the_list_with_where_the_phone_opens_it(hub, people, home_client):
    _netflix_only(hub, people, home_client)
    tv = _tv_only(needsyou.items(hub))
    assert len(tv) == 1
    i = tv[0]
    assert i["level"] == "bad" and i["key"] == f"tv:{TV_ID}:home screen differs"
    assert i["ref"] == f"thomascreek://tvs/{TV_ID}" and i["link"] == f"/admin/devices/{TV_ID}?tab=home"
    assert i["name"] == "Kids' room" and i["short"] == "Home screen differs"


def test_each_problem_is_pushed_to_admins_once(hub, people, home_client, monkeypatch):
    import asyncio

    _netflix_only(hub, people, home_client)
    every = needsyou.items
    # Only the TV: the test hub's missing keys would go out too, after their half hour.
    monkeypatch.setattr(needsyou, "items", lambda h, now=None: _tv_only(every(h, now)))
    watch = hub.needs_you
    t0 = hub.started_at + needsyou.STARTUP_GRACE_S + 1

    async def run(t):
        return await watch.check(t)

    assert asyncio.run(run(hub.started_at + 60)) == []          # still starting up
    assert asyncio.run(run(t0)) == []                           # just appeared: give it a few minutes
    sent = asyncio.run(run(t0 + needsyou.BAD_FOR_S + 1))
    assert [i["kind"] for i in sent] == ["tv"]
    dylan = _inbox(hub, people["dylan"]["id"])
    assert len(dylan) == 1 and dylan[0]["title"] == "Kids' room: home screen differs"
    assert dylan[0]["cat"] == "systems" and dylan[0]["ref"] == f"thomascreek://tvs/{TV_ID}"
    assert _inbox(hub, people["avery"]["id"]) == [] and _inbox(hub, people["theo"]["id"]) == []

    assert asyncio.run(run(t0 + needsyou.BAD_FOR_S + 120)) == []  # still there: not told again
    assert len(_inbox(hub, people["dylan"]["id"])) == 1
    assert _inbox(hub, people["dylan"]["id"])[0]["acked_at"] is None

    monkeypatch.setattr(needsyou, "items", lambda h, now=None: [])  # fixed: the push leaves the inbox by itself
    assert asyncio.run(run(t0 + needsyou.BAD_FOR_S + 240)) == []
    assert _inbox(hub, people["dylan"]["id"])[0]["acked_at"] is not None


def test_a_told_problem_that_comes_back_is_not_told_again_for_a_week(hub, people):
    watch = hub.needs_you
    item = {"kind": "tv", "key": "tv:1:home screen differs", "level": "bad", "title": "Den: home screen differs",
            "why": "", "ref": "thomascreek://tvs/1", "short": "Home screen differs", "name": "Den"}
    t = 1_000_000.0
    assert watch.due([item], t) == []
    assert watch.due([item], t + needsyou.WARN_FOR_S + 1) == [item]
    watch.mark_told([item], t + needsyou.WARN_FOR_S + 1)
    assert watch.due([], t + 8 * 3600) == []                      # the TV sleeps for the night
    morning = t + 20 * 3600
    assert watch.due([item], morning) == []                       # same problem in the morning
    assert watch.due([item], morning + needsyou.WARN_FOR_S + 1) == []
    gone = morning + needsyou.WARN_FOR_S + 1
    assert watch.due([], gone + 60) == []
    back = gone + needsyou.FORGET_S + 120                         # a week after it last showed: new again
    assert watch.due([item], back) == []
    assert watch.due([item], back + needsyou.WARN_FOR_S + 1) == [item]


def test_warnings_are_chores_and_kinds_told_elsewhere_stay_quiet(hub, people):
    watch = hub.needs_you
    now = hub.started_at + needsyou.STARTUP_GRACE_S + 1
    warn = {"kind": "key_missing", "key": "key_missing:plex", "level": "warn",
            "title": "Plex is on but its key isn't saved",
            "why": "", "ref": "thomascreek://hubweb", "short": "Check soon", "name": "Plex"}
    elsewhere = {**warn, "kind": "key_check", "key": "key:plex:bad", "level": "bad"}
    waiting = {**warn, "kind": "devices", "key": "devices_pending", "title": "1 device waiting"}
    assert watch.due([warn, elsewhere, waiting], now) == []
    assert watch.due([warn, elsewhere, waiting], now + needsyou.BAD_FOR_S + 1) == []
    # A warning is a chore for House upkeep, never pushed (phones waiting are pushed by the sign-in route).
    assert watch.due([warn, elsewhere, waiting], now + needsyou.WARN_FOR_S + 1) == []
    watch.latest, watch.checked_at = [warn, elsewhere, waiting], now
    assert [i["key"] for i in watch.current()] == ["key:plex:bad", "devices_pending"]  # someone waiting stays on Home


def test_several_new_problems_go_out_as_one_push():
    a = {"kind": "tv", "key": "tv:1:x", "level": "bad", "title": "Den: home screen differs", "why": "w",
         "ref": "thomascreek://tvs/1", "short": "Home screen differs", "name": "Den"}
    b = {"kind": "ai_key", "key": "ai_key", "level": "warn", "title": "No Claude API key", "why": "the brain is off",
         "ref": "thomascreek://hubweb", "short": "Check soon", "name": "No Claude API key"}
    title, body, ref = needsyou.push_words([a, b], 3)
    assert title == "2 things need you, 1 broken"
    assert body.startswith("Den: home screen differs; No Claude API key") and "on the list in all" not in body
    assert ref == "thomascreek://home"
    title, body, ref = needsyou.push_words([b], 1)
    assert (title, body, ref) == ("No Claude API key", "the brain is off", "thomascreek://hubweb")


def test_home_card_is_for_admins_only_and_lists_each_problem(hub, people, home_client):
    _netflix_only(hub, people, home_client)
    hub.needs_you.checked_at = None
    dylan = subj(hub, people["dylan"], people["phones"]["Dylan"])
    # Mid-morning: Home shows one red card at a time, and from 9:30 PM "Lights still on" is it (Dec 23 2026).
    morning = hub.policy.now().replace(hour=11, minute=0)
    card = next(c for c in hub.smart.cards(dylan, now=morning) if c["rule"] == "needs_you")
    assert card["eyebrow"] == "Needs you" and card["tint"] == "bad" and card["id"].startswith("needs_you:")
    found = hub.needs_you.current()
    if len(found) == 1:
        assert card["title"] == "Kids' room: home screen differs"
        assert card["buttons"][0]["url"] == f"thomascreek://tvs/{TV_ID}"
    else:
        assert card["title"].startswith(f"{len(found)} things need you")
        line = {"title": "Kids' room", "value": "Home screen differs", "url": f"thomascreek://tvs/{TV_ID}",
                "level": "bad"}
        assert line in card["items"]
    for who in ("Avery", "Theo"):
        s = subj(hub, None, people["phones"][who])
        assert all(c["rule"] != "needs_you" for c in hub.smart.cards(s))


def test_the_card_id_changes_with_the_problems_so_not_now_doesnt_hide_a_new_one():
    a = [{"key": "tv:1:x"}]
    assert needsyou.card_id(a) == needsyou.card_id(list(a))
    assert needsyou.card_id(a) != needsyou.card_id(a + [{"key": "ai_key"}])


def test_web_link_lands_on_the_page_the_card_names(hub, people, home_client):
    dylan = people["phones"]["Dylan"]
    url = dylan.secure_post("/v1/admin/web-link", {"next": "/admin/connections#keys"}).json()["url"]
    r = home_client.get(url, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/connections#keys"
    home_client.cookies.clear()
    url = dylan.secure_post("/v1/admin/web-link", {"next": "https://example.com/admin"}).json()["url"]
    assert home_client.get(url, follow_redirects=False).headers["location"] == "/admin"
    for bad in ("//evil/admin", "/admin//evil", "/adminx", "/v1/admin", None, 5, "/admin/\nx"):
        assert safe_next(bad) is None
    assert safe_next("/admin") == "/admin" and safe_next("/admin/devices/x?tab=home") == "/admin/devices/x?tab=home"


def test_overview_still_lists_the_same_things(hub, people, home_client):
    from tests.test_tv_downloads import _sign_in

    _netflix_only(hub, people, home_client)
    _sign_in(home_client, people)
    page = home_client.get("/admin").text
    assert "Needs you" in page and "Kids&#x27; room: home screen differs" in page


def test_a_tv_an_agent_let_in_is_on_the_card_but_never_pushed(hub, people, home_client):
    _netflix_only(hub, people, home_client)
    tvs = hub.tv_app.tvs()
    tvs[TV_ID]["approved_by"] = "agent:test"
    hub.tv_app._save_tvs(tvs)
    tv = [i for i in needsyou.items(hub) if i["key"].startswith("tv:")]
    assert [i["kind"] for i in tv] == ["tv_test"]
    t = 1_000_000.0
    hub.needs_you.due(tv, t)
    assert hub.needs_you.due(tv, t + needsyou.WARN_FOR_S + 1) == []


def test_a_long_list_says_how_many_more_and_the_status_line_agrees(hub, people, home_client, monkeypatch):
    many = [{"kind": "key_missing", "key": f"k{n}", "level": "warn", "title": f"Thing {n}", "why": "",
             "ref": "thomascreek://hubweb", "short": "Check soon", "name": f"Thing {n}"} for n in range(8)]
    broken = {**many[0], "key": "svc", "kind": "service", "level": "bad", "title": "Camera feeds is down",
              "name": "Camera feeds is down"}
    hub.needs_you.latest, hub.needs_you.checked_at = [broken, *many], 1.0
    dylan = subj(hub, people["dylan"], people["phones"]["Dylan"])
    card = next(c for c in hub.smart.cards(dylan) if c["rule"] == "needs_you")
    # The eight warnings are chores (House upkeep): Home shows only the broken thing.
    assert card["title"] == "Camera feeds is down" and not card.get("items")
    many2 = [{**broken, "key": f"svc{n}", "title": f"Thing {n} is down", "name": f"Thing {n}"} for n in range(8)]
    hub.needs_you.latest = [broken, *many2]
    card = next(c for c in hub.smart.cards(dylan) if c["rule"] == "needs_you")
    assert card["title"] == "9 things are broken"
    assert len(card["items"]) == 7 and card["items"][-1]["title"] == "And 3 more"
    # The card lists it, so the status strip on the same screen doesn't say it again.
    status = hub.home.snapshot(dylan)["status"]
    assert status.get("covered") is True and "Camera feeds" not in status["line"]
    assert hub.home.status(dylan, [])["covered"] is True  # the live status event agrees
    # Put the card away and the strip says it again, so it's never lost.
    hub.smart.dismiss(dylan, card["id"], "needs_you", handled=False)
    status = hub.home.status(dylan, [])
    assert status["level"] == "attention" and "Camera feeds is down" in status["line"]
