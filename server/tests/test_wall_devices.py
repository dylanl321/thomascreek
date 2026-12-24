"""A device, a room and their history on the wall tablets (hub/walldevices.py)."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone

import httpx
import pytest
import respx

from hub.policy import Subject
from hub.wallpages import TILE_OPENS, check
from hub.walldevices import DeviceError, joined, lasted, number, readings, runs, thin

from .test_wall_screens import _tablet

WALL = Subject("w", "tablet", areas=["kitchen"], at_home=True, wall=True)
IPAD = Subject("i", "tablet", areas=["kitchen"], at_home=True)
THEO = Subject("t", "child", areas=["theo_room"], shared_areas=["living_room"], at_home=True)
T0 = 1_000_000.0
HISTORY = r"http://ha\.test/api/history/period/.*"


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _row(t, state, eid=None):
    return {"state": state, "last_changed": _iso(t), **({"entity_id": eid} if eid else {})}


@pytest.fixture
def house(hub):
    """A front door lock with its battery, a contact sensor seen through two integrations, a camera and a lamp."""
    home = hub.home

    def add(eid, state, area=None, device=None, changed=None, **attrs):
        home.states[eid] = {"entity_id": eid, "state": state, "attributes": attrs,
                            "last_changed": _iso(changed or time.time() - 7200)}
        if area:
            home.entity_area[eid] = area
        if device:
            home.entity_device[eid] = device
            home.ha_devices.setdefault(device, {"id": device, "entities": []})["entities"].append(eid)

    add("sensor.front_battery", "14", "front", "lock1", device_class="battery", unit_of_measurement="%",
        friendly_name="Front door Battery", state_class="measurement")
    home.entity_device["lock.front_door"] = "lock1"
    home.ha_devices["lock1"].update(entities=["lock.front_door", "sensor.front_battery"], manufacturer="Yale",
                                    model="A1")
    add("binary_sensor.closet", "off", "theo_room", "c1", device_class="door", friendly_name="Theos Closet Door Sensor")
    add("binary_sensor.closet_2", "off", "theo_room", "c2", device_class="door",
        friendly_name="Theos Closet Door Sensor Window/door is open")
    add("sensor.theo_temp", "70.6", "theo_room", "t1", device_class="temperature", unit_of_measurement="°F",
        friendly_name="Theo Shelf Temperature", state_class="measurement")
    home.entity_device["camera.driveway"] = "cam"
    home.ha_devices["cam"] = {"id": "cam", "entities": ["camera.driveway"]}
    add("binary_sensor.driveway_motion", "on", "front", "cam", device_class="motion", friendly_name="Driveway Motion")
    add("sensor.phone_battery", "3", None, device_class="battery", unit_of_measurement="%", friendly_name="A phone")
    hub.add = add
    return hub


@pytest.fixture
def recorder():
    with respx.mock(assert_all_called=False) as mock:
        yield mock.get(url__regex=HISTORY)


def _go(coro):
    """One page, checked against what the app can draw."""
    got = asyncio.run(coro)
    return check(got) if isinstance(got, dict) else got


def _part(page, what):
    """The one chart or set of controls of a page."""
    return next(x[what] for x in page["sections"] if what in x)


def _rows(page, title=None):
    return [r for x in page["sections"] if "card" in x and title in (None, x.get("title"))
            for r in x["card"].get("rows", [])]


# ---------------------------------------------------------------- shaping

def test_a_long_line_is_thinned_but_keeps_its_peaks_and_gaps():
    points = [(T0 + i, 20.0) for i in range(86400)]
    points[40000] = (T0 + 40000, 1500.0)
    points[50000:52000] = [(T0 + 50000 + i, None) for i in range(2000)]
    out = thin(points, T0, T0 + 86400)
    assert len(out) <= 300 and max(v for _, v in out if v is not None) == 1500
    assert sum(1 for _, v in out if v is None) == 1
    assert [t for t, _ in out] == sorted(t for t, _ in out)


def test_the_last_reading_holds_until_now_and_no_answer_is_a_gap():
    got = readings([_row(T0, "20"), _row(T0 + 60, "unavailable"), _row(T0 + 90, "21")], T0, T0 + 600)
    assert got == [(T0, 20.0), (T0 + 60, None), (T0 + 90, 21.0), (T0 + 600, 21.0)]


def test_a_door_that_dropped_out_while_open_was_opened_once():
    rows = [_row(T0, "off"), _row(T0 + 100, "on"), _row(T0 + 200, "unavailable"), _row(T0 + 400, "on"),
            _row(T0 + 500, "off")]
    r = runs(rows, lambda x: x == "on", T0, T0 + 1000)
    assert r["times"] == 1 and r["seconds"] == 200 and r["last"] == T0 + 100 and r["gaps"] == [[T0 + 200, T0 + 400]]
    # Already open when the window starts: open, but not opened in it.
    r = runs([_row(T0 - 50, "on")], lambda x: x == "on", T0, T0 + 1000)
    assert r["times"] == 0 and r["seconds"] == 1000


def test_a_busy_motion_sensor_becomes_few_enough_blocks_to_draw():
    spans = [[T0 + i * 300, T0 + i * 300 + 30] for i in range(2000)]
    out = joined(spans, T0, T0 + 600000)
    assert 0 < len(out) <= 150 and out[0][0] == T0 and out[-1][1] == spans[-1][1]


@pytest.mark.parametrize("got,said", [
    (number(70.6, "°F"), "71°"), (number(1234, "W"), "1,234 W"), (number(0.42, "kWh"), "0.42 kWh"),
    (number(0, "W"), "0 W"), (number(100, "%"), "100%"), (lasted(20), "under a minute"), (lasted(7800), "2 h 10 min"),
    (lasted(3 * 86400), "3 days")])
def test_numbers_and_times_in_words(got, said):
    assert got == said


# ---------------------------------------------------------------- who sees what

def test_who_may_see_which(house):
    may = house.wall_devices.may
    assert may(WALL, "lock.front_door") and may(WALL, "sensor.front_battery") and may(WALL, "binary_sensor.closet")
    # No room, a camera's own sensor, something this page has no words for.
    assert not may(WALL, "sensor.phone_battery") and not may(WALL, "binary_sensor.driveway_motion")
    assert not may(WALL, "scene.movie_night") and not may(WALL, "light.nowhere")
    # An iPad with the same role has no doors, so no door sensors either.
    assert may(IPAD, "light.kitchen") and not may(IPAD, "lock.front_door") and not may(IPAD, "binary_sensor.closet")
    # A child: their own rooms, and never doors or movement.
    assert may(THEO, "light.theo_room") and may(THEO, "sensor.theo_temp") and may(THEO, "light.living_room")
    assert not may(THEO, "light.kitchen") and not may(THEO, "sensor.front_battery")
    assert not may(THEO, "binary_sensor.closet")
    house.home.areas["front"]["hidden"] = True
    assert not may(WALL, "lock.front_door")


def test_pages_refuse_the_same_things(house, recorder):
    d = house.wall_devices
    for page in (d.device(THEO, "lock.front_door", None), d.device(WALL, "sensor.phone_battery", None),
                 d.room(THEO, "kitchen", None, None), d.room(WALL, "nowhere", None, None)):
        with pytest.raises(DeviceError) as e:
            _go(page)
        assert e.value.status == 404
    for s in (Subject("tv", "tablet", tv=True), Subject("p", "pending")):
        with pytest.raises(DeviceError) as e:
            _go(d.house(s, None))
        assert e.value.status == 403
    assert not recorder.called


# ---------------------------------------------------------------- the house

def test_one_row_a_device_and_the_same_sensor_twice_is_one(house):
    d = house.wall_devices
    front = d.rows_of(d.seen(WALL, "front"))
    assert front == ["lock.front_door"]  # its battery is on its page, the camera's sensor is nowhere
    theo = d.rows_of(d.seen(WALL, "theo_room"))
    assert sum(e.startswith("binary_sensor.") for e in theo) == 1
    assert d.name("binary_sensor.closet") == d.name("binary_sensor.closet_2") == "Theos Closet"


def test_what_needs_a_look_comes_first(house):
    house.add("binary_sensor.sink", "on", "kitchen", device_class="moisture", friendly_name="Under the sink")
    house.home.states["lock.front_door"]["state"] = "unlocked"
    house.home.states["cover.large_garage"]["state"] = "open"
    house.add("light.lamp", "unavailable", "living_room", friendly_name="Corner lamp")
    house.add("light.blip", "unavailable", "living_room", friendly_name="Blip")
    house.devsweep.since.update({"light.lamp": time.time() - 7200, "light.blip": time.time() - 60})
    page = _go(house.wall_devices.house(WALL, None))
    rows = _rows(page, "Needs a look")
    assert [r["name"] for r in rows] == ["Under the sink", "Large garage door", "Front door", "Corner lamp",
                                         "Front door battery"]
    assert rows[0]["tone"] == "alert" and rows[3]["value"] == "Quiet for 2 hours" and rows[4]["value"] == "14%"
    assert [b["title"] for b in rows[2]["buttons"]] == ["Lock"]
    assert rows[1]["buttons"] == [] and rows[1]["open"] == "device:cover.large_garage"  # closed on its page, not here
    rooms = {r["name"]: r for r in _rows(page, "Rooms")}
    assert rooms["Living Room"]["sub"] == "3 devices, 2 not answering" and rooms["Kitchen"]["open"] == "room:kitchen"
    assert not any(r["name"] == "A phone" for r in rows)


def test_a_child_gets_their_rooms_and_no_list_of_problems(house):
    page = _go(house.wall_devices.house(THEO, None))
    assert [x.get("title") for x in page["sections"]] == ["Rooms"]
    assert {r["name"] for r in _rows(page)} == {"Theo's room", "Living Room"}


def test_batteries_and_temperatures_have_their_own_tabs(house):
    page = _go(house.wall_devices.house(WALL, "batteries"))
    assert page["tab"] == "batteries" and page["sub"] == "1 low" and _rows(page)[0]["value"] == "14%"
    rows = _rows(_go(house.wall_devices.house(WALL, "climate")))
    assert [r["value"] for r in rows] == ["70°", "71°"]


# ---------------------------------------------------------------- a room

def test_a_room_has_its_controls_and_its_temperature(house, recorder):
    page = _go(house.wall_devices.room(WALL, "theo_room", None, None))
    [lamp] = _part(page, "controls")
    assert lamp["title"] == "Theo's lamp" and lamp["open"] == "device:light.theo_room"
    assert "device:climate.theo_room" in {r["open"] for r in _rows(page, "Also here")}
    assert [t["id"] for t in page["tabs"]] == ["now", "history"] and not recorder.called
    front = _rows(_go(house.wall_devices.room(WALL, "front", None, None)), "Also here")[0]
    assert front["buttons"][0] == {"title": "Unlock", "action": "lock.set", "target": "lock.front_door",
                                   "params": {"locked": False}, "confirm": "Tap again to unlock"}
    recorder.mock(return_value=httpx.Response(200, json=[[_row(time.time() - 3600, "69", "sensor.theo_temp")]]))
    # The thermostat's own history is another read of the same address; it answers with nothing here.
    page = _go(house.wall_devices.room(WALL, "theo_room", "history", None))
    chart = _part(page, "chart")
    assert page["tab"] == "history" and [x["name"] for x in chart["series"]] == ["Theo Shelf"]


def test_every_button_and_control_is_one_the_hub_would_do(house, recorder):
    """No dead buttons: each goes through the same plan the press will (hub/actions.py)."""
    recorder.mock(return_value=httpx.Response(200, json=[]))
    house.home.states["light.kitchen"]["attributes"]["supported_color_modes"] = ["hs"]
    d = house.wall_devices
    for s in (WALL, IPAD, THEO):
        for eid in d.rows_of(d.seen(s)):
            for c in [c for x in _go(d.device(s, eid, None))["sections"] for c in x.get("controls", [])]:
                value = c["value"]
                if c["kind"] != "slider" and c["kind"] != "stepper":
                    value = c["options"][0]["id"] if c["kind"] == "choice" else True
                plan = house.actions.plan(s, c["action"], c["target"], {**c["params"], c["param"]: value})
                assert plan.decision.allowed and plan.calls, (eid, c)


# ---------------------------------------------------------------- a device

def test_a_lock_shows_its_battery_and_when_it_was_unlocked(house, recorder):
    now = time.time()
    recorder.mock(return_value=httpx.Response(200, json=[[
        _row(now - 86400, "locked", "lock.front_door"), _row(now - 7200, "unlocked"), _row(now - 6600, "locked")]]))
    page = _go(house.wall_devices.device(WALL, "lock.front_door", None))
    assert page["title"] == "Front door" and page["sections"][0]["card"]["big"] == "Locked"
    lock = _part(page, "controls")[0]
    assert lock["kind"] == "toggle" and lock["value"] is True and lock["confirm"] == "Tap again to unlock"
    chart = _part(page, "chart")
    assert chart["range"] == "24h" and [r["id"] for r in chart["ranges"]] == ["6h", "24h", "3d", "7d"]
    [span] = chart["spans"][0]["items"]
    assert span[2:] == ["Unlocked", "warn"] and span[1] - span[0] == 600
    assert chart["stats"][:2] == [{"name": "Unlocked", "value": "once"}, {"name": "Unlocked for", "value": "10 min"}]
    details = {r["name"]: r for r in _rows(page, "Details")}
    assert details["Battery"]["value"] == "14%" and details["Battery"]["tone"] == "warn"
    assert details["Battery"]["open"] == "device:sensor.front_battery" and details["Made by"]["value"] == "Yale A1"
    q = dict(recorder.calls[0].request.url.params)
    assert q["filter_entity_id"] == "lock.front_door" and "minimal_response" in q and "no_attributes" in q


def test_reading_pages_never_calls_a_service(house, recorder, monkeypatch):
    async def never(*_a, **_k):
        raise AssertionError("a page called a service")

    monkeypatch.setattr(house.ha, "call_service", never)
    monkeypatch.setattr(house.actions, "run", never)
    recorder.mock(return_value=httpx.Response(200, json=[]))
    d = house.wall_devices
    for eid in d.rows_of(d.seen(WALL)):
        _go(d.device(WALL, eid, "6h"))
    for area in ("kitchen", "front", "garage", "living_room"):
        _go(d.room(WALL, area, None, None))


def test_a_thermostat_has_steppers_and_the_time_it_ran(house, recorder):
    st = house.home.states["climate.theo_room"]
    st.update(state="heat_cool", attributes={"friendly_name": "Upstairs", "current_temperature": 68.4,
              "target_temp_low": 68, "target_temp_high": 74, "hvac_action": "heating", "min_temp": 45, "max_temp": 92,
              "hvac_modes": ["off", "heat", "cool", "heat_cool"], "temperature_unit": "°F"})
    now = time.time()

    def at(ago, does, temp):
        return {**_row(now - ago, "heat_cool", "climate.theo_room"), "last_updated": _iso(now - ago),
                "attributes": {**st["attributes"], "hvac_action": does, "current_temperature": temp}}

    recorder.mock(return_value=httpx.Response(200, json=[[at(7200, "idle", 69), at(3600, "heating", 67),
                                                          at(1800, "idle", 68)]]))
    page = _go(house.wall_devices.device(WALL, "climate.theo_room", "6h"))
    first = page["sections"][0]["card"]
    assert (first["big"], first["sub"]) == ("68°", "Heating to 68°")
    c = {x["id"]: x for x in _part(page, "controls")}
    assert c["heat_to"]["params"] == {"target_high": 74} and c["heat_to"]["max"] == 72
    assert c["mode"]["value"] == "heat_cool"
    chart = _part(page, "chart")
    assert [x["name"] for x in chart["series"]] == ["Room", "Heat to", "Cool to"]
    assert chart["series"][1]["kind"] == "step" and chart["spans"][0]["name"] == "Heating"
    assert {"name": "Heat ran", "value": "30 min, once"} in chart["stats"]


def test_a_month_comes_from_the_averages_home_assistant_keeps(house, monkeypatch):
    asked = []

    class Socket:
        ready = True

        async def request(self, msg):
            asked.append(msg)
            now = time.time()
            return {"sensor.theo_temp": [{"start": (now - 3600 * i) * 1000, "mean": 60 + i % 10}
                                         for i in range(720, 0, -1)]}

    monkeypatch.setattr(house, "ha_ws", Socket())
    page = _go(house.wall_devices.device(WALL, "sensor.theo_temp", "30d"))
    chart = _part(page, "chart")
    assert chart["range"] == "30d" and 100 < len(chart["series"][0]["points"]) <= 300
    assert asked[0]["type"] == "recorder/statistics_during_period" and asked[0]["period"] == "hour"
    assert [x["name"] for x in chart["stats"]] == ["Lowest", "Average", "Highest"]
    json.dumps(page)


def test_a_slow_history_never_holds_the_page_and_follows_by_itself(house, monkeypatch):
    monkeypatch.setattr("hub.walldevices.CHART_WAIT_S", 0.02)
    told = []
    monkeypatch.setattr(house.bus, "publish", told.append)

    async def slow(_path, **_kw):
        await asyncio.sleep(0.1)
        return [[_row(time.time() - 60, "71", "sensor.theo_temp")]]

    monkeypatch.setattr(house.ha, "get_json", slow)

    async def go():
        d = house.wall_devices
        first = await d.device(WALL, "sensor.theo_temp", None)
        await asyncio.sleep(0.15)
        return first, await d.device(WALL, "sensor.theo_temp", None)

    first, then = _go(go())
    assert _part(first, "chart")["line"] == "Reading the history"
    assert told == [{"type": "wall_page", "data": {"ref": "device:sensor.theo_temp"}}]
    assert _part(then, "chart")["series"]


def test_home_assistant_down_leaves_the_page_and_says_so(house, recorder):
    recorder.mock(side_effect=httpx.ConnectError("no"))
    page = _go(house.wall_devices.device(WALL, "sensor.theo_temp", None))
    assert _part(page, "chart")["line"] == "The history isn't answering. Trying again." and _rows(page, "Details")
    [(at, _)] = house.wall_devices._kept.values()
    assert time.time() - at > 40  # good for a moment only: the next read after that asks again


def test_a_device_that_is_gone_quiet_says_since_when_and_offers_nothing(house, recorder):
    recorder.mock(return_value=httpx.Response(200, json=[]))
    house.home.states["light.kitchen"]["state"] = "unavailable"
    house.devsweep.since["light.kitchen"] = time.time() - 7200
    page = _go(house.wall_devices.device(WALL, "light.kitchen", None))
    assert page["sections"][0]["card"]["big"] == "Not answering" and _part(page, "controls")[0]["available"] is False
    assert "Quiet since" in {r["name"] for r in _rows(page, "Details")}


def test_a_quiet_sensor_keeps_its_last_number_with_its_age(house, recorder):
    now = time.time()
    recorder.mock(return_value=httpx.Response(200, json=[[
        _row(now - 9000, "71", "sensor.theo_temp"), _row(now - 7200, "unavailable")]]))
    house.home.states["sensor.theo_temp"]["state"] = "unavailable"
    page = _go(house.wall_devices.device(WALL, "sensor.theo_temp", None))
    first = page["sections"][0]["card"]
    assert first["big"] == "71°" and first["sub"].startswith("Last heard ")


def test_lights_can_go_off_together_and_a_dimmer_goes_down_to_off(house):
    for i in (1, 2):
        house.add(f"light.l{i}", "on", "living_room", friendly_name=f"Lamp {i}", brightness=128,
                  supported_color_modes=["brightness"])
    page = _go(house.wall_devices.house(WALL, "lights"))
    [off] = page["sections"][0]["card"]["buttons"]
    assert off["title"] == "All off" and {"light.l1", "light.l2"} <= {x["target"] for x in off["params"]["steps"]}
    room = _go(house.wall_devices.room(WALL, "living_room", None, None))
    lamp = next(c for c in _part(room, "controls") if c["title"] == "Lamp 1")
    assert (lamp["kind"], lamp["value"], lamp["min"]) == ("slider", 50, 0)
    [call] = house.actions.plan(WALL, lamp["action"], lamp["target"], {**lamp["params"], lamp["param"]: 0}).calls
    assert "0" in str(call)


def test_a_room_with_lights_keeps_its_narrow_column_free_of_buttons(house):
    house.add("fan.hood", "on", "kitchen", friendly_name="Hood", percentage=60)
    house.add("lock.back", "locked", "kitchen", friendly_name="Back door")
    page = _go(house.wall_devices.room(WALL, "kitchen", None, None))
    fans = next(x for x in page["sections"] if x.get("title") == "Fans and switches")
    assert [(c["title"], c["kind"], c["value"]) for c in fans["controls"]] == [("Hood", "toggle", True)]
    [lock] = [r for r in _rows(page, "Also here") if r["name"] == "Back door"]
    assert lock["buttons"] == [] and lock["open"] == "device:lock.back"


# ---------------------------------------------------------------- through the address the tablet asks

def _get(ph, ref, **q):
    return ph.client.get("/v1/wall/page", params={"ref": ref, **q}, headers=ph.h)


@pytest.mark.usefixtures("ordinary_day")
def test_the_tablet_opens_every_page_a_tile_leads_to(house, home_client, people, recorder):
    recorder.mock(return_value=httpx.Response(200, json=[]))
    tablet = _tablet(house, home_client, "Kitchen Wall Tablet", "android-wall")
    mine = {r for r in TILE_OPENS.values() if r.startswith("devices:")}
    assert len(mine) == 6
    for ref in [*mine, "room:kitchen", "device:light.kitchen"]:
        r = _get(tablet, ref)
        assert r.status_code == 200, (ref, r.text)
        assert check(r.json())["ref"] == ref
        # Every row leads somewhere this tablet may go.
        for row in _rows(r.json()):
            if row.get("open"):
                assert _get(tablet, row["open"]).status_code == 200, row
    r = _get(tablet, "device:sensor.phone_battery")
    assert r.status_code == 404 and "isn't in the house" in r.json()["message"]


def test_a_big_house_is_worked_out_fast_enough(house):
    """The real one has several thousand entities, and the answer is due in 300 ms."""
    for i in range(4000):
        house.add(f"sensor.x{i}", str(60 + i % 20), ("kitchen", "living_room", "theo_room")[i % 3], f"d{i // 6}",
                  device_class=("temperature", "humidity", "battery", "power", None, None)[i % 6],
                  friendly_name=f"Thing {i // 6} {i % 6}", unit_of_measurement="%")
    began = time.perf_counter()
    _go(house.wall_devices.house(WALL, None))
    assert time.perf_counter() - began < 1.5  # slow test machines; see the timing in the pull request


@pytest.mark.usefixtures("ordinary_day")
def test_a_tablet_in_a_childs_room_opens_that_room_and_nothing_else(house, home_client, people, recorder):
    recorder.mock(return_value=httpx.Response(200, json=[]))
    ph = _tablet(house, home_client, "Bedroom Wall Tablet", "android-wall", area="theo_room")
    rooms = _get(ph, "devices:").json()
    assert [r["open"] for r in _rows(rooms)] == ["room:theo_room"]
    for ref in ("room:theo_room", "device:light.theo_room", "device:sensor.theo_temp"):
        assert _get(ph, ref).status_code == 200, ref
    for ref in ("room:kitchen", "room:living_room", "device:light.living_room", "device:lock.front_door",
                "device:binary_sensor.closet"):
        assert _get(ph, ref).status_code == 404, ref
    assert "Closet" not in _get(ph, "room:theo_room").text
    for tab in ("doors", "appliances"):
        assert not _rows(_get(ph, f"devices:{tab}").json())


@pytest.mark.usefixtures("ordinary_day")
def test_the_rows_of_a_tile_open_the_thing_they_are_about(house, home_client, people, recorder):
    recorder.mock(return_value=httpx.Response(200, json=[]))
    house.home.states["lock.front_door"]["state"] = "unlocked"
    house.home.states["light.kitchen"]["state"] = "on"
    tablet = _tablet(house, home_client, "Kitchen Wall Tablet", "android-wall")
    cards = house.wall_tiles.cards
    want = {"batteries": "device:sensor.front_battery", "room_temps": "room:theo_room",
            "thermostats": "device:climate.theo_room", "lights_on": "device:light.kitchen",
            "open_things": "device:lock.front_door"}
    for tile, ref in want.items():
        opens = [r["open"] for r in getattr(cards, tile)(WALL, {"params": {}})["card"]["rows"] if r.get("open")]
        assert ref in opens, (tile, opens)
        for o in opens:
            assert _get(tablet, o).status_code == 200, o
    # A tile may name a warm room a child can't open.
    rows = {r["name"]: r["open"] for r in cards.room_temps(THEO, {"params": {}})["card"]["rows"]}
    assert rows["Theo's room"] == "room:theo_room" and all(
        o in (None, "room:theo_room", "room:living_room") for o in rows.values())
