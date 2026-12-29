"""The kids' version of the wall tablet: one in a child's own room acts with that child's limits, follows the child's
bedtime and never reaches the rest of the house (hub/wallkids.py)."""

from __future__ import annotations

import json
import re
from datetime import datetime

import pytest

from hub import wallkids
from hub.wallscreens import STARTERS, is_kids

from .test_wall_screens import _tablet
from .test_wall_web import _no_fully, _sign_in

FULL = {"doors", "cameras", "steam", "energy", "open_things", "activity", "systems", "thermostats", "lights_on",
        "ovens"}


def _at(hub, monkeypatch, text):
    monkeypatch.setattr(hub.policy, "now", lambda: datetime.fromisoformat(text).replace(tzinfo=hub.policy.tz))
    hub.housemode._cache = None


@pytest.fixture(autouse=True)
def noon(hub, monkeypatch):
    _at(hub, monkeypatch, "2026-12-09T16:00:00")
    monkeypatch.setattr(hub.housemode, "school_day", lambda d: (d.weekday() < 5, "School day"))


@pytest.fixture
def theo(hub, home_client, people):
    """The tablet in the child's own room, which is called after them."""
    hub.config.hub.dry_run = False
    hub.household.set_bedtime(people["theo"]["id"], time_="20:30", wake="07:00", enabled=True)
    return _tablet(hub, home_client, "Bedroom Wall Tablet", "android-wall", area="theo_room")


def _get(ph, path="/v1/wall/screen", code=200):
    r = ph.client.get(path, headers=ph.h)
    assert r.status_code == code, r.text
    return r.json()


def _tiles(body):
    s = body["screen"]
    return {t["tile"] for part in [s["layout"], (s.get("idle") or {}).get("layout") or [],
                                   *(p["layout"] for p in s.get("pages") or [])] for t in part}


def _light(hub, name, area="theo_room", state="off", **attrs):
    eid = f"light.{name}"
    hub.home.states[eid] = {"entity_id": eid, "state": state, "attributes": {
        "friendly_name": name.replace("_", " ").title(), "supported_color_modes": ["brightness"], **attrs}}
    hub.home.entity_area[eid] = area
    return eid


# ---------------------------------------------------------------- rights

def test_a_tablet_in_a_childs_room_has_the_childs_limits(theo, hub, people):
    s = hub.subject_for(hub.db.device(theo.device_id), True)
    assert s.role == "child" and s.person_id == people["theo"]["id"] and s.areas == ["theo_room"] and not s.shared_areas
    for cap in ("doors", "cameras", "lights.all", "climate.all", "media.all", "systems", "appliances"):
        assert not hub.policy.has(s, cap), cap
    mine, kitchen = _light(hub, "desk_lamp"), _light(hub, "kitchen_main", area="kitchen")
    assert hub.actions.plan(s, "light.set", mine, {"on": True}).decision.allowed
    assert not hub.actions.plan(s, "light.set", kitchen, {"on": True}).decision.allowed
    assert theo.client.post("/v1/wall/steam", headers=theo.h, json={"on": True}).status_code == 403
    assert theo.client.get("/v1/cameras", headers=theo.h).status_code == 403


def test_a_shared_room_keeps_full_control(theo, hub, home_client):
    kitchen = _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")
    s = hub.subject_for(hub.db.device(kitchen.device_id), True)
    assert s.role == "tablet" and hub.policy.has(s, "doors") and hub.policy.has(s, "cameras")
    assert not is_kids(hub.wall.pick(s, kitchen.device_id))


def test_a_shared_room_on_a_childs_record_stays_everyones(hub, home_client, people):
    hub.db.update("people", "id", people["theo"]["id"], {"areas": json.dumps(["theo_room", "basement_main_room"])})
    ph = _tablet(hub, home_client, "Basement Wall Tablet", "android-wall", area="basement_main_room")
    s = hub.subject_for(hub.db.device(ph.device_id), True)
    assert s.role == "tablet" and hub.policy.has(s, "doors")
    assert not is_kids(hub.wall.pick(s, ph.device_id))
    assert [k["name"] for k in hub.wall_kids.listed("basement_main_room")] == ["Theo"], "the page only says so"


