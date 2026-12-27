"""The Ambiance section: the hub's shelves for the moment (AI, plain fallback), favorites per person or per TV,
search from a TV, and schedules that turn TVs on and start a scene."""

from __future__ import annotations

import asyncio
from datetime import datetime
from urllib.parse import unquote
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from hub import ambient_ai
from hub.ambient_schedule import ScheduleError

from tests.test_ambient_scenes import _fake_youtube, _fill, _result
from tests.test_tv_api import TV_ID
from tests.test_tvs import _drain, _screen, _tv

TZ = ZoneInfo("America/New_York")
DECEMBER = datetime(2026, 12, 6, 18, tzinfo=TZ)


def test_occasions_look_three_weeks_ahead():
    assert ambient_ai.occasions(DECEMBER) == ["christmas", "new_year"]
    assert ambient_ai.occasions(datetime(2026, 12, 28, tzinfo=TZ)) == ["new_year"]
    assert ambient_ai.occasions(datetime(2027, 3, 1, tzinfo=TZ))[:1] == ["st_patricks"]
    assert ambient_ai.easter(2027).isoformat() == "2027-03-28"
    assert ambient_ai.thanksgiving(2026).isoformat() == "2026-11-26"
    assert "thanksgiving" in ambient_ai.occasions(datetime(2026, 11, 10, tzinfo=TZ))
    assert ambient_ai.occasions(datetime(2026, 8, 10, tzinfo=TZ)) == []


def test_without_a_claude_key_the_plain_shelves_lead_the_page(hub, people):
    hub.config.ambient.save = False
    _fake_youtube(hub, {"christmas+fireplace": [_result("xmasFire001", "Christmas Fireplace 8 hours")],
                        "christmas+village": [_result("village0001", "Snowy Christmas Village")]})
    asyncio.run(hub.ambient.scenes.refresh(DECEMBER))
    dylan = people["phones"]["Dylan"]
    page = dylan.client.get("/v1/ambient/scenes", headers=dylan.h).json()
    assert page["planned_by"] == "plain"
    first = page["categories"][0]
    assert first["kind"] == "ai" and first["title"] == "Christmas by the fire" and first["why"] == "For the holidays"
    assert first["items"][0]["id"] == "xmasFire001"
    assert page["can_search"] is True and page["can_schedule"] is True
    assert {c["kind"] for c in page["categories"]} <= {"ai", "category"}


def test_the_ai_plans_the_shelves_and_learns_from_favorites(hub, people, monkeypatch):
    hub.config.ambient.save = False
    seen: list[dict] = []

    async def think(*, system, payload, schema, tier, escalate, max_tokens, **kw):
        seen.append(payload)
        return SimpleNamespace(data={
            "shelves": [
                {"title": "Hanukkah candles", "query": "hanukkah menorah candles ambience",
                 "why": "Hanukkah starts soon", "kid_ok": True},
                {"title": "Spooky night", "query": "horror haunted house ambience", "why": "x",
                 "kid_ok": True},   # the word filter drops it
                {"title": "Grown-up lounge", "query": "late night lounge jazz bar ambience",
                 "why": "For after bedtime", "kid_ok": False},
            ],
            "for_you": {"title": "More snowy porches", "query": "snowy porch cabin ambience",
                        "why": "Because you saved Snowy Cabin Porch"},
        })

    monkeypatch.setattr(type(hub.brain), "on", property(lambda self: True))
    monkeypatch.setattr(hub.brain, "has_key", lambda: True)
    monkeypatch.setattr(hub.brain, "router", SimpleNamespace(think=think))
    _fake_youtube(hub, {"hanukkah": [_result("menorah0001", "Hanukkah Menorah Candles")],
                        "lounge": [_result("lounge00001", "Late Night Lounge")],
                        "snowy+porch": [_result("porch000001", "Snowy Porch 4K")],
                        "christmas+cabin": [_result("cabinJazz02", "Snowy Cabin Porch Ambience")]})
    asyncio.run(hub.ambient.scenes.refresh(DECEMBER))
    assert seen and seen[0]["occasions_soon"] == ["Christmas", "New Year's"] and seen[0]["favorites"] == []
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    page = dylan.client.get("/v1/ambient/scenes", headers=dylan.h).json()
    titles = [c["title"] for c in page["categories"] if c["kind"] == "ai"]
    assert titles == ["Hanukkah candles", "Grown-up lounge"] and page["planned_by"] == "ai"   # no for_you yet
    kids = theo.client.get("/v1/ambient/scenes", headers=theo.h).json()
    assert "Grown-up lounge" not in [c["title"] for c in kids["categories"]] and kids["can_search"] is False

    # A favorite: first on that person's page, nobody else's, and the AI plans again with it.
    starred = dylan.client.put("/v1/ambient/favorites/cabinJazz02", headers=dylan.h)
    assert starred.status_code == 200 and starred.json()["favorite"] is True
    page = dylan.client.get("/v1/ambient/scenes", headers=dylan.h).json()
    assert page["categories"][0]["kind"] == "favorites" and page["categories"][0]["items"][0]["id"] == "cabinJazz02"
    assert all(i.get("favorite") for c in page["categories"] for i in c["items"] if i["id"] == "cabinJazz02")
    avery = people["phones"]["Avery"]
    assert avery.client.get("/v1/ambient/favorites", headers=avery.h).json()["items"] == []
    asyncio.run(hub.ambient.scenes.refresh(DECEMBER))
    assert seen[-1]["favorites"] == [{"title": "Snowy Cabin Porch Ambience", "channel": "Cozy Channel"}]
    page = dylan.client.get("/v1/ambient/scenes", headers=dylan.h).json()
    assert [c["title"] for c in page["categories"] if c["kind"] == "ai"][0] == "More snowy porches"
    assert dylan.client.delete("/v1/ambient/favorites/cabinJazz02", headers=dylan.h).json()["favorite"] is False
    assert dylan.client.get("/v1/ambient/favorites", headers=dylan.h).json()["items"] == []


