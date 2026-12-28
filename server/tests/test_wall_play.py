"""What a child does on their own room's tablet: stars, timer, quiz, jokes, light colours, and calling a grown-up."""

import random
import time

import pytest

from hub import wallplay, wallscreens
from hub.wallpages import check
from tests.test_wall_kids import _at, _get, _light, _tile, _tiles, noon, theo  # noqa: F401


def _press(ph, params, code=200):
    r = ph.client.post("/v1/actions", headers=ph.h, json={"action": "kid.play", "params": params})
    assert r.status_code == code, r.text
    return r.json().get("message")


def _buttons(ph, kind):
    return _tile(ph, kind)["card"].get("buttons") or []


def _quiz(hub):
    return next(iter(hub.db.kv_get(wallplay.KV_PLAY).values()))["quiz"]


def test_every_tile_was_decided_for_a_childs_tablet():
    assert not wallscreens.CHILD_TILES & wallscreens.CHILD_NOT
    assert wallscreens.CHILD_TILES | wallscreens.CHILD_NOT == set(wallscreens.TILES), \
        "a new tile goes in CHILD_TILES (a child may have it on the tablet in their room) or CHILD_NOT"


def test_a_tile_that_was_not_decided_stays_off(theo, hub, monkeypatch):  # noqa: F811
    s = hub.subject_for(hub.db.device(theo.device_id), True)
    grid = [{"tile": t, "x": 0, "y": 0, "w": 1, "h": 1} for t in ("clock", "doors", "brand_new")]
    assert [t["tile"] for t in hub.wall._for(s, grid)] == ["clock"]


def test_the_day_screen_has_its_pages(theo, hub):  # noqa: F811
    body = _get(theo)
    assert [p["name"] for p in body["screen"]["pages"]] == ["My jobs", "Fun", "My week", "My room"]
    assert {"kid_quiz", "kid_stars", "kid_timer", "my_week"} <= _tiles(body)


@pytest.mark.parametrize("little", [True, False])
@pytest.mark.parametrize("level", range(1, wallplay.TOP_LEVEL + 1))
def test_every_question_has_one_right_answer_among_three(little, level):
    rng = random.Random(level)
    for _ in range(300):
        q = wallplay.question(little, level, rng)
        assert len(set(q["options"])) == 3 and q["answer"] in q["options"] and min(q["options"]) >= 0
        assert str(q["answer"]) in q["say"]
        if not little:
            a, op, b = q["big"].split()
            assert {"+": int(a) + int(b), "−": int(a) - int(b), "×": int(a) * int(b),
                    "÷": int(a) / int(b)}[op] == q["answer"]


def test_the_quiz_follows_the_child(theo, hub):  # noqa: F811
    for _ in range(wallplay.RIGHT_FOR_MORE):
        assert len(_buttons(theo, "kid_quiz")) == 3
        q = _quiz(hub)
        assert _press(theo, {"do": "answer", "n": q["n"], "pick": q["ask"]["answer"]}).startswith("Yes!")
    q = _quiz(hub)
    assert q["level"] == 2 and "5 in a row" in _tile(theo, "kid_quiz")["line"]
    wrong = [o for o in q["ask"]["options"] if o != q["ask"]["answer"]]
    assert "Try again" in _press(theo, {"do": "answer", "n": q["n"], "pick": wrong[0]})
    assert wrong[0] not in [b["params"]["pick"] for b in _buttons(theo, "kid_quiz")]
    assert q["ask"]["say"] in _press(theo, {"do": "answer", "n": q["n"], "pick": wrong[1]})
    assert _quiz(hub)["level"] == 1 and _quiz(hub)["n"] == q["n"] + 1
    _press(theo, {"do": "answer", "n": q["n"], "pick": wrong[1]})
    assert _quiz(hub)["n"] == q["n"] + 1, "a second tap on the last question is not an answer to this one"