def test_what_a_parent_granted_the_child_elsewhere_stays_off_the_wall(theo, hub, people):
    hub.db.update("people", "id", people["theo"]["id"], {"grants": json.dumps([{"capability": "lights.all"}])})
    assert not hub.policy.has(hub.subject_for(hub.db.device(theo.device_id), True), "lights.all")


def test_a_room_called_after_a_child_is_theirs_and_a_choice_wins(hub, home_client, people):
    kids = hub.wall_kids
    robin = hub.db.add_person("Robin", "child", ui_style="little")
    assert [k["id"] for k in kids.kids_in(["robins"])] == [robin["id"]]
    assert kids.kids_in(["robinson_office"]) is None and kids.kids_in(["kitchen"]) is None
    kids.choose("robins", wallkids.EVERYONE)
    assert kids.kids_in(["robins"]) is None
    kids.choose("Play Room", people["theo"]["id"])
    assert [k["name"] for k in kids.kids_in(["play_room"])] == ["Theo"]
    with pytest.raises(ValueError):
        kids.choose("kitchen", people["dylan"]["id"])
    # The child chosen for a room is gone: it stays a kids' room and opens nothing up.
    hub.db.update("people", "id", people["theo"]["id"], {"role": "guest"})
    ph = _tablet(hub, home_client, "Play Tablet", "android-wall", area="play_room")
    s = hub.subject_for(hub.db.device(ph.device_id), True)
    assert s.role == "child" and s.person_id is None
    assert _get(ph)["screen"]["id"] == "kid_day" and _get(ph, "/v1/wall/data")["tiles"]
    kids.choose("robins", None)
    assert kids.choice("robins") is None and kids.kids_in(["robins"])


# ---------------------------------------------------------------- a room the kids share

@pytest.fixture
def playroom(hub, home_client, people):
    """The tablet in the playroom, for both children."""
    hub.config.hub.dry_run = False
    robin = hub.db.add_person("Robin", "child")
    hub.household.set_bedtime(people["theo"]["id"], time_="20:30", wake="07:00", enabled=True)
    hub.household.set_bedtime(robin["id"], time_="21:00", wake="07:00", enabled=True)
    ph = _tablet(hub, home_client, "Playroom Wall Tablet", "android-wall", area="kids_living_room")
    ph.robin = robin
    return ph


def test_a_playroom_is_for_all_the_kids_and_never_opens_the_house(playroom, hub, people):
    s = hub.subject_for(hub.db.device(playroom.device_id), True)
    assert s.role == "child" and s.person_id is None and s.areas == ["kids_living_room"]
    assert [k["name"] for k in hub.wall_kids.together(s)] == ["Robin", "Theo"]
    for cap in ("doors", "cameras", "lights.all", "climate.all", "media.all", "systems", "appliances"):
        assert not hub.policy.has(s, cap), cap
    here, kitchen = _light(hub, "play_lamp", area="kids_living_room"), _light(hub, "kitchen_main", area="kitchen")
    assert hub.actions.plan(s, "light.set", here, {"on": True}).decision.allowed
    assert not hub.actions.plan(s, "light.set", kitchen, {"on": True}).decision.allowed
    assert playroom.client.get("/v1/cameras", headers=playroom.h).status_code == 403


