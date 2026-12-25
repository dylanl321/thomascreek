"""The family's pages, kitchen timers and notes on the wall tablets (hub/wallfamily.py, walltimers.py, wallnotes.py)."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime

import pytest

from hub.adapters.base import Unreachable
from hub.wallfamily import FamilyError, columns, lanes, step_timers
from hub.wallpages import check

from .test_wall_screens import _tablet

NOW = "2026-12-23T15:30:00"  # a Wednesday


def _event(day, title, a=None, b=None, who=None, key=None, **more):
    return {"id": f"{key or title.lower()}-{day}@family-command-center", "title": title,
            "start": f"{day}T{a}:00" if a else day, "end": f"{day}T{b}:00" if b else None, "who": who,
            "all_day": a is None, "location": None, **more}


EVENTS = [
    _event("2026-12-23", "Pajama day"),
    _event("2026-12-23", "Dentist", "09:00", "09:30", "Avery", description="Ask about the bill"),
    _event("2026-12-23", "Swim", "16:00", "17:00", "Theo"),
    _event("2026-12-23", "Call Grandma", "16:30", "17:30", "Whole family"),
    _event("2026-12-23", "Pack bags", "17:00", "17:30", "Dylan, Theo"),
    _event("2026-12-25", "Early present", "05:30", "06:00"),
    _event("2026-12-30", "Swim", "16:00", "17:00", "Theo"),
]
CHORES = {"points": 12, "streak": 3, "items": [
    {"id": "room", "title": "Tidy bedroom", "icon": "🧸", "done": False, "waiting": False, "points": 2},
    {"id": "table", "title": "Clear the table", "done": False, "waiting": True, "points": 1},
    {"id": "teeth", "title": "Brush teeth", "done": False, "waiting": False, "locked": True}]}
RECIPE = {"id": "r1", "title": "Chili", "servings": "6", "total_time": "1 hour", "image_url": "/v1/meals/image/r1",
          "ingredients": ["2 onions", "1 can beans"],
          "steps": ["Brown the meat.", "Simmer 20 to 25 minutes, then rest for 5 minutes."]}


@pytest.fixture
def tablet(hub, home_client, people, monkeypatch):
    hub.config.hub.dry_run = False
    monkeypatch.setattr(hub.policy, "now", lambda: datetime.fromisoformat(NOW).replace(tzinfo=hub.policy.tz))
    asked = hub.asked = []

    async def calendar(days, tz):
        asked.append(days)
        return {"events": EVENTS}

    async def week():
        return [{"date": "2026-12-23", "meal": "dinner", "title": "Chili", "slug": "chili", "total_time": "1 hour",
                 "image_url": "/v1/meals/image/r1"}, {"date": "2026-12-24", "meal": "dinner", "title": "Leftovers"}]

    async def recipe(slug):
        return RECIPE

    async def shopping():
        return [{"id": "l1", "name": "Groceries", "items": [
            {"id": "a", "text": "Eggs", "done": True}, {"id": "b", "text": "Milk", "done": False}]}]

    async def nothing():
        raise Unreachable("away")

    for cfg, url in ((hub.config.family_board, "http://fcc.test"), (hub.config.mealie, "http://mealie.test")):
        cfg.enabled, cfg.url = True, url
    monkeypatch.setattr(hub.family_board, "calendar", calendar)
    monkeypatch.setattr(hub.mealie, "week", week)
    monkeypatch.setattr(hub.mealie, "recipe", recipe)
    monkeypatch.setattr(hub.mealie, "shopping", shopping)
    monkeypatch.setattr(hub.forecasts, "home", nothing)
    hub.smart.chores[people["theo"]["id"]] = CHORES
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


def _page(hub, ph, kind, id="", tab=None, span=None):
    s = hub.subject_for(hub.db.device(ph.device_id), True)
    return check(asyncio.run(hub.wall_family.page(s, kind, id, tab, span)))


def _act(ph, action, target=None, **params):
    return ph.client.post("/v1/actions", headers=ph.h, json={"action": action, "target": target, "params": params})


# ---------------------------------------------------------------- the calendar

def test_the_week_starts_today_and_puts_overlapping_events_side_by_side(tablet, hub):
    page = _page(hub, tablet, "calendar")
    cal = page["family"]["calendar"]
    assert page["title"] == "December 23 to 29" and [d["number"] for d in cal["days"]] == list(range(23, 30))
    today = cal["days"][0]
    assert today["today"] and today["name"] == "Today" and [e["title"] for e in today["all_day"]] == ["Pajama day"]
    assert [(e["title"], e["lane"], e["lanes"]) for e in today["events"]] == [
        ("Dentist", 0, 1), ("Swim", 0, 2), ("Call Grandma", 1, 2), ("Pack bags", 0, 2)]
    assert (cal["from_hour"], cal["to_hour"], cal["now_min"]) == (5, 21, 15 * 60 + 30)
    assert cal["previous"] is None and cal["next"] == "week:2026-12-30"
    # The same as a plain list, for an app without the drawing.
    assert [s["title"] for s in page["sections"]] == ["Today", "Fri"]
    assert page["sections"][0]["card"]["rows"][1]["open"] == today["events"][0]["ref"]
    assert hub.asked == [8]  # the read the calendar tile keeps anyway


def test_a_day_and_the_ends_of_the_calendar(tablet, hub):
    day = _page(hub, tablet, "calendar", "2026-12-25")
    cal = day["family"]["calendar"]
    assert day["title"] == "Friday, December 25" and cal["view"] == "day" and cal["now_min"] is None
    assert (cal["previous"], cal["next"]) == ("day:2026-12-24", "day:2026-12-26")
    assert _page(hub, tablet, "calendar", span="day:2020-01-01")["title"] == "Today"
    far = _page(hub, tablet, "calendar", span="week:2030-01-01")["family"]["calendar"]
    assert far["next"] is None and far["days"][-1]["date"] == "2027-01-19"
    assert max(hub.asked) <= 31  # the board answers for a month at most
    assert _page(hub, tablet, "calendar", span="nonsense")["title"] == "December 23 to 29"


def test_each_person_keeps_one_colour(tablet, hub):
    days = _page(hub, tablet, "calendar")["family"]["calendar"]["days"]
    by = {e["title"]: e for e in days[0]["events"]}
    assert by["Swim"]["color"] == by["Swim"]["who"][0]["color"] == by["Pack bags"]["who"][1]["color"]
    assert by["Call Grandma"]["who"] == [] and by["Swim"]["color"] != by["Dentist"]["color"]


def test_an_event_says_when_who_and_what_else_but_never_its_notes(tablet, hub):
    swim = next(e for e in EVENTS if e["title"] == "Swim")["id"]
    page = _page(hub, tablet, "event", swim)
    rows = page["sections"][0]["card"]["rows"]
    assert page["title"] == "Swim" and page["sub"] == "Today"
    assert (rows[0]["name"], rows[0]["sub"], rows[1]["name"]) == ("4 pm to 5 pm", "In 30 min", "Theo")
    assert page["sections"][1]["title"] == "And again"
    assert [r["name"] for r in page["sections"][2]["card"]["rows"]] == ["Pajama day", "Dentist", "Call Grandma",
                                                                       "Pack bags"]
    # The board keeps an entry's notes on its admin page, so a wall anyone reads doesn't show them.
    assert "bill" not in json.dumps(_page(hub, tablet, "event", EVENTS[1]["id"]))
    with pytest.raises(FamilyError) as gone:
        _page(hub, tablet, "event", "nope")
    assert gone.value.status == 404


def test_a_trip_kept_from_the_children_never_shows(tablet, hub):
    hub.config.trek.enabled, hub.config.trek.url = True, "http://trek.test"
    trip = {"start_date": "2026-12-22", "end_date": "2026-12-24", "status": "now"}
    hub.smart.trips = [{"id": 1, "title": "Cabin", **trip}, {"id": 2, "title": "Surprise", **trip}]
    hub.config.trek.hidden_from_children = [2]
    text = json.dumps(_page(hub, tablet, "calendar"))
    assert text.count("Cabin") == 4 and "Surprise" not in text  # two days, in both shapes


def test_an_entry_that_begins_with_a_familys_name_is_theirs(hub, people):
    fam = hub.wall_family
    known = fam._people()

    def who(title, named=None):
        return [w["name"] for w in fam._event(_event("2026-12-23", title, "09:00", "10:00", named), known)["who"]]

    assert who("Theo Developmental Swim (5-7)") == ["Theo"] and who("Theo's recital") == ["Theo"]
    assert who("Theo swims", "Avery") == ["Avery"], "the board's own word comes first"
    assert who("Theology class") == [] and who("Dentist") == []


def test_a_day_has_a_column_for_each_who_has_something_on():
    ann, ben = {"name": "Ann", "color": "#111111"}, {"name": "Ben", "color": "#222222"}
    got = columns([{"title": "Swim", "who": [ann], "color": "#111111", "from_min": 540, "to_min": 600},
                   {"title": "Party", "who": [ann, ben], "color": "#000000", "from_min": 570, "to_min": 660},
                   {"title": "Dinner", "who": [], "color": "#000000", "from_min": 1080, "to_min": 1140}])
    assert [(c["name"], [(e["title"], e["lane"], e["lanes"]) for e in c["events"]]) for c in got] == [
        ("Everyone", [("Dinner", 0, 1)]), ("Ann", [("Swim", 0, 2), ("Party", 1, 2)]), ("Ben", [("Party", 0, 1)])]


def test_lanes_start_over_after_a_gap():
    rows = [{"from_min": a, "to_min": b} for a, b in ((0, 60), (30, 90), (30, 45), (90, 120))]
    lanes(rows)
    assert [(r["lane"], r["lanes"]) for r in rows] == [(0, 3), (1, 3), (2, 3), (0, 1)]


# ---------------------------------------------------------------- chores, dinner, shopping

def test_chores_and_a_childs_page_tick_like_the_tile(tablet, hub, people):
    page = _page(hub, tablet, "family", tab="chores")
    rows = page["sections"][0]["card"]["rows"]
    assert page["tab"] == "chores" and page["sections"][0]["title"] == "Theo · 2 to go"
    assert [(r["name"], r["done"], bool(r["tick"])) for r in rows] == [
        ("Tidy bedroom", False, True), ("Brush teeth", False, False), ("Clear the table", True, False)]
    done = []

    async def chore_done(item, person, day=None):
        done.append(item)
    hub.family_board.chore_done = chore_done
    hub.db.update("people", "id", people["theo"]["id"], {"family_board_id": "theo"})
    r = tablet.client.post("/v1/wall/tick", headers=tablet.h, json={**rows[0]["tick"], "done": True})
    assert r.status_code == 200 and done == ["room"]
    CHORES["items"][0]["done"] = False
    theo = _page(hub, tablet, "person", people["theo"]["id"])
    assert theo["title"] == "Theo" and theo["sections"][0]["card"]["rows"][0]["name"] == "12 points"
    assert [r["name"] for r in theo["sections"][2]["card"]["rows"]] == ["Swim", "Pack bags", "Swim"]


def test_a_recipe_stays_up_and_offers_a_timer_for_each_time_in_a_step(tablet, hub):
    dinner = _page(hub, tablet, "meals")
    assert dinner["sections"][0]["picture"]["path"] == "/v1/meals/image/r1"
    row = dinner["sections"][1]["card"]["rows"][0]
    assert row["open"] == "recipe:chili" and "open" not in dinner["sections"][1]["card"]["rows"][1]
    page = _page(hub, tablet, "recipe", "chili")
    cook = page["family"]["recipe"]
    assert page["hold_s"] == 1800 and [len(x["timers"]) for x in cook["steps"]] == [0, 2]
    timer = cook["steps"][1]["timers"][0]
    assert timer["title"] == "Start 20 min"
    assert _act(tablet, timer["action"], timer["target"], **timer["params"]).json()["message"] == "Chili: 20 min"
    with pytest.raises(FamilyError):
        _page(hub, tablet, "recipe", "../users")


@pytest.mark.parametrize("text,want", [
    ("Bake 45-50 minutes", [2700]), ("Cook for 1 hour 30 minutes", [5400]), ("Rest 1½ hours", [5400]),
    ("Whisk 30 seconds", [30]), ("Heat oven to 350°F", []), ("Stir 5 min, wait 5 min", [300]),
    ("Use a 10-minute timer", [600]), ("Freeze 2 days", [])])
def test_times_in_a_step(text, want):
    assert step_timers(text) == want


def test_a_recipes_things_go_on_the_list_after_a_second_tap(tablet, hub, monkeypatch):
    added = []

    async def first_list():
        return "l1"

    async def add(list_id, recipe_id):
        added.append((list_id, recipe_id))
    monkeypatch.setattr(hub.mealie, "first_list", first_list)
    monkeypatch.setattr(hub.mealie, "add_recipe_to_list", add)
    button = _page(hub, tablet, "recipe", "chili")["sections"][1]["card"]["buttons"][0]
    assert button["confirm"] == "Tap again to add 2 things"
    assert _act(tablet, button["action"], button["target"]).json()["message"] == "Added 2 things to the list"
    assert added == [("l1", "r1")]


def test_the_shopping_list_keeps_what_was_ticked_at_the_end(tablet, hub):
    sec = _page(hub, tablet, "shopping")["sections"][0]
    assert sec["line"] == "1 to get" and [(r["name"], r["done"]) for r in sec["card"]["rows"]] == [
        ("Milk", False), ("Eggs", True)]


def test_a_service_that_is_away_leaves_its_own_line(tablet, hub, monkeypatch):
    async def away(*_a):
        raise Unreachable("away")
    monkeypatch.setattr(hub.family_board, "calendar", away)
    today = _page(hub, tablet, "family")
    assert "didn't answer" in today["sections"][0]["line"] and today["sections"][1]["title"] == "Dinner"
    with pytest.raises(FamilyError) as gone:
        _page(hub, tablet, "calendar")
    assert gone.value.status == 503
    monkeypatch.setattr(hub.mealie, "week", away)
    monkeypatch.setattr(hub.mealie, "shopping", away)
    hub.__dict__.pop("_kept_answers")
    assert all("didn't answer" in s["line"] for s in _page(hub, tablet, "family", tab="food")["sections"])


def test_today_leads_with_what_is_still_to_come(tablet, hub):
    page = _page(hub, tablet, "family")
    assert [r["name"] for r in page["sections"][0]["card"]["rows"]] == ["Pajama day", "Swim", "Call Grandma",
                                                                       "Pack bags"]
    assert [t["id"] for t in page["tabs"]] == ["today", "calendar", "chores", "food", "notes"]
    assert _page(hub, tablet, "family", "chores")["tab"] == "chores"


def test_today_as_data_has_what_is_still_to_come_and_when_to_start_dinner(tablet, hub):
    hub.config.smart.dinner_time = "18:15"
    today = _page(hub, tablet, "family", tab="today")["family"]["today"]
    assert [e["title"] for e in today["events"]] == ["Swim", "Call Grandma", "Pack bags", "Pajama day"]
    assert today["dinner"] == {"title": "Chili", "line": "1 hour", "image": "/v1/meals/image/r1",
                               "start": "Start at 5:15 pm", "open": "recipe:chili"}
    assert today["line"] is None and today["dinner_line"] is None and today["notes"] == []
    assert "Ask about the bill" not in str(today)


def test_no_time_to_start_once_it_has_passed(tablet, hub):
    hub.config.smart.dinner_time = "16:00"
    assert "start" not in _page(hub, tablet, "family", tab="today")["family"]["today"]["dinner"]


def test_today_says_why_a_part_is_missing(tablet, hub, monkeypatch):
    async def away():
        raise Unreachable("away")

    monkeypatch.setattr(hub.mealie, "week", away)
    today = _page(hub, tablet, "family", tab="today")["family"]["today"]
    assert today["dinner"] is None and today["dinner_line"] and today["events"]


def test_one_day_comes_with_the_seven_it_lies_among(tablet, hub):
    week = _page(hub, tablet, "calendar", "2026-12-31")["family"]["calendar"]["week"]
    assert [d["number"] for d in week] == [30, 31, 1, 2, 3, 4, 5]
    assert [d["range"] for d in week if d["on"]] == ["day:2026-12-31"] and not any(d["today"] for d in week)
    assert "week" not in _page(hub, tablet, "calendar")["family"]["calendar"]


def test_chores_dinners_shopping_and_timers_as_data(tablet, hub, people):
    board = _page(hub, tablet, "family", tab="chores")["family"]["chores"][0]
    assert board["line"] == "2 to go" and [i["done"] for i in board["items"]] == [False, False, True]
    assert board["items"][0]["tick"]["kind"] == "chore"
    own = _page(hub, tablet, "person", people["theo"]["id"])["family"]["person"]
    assert own["chores"]["line"] == "2 to go" and [d["number"] for d in own["days"]] == [23, 30]
    food = _page(hub, tablet, "family", tab="food")["family"]
    assert [d["meals"][0]["title"] if d["meals"] else None for d in food["meals"]["days"]] == [
        "Chili", "Leftovers", None, None, None, None, None]
    assert food["meals"]["days"][0]["meals"][0]["open"] == "recipe:chili"
    assert [i["name"] for i in food["shopping"]["shown"][0]["items"]] == ["Milk", "Eggs"]
    assert _act(tablet, "timer.start", seconds=600, title="Rice").status_code == 200
    timers = _page(hub, tablet, "timers")["family"]["timers"]
    assert [t["title"] for t in timers["running"]] == ["Rice"] and 10 in timers["quick_min"]


def test_the_tablet_opens_the_pages_from_its_tiles(tablet, hub, people):
    def get(ph, ref, **more):
        return ph.client.get("/v1/wall/page", headers=ph.h, params={"ref": ref, **more})
    r = get(tablet, "family:", tab="calendar", range="day:2026-12-25")
    assert r.status_code == 200 and r.json()["family"]["calendar"]["view"] == "day"
    gone = get(tablet, "event:nope")
    assert gone.status_code == 404 and gone.json()["message"] == "That is no longer on the calendar"
    assert get(people["phones"]["Theo"], "shopping:").status_code == 403
    assert get(people["phones"]["Theo"], "notes:").status_code == 200  # a child may read and leave notes


def test_the_pages_are_not_for_a_child(tablet, hub, people):
    for kind in ("family", "calendar", "shopping", "timers"):
        with pytest.raises(FamilyError) as no:
            _page(hub, people["phones"]["Theo"], kind)
        assert no.value.status == 403


# ---------------------------------------------------------------- timers

def test_a_timer_shows_on_every_shared_tablet_and_rings_on_its_own(tablet, hub, home_client, monkeypatch):
    other = _tablet(hub, home_client, "Den Wall Tablet", "android-wall", area="living_room")
    assert _act(tablet, "timer.start", minutes=10, title="Pasta").json()["message"] == "Pasta: 10 min"

    def seen(ph):
        return ph.client.get("/v1/wall/now", headers=ph.h).json().get("timers", [])
    (mine,), (theirs,) = seen(tablet), seen(other)
    assert mine["here"] and not theirs["here"] and 595 <= mine["left_s"] <= 600 and mine["state"] == "running"
    clock = time.time() + 601
    monkeypatch.setattr("hub.walltimers.time.time", lambda: clock)
    assert hub.wall_timers.view(hub.subject_for(hub.db.device(other.device_id), True))[0]["state"] == "ringing"
    assert _act(other, "timer.more", mine["id"], minutes=1).status_code == 200
    assert hub.wall_timers.view(hub.subject_for(hub.db.device(other.device_id), True))[0]["left_s"] == 60
    monkeypatch.setattr("hub.walltimers.time.time", lambda: clock + 60 + 301)
    assert hub.wall_timers.view(hub.subject_for(hub.db.device(other.device_id), True)) == []


def test_a_timer_waits_goes_on_and_stops(tablet, hub):
    _act(tablet, "timer.start", minutes=5)
    s = hub.subject_for(hub.db.device(tablet.device_id), True)
    tid = hub.wall_timers.view(s)[0]["id"]
    _act(tablet, "timer.pause", tid, on=True)
    t = hub.wall_timers.view(s)[0]
    assert t["state"] == "paused" and t["at"] is None and t["title"] == "5 min timer"
    assert "Go on" in json.dumps(hub.wall_timers.card(s))
    _act(tablet, "timer.pause", tid, on=False)
    assert hub.wall_timers.view(s)[0]["state"] == "running"
    assert _act(tablet, "timer.stop", tid).status_code == 200 and hub.wall_timers.view(s) == []
    assert _act(tablet, "timer.stop", tid).status_code == 200  # stopped at another tablet a moment ago
    assert _act(tablet, "timer.more", tid, minutes=1).status_code == 404


def test_a_finger_that_lands_twice_starts_one_timer(tablet, hub, monkeypatch):
    s, now = hub.subject_for(hub.db.device(tablet.device_id), True), time.time()
    for after, running in ((0, 1), (0.4, 1), (5, 2)):  # a second one of the same length is fine a moment later
        monkeypatch.setattr("hub.walltimers.time.time", lambda at=now + after: at)
        assert _act(tablet, "timer.start", minutes=5).status_code == 200
        assert len(hub.wall_timers.view(s)) == running


def test_timers_refuse_nonsense_and_children(tablet, hub, people):
    for params in ({}, {"minutes": 0}, {"minutes": 9999}, {"minutes": True}, {"minutes": 5, "sound": "x"}):
        assert _act(tablet, "timer.start", **params).status_code == 400
    assert _act(people["phones"]["Theo"], "timer.start", minutes=5).status_code == 403
    for n in range(8):
        assert _act(tablet, "timer.start", minutes=5 + n).status_code == 200
    r = _act(tablet, "timer.start", minutes=20)
    assert r.status_code == 409 and "Stop one first" in r.json()["message"]


# ---------------------------------------------------------------- notes

def _leave(ph, **body):
    return ph.client.post("/v1/wall/notes", headers=ph.h, json=body)


def _up(ph):
    return ph.client.get("/v1/wall/notes", headers=ph.h).json()["items"]


def test_a_note_is_signed_on_a_shared_tablet_and_by_yourself_on_your_own(tablet, hub, people):
    theo, avery = people["phones"]["Theo"], people["phones"]["Avery"]
    got = tablet.client.get("/v1/wall/notes", headers=tablet.h).json()
    assert {w["name"] for w in got["writers"]} == {"Dylan", "Avery", "Theo"} and got["items"] == []
    ink = [[0, 0, 500, 400], [2000, 2000]]
    drawn = _leave(tablet, ink=ink, person=people["theo"]["id"], color="sky").json()["note"]
    assert drawn["by"] == "Theo" and drawn["ink"] == [[0, 0, 500, 400], [1000, 750]] and drawn["text"] is None
    assert _leave(theo, text="Good night", person=people["avery"]["id"]).json()["note"]["by"] == "Theo"
    assert [w["name"] for w in avery.client.get("/v1/wall/notes", headers=avery.h).json()["writers"]] == ["Avery"]
    assert len(_up(tablet)) == 2
    log = hub.db.all("SELECT * FROM activity WHERE action='wall.note'")
    assert len(log) == 2 and "Good night" not in json.dumps(log, default=str)


def test_a_note_taken_down_can_be_put_back_and_a_child_only_takes_its_own(tablet, hub, people):
    theo = people["phones"]["Theo"]
    nid = _leave(tablet, text="Milk is in the garage fridge").json()["note"]["id"]
    url = f"/v1/wall/notes/{nid}"
    assert _up(theo)[0]["can_take_down"] is False
    assert theo.client.post(url, headers=theo.h, json={"up": False}).status_code == 403
    assert tablet.client.post(url, headers=tablet.h, json={"up": False}).status_code == 200 and _up(tablet) == []
    assert tablet.client.post(url, headers=tablet.h, json={"up": True}).status_code == 200 and len(_up(tablet)) == 1


def test_notes_refuse_what_they_cannot_hold(tablet, hub):
    assert _leave(tablet, text="  ").status_code == 400
    assert _leave(tablet, ink=[[1, 2, 3]]).status_code == 400
    assert _leave(tablet, ink=[[1, 2] * 7000]).status_code == 400
    assert _leave(tablet, text="Hi", color="lava").status_code == 400
    assert _leave(tablet, text="Hi", person="nobody").status_code == 404
    for i in range(24):
        assert _leave(tablet, text=f"Note {i}").status_code == 200
    assert _leave(tablet, text="One more").status_code == 409


def test_a_note_for_tonight_is_gone_tomorrow(tablet, hub, monkeypatch):
    end = datetime.fromisoformat("2026-12-24T00:00:00").replace(tzinfo=hub.policy.tz).timestamp()
    monkeypatch.setattr("hub.wallnotes.time.time", lambda: end - 60)
    _leave(tablet, text="Pizza is on its way", until="tonight")
    assert len(_up(tablet)) == 1
    monkeypatch.setattr("hub.wallnotes.time.time", lambda: end + 60)
    assert _up(tablet) == []