def test_a_timer_counts_down_says_so_and_goes_away(theo, hub, monkeypatch):  # noqa: F811
    assert [b["params"]["id"] for b in _buttons(theo, "kid_timer")] == ["teeth", "tidy", "read", "play"]
    assert "2 minutes" in _press(theo, {"do": "timer", "id": "teeth"})
    card = _tile(theo, "kid_timer")["card"]
    assert card["rows"][0]["at"] and card["buttons"][0]["title"] == "Stop"
    now = time.time()
    monkeypatch.setattr(wallplay.time, "time", lambda: now + 130)
    assert _tile(theo, "kid_timer")["card"]["big"] == "Time's up!"
    monkeypatch.setattr(wallplay.time, "time", lambda: now + 130 + wallplay.TIMER_SAYS_S)
    assert _tile(theo, "kid_timer")["card"].get("big") is None
    _press(theo, {"do": "timer", "id": "nap"})
    assert _tile(theo, "kid_timer")["card"].get("big") is None


def test_a_joke_keeps_its_answer_until_asked(theo):  # noqa: F811
    first = _tile(theo, "kid_joke")
    assert first["card"]["buttons"][0]["title"] == "Tell me!"
    _press(theo, first["card"]["buttons"][0]["params"])
    told = _tile(theo, "kid_joke")
    assert (first["card"]["text"], told["card"]["big"]) in wallplay.JOKES
    _press(theo, told["card"]["buttons"][0]["params"])
    assert _tile(theo, "kid_joke")["card"]["text"] != first["card"]["text"]
    fact = _tile(theo, "kid_fact")["card"]["text"]
    _press(theo, {"do": "next", "deck": "fact"})
    assert _tile(theo, "kid_fact")["card"]["text"] != fact


def test_a_tick_is_a_star_and_yesterdays_stay(theo, hub, people, monkeypatch):  # noqa: F811
    def tick(id_, done=True):
        body = {"kind": "step", "id": id_, "person": people["theo"]["id"], "list": "bedtime", "done": done}
        assert theo.client.post("/v1/wall/tick", headers=theo.h, json=body).status_code == 200

    tick("Teeth")
    tick("Book")
    tick("Book", False)
    _at(hub, monkeypatch, "2026-12-10T16:00:00")
    tick("Teeth")
    tick("Book")
    got = _tile(theo, "kid_stars")
    assert got["line"] == "3 this week"
    assert [c["big"] for c in got["card"]["columns"]][2:5] == ["1", "2", " "]


def test_only_a_childs_own_tablet_plays_and_nothing_is_logged(theo, hub, people):  # noqa: F811
    before = len(hub.db.all("SELECT id FROM activity"))
    _press(theo, {"do": "next", "deck": "fact"})
    _press(theo, {"do": "nonsense"})
    assert len(hub.db.all("SELECT id FROM activity")) == before
    for name in ("Theo", "Dylan"):
        _press(people["phones"][name], {"do": "next", "deck": "fact"}, 403)


def test_light_colors_only_where_the_lights_have_them(theo, hub):  # noqa: F811
    s = hub.subject_for(hub.db.device(theo.device_id), True)
    _light(hub, "white_lamp")
    assert hub.wall_tiles.cards.my_colors(s, {})["hide"] is True
    strip = _light(hub, "strip", supported_color_modes=["hs", "color_temp"])
    _light(hub, "kitchen_strip", area="kitchen", supported_color_modes=["hs"])
    buttons = hub.wall_tiles.cards.my_colors(s, {})["card"]["buttons"]
    assert len(buttons) == len(wallplay.COLORS)
    assert {x["target"] for b in buttons for x in b["params"]["steps"]} == {strip}


def test_my_week_says_school_and_only_my_plans(theo, hub, monkeypatch):  # noqa: F811
    async def calendar(*a, **k):
        return {"events": [{"title": "Swimming", "who": "Theo", "start": "2026-12-10T17:00:00-05:00"},
                           {"title": "Wrap the presents", "who": "Avery", "start": "2026-12-10T19:00:00-05:00"}]}

    monkeypatch.setattr(type(hub.family_board), "enabled", True, raising=False)
    monkeypatch.setattr(hub.family_board, "calendar", calendar)
    rows = _tile(theo, "my_week")["card"]["rows"]
    names = [r["name"] for r in rows]
    assert "Swimming" in names and "Wrap the presents" not in names
    assert [r["name"] for r in rows if r.get("group")] == ["School"] * 3 + ["No school"] * 2