def test_which_rooms_are_the_kids_by_name_and_a_choice_wins(hub, people):
    kids = hub.wall_kids
    hub.db.add_person("Robin", "child")
    for room in ("playroom", "Play Room", "basement_playroom", "Kids Living Room", "childrens_room"):
        assert len(kids.kids_in([room]) or []) == 2, room
    for room in ("kitchen", "living_room", "display_room", "basement_main_room", "kidston_office"):
        assert kids.kids_in([room]) is None, room
    kids.choose("playroom", wallkids.EVERYONE)
    assert kids.kids_in(["playroom"]) is None
    kids.choose("sunroom", wallkids.ALL_KIDS)
    assert len(kids.kids_in(["sunroom"])) == 2


@pytest.mark.parametrize("when,want", [
    ("2026-12-09T07:10:00", "play_day"), ("2026-12-09T16:00:00", "play_day"), ("2026-12-09T20:05:00", "play_day"),
    ("2026-12-09T20:30:00", "kid_night"), ("2026-12-09T06:59:00", "kid_night")])
def test_a_shared_screen_is_nobodys_own_list_and_sleeps_with_the_first_to_bed(playroom, hub, monkeypatch, when, want):
    _at(hub, monkeypatch, when)
    b = _get(playroom)
    assert b["screen"]["id"] == want and not _tiles(b) & FULL
    tiles = _get(playroom, "/v1/wall/data")["tiles"]
    assert tiles and not any("couldn't read" in str(t.get("line")) for t in tiles.values()), tiles


def test_a_shared_tablet_names_both_children(playroom, hub, people):
    theo, robin = people["theo"]["id"], playroom.robin["id"]
    hub.smart.chores = {theo: {"items": [{"id": "c-1", "title": "Feed the fish", "done": True, "waiting": False}]},
                        robin: {"items": [{"id": "c-2", "title": "Tidy up", "done": False, "waiting": False}]}}
    hub.home.calendar = [{"title": "Swimming", "who": "Theo", "start": "2026-12-09T17:00:00-05:00"},
                         {"title": "Piano", "who": "Robin", "start": "2026-12-09T16:30:00-05:00"},
                         {"title": "Movie night", "who": "Everyone", "start": "2026-12-09T18:00:00-05:00"},
                         {"title": "Wrap the presents", "who": "Avery", "all_day": True}]
    assert {(i["title"], i["who"]) for i in _tile(playroom, "chores")["items"]} == {
        ("Feed the fish", "Theo"), ("Tidy up", "Robin")}
    names = [r["name"] for r in _tile(playroom, "my_day")["card"]["rows"]]
    assert [n for n in names if n in ("Piano", "Swimming", "Movie night")] == ["Piano", "Swimming", "Movie night"]
    assert "Robin's bedtime" in names and "Theo's bedtime" in names and "Wrap the presents" not in names
    assert [(r["name"], r["value"]) for r in _tile(playroom, "kid_stars")["card"]["rows"]] == [
        ("Robin", "None yet"), ("Theo", "1 today")]
    r = playroom.client.get("/v1/wall/page?ref=kid_stars:", headers=playroom.h)
    assert r.status_code == 200 and [x["title"] for x in r.json()["sections"]] == ["Robin", "Theo"], r.text


def test_the_page_offers_all_the_kids_together(playroom, hub, people, home_client, monkeypatch):
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch))
    csrf = _sign_in(people, home_client)
    page = home_client.get("/admin/wall").text
    assert "Kids' version for" in page and "All the kids together" in page
    for who, role in (("everyone", "tablet"), ("kids", "child")):
        home_client.post("/admin/wall/who", follow_redirects=False,
                         data={"csrf": csrf, "device": playroom.device_id, "who": who})
        assert hub.subject_for(hub.db.device(playroom.device_id), True).role == role


def test_the_tablet_never_says_the_child_is_home(theo, hub, monkeypatch):
    seen = []
    monkeypatch.setattr(hub.household.wifi, "saw_at_home", lambda *a, **k: seen.append(a))
    _get(theo)
    assert not seen


# ---------------------------------------------------------------- screens