def test_a_tv_searches_and_keeps_its_own_favorites(hub, home_client, people):
    hub.config.ambient.save = False
    _fill(hub, DECEMBER)
    _, headers = _tv(hub, home_client)
    _fake_youtube(hub, {"aquarium+night": [_result("fishTank001", "Night Aquarium 3 hours"),
                                           _result("fishShort01", "Fish clip", minutes=3)]})
    found = home_client.get("/v1/ambient/search", headers=headers,
                            params={"q": "aquarium night", "long": "true"}).json()
    assert [i["id"] for i in found["items"]] == ["fishTank001"] and found["catalog_only"] is False
    assert home_client.put("/v1/ambient/favorites/fishTank001", headers=headers).status_code == 200
    page = home_client.get("/v1/ambient/scenes", headers=headers).json()
    assert page["categories"][0]["items"][0]["id"] == "fishTank001" and page["can_schedule"] is False
    # The TV names who is watching: that person's favorites, not the TV's.
    dylan = people["dylan"]
    page = home_client.get("/v1/ambient/scenes", headers=headers, params={"person": dylan["id"]}).json()
    assert page["categories"][0]["kind"] != "favorites"
    # A kids' TV searches only the hub's lists.
    hub.tv_app.set_tv(TV_ID, profile="kids")
    kids = home_client.get("/v1/ambient/search", headers=headers, params={"q": "cabin"}).json()
    assert kids["catalog_only"] is True and all(i["id"].startswith("cabin") for i in kids["items"])


def test_schedules_turn_tvs_on_and_start_a_scene(hub, home_client, people, monkeypatch):
    hub.config.ambient.save = False
    _fill(hub, DECEMBER)
    _tv(hub, home_client)
    hub.tv_app.set_tv(TV_ID, media_entity="media_player.living_room")
    screen = _screen(hub)
    calls: list[tuple] = []

    async def call_service(domain, service, data):
        calls.append((domain, service, data))

    monkeypatch.setattr(hub.ha, "call_service", call_service)
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    body = {"name": "Christmas evenings", "tvs": [TV_ID], "days": [0, 1, 2, 3, 4, 5, 6], "at": "17:30",
            "until": "22:00", "scene": "season", "power_off": True}
    assert theo.client.post("/v1/ambient/schedules", headers=theo.h, json=body).status_code == 403
    assert dylan.client.post("/v1/ambient/schedules", headers=dylan.h, json={**body, "at": "5pm"}).status_code == 400
    nope = dylan.client.post("/v1/ambient/schedules", headers=dylan.h, json={**body, "tvs": ["nope"]})
    assert nope.status_code == 400
    made = dylan.client.post("/v1/ambient/schedules", headers=dylan.h, json=body)
    assert made.status_code == 200, made.text
    sid = made.json()["id"]
    listed = dylan.client.get("/v1/ambient/schedules", headers=dylan.h).json()
    assert listed["items"][0]["name"] == "Christmas evenings" and listed["tvs"][0]["id"] == TV_ID

    schedules = hub.ambient.schedules
    assert asyncio.run(schedules.tick(datetime(2026, 12, 6, 17, 29, tzinfo=TZ))) == []
    assert asyncio.run(schedules.tick(datetime(2026, 12, 6, 17, 31, tzinfo=TZ))) == [f"start:{sid}"]
    assert asyncio.run(schedules.tick(datetime(2026, 12, 6, 17, 32, tzinfo=TZ))) == []       # once a day
    assert ("media_player", "turn_on", {"entity_id": "media_player.living_room"}) in calls
    sent = [e["data"] for e in _drain(screen.queue) if e.get("type") == "tv_command"]
    assert sent and sent[-1]["kind"] == "ambience" and sent[-1]["ambience_id"] == "cabinJazz01"
    run = dylan.client.get("/v1/ambient/schedules", headers=dylan.h).json()["items"][0]["last_run"]
    assert run["tvs"][0]["ok"] is True

    assert asyncio.run(schedules.tick(datetime(2026, 12, 6, 22, 1, tzinfo=TZ))) == [f"stop:{sid}"]
    assert ("media_player", "turn_off", {"entity_id": "media_player.living_room"}) in calls
    assert [e["data"]["action"] for e in _drain(screen.queue) if e.get("type") == "tv_command"] == ["stop"]

    # Days: a Saturday-only schedule doesn't start on a Sunday. A missed start (hub down) isn't run late.
    dylan.client.put(f"/v1/ambient/schedules/{sid}", headers=dylan.h, json={"days": [5]})
    assert asyncio.run(schedules.tick(datetime(2026, 12, 13, 17, 31, tzinfo=TZ))) == []       # Sunday
    assert asyncio.run(schedules.tick(datetime(2026, 12, 12, 18, 30, tzinfo=TZ))) == []       # an hour late
    # Try it now, on a December evening whatever the real date (Christmas scenes end after Dec 26), then delete it.
    clock = hub.ambient._now
    monkeypatch.setattr(hub.ambient, "_now", lambda now: clock(now or DECEMBER))
    tried = dylan.client.post(f"/v1/ambient/schedules/{sid}/run", headers=dylan.h).json()
    assert tried["tvs"][0]["scene"] == "cabinJazz01"
    assert dylan.client.delete(f"/v1/ambient/schedules/{sid}", headers=dylan.h).json() == {"ok": True}
    try:
        schedules.get(sid)
        raise AssertionError("still there")
    except ScheduleError as exc:
        assert exc.code == "not_found"