def test_my_week_has_no_bus_without_school(theo, hub, monkeypatch):  # noqa: F811
    async def calendar(*a, **k):
        return {"events": [{"title": "Morning bus", "who": "Theo", "start": f"2026-12-{d}T06:58:00-05:00"}
                           for d in (11, 12)]}  # a Friday and a Saturday

    monkeypatch.setattr(type(hub.family_board), "enabled", True, raising=False)
    monkeypatch.setattr(hub.family_board, "calendar", calendar)
    assert [r["name"] for r in _tile(theo, "my_week")["card"]["rows"]].count("Morning bus") == 1
    for day, there in (("2026-12-11", True), ("2026-12-12", False)):
        rows = _page(theo, f"kid_day:{day}")["sections"][0]["card"]["rows"]
        assert ("Morning bus" in [r["name"] for r in rows]) is there


def test_a_call_says_why_and_shows_the_answer(theo, hub, people, monkeypatch):  # noqa: F811
    s = hub.subject_for(hub.db.device(theo.device_id), True)
    whys = hub.wall_tiles.cards.call_grownup(s, {"params": {"reasons": True}})["card"]["buttons"]
    assert [b["params"]["why"] for b in whys] == ["help", "ill", "dream", "drink"]

    def call(why):
        return theo.client.post("/v1/actions", headers=theo.h, json={"action": "grownup.call", "params": {"why": why}})

    assert call("<b>").status_code == 400
    assert call("dream").status_code == 200
    phone = people["phones"]["Dylan"]
    items = phone.client.get("/v1/inbox", headers=phone.h).json()
    items = items["items"] if isinstance(items, dict) else items
    row = next(x for x in items if x["title"] == "Theo had a bad dream")
    assert [a["title"] for a in row["actions"]] == ["On my way", "In 5 minutes"]
    r = phone.client.post(f"/v1/inbox/{row['id']}/act", headers=phone.h, json={"action": "coming"})
    assert r.status_code == 200 and r.json()["ok"], r.text
    card = _tile(theo, "call_grownup")["card"]
    assert card["big"] == "Dylan: on my way" and not card.get("buttons")


def _page(ph, ref, code=200, **q):
    r = ph.client.get("/v1/wall/page", params={"ref": ref, **q}, headers=ph.h)
    assert r.status_code == code, r.text
    return check(r.json()) if code == 200 else r.json()


def test_a_day_of_the_week_opens(theo, hub, monkeypatch):  # noqa: F811
    async def calendar(*a, **k):
        return {"events": [{"title": "Swimming", "who": "Theo", "start": "2026-12-10T17:00:00-05:00"},
                           {"title": "Wrap the presents", "who": "Avery", "start": "2026-12-10T19:00:00-05:00"}]}

    monkeypatch.setattr(type(hub.family_board), "enabled", True, raising=False)
    monkeypatch.setattr(hub.family_board, "calendar", calendar)
    ref = next(r["open"] for r in _tile(theo, "my_week")["card"]["rows"] if r.get("group") == "Tomorrow")
    body = _page(theo, ref)
    assert body["title"] == "Tomorrow" and [t["title"] for t in body["tabs"]][:2] == ["Today", "Tomorrow"]
    assert "Swimming" in str(body["sections"]) and "Wrap the presents" not in str(body["sections"])
    assert _page(theo, ref, tab="2026-12-12")["title"] == "Saturday"
    for bad in ("kid_day:yesterday", "kid_day:2026-12-08", "kid_day:2027-12-08"):
        _page(theo, bad, 404)


def test_my_stars_open_to_the_last_weeks(theo, hub, people):  # noqa: F811
    hub.db.kv_set(wallplay.KV_STARS, {people["theo"]["id"]: {"2026-12-08": 4, "2026-12-01": 2}})
    assert _tile(theo, "kid_stars")["open"] == "kid_stars:"
    body = _page(theo, "kid_stars:")
    assert "6 stars" in body["sub"] and len(body["sections"]) == 2