def test_every_kids_screen_holds_only_what_a_child_may_see():
    kids = {k: v for k, v in STARTERS.items() if is_kids(v)}
    assert set(kids) == {"kid_day", "little_day", "play_day", "kid_morning", "kid_bedtime", "kid_night"}
    for sid, sc in kids.items():
        assert not _tiles({"screen": sc}) & FULL, sid


@pytest.mark.parametrize("when,want", [
    ("2026-12-09T07:10:00", "kid_morning"), ("2026-12-09T09:00:00", "kid_day"), ("2026-12-12T07:10:00", "kid_day"),
    ("2026-12-09T20:05:00", "kid_bedtime"), ("2026-12-09T20:30:00", "kid_night"), ("2026-12-09T06:59:00", "kid_night")])
def test_the_screen_follows_the_childs_own_day(theo, hub, monkeypatch, when, want):
    monkeypatch.setattr(hub.housemode, "wall_for", lambda *a, **k: pytest.fail("the house's moments are not for here"))
    _at(hub, monkeypatch, when)
    b = _get(theo)
    assert b["screen"]["id"] == want and not {"moment", "home_screen", "kids"} & set(b["screen"]) and "picked" not in b
    assert not _tiles(b) & FULL
    tiles = _get(theo, "/v1/wall/data")["tiles"]
    assert tiles and not any("couldn't read" in str(t.get("line")) for t in tiles.values()), tiles
    if want == "kid_night":
        assert b["screen"]["night"] == {"from": "20:30", "to": "07:00", "brightness": 0.04}
        # Asking for the day's screen by name doesn't get around bedtime.
        assert _get(theo, "/v1/wall/screen?id=kid_day")["screen"]["id"] == "kid_night"


def test_more_time_from_a_parent_keeps_the_evening_screen(theo, hub, people, monkeypatch):
    now = datetime.now(hub.policy.tz)
    monkeypatch.setattr(hub.policy, "now", lambda: now)
    m = now.hour * 60 + now.minute
    before = (m - 5) % 1440
    hub.household.set_bedtime(people["theo"]["id"], time_=f"{before // 60:02d}:{before % 60:02d}",
                              wake=f"{(m + 60) % 1440 // 60:02d}:{(m + 60) % 60:02d}", enabled=True)
    hub.household.extend_bedtime(people["theo"]["id"], 15)
    assert _get(theo)["screen"]["id"] == "kid_bedtime"


def test_a_little_one_gets_larger_words(theo, hub, people):
    big = _get(theo)["theme"]["type"]["scale"]
    hub.db.update("people", "id", people["theo"]["id"], {"ui_style": "little"})
    b = _get(theo)
    assert b["screen"]["id"] == "little_day" and b["theme"]["type"]["scale"] > big


def test_no_shared_room_is_offered_a_kids_screen(theo, hub, home_client, monkeypatch):
    kitchen = _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")
    hub.wall.save_screen("kid_day", {"layout": [{"tile": "clock", "x": 0, "y": 0, "w": 4, "h": 2}]})
    offered = []
    monkeypatch.setattr(hub.housemode, "wall_for", lambda room, screens, own=None: offered.extend(screens))
    _get(kitchen)
    assert offered and not [x["id"] for x in offered if x["id"].startswith(("kid_", "little_"))]
    # The saved day screen still shows in the child's room.
    assert {t["tile"] for t in _get(theo)["screen"]["layout"]} == {"clock"}


def test_a_changed_moment_reaches_the_tablet_once(theo, hub, monkeypatch):
    told = []
    monkeypatch.setattr(hub.bus, "publish", lambda ev, **k: told.append(ev["type"]))
    hub.wall_kids.tick()
    hub.wall_kids.tick()
    assert "wall_screen" not in told
    _at(hub, monkeypatch, "2026-12-09T20:30:00")
    hub.wall_kids.tick()
    hub.wall_kids.tick()
    assert told.count("wall_screen") == 1


# ---------------------------------------------------------------- tiles