def test_a_kids_tv_schedule_never_plays_a_search_result(hub, home_client):
    hub.config.ambient.save = False
    _fill(hub, DECEMBER)
    _tv(hub, home_client)
    hub.tv_app.set_tv(TV_ID, profile="kids")
    scenes = hub.ambient.scenes
    scenes._remember_seen([{"id": "searchOnly1", "title": "Found by a grown-up"}])
    pick = hub.ambient.schedules.pick("searchOnly1", True, DECEMBER)
    assert pick is not None and pick["id"] != "searchOnly1"
    assert hub.ambient.schedules.pick("searchOnly1", False, DECEMBER)["id"] == "searchOnly1"


def test_the_web_page_searches_stars_and_schedules(hub, people, home_client, away_client):
    from tests.test_tv_downloads import _sign_in

    hub.config.ambient.save = False
    _fill(hub, DECEMBER)
    _tv(hub, home_client)
    assert away_client.get("/admin/ambiance").status_code == 403
    assert "Sign in with the app" in home_client.get("/admin/ambiance").text
    csrf = _sign_in(home_client, people)
    page = home_client.get("/admin/ambiance")
    assert page.status_code == 200 and "Holiday cabin" in page.text and "Plan again now" in page.text
    assert "<a href=/admin/ambiance class=on" in page.text
    assert "href=/admin/ambiance" in home_client.get("/admin/watching").text
    _fake_youtube(hub, {"aquarium": [_result("fishTank001", "Night Aquarium 3 hours")]})
    found = home_client.get("/admin/ambiance", params={"q": "aquarium", "long": "1"})
    assert "Night Aquarium 3 hours" in found.text
    starred = home_client.post("/admin/ambiance/favorite", data={"csrf": csrf, "id": "fishTank001", "on": "1"},
                               follow_redirects=False)
    assert starred.status_code == 303 and "Added" in unquote(starred.headers["location"])
    assert hub.ambient.scenes.favorite_ids(f"person:{people['dylan']['id']}") == {"fishTank001"}
    made = home_client.post("/admin/ambiance/schedule", follow_redirects=False, data={
        "csrf": csrf, "name": "Evenings", "tvs": [TV_ID], "days": ["0", "6"], "at": "17:30", "scene": "favorites",
        "power_on": "1"})
    assert "Added Evenings" in unquote(made.headers["location"])
    sid = hub.ambient.schedules.rows()[0]["id"]
    assert hub.ambient.schedules.rows()[0]["days"] == [0, 6]
    ran = home_client.post(f"/admin/ambiance/schedule/{sid}/run", data={"csrf": csrf}, follow_redirects=False)
    assert "Started on 1 of 1" in unquote(ran.headers["location"])
    assert "Last run" in home_client.get("/admin/ambiance").text
    home_client.post(f"/admin/ambiance/schedule/{sid}/toggle", data={"csrf": csrf})
    assert hub.ambient.schedules.rows()[0]["enabled"] is False
    home_client.post(f"/admin/ambiance/schedule/{sid}/delete", data={"csrf": csrf})
    assert hub.ambient.schedules.rows() == []
