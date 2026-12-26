"""Pages, backgrounds, the screensaver and the card tiles of the wall tablets (hub/wallscreens.py, hub/wallcards.py)."""

from __future__ import annotations

import time
from datetime import date, datetime

import pytest

from hub import wallscreens as ws
from hub.config import ModeConfig
from hub.routes import wall_editor
from hub.wallcards import CARDS, next_holiday

from .test_wall_screens import _tablet

CLOCK = {"tile": "clock", "x": 0, "y": 0, "w": 4, "h": 2}


@pytest.fixture
def tablet(hub, home_client, people):
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


def _show(hub, ph, *tiles, **screen):
    layout = [{"x": (i % 3) * 4, "y": (i // 3) * 2, "w": 4, "h": 2, **t} for i, t in enumerate(tiles)]
    hub.wall.save_screen("test", {"layout": layout or [CLOCK], **screen})
    hub.wall.assign(ph.device_id, "test")
    r = ph.client.get("/v1/wall/data", headers=ph.h)
    assert r.status_code == 200, r.text
    return {k.split("@")[0]: v for k, v in r.json()["tiles"].items()}


def _at(hub, monkeypatch, text):
    monkeypatch.setattr(hub.policy, "now", lambda: datetime.fromisoformat(text).replace(tzinfo=hub.policy.tz))


def _state(hub, eid, state, **attrs):
    hub.home.states[eid] = {"entity_id": eid, "state": state, "attributes": attrs}


# ---------------------------------------------------------------- pages, backgrounds, screensaver

def test_pages_come_with_their_tiles_and_background_and_are_all_filled(tablet, hub):
    got = _show(hub, tablet, pages=[{"name": "House", "background": {"kind": "sky"}, "layout": [
        {"tile": "bins", "x": 0, "y": 0, "w": 3, "h": 1}]}])
    assert got["bins"]["card"]["big"]
    screen = tablet.client.get("/v1/wall/screen", headers=tablet.h).json()["screen"]
    assert [p["name"] for p in screen["pages"]] == ["House"] and screen["pages"][0]["background"]["kind"] == "sky"
    assert screen["pages"][0]["layout"][0]["access"] == "full"


def test_an_app_from_before_cards_gets_its_screen_without_them(tablet, hub):
    _show(hub, tablet, {"tile": "clock"}, {"tile": "bins"}, pages=[{"name": "House", "layout": [CLOCK]}])
    hub.db.update("devices", "id", tablet.device_id, {"app_version": "0.2.1"})
    screen = tablet.client.get("/v1/wall/screen", headers=tablet.h).json()["screen"]
    assert [t["tile"] for t in screen["layout"]] == ["clock"] and "pages" not in screen
    hub.db.update("devices", "id", tablet.device_id, {"app_version": "0.3.0-debug"})
    screen = tablet.client.get("/v1/wall/screen", headers=tablet.h).json()["screen"]
    assert len(screen["layout"]) == 2 and len(screen["pages"]) == 1


@pytest.mark.parametrize("bad", [
    {"kind": "video"}, {"kind": "color"}, {"kind": "gradient", "colors": ["red"]}, {"kind": "sky", "dim": 2},
    {"kind": "sky", "motion": "lava"}, {"kind": "photo", "photos": ["../../etc"]}, {"kind": "album", "every_s": 1},
    {"kind": "sky", "glass": True}, "a".split()])
def test_a_background_the_tablet_could_not_draw_is_refused(bad):
    with pytest.raises(ws.WallError):
        ws.check_background(bad, "Home")


def test_the_editors_ready_made_backgrounds_and_tile_settings_stand():
    for name, bg in wall_editor.PRESETS.items():
        assert ws.check_background(bg, name)["kind"] == bg["kind"]
    assert set(wall_editor.TILE_OPTIONS) <= set(ws.TILES) and set(CARDS) <= set(ws.TILES)
    assert {k for _, ks in wall_editor.GROUPS for k in ks} == set(ws.TILES)
    assert set(ws.IDLE_SHOWS) <= set(ws.TILES)


@pytest.mark.parametrize("cols,rows", [(12, 8), (8, 12)])
@pytest.mark.parametrize("style", list(ws.IDLE_STYLES))
def test_every_ready_made_screensaver_fits(style, cols, rows):
    for n in range(len(ws.IDLE_SHOWS) + 1):
        tiles = ws.compose_idle(style, list(ws.IDLE_SHOWS[:n]), cols, rows)
        if tiles:
            ws._layout(tiles, "idle", cols, rows)  # inside the grid, none over another
        assert (style == "blank") == ("clock" not in [t["tile"] for t in tiles])
    screen = ws.check_screen("x", {"grid": {"cols": cols, "rows": rows}, "layout": [CLOCK], "idle": {
        "style": style, "shows": ["heads_up"], "background": {"kind": "sky"}}})
    assert screen["idle"]["style"] == style


# ---------------------------------------------------------------- cards

def test_every_card_answers_even_with_nothing_set_up(tablet, hub):
    for i in range(0, len(CARDS), 9):
        got = _show(hub, tablet, *({"tile": k} for k in list(CARDS)[i:i + 9]))
        for k, v in got.items():
            assert "card" in v and "just now" not in str(v.get("line")), (k, v)
            assert v.get("line") or v.get("hide") or v["card"], k


def test_a_child_like_caller_never_gets_the_house_cards(hub, people):
    kid = people["phones"]["Theo"]
    s = hub.subject_for(hub.db.device(kid.device_id), True)
    assert s.role == "child"
    tiles = [{"tile": k, "x": 0, "y": 0, "w": 1, "h": 1} for k in ws.TILES]
    left = {t["tile"] for t in hub.wall._for(s, tiles)}
    assert not left & {"open_things", "activity", "systems", "thermostats", "lights_on", "ovens", "doors", "cameras"}
    assert "calendar" in left


def test_heads_up_is_gone_when_all_is_well_and_speaks_up_otherwise(tablet, hub, monkeypatch):
    hub.home.states.clear()
    _at(hub, monkeypatch, "2026-12-23T12:00:00")  # a Wednesday
    monkeypatch.setattr(hub.forecasts, "cached_home_alerts", lambda: [])
    assert _show(hub, tablet, {"tile": "heads_up"})["heads_up"]["hide"] is True
    _state(hub, "lock.front", "unlocked", friendly_name="Front door")
    monkeypatch.setattr(hub.forecasts, "cached_home_alerts", lambda: [
        {"event": "Winter Storm Warning", "level": "warning", "ends": "2026-12-24T06:00:00-05:00"},
        {"event": "Special Weather Statement", "level": "statement"}])
    got = _show(hub, tablet, {"tile": "heads_up"})["heads_up"]
    assert [r["name"] for r in got["card"]["rows"]] == ["Winter Storm Warning", "Front door is unlocked"]
    assert got["hide"] is False and got["card"]["rows"][0]["tone"] == "alert"


def test_open_things_offer_a_fix_but_never_close_the_garage(tablet, hub):
    hub.home.states.clear()
    _state(hub, "lock.front", "unlocked", friendly_name="Front door")
    _state(hub, "cover.garage", "open", friendly_name="Garage", device_class="garage")
    rows = {r["name"]: r for r in _show(hub, tablet, {"tile": "open_things"})["open_things"]["card"]["rows"]}
    assert rows["Front door is unlocked"]["buttons"][0]["params"] == {"locked": True}
    assert rows["Garage is open"]["buttons"] == []


def test_one_lock_under_two_entities_is_one_door_and_two_rooms_are_two(tablet, hub):
    hub.home.states.clear()
    for eid in ("lock.model_620", "lock.model_620_2"):
        _state(hub, eid, "unlocked", friendly_name="Model 620 Smart Lock")
    rows = _show(hub, tablet, {"tile": "open_things"})["open_things"]["card"]["rows"]
    assert [r["name"] for r in rows] == ["Model 620 Smart Lock is unlocked"]
    steps = rows[0]["buttons"][0]["params"]["steps"]
    assert [s["target"] for s in steps] == ["lock.model_620", "lock.model_620_2"]
    assert all(s["action"] == "lock.set" and s["params"] == {"locked": True} for s in steps)
    a, b = list(hub.home.areas)[:2]
    hub.home.entity_area.update({"lock.model_620": a, "lock.model_620_2": b})
    rows = _show(hub, tablet, {"tile": "open_things"})["open_things"]["card"]["rows"]
    rooms = [hub.home.areas[x]["name"] for x in (a, b)]
    assert [r["name"] for r in rows] == [f"Model 620 Smart Lock ({room}) is unlocked" for room in rooms]
    assert [r["buttons"][0]["params"] for r in rows] == [{"locked": True}] * 2


def test_goodnight_turns_the_lights_off_and_locks_up_on_a_second_tap(tablet, hub, people):
    hub.home.states.clear()
    _state(hub, "light.one", "on", friendly_name="One")
    _state(hub, "light.child", "on", friendly_name="Night light")
    kids = {a for p in hub.db.people_with_role("child") for a in p["areas"]}
    hub.home.entity_area.update({"light.one": "kitchen", "light.child": sorted(kids)[0]})
    _state(hub, "lock.front", "unlocked", friendly_name="Front door")
    _state(hub, "cover.garage", "open", friendly_name="Large Garage Door Garage Door", device_class="garage")
    button, = _show(hub, tablet, {"tile": "goodnight"})["goodnight"]["card"]["buttons"]
    assert button["title"] == "Goodnight" and button["confirm"] == "Tap again: lights off and doors locked"
    assert [x["target"] for x in button["params"]["steps"]] == ["lock.front", "light.one"], "no garage, no child's lamp"
    # One light left still asks twice, and with nothing left there is no button, only a garage nobody closed.
    _state(hub, "lock.front", "locked", friendly_name="Front door")
    button, = _show(hub, tablet, {"tile": "goodnight"})["goodnight"]["card"]["buttons"]
    assert button["confirm"] == "Tap again: lights off"
    _state(hub, "light.one", "off", friendly_name="One")
    got = _show(hub, tablet, {"tile": "goodnight"})["goodnight"]
    assert got["line"] == "Large Garage Door is open" and not got["card"].get("buttons")
    _state(hub, "cover.garage", "closed", friendly_name="Garage", device_class="garage")
    assert _show(hub, tablet, {"tile": "goodnight"})["goodnight"]["line"] == "All set for the night"
    hub.config.modes = [ModeConfig(id="night", name="Night", roles=["tablet"], steps=[
        {"action": "light.set", "target": "light.one", "params": {"on": False}}])]
    hub.config.smart.goodnight_mode = "night"
    button, = _show(hub, tablet, {"tile": "goodnight"})["goodnight"]["card"]["buttons"]
    assert (button["action"], button["target"], button["confirm"]) == ("mode.run", "night", "Tap again")


def test_all_off_asks_for_a_second_tap_and_one_light_does_not(tablet, hub):
    hub.home.states.clear()
    for name in ("one", "two"):
        _state(hub, f"light.{name}", "on", friendly_name=name.title())
        hub.home.entity_area[f"light.{name}"] = "kitchen"
    card = _show(hub, tablet, {"tile": "lights_on"})["lights_on"]["card"]
    assert [b["confirm"] for b in card["buttons"]] == ["Tap again for all 2"]
    assert all("confirm" not in b for r in card["rows"] for b in r["buttons"])
    lights = _show(hub, tablet, {"tile": "open_things"})["open_things"]["card"]["rows"][0]
    assert lights["buttons"][0]["confirm"] == "Tap again for all 2"


def test_all_off_reaches_every_light_of_a_large_house(tablet, hub, monkeypatch):
    """More than 40 lights on used to be refused as too many steps, so the button went missing just then."""
    hub.home.states.clear()
    for i in range(45):
        _state(hub, f"light.l{i}", "on", friendly_name=f"Light {i}")
        hub.home.entity_area[f"light.l{i}"] = "kitchen"
    off = _show(hub, tablet, {"tile": "lights_on"})["lights_on"]["card"]["buttons"][0]
    assert off["confirm"] == "Tap again for all 45"
    told = []

    async def call(dom, svc, data):
        told.append((dom, svc, data["entity_id"]))
        if data["entity_id"] == "light.l7":
            raise RuntimeError("dead")
        return True

    monkeypatch.setattr(hub.actions, "_call", call)
    monkeypatch.setattr(hub.actions, "is_live", lambda action: True)
    r = tablet.client.post("/v1/actions", headers=tablet.h, json={k: off[k] for k in ("action", "target", "params")})
    assert r.status_code == 200, r.text
    assert sorted(told) == sorted(("light", "turn_off", f"light.l{i}") for i in range(45))
    assert "Light 7 didn't change" in r.text


def test_thermostats_move_a_degree_and_leave_the_steam_shower_out(tablet, hub):
    hub.home.states.clear()
    _state(hub, "climate.steam_shower", "off", friendly_name="Steam Shower", current_temperature=70, temperature=105)
    _state(hub, "climate.upstairs", "heat", friendly_name="Upstairs", current_temperature=69, temperature=70)
    _state(hub, "climate.main", "heat_cool", friendly_name="Main", current_temperature=71, target_temp_low=68,
           target_temp_high=74)
    rows = {r["name"]: r for r in _show(hub, tablet, {"tile": "thermostats"})["thermostats"]["card"]["rows"]}
    assert set(rows) == {"Upstairs", "Main"}
    assert [b["params"] for b in rows["Upstairs"]["buttons"]] == [{"target_temp": 69.0}, {"target_temp": 71.0}]
    assert rows["Main"]["buttons"][1]["params"] == {"target_low": 69.0, "target_high": 75.0}


def test_the_shopping_list_is_ticked_on_the_wall(tablet, hub, monkeypatch):
    items = [{"id": "aa-1", "text": "Milk", "done": False}, {"id": "aa-2", "text": "Eggs", "done": True}]

    async def shopping():
        return [{"id": "l", "name": "Groceries", "items": [dict(i) for i in items]}]

    async def done(item_id, is_done):
        next(i for i in items if i["id"] == item_id)["done"] = is_done

    monkeypatch.setattr(type(hub.mealie), "enabled", True, raising=False)
    monkeypatch.setattr(hub.mealie, "shopping", shopping)
    monkeypatch.setattr(hub.mealie, "set_item_done", done)
    hub.config.hub.dry_run = False
    got = _show(hub, tablet, {"tile": "shopping"})["shopping"]
    assert got["line"] == "1 to get"
    assert got["card"]["rows"][0]["tick"] == {"kind": "shopping", "id": "aa-1", "person": ""}
    r = tablet.client.post("/v1/wall/tick", headers=tablet.h, json={"kind": "shopping", "id": "aa-1"})
    assert r.status_code == 200, r.text
    assert _show(hub, tablet, {"tile": "shopping"})["shopping"]["line"] == "Nothing to buy"
    assert tablet.client.post("/v1/wall/tick", headers=tablet.h,
                              json={"kind": "shopping", "id": "../x"}).status_code == 404


def test_a_trip_kept_from_the_children_never_shows_on_a_wall(tablet, hub, monkeypatch):
    monkeypatch.setattr(type(hub.trek), "enabled", True, raising=False)
    hub.smart.trips = [{"id": 1, "title": "Surprise", "status": "upcoming", "days_until": 3},
                       {"id": 2, "title": "Beach", "status": "upcoming", "days_until": 1}]
    hub.config.trek.hidden_from_children = [1]
    assert _show(hub, tablet, {"tile": "trips"})["trips"]["card"] == {"icon": "🧳", "big": "Tomorrow", "sub": "Beach"}
    hub.config.trek.hidden_from_children = [1, 2]
    assert _show(hub, tablet, {"tile": "trips"})["trips"]["line"] == "No trip planned"


def test_activity_tells_only_what_the_children_may_hear(tablet, hub, monkeypatch):
    now = hub.policy.now().timestamp()
    for i, (kind, title) in enumerate((("camera", "Person at the back door"), ("package", "A package came"),
                                       ("kids", "Asked for more time"))):
        hub.db.insert("alert_log", {"id": f"a{i}", "ts": now, "kind": kind, "title": title, "body": None, "ref": None,
                                    "image": None, "people": ",x,", "payload": {}})
    rows = _show(hub, tablet, {"tile": "activity"})["activity"]["card"]["rows"]
    assert [r["name"] for r in rows] == ["A package came"]


def test_days_until_counts_to_a_holiday_or_your_own_day(tablet, hub, monkeypatch):
    _at(hub, monkeypatch, "2026-12-23T12:00:00")
    assert next_holiday(date(2026, 12, 23))[0] == "Christmas" and next_holiday(date(2027, 1, 2))[0] == "Valentine's Day"
    assert next_holiday(date(2027, 3, 18))[2] == date(2027, 3, 28)  # Easter 2027
    assert next_holiday(date(2026, 11, 1))[2] == date(2026, 11, 26) and next_holiday(date(2027, 5, 10))[2].day == 31
    got = _show(hub, tablet, {"tile": "days_until"})["days_until"]["card"]
    assert got["big"] == "2 days" and got["sub"] == "until Christmas"
    got = _show(hub, tablet, {"tile": "days_until", "params": {"title": "The party", "date": "2020-12-24",
                                                              "yearly": True}})["days_until"]["card"]
    assert got["big"] == "Tomorrow" and got["sub"] == "The party"


def test_the_forecast_cards_read_the_houses_forecast(tablet, hub, monkeypatch):
    _at(hub, monkeypatch, "2026-12-23T12:00:00")

    async def home():
        return (40.0, -80.0)

    async def forecast(lat, lon):
        return {"now": {"uv": 1, "uv_words": "Low", "is_day": True}, "next_hour": "No rain for two hours",
                "hourly": [{"t": f"2026-12-23T{h:02d}:00", "temp": 30 + h, "symbol": "cloud.snow.fill",
                            "art": "snow", "rain_chance": 40} for h in range(12, 24)],
                "daily": [{"date": f"2026-12-{d}", "high": 40, "low": 28, "symbol": "sun.max.fill", "rain_chance": 5}
                          for d in range(23, 30)], "sunrise": "2026-12-23T07:40", "sunset": "2026-12-23T16:58"}

    async def air(lat, lon):
        return {"aqi": 40, "words": "Good"}

    async def dry():
        return None     # the real radar isn't asked: when it rains at the made-up place, the first column says so

    monkeypatch.setattr(hub.wall_radar, "over_home", dry)
    monkeypatch.setattr(hub.forecasts, "home", home)
    monkeypatch.setattr(hub.forecasts, "forecast", forecast)
    monkeypatch.setattr(hub.forecasts, "air", air)
    got = _show(hub, tablet, {"tile": "hourly"}, {"tile": "forecast"}, {"tile": "sun"})
    cols = got["hourly"]["card"]["columns"]
    assert cols[0] == {"top": "Now", "icon": "❄️", "big": "42°", "sub": "40%", "art": "snow"}
    assert cols[1]["top"] == "1 pm"
    assert [c["top"] for c in got["forecast"]["card"]["columns"]][:3] == ["Today", "Tomorrow", "Fri"]
    assert got["sun"]["card"]["rows"][1]["value"] == "4:58 pm"


def test_games_hide_scores_when_one_person_asked_for_that(tablet, hub, monkeypatch):
    from hub import sportfollow

    game = {"id": "NFL|1", "league": "NFL", "state": "live", "start": time.time(), "title": "",
            "home": {"id": "1", "name": "Homers", "short": "Homers", "score": "7"},
            "away": {"id": "2", "name": "Visitors", "short": "Visitors", "score": "3"}}

    class Feed:
        async def games(self, now):
            return [game]

    monkeypatch.setattr(sportfollow, "feed", lambda h: Feed())
    assert _show(hub, tablet, {"tile": "games"})["games"]["card"]["rows"][0]["value"] == "3–7"
    monkeypatch.setattr(sportfollow, "choices", lambda h, pid: ([], True, False))
    assert _show(hub, tablet, {"tile": "games"})["games"]["card"]["rows"][0]["value"] == "Live"


def test_the_same_tile_in_the_same_place_on_two_pages_keeps_its_own_words(tablet, hub):
    note = {"tile": "note", "x": 0, "y": 0, "w": 3, "h": 2}
    hub.wall.save_screen("test", {"layout": [{**note, "params": {"text": "One"}}],
                                  "pages": [{"name": "Two", "layout": [{**note, "params": {"text": "Two"}}]}]})
    hub.wall.assign(tablet.device_id, "test")
    screen = tablet.client.get("/v1/wall/screen", headers=tablet.h).json()["screen"]
    tiles = tablet.client.get("/v1/wall/data", headers=tablet.h).json()["tiles"]
    assert "data" not in screen["layout"][0] and tiles["note@0,0"]["card"]["text"] == "One"
    assert tiles[screen["pages"][0]["layout"][0]["data"]]["card"]["text"] == "Two"


def test_a_moment_never_brings_in_the_whole_house_or_another_rooms_screen(tablet, hub, monkeypatch):
    hub.wall.assign(tablet.device_id, "basement")
    monkeypatch.setattr(hub.wall, "_stays", lambda _home: False)  # the basement's own rule: test_wall_activity.py
    for pick, shown in (("default", "basement"), ("kitchen", "basement"), ("wind_down", "wind_down")):
        monkeypatch.setattr(hub.housemode, "wall_for", lambda *_a, p=pick, **_k: {"screen": p, "by": "ai"})
        body = tablet.client.get("/v1/wall/screen", headers=tablet.h).json()
        assert body["screen"]["id"] == shown and body["picked"]["screen"] == shown


def test_an_updated_app_says_its_version_and_gets_its_pages(tablet, hub):
    _show(hub, tablet, pages=[{"name": "House", "layout": [CLOCK]}])
    hub.db.update("devices", "id", tablet.device_id, {"app_version": "0.1.0"})
    ask = lambda q="": tablet.client.get(f"/v1/wall/screen{q}", headers=tablet.h).json()["screen"]  # noqa: E731
    assert "pages" not in ask() and "pages" not in ask("?app=<b>")
    assert len(ask("?app=0.3.0")["pages"]) == 1 and len(ask()["pages"]) == 1
    assert hub.db.device(tablet.device_id)["app_version"] == "0.3.0"