def _tile(ph, kind):
    return next(v for k, v in _get(ph, "/v1/wall/data")["tiles"].items() if k.startswith(kind + "@"))


def test_the_child_ticks_their_own_list_and_nobody_elses(theo, hub, people, monkeypatch):
    robin = hub.db.add_person("Robin", "child")
    hub.smart.chores = {k: {"items": [{"id": f"c-{n}", "title": f"{n} chore", "done": False, "waiting": False}]}
                        for k, n in ((people["theo"]["id"], "mine"), (robin["id"], "theirs"))}
    assert [i["title"] for i in _tile(theo, "chores")["items"]] == ["mine chore"]
    _at(hub, monkeypatch, "2026-12-09T07:10:00")
    steps = _tile(theo, "chores")
    assert steps["title"] == "Theo" and len(steps["items"]) == 5

    def tick(**body):
        return theo.client.post("/v1/wall/tick", headers=theo.h, json=body).status_code

    first = steps["items"][0]
    assert tick(**{k: first[k] for k in ("kind", "id", "person", "list")}, done=True) == 200
    assert _tile(theo, "chores")["line"] == "4 to go"
    assert tick(kind="step", id="Teeth", person=robin["id"], list="get_ready") == 404
    assert tick(kind="chore", id="c-theirs", person=robin["id"]) == 404
    assert tick(kind="shopping", id="abc") == 403
    phone = people["phones"]["Theo"]
    assert phone.client.post("/v1/wall/tick", headers=phone.h, json={
        "kind": "step", "id": "Teeth", "person": people["theo"]["id"]}).status_code == 403


def test_my_lights_are_one_tap_each_and_stay_in_the_room(theo, hub, monkeypatch):
    _light(hub, "overhead", state="on", brightness=255)
    lamp = _light(hub, "bed_lamp")
    _light(hub, "kitchen_main", area="kitchen")
    tile = _tile(theo, "my_lights")
    card = tile["card"]
    assert (tile["line"] or card.get("big")) == "On" and [b["title"] for b in card["buttons"]] == ["On", "Night", "Off"]
    assert not any("confirm" in b for b in card["buttons"])
    night = {x["target"]: x["params"] for x in card["buttons"][1]["params"]["steps"]}
    assert night.pop(lamp) == {"on": True, "brightness": 5} and "light.overhead" in night
    assert all(p == {"on": False} for p in night.values()) and "light.kitchen_main" not in night
    done = []

    async def call(dom, svc, data, **k):
        done.append((svc, data["entity_id"]))
        return True

    monkeypatch.setattr(hub.actions, "_call", call)
    r = theo.client.post("/v1/actions", headers=theo.h, json={k: card["buttons"][1][k] for k in ("action", "target",
                                                                                              "params")})
    assert r.status_code == 200 and {x[0] for x in done} == {"turn_off", "turn_on"}, r.text


def test_the_night_screen_says_when_to_get_up(theo, hub, monkeypatch):
    _at(hub, monkeypatch, "2026-12-09T05:50:00")
    card = _tile(theo, "sleep")["card"]
    assert card["icon"] == "🌙" and "7" in card["sub"]


def test_my_day_leaves_out_what_is_for_somebody_else(theo, hub):
    hub.home.calendar = [{"title": "Swimming", "who": "Theo", "start": "2026-12-09T17:00:00-05:00"},
                         {"title": "Wrap the presents", "who": "Avery", "all_day": True},
                         {"title": "Dentist", "who": "Theo", "start": "2026-12-09T09:00:00-05:00"}]
    names = [r["name"] for r in _tile(theo, "my_day")["card"]["rows"]]
    assert "Swimming" in names and "Bedtime" in names and "School tomorrow" in names
    assert "Wrap the presents" not in names and "Dentist" not in names


def test_my_lights_on_a_low_tile_say_it_beside_the_title(theo, hub):
    _light(hub, "overhead", state="on", brightness=255)
    s = hub.subject_for(hub.db.device(theo.device_id), True)
    low = hub.wall_tiles.cards.my_lights(s, {"h": 2})
    assert low["line"] == "On" and "big" not in low["card"] and len(low["card"]["buttons"]) == 3
    assert hub.wall_tiles.cards.my_lights(s, {"h": 3})["card"]["big"] == "On"


def test_the_school_bus_is_only_there_on_a_school_day(theo, hub, monkeypatch):
    hub.home.calendar = [{"title": t, "who": "Theo", "start": "2026-12-09T17:00:00-05:00"}
                         for t in ("Afternoon bus home", "Bus trip to the zoo")]

    def names():
        s = hub.subject_for(hub.db.device(theo.device_id), True)
        return {r["name"] for r in hub.wall_tiles.cards.my_day(s, {})["card"]["rows"]}

    assert {"Afternoon bus home", "Bus trip to the zoo"} <= names()
    monkeypatch.setattr(hub.housemode, "school_day", lambda d: (False, "Winter break"))
    assert "Afternoon bus home" not in names() and "Bus trip to the zoo" in names()


@pytest.mark.parametrize("title,bus", [
    ("Morning bus", True), ("Afternoon bus home", True), ("School bus", True), ("🚌 Bus", True), ("Bus pickup", True),
    ("Bus to school", True), ("Bus trip to the zoo", False), ("Bus tour", False), ("Business", False)])
def test_what_counts_as_the_school_bus(title, bus):
    assert wallkids.is_school_bus({"title": title}) is bus


def test_calling_a_grown_up_reaches_them_once(theo, hub, people, monkeypatch):
    sent = []

    async def send(**k):
        sent.append(k)
        return ["n1"]

    monkeypatch.setattr(hub.notify, "send", send)
    call = _tile(theo, "call_grownup")["card"]["buttons"][0]
    body = {k: call[k] for k in ("action", "target", "params")}
    for _ in range(2):
        assert theo.client.post("/v1/actions", headers=theo.h, json=body).status_code == 200
    assert len(sent) == 1 and sent[0]["title"].startswith("Theo") and sent[0]["roles"] == ("admin", "adult")
    assert _tile(theo, "call_grownup")["card"]["big"] == "You asked"
    phone = people["phones"]["Theo"]
    assert phone.client.post("/v1/actions", headers=phone.h, json=body).status_code == 403


@pytest.mark.parametrize("when", ["2026-12-09T20:10:00", "2026-12-10T02:00:00"])
def test_a_call_at_bedtime_or_in_the_night_still_buzzes_the_phones(theo, hub, people, monkeypatch, when):
    _at(hub, monkeypatch, when)
    buzzed = []

    async def push(person_id, title, body, **k):
        buzzed.append((person_id, k.get("interruption")))

    monkeypatch.setattr(hub.notify, "_push_person", push)
    r = theo.client.post("/v1/actions", headers=theo.h, json={"action": "grownup.call", "params": {}})
    assert r.status_code == 200 and sorted(buzzed) == sorted(
        [(people["dylan"]["id"], "time-sensitive"), (people["avery"]["id"], "time-sensitive")])


def test_a_call_nobody_got_says_so_and_can_be_tried_again(theo, hub, monkeypatch):
    async def send(**k):
        return []

    monkeypatch.setattr(hub.notify, "send", send)
    r = theo.client.post("/v1/actions", headers=theo.h, json={"action": "grownup.call", "params": {}})
    assert "Go and find" in r.json()["message"]
    assert _tile(theo, "call_grownup")["card"]["buttons"]


# ---------------------------------------------------------------- the page

def test_the_page_says_whose_tablet_it_is_and_changes_it(theo, hub, people, home_client, monkeypatch):
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch))
    csrf = _sign_in(people, home_client)
    page = home_client.get("/admin/wall").text
    assert "Kids' version for Theo" in page and "Who it is for" in page

    def who(value):
        r = home_client.post("/admin/wall/who", follow_redirects=False,
                             data={"csrf": csrf, "device": theo.device_id, "who": value})
        assert r.status_code == 303
        return r.headers["location"]

    assert "everyone" in who("everyone")
    s = hub.subject_for(hub.db.device(theo.device_id), True)
    assert s.role == "tablet" and hub.policy.has(s, "doors")
    assert "full control" in re.sub(r"\s+", " ", home_client.get("/admin/wall").text)
    who("")
    assert hub.subject_for(hub.db.device(theo.device_id), True).role == "child"
    assert "one%20of%20the%20children" in who("nobody")


def test_a_sleeping_child_is_only_lit_up_by_an_alarm(theo, hub, monkeypatch):
    monkeypatch.setattr(hub.home, "appliances", lambda: [
        {"name": "Washer", "type": "washer", "available": True, "status": "Finished"}])
    hub.home_alerts.set_settings({"kids": True})
    hub.home_alerts.note_doorbell("event.front_door", "front_door")
    got = _get(theo, "/v1/wall/now")
    assert got["alert"]["kind"] == "doorbell" and got["light"], "by day, once a grown-up switched it on for kids"
    _at(hub, monkeypatch, "2026-12-10T02:00:00")
    assert _get(theo, "/v1/wall/now") == {"alert": None, "light": None}
    hub.home.states["binary_sensor.sink_leak"] = {"state": "on", "attributes": {
        "device_class": "moisture", "friendly_name": "Kitchen sink"}}
    monkeypatch.setattr(hub.alerts, "hazards", lambda: ["binary_sensor.sink_leak"])
    assert _get(theo, "/v1/wall/now")["light"]["pulse"] is True


def test_the_watch_page_is_not_on_a_childs_tablet(theo):
    _get(theo, "/v1/wall/media", 403)


def test_the_bedtime_tile_is_never_blank(theo, hub, monkeypatch):
    tile = {"tile": "countdown", "params": {"target": "my_bedtime"}}
    s = hub.subject_for(hub.db.device(theo.device_id), True)
    _at(hub, monkeypatch, "2026-12-09T20:10:00")
    assert hub.wall_tiles.countdown(s, tile)["at"]
    _at(hub, monkeypatch, "2026-12-09T21:10:00")
    assert hub.wall_tiles.countdown(s, tile) == {"title": "Bedtime", "line": "Time to sleep"}


def test_the_house_line_opens_the_3d_house_for_the_grown_ups_only(theo, hub, home_client):
    ways = [{"tile": "summary", "x": 0, "y": 0, "w": 4, "h": 1}, {"tile": "house_3d", "x": 0, "y": 1, "w": 4, "h": 2}]
    hub.wall.save_screen("kid_day", {"layout": ways})
    kid = _get(theo)
    assert kid["screen"]["id"] == "kid_day" and "map" not in kid["opens"]
    assert not [t for t in kid["screen"]["layout"] if t.get("open")]
    hub.wall.save_screen("kitchen", {"room": "Kitchen", "layout": ways})
    kitchen = _get(_tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall"))
    assert "map" in kitchen["opens"]
    assert [t.get("open") for t in kitchen["screen"]["layout"]] == ["map:", "map:"]


@pytest.mark.parametrize("title,up,bed", [
    ("Wake up", True, False), ("Theo wake-up time", True, False), ("Get up for school", True, False),
    ("Theo's bedtime", False, True), ("Bed time", False, True), ("Bedtime story hour", False, False),
    ("Bed delivery", False, False), ("Wake up call with the bank", False, False)])
def test_what_every_day_has(title, up, bed):
    assert (wallkids.is_wake_up({"title": title}, ["Theo Example"]),
            wallkids.is_bedtime({"title": title}, ["Theo Example"])) == (up, bed)
