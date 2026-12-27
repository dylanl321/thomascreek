"""What the wall tablets' own tiles show, the steam shower's rules, and the wall app's own update
(hub/walltiles.py, hub/routes/wall.py, hub/phoneapp.py WallApp)."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest

from hub import walltiles
from hub.wallmedia import Screen

from .test_wall_screens import _tablet


@pytest.fixture
def tablet(hub, home_client, people):
    st = hub.home.states
    st["climate.steam_shower"] = {"entity_id": "climate.steam_shower", "state": "off", "attributes": {
        "friendly_name": "Steam Shower", "current_temperature": 73, "temperature": 105}}
    st["switch.shower_blower"] = {"entity_id": "switch.shower_blower", "state": "off",
                                  "attributes": {"friendly_name": "Shower Blower"}}
    hub.config.hub.dry_run = False
    return _tablet(hub, home_client, "Basement Wall Tablet", "android-wall", area="basement_main_room")


def _show(hub, ph, *tiles, idle=None):
    layout = [{"x": (i % 3) * 4, "y": (i // 3) * 2, "w": 4, "h": 2, **t} for i, t in enumerate(tiles)]
    hub.wall.save_screen("test", {"layout": layout})
    hub.wall.assign(ph.device_id, "test")
    r = ph.client.get("/v1/wall/data", headers=ph.h)
    assert r.status_code == 200, r.text
    return r.json()["tiles"]


def _at(hub, monkeypatch, text):
    monkeypatch.setattr(hub.policy, "now", lambda: datetime.fromisoformat(text).replace(tzinfo=hub.policy.tz))


def test_the_basement_opens_the_steam_screen_and_others_do_not(tablet, hub, home_client, people):
    b = tablet.client.get("/v1/wall/screen", headers=tablet.h).json()
    assert b["screen"]["links"] == [{"id": "steam_shower", "name": "Steam shower"}]
    assert tablet.client.get("/v1/wall/data", headers=tablet.h).json()["steam"]["line"] == "Off"
    opened = tablet.client.get("/v1/wall/screen?id=steam_shower", headers=tablet.h)
    assert opened.status_code == 200 and opened.json()["screen"]["links"] == []
    tiles = tablet.client.get("/v1/wall/data?id=steam_shower", headers=tablet.h).json()["tiles"]
    assert all(not v["can_start"] and v["temp"] == 73 for k, v in tiles.items() if k.startswith("steam@"))
    kitchen = _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")
    assert kitchen.client.get("/v1/wall/screen", headers=kitchen.h).json()["screen"]["links"] == []
    assert kitchen.client.get("/v1/wall/screen?id=steam_shower", headers=kitchen.h).status_code == 403
    # The basement's own look saved on the hub without a word about links still opens it.
    hub.wall.save_screen("basement", {"room": "basement_main_room", "layout": [
        {"tile": "clock", "x": 0, "y": 0, "w": 4, "h": 2}]})
    assert tablet.client.get("/v1/wall/screen", headers=tablet.h).json()["screen"]["links"][0]["id"] == "steam_shower"


def test_the_steam_screen_comes_up_by_itself_while_it_is_on_and_a_film_comes_first(tablet, hub, monkeypatch):
    def shown():
        return tablet.client.get("/v1/wall/screen", headers=tablet.h).json()["screen"]

    assert shown()["id"] == "basement"
    hub.home.states["climate.steam_shower"]["state"] = "heat"
    got = shown()
    assert got["id"] == "steam_shower" and got["pages"][0]["name"] == "Home", "the room's own pages stay a touch away"
    monkeypatch.setattr(hub.wall_activity, "plays", lambda *a, **k: (True, "Dune"))
    assert shown()["id"] == "basement_movie"
    monkeypatch.undo()
    hub.wall_activity._was_on.clear()
    hub.home.states["climate.steam_shower"]["state"] = "off"
    assert shown()["id"] == "basement"


def _steam(people, body):
    avery = people["phones"]["Avery"]
    return avery.client.post("/v1/wall/steam", headers=avery.h, json=body)


def test_a_wall_tablet_cannot_turn_the_steam_on(tablet, hub, people):
    """Anyone can stand at a wall tablet, a small child too."""
    st = hub.home.states
    st["switch.steam_generator"] = {"entity_id": "switch.steam_generator", "state": "off", "attributes": {
        "friendly_name": "Shower Steam Generator Steam Generator"}}
    go = {"on": True, "minutes": 10, "temp": 105}

    def act(action, target, **params):
        return tablet.client.post("/v1/actions", headers=tablet.h,
                                  json={"action": action, "target": target, "params": params})

    assert act("climate.set", "climate.steam_shower", hvac="heat").status_code == 403
    assert act("climate.set", "climate.steam_shower", target_temp=110).status_code == 403
    assert act("switch.set", "switch.steam_generator", on=True).status_code == 403
    assert act("switch.set", "switch.steam_generator").status_code == 403
    # Its own screen asks and starts nothing, also while the tablet's record is still a grown-up's own.
    hub.db.update("devices", "id", tablet.device_id, {"person_id": people["dylan"]["id"]})
    assert act("climate.set", "climate.steam_shower", hvac="heat").status_code == 403
    assert act("switch.set", "switch.steam_generator", on=True).status_code == 403
    _add(hub, "scene.bath_all_on", "Basement Bath All On", entity_id=["climate.steam_shower"])
    assert act("scene.run", "scene.bath_all_on").status_code == 403
    r = tablet.client.post("/v1/wall/steam", headers=tablet.h, json=go)
    assert r.status_code == 200 and r.json()["asking"] and "says yes" in r.json()["message"]
    row = _asked(hub, people["dylan"]["id"])[0]
    r = tablet.client.post(f"/v1/inbox/{row['id']}/act", headers=tablet.h, json={"action": "approve"})
    assert r.status_code == 403
    assert not hub.calls and not hub.timers.pending("steam.off")


def _add(hub, eid, name, area="kitchen", **attrs):
    hub.home.states[eid] = {"entity_id": eid, "state": "off", "attributes": {"friendly_name": name, **attrs}}
    hub.home.entity_area = {**hub.home.entity_area, eid: area}


def _room(ph):
    home = ph.client.get("/v1/home", headers=ph.h).json()
    return next(r for r in home["rooms"] if r["id"] == "kitchen")


def test_a_scene_that_heats_the_steam_is_not_for_a_wall_tablet(tablet, hub, people):
    _add(hub, "scene.bath_all_on", "Basement Bath All On", entity_id=["light.x", "climate.steam_shower"])
    _add(hub, "scene.bath_calm", "Basement Bath Calm", entity_id=["light.x"])

    def run(ph, scene):
        return ph.client.post("/v1/actions", headers=ph.h, json={"action": "scene.run", "target": scene, "params": {}})

    assert [x["id"] for x in _room(tablet)["scenes"]] == ["scene.bath_calm"]
    r = run(tablet, "scene.bath_all_on")
    assert r.status_code == 403 and "grown-up" in r.text and not hub.calls
    assert run(tablet, "scene.bath_calm").status_code == 200
    avery = people["phones"]["Avery"]
    assert "scene.bath_all_on" in [x["id"] for x in _room(avery)["scenes"]]
    assert run(avery, "scene.bath_all_on").status_code == 200


def test_a_lights_own_settings_are_not_in_its_room(tablet, hub):
    _add(hub, "switch.strip_sync_send", "Strip Sync send")
    _add(hub, "switch.vent_fan", "Vent Fan")
    hub.home.entity_meta["switch.strip_sync_send"] = {"category": "config"}
    hub.home.entity_meta["switch.vent_fan"] = {"category": None}
    ids = _room(tablet)["device_ids"]
    assert "switch.vent_fan" in ids and "switch.strip_sync_send" not in ids


def _asked(hub, person_id):
    return hub.db.all("SELECT * FROM inbox WHERE person_id=? AND group_key LIKE 'steam:ask:%' ORDER BY ts", [person_id])


def _answer(hub, people, name, action):
    ph = people["phones"][name]
    row = _asked(hub, people[name.lower()]["id"])[-1]
    return ph.client.post(f"/v1/inbox/{row['id']}/act", headers=ph.h, json={"action": action})


def test_a_grown_up_says_yes_on_their_phone(tablet, hub, people):
    go = {"on": True, "minutes": 20, "temp": 108}
    for _ in range(3):  # pressing again doesn't ask again
        assert tablet.client.post("/v1/wall/steam", headers=tablet.h, json=go).status_code == 200
    assert len(_asked(hub, people["avery"]["id"])) == 1 and not _asked(hub, people["theo"]["id"])
    state = tablet.client.get("/v1/wall/data", headers=tablet.h).json()["steam"]
    assert state["asking"] and not state["can_ask"] and "Waiting" in state["line"] and not hub.calls
    assert _answer(hub, people, "Avery", "approve").status_code == 200
    off = hub.timers.pending("steam.off")
    assert len(off) == 1 and 19 * 60 < off[0]["due_at"] - time.time() <= 20 * 60
    assert ("climate", "set_temperature", {"entity_id": "climate.steam_shower", "temperature": 108.0}) in hub.calls
    # One yes is one start: the other grown-up's copy does nothing more.
    n = len(hub.calls)
    assert _answer(hub, people, "Dylan", "approve").status_code == 409 and len(hub.calls) == n


def test_not_now_an_old_ask_and_stop(tablet, hub, people):
    go = {"on": True, "minutes": 10, "temp": 105}

    def ask():
        return tablet.client.post("/v1/wall/steam", headers=tablet.h, json=go)

    ask()
    assert _answer(hub, people, "Avery", "deny").status_code == 200
    assert ask().status_code == 409 and len(_asked(hub, people["avery"]["id"])) == 1
    # Five minutes later it may be asked again; an ask nobody answered runs out by itself.
    for _ in range(2):
        hub.db.kv_set("wall.steam_ask", {**hub.db.kv_get("wall.steam_ask"), "until": time.time() - 1})
        assert _answer(hub, people, "Avery", "approve").status_code == 409
        assert ask().status_code == 200
    # Stop also takes back an ask, without running anything, and not to ring the phones again at once.
    assert tablet.client.post("/v1/wall/steam", headers=tablet.h, json={"on": False}).json()["message"] == "Taken back"
    assert _answer(hub, people, "Avery", "approve").status_code == 409 and ask().status_code == 409
    assert not hub.calls


def test_a_wall_tablet_stops_the_steam(tablet, hub, people):
    assert _steam(people, {"on": True, "minutes": 10, "temp": 105}).status_code == 200
    r = tablet.client.post("/v1/wall/steam", headers=tablet.h, json={"on": False})
    assert r.status_code == 200 and hub.calls[-2][2]["hvac_mode"] == "off" and not hub.timers.pending("steam.off")


def test_the_switch_off_survives_a_restart(tablet, hub, people, tmp_path, config):
    """The hub stops while the steam runs, and comes back after the end has passed."""
    from hub.db import DB
    from hub.state import Hub

    assert _steam(people, {"on": True, "minutes": 10, "temp": 105}).status_code == 200
    again = Hub(config, hub.vault, DB(tmp_path / "hub.db"))
    calls = []

    async def call_service(domain, service, data):
        calls.append((domain, service, data))

    again.ha.call_service = call_service
    later = time.time() + 11 * 60
    asyncio.run(again.timers.tick(later))  # Home Assistant isn't read yet: it waits, it doesn't give up
    assert not calls and len(again.timers.pending("steam.off")) == 1
    again.home.states = dict(hub.home.states)
    asyncio.run(again.timers.tick(later))
    assert calls[0] == ("climate", "set_hvac_mode", {"entity_id": "climate.steam_shower", "hvac_mode": "off"})
    assert not again.timers.pending("steam.off")
    again.db.close()


def test_steam_always_has_an_end_and_the_blower_runs_after(tablet, hub, people):
    r = _steam(people, {"on": True, "minutes": 15, "temp": 110})
    assert r.status_code == 200, r.text
    assert r.json()["on"] and r.json()["ends_at"]
    assert ("climate", "set_hvac_mode", {"entity_id": "climate.steam_shower", "hvac_mode": "heat"}) in hub.calls
    off = hub.timers.pending("steam.off")
    assert len(off) == 1 and 14 * 60 < off[0]["due_at"] - time.time() <= 15 * 60
    hub.calls.clear()
    asyncio.run(hub.timers.tick(time.time() + 16 * 60))
    assert ("climate", "set_hvac_mode", {"entity_id": "climate.steam_shower", "hvac_mode": "off"}) in hub.calls
    assert ("switch", "turn_on", {"entity_id": "switch.shower_blower"}) in hub.calls
    assert not hub.timers.pending("steam.off") and len(hub.timers.pending("steam.fan_off")) == 1


def test_steam_off_is_tried_until_it_is_answered(tablet, hub, people):
    _steam(people, {"on": True, "minutes": 10, "temp": 105})
    works = hub.ha.call_service

    async def down(*_a):
        raise httpx.ConnectError("no")

    hub.ha.call_service = down
    r = _steam(people, {"on": False})
    assert r.status_code == 503 and "keeps trying" in r.text
    for _ in range(3):
        asyncio.run(hub.timers.tick(time.time() + 60))
        assert len(hub.timers.pending("steam.off")) == 1
    hub.ha.call_service = works
    # Back, but Home Assistant has lost the shower: a call would be taken and do nothing, so the hub keeps waiting.
    shower = hub.home.states.pop("climate.steam_shower")
    asyncio.run(hub.timers.tick(time.time() + 60))
    assert len(hub.timers.pending("steam.off")) == 1
    hub.home.states["climate.steam_shower"] = shower
    hub.calls.clear()
    asyncio.run(hub.timers.tick(time.time() + 60))
    assert hub.calls[0][2]["hvac_mode"] == "off" and not hub.timers.pending("steam.off")


def test_a_start_that_fails_is_switched_off(tablet, hub, people):
    calls = []

    async def half(domain, service, data):
        calls.append(data)
        if data.get("hvac_mode") == "heat":
            raise httpx.ReadTimeout("slow")

    hub.ha.call_service = half
    r = _steam(people, {"on": True, "minutes": 10, "temp": 105})
    assert r.status_code == 503 and any(c.get("hvac_mode") == "off" for c in calls)


def test_steam_limits_and_who_may(tablet, hub, home_client, people):
    for body in ({"minutes": 45, "temp": 110}, {"minutes": 15, "temp": 125}, {"minutes": 12, "temp": 110}):
        assert _steam(people, {"on": True, **body}).status_code == 400
    go = {"on": True, "minutes": 10, "temp": 105}
    theo = people["phones"]["Theo"]
    assert theo.client.post("/v1/wall/steam", headers=theo.h, json=go).status_code == 403
    ipad = _tablet(hub, home_client, "Den iPad", "iOS", area="basement_main_room")
    assert ipad.client.post("/v1/wall/steam", headers=ipad.h, json=go).status_code == 403
    assert not hub.calls and not hub.timers.pending("steam.off")
    hub.home.states["climate.steam_shower"]["state"] = "unavailable"
    assert _steam(people, go).status_code == 503


def test_countdown_to_school_and_to_bed(tablet, hub, monkeypatch, people):
    _at(hub, monkeypatch, "2026-12-01T07:40:00")
    monkeypatch.setattr(hub.housemode, "school_day", lambda d: (True, "School day"))
    bus = {"tile": "countdown", "params": {"target": "school_bus", "warn_min": 10, "alert_min": 3}}
    bed = {"tile": "countdown", "params": {"target": "first_kid_bedtime"}}
    got = _show(hub, tablet, bus, bed)
    assert got["countdown@0,0"]["line"].startswith("Shoes on by") and got["countdown@0,0"]["at"]
    assert got["countdown@4,0"]["title"] == "Theo's bedtime" and got["countdown@4,0"]["line"].startswith("Upstairs by")
    monkeypatch.setattr(hub.housemode, "school_day", lambda d: (False, "Winter break"))
    assert _show(hub, tablet, bus)["countdown@0,0"] == {"title": "School", "line": "Winter break"}


def test_a_childs_steps_are_ticked_for_the_day(tablet, hub, monkeypatch, people):
    _at(hub, monkeypatch, "2026-12-01T07:00:00")
    tile = {"tile": "chores", "params": {"person": "theo", "list": "get_ready", "steps": ["Dressed", "Teeth"]}}
    got = _show(hub, tablet, tile)["chores@0,0"]
    assert got["title"] == "Theo" and got["line"] == "2 to go"
    item = got["items"][0]
    body = {k: item[k] for k in ("kind", "id", "person", "list")}
    assert tablet.client.post("/v1/wall/tick", headers=tablet.h, json={**body, "done": True}).status_code == 200
    got = _show(hub, tablet, tile)["chores@0,0"]
    assert [x["done"] for x in got["items"]] == [True, False] and got["line"] == "1 to go"
    tablet.client.post("/v1/wall/tick", headers=tablet.h, json={**body, "done": False})
    assert _show(hub, tablet, tile)["chores@0,0"]["line"] == "2 to go"
    tablet.client.post("/v1/wall/tick", headers=tablet.h, json={**body, "done": True})
    _at(hub, monkeypatch, "2026-12-02T07:00:00")
    assert _show(hub, tablet, tile)["chores@0,0"]["line"] == "2 to go"


def test_board_chores_on_the_wall(tablet, hub, people):
    theo = people["theo"]["id"]
    hub.db.update("people", "id", theo, {"family_board_id": "theo-b"})
    hub.smart.chores = {theo: {"items": [
        {"id": 4, "title": "Set the table", "done": False, "waiting": False, "locked": False},
        {"id": 5, "title": "Feed the cats", "done": True, "waiting": False, "locked": False},
        {"id": 6, "title": "Bath", "done": False, "waiting": False, "locked": True}]}}
    sent = []

    async def chore_done(item, person, day=None):
        sent.append((item, person))

    hub.family_board.chore_done = chore_done
    got = _show(hub, tablet, {"tile": "chores"})["chores@0,0"]
    assert got["line"] == "2 left" and got["items"][0]["who"] == "Theo"
    post = lambda i: tablet.client.post("/v1/wall/tick", headers=tablet.h,  # noqa: E731
                                        json={"kind": "chore", "id": i, "person": theo})
    assert post("4").status_code == 200 and sent == [("4", "theo-b")]
    assert _show(hub, tablet, {"tile": "chores"})["chores@0,0"]["line"] == "1 left"
    assert post("6").status_code == 409 and post("99").status_code == 404 and len(sent) == 1
    kid = people["phones"]["Theo"]
    r = kid.client.post("/v1/wall/tick", headers=kid.h, json={"kind": "chore", "id": "4", "person": theo})
    assert r.status_code == 403


def test_energy_says_so_when_nothing_measures_it(tablet, hub):
    for k in [k for k, v in hub.home.states.items() if (v.get("attributes") or {}).get("device_class") == "power"]:
        del hub.home.states[k]
    assert "measures" in _show(hub, tablet, {"tile": "energy"})["energy@0,0"]["line"]
    for eid, name, v, unit in (("sensor.mains", "Whole House Power", "2.4", "kW"),
                               ("sensor.dryer", "Dryer Power", "900", "W"),
                               ("sensor.panel", "panel B Power Minute Average", "2.6", "kW"),
                               ("sensor.rest", "Balance Power Minute Average", "2.6", "kW"),
                               ("sensor.lamp", "Desk Lamp Electric Consumption [W]", "6", "W"),
                               ("sensor.gone", "Gone Power", "unavailable", "W")):
        hub.home.states[eid] = {"entity_id": eid, "state": v, "attributes": {
            "friendly_name": name, "device_class": "power", "unit_of_measurement": unit}}
    got = _show(hub, tablet, {"tile": "energy"})["energy@0,0"]
    assert got["watts"] == 2400 and got["rows"] == [
        {"name": "Panel B", "watts": 2600}, {"name": "Dryer", "watts": 900}, {"name": "Desk Lamp", "watts": 6}]


def test_cameras_tree_and_ask(tablet, hub, home_client, people, monkeypatch):
    hub.frigate._info = {"front_door": {"name": "Front Door", "enabled": True, "online": True}}
    monkeypatch.setattr(hub.camera_sense, "allowed_cameras",
                        lambda s: {"front_door"} if hub.policy.has(s, "cameras") else set())
    tiles = ({"tile": "cameras"}, {"tile": "tree"}, {"tile": "ask"})
    got = _show(hub, tablet, *tiles)
    assert got["cameras@0,0"]["cameras"][0]["snapshot_url"] == "/v1/cameras/front_door/snapshot.jpg"
    assert got["tree@4,0"]["available"] is False and got["tree@4,0"]["line"]
    assert got["ask@8,0"]["ready"] is False and got["ask@8,0"]["chips"] == []
    ipad = _tablet(hub, home_client, "Den iPad", "iOS")
    assert _show(hub, ipad, *tiles)["cameras@0,0"]["cameras"] == []

    async def view(can_save):
        return {"on": True, "note": None, "summary": "Candle", "brightness": 60, "vibe": "candle",
                "vibes": [{"id": "candle", "name": "Candle", "symbol": "x"}]}

    monkeypatch.setattr(hub, "tree_lights", SimpleNamespace(enabled=True, view=view))
    tree = _show(hub, tablet, *tiles)["tree@4,0"]
    assert tree["vibes"] == [{"id": "candle", "name": "Candle"}] and tree["line"] == "Now: Candle"


def test_a_child_gets_no_steam_cameras_or_energy(hub, people):
    theo = people["phones"]["Theo"]
    assert _show(hub, theo, {"tile": "steam"}, {"tile": "cameras"}, {"tile": "energy"}, {"tile": "clock"}) == {}


def test_a_wall_tablet_updates_itself_from_the_hub(tablet, hub, people):
    from tests.test_tvapp import CERT_A, make_apk

    apk = make_apk(CERT_A)
    hub.vault.set("github.tv_app_token", "gh-token")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/releases"):
            return httpx.Response(200, json=[
                {"tag_name": "phone-9.0.0", "draft": False, "assets": [{"id": 1, "name": "ThomasCreekPhone.apk"}]},
                {"tag_name": "wall-0.2.0", "draft": False, "assets": [
                    {"id": 7, "name": "ThomasCreekWall.apk", "size": len(apk)},
                    {"id": 8, "name": "wall-update.json"}]}])
        if request.url.path.endswith("/7"):
            return httpx.Response(200, content=apk)
        return httpx.Response(200, json={"versionCode": 2, "versionName": "0.2.0"})

    hub.tv_app._transport = httpx.MockTransport(handler)
    got = tablet.client.get("/v1/wall/update?version_code=1", headers=tablet.h).json()
    assert got["version_code"] == 2 and got["tag"] == "wall-0.2.0" and got["signer_sha256"]
    assert tablet.client.get(got["apk_path"], headers=tablet.h).content == apk
    assert tablet.client.get("/v1/wall/update?version_code=2", headers=tablet.h).json()["up_to_date"]
    assert hub.phone_app.latest() is None
    avery = people["phones"]["Avery"]
    assert avery.client.get("/v1/wall/update", headers=avery.h).status_code == 403


def test_a_slow_tile_shows_what_it_last_showed(tablet, hub, monkeypatch):
    calls = []

    async def meals(_s, _t):
        calls.append(1)
        if len(calls) > 1:
            await asyncio.sleep(0.5)
        return {"line": f"read {len(calls)}"}

    monkeypatch.setattr(walltiles, "TILE_WAIT_S", 0.05)
    monkeypatch.setattr(hub.wall_tiles.cards, "meals", meals)
    monkeypatch.setattr(hub.wall_tiles.cards, "shopping", meals)
    assert _show(hub, tablet, {"tile": "meals"})["meals@0,0"]["line"] == "read 1", "nothing kept yet: it waits"

    def again():
        return tablet.client.get("/v1/wall/data", headers=tablet.h).json()["tiles"]["meals@0,0"]["line"]

    began = time.monotonic()
    assert again() == "read 1" and time.monotonic() - began < 0.4
    assert again() == "read 1" and len(calls) == 2, "one read at a time"
    time.sleep(0.7)
    monkeypatch.setattr(walltiles, "TILE_WAIT_S", 0.0)
    assert again() == "read 2", "the slow read arrived meanwhile"
    monkeypatch.setattr(walltiles, "LAST_KEEP_S", 0.0)
    assert again().startswith("read ") and hub.wall_tiles._last.keys() != set(), "too old: it waits again"
    got = _show(hub, tablet, {"tile": "shopping"})["shopping@0,0"]["line"]
    assert got == f"read {len(calls)}", "a press: never kept"
    assert not any("'shopping'" in k for k in hub.wall_tiles._last)


def test_other_requests_get_a_turn_between_two_tiles(tablet, hub, monkeypatch):
    """A page of cards made in one go held the event loop, and every other caller, for over a second on the NAS."""
    made, turns = [], []

    def card(_s, _t):
        made.append(len(turns))
        return {"line": "here"}

    async def page():
        async def others():
            while True:
                turns.append(1)
                await asyncio.sleep(0)

        busy = asyncio.create_task(others())
        layout = [{"tile": k, "x": 0, "y": n, "w": 4, "h": 1} for n, k in enumerate(kinds)]
        got = await hub.wall_tiles.data(None, SimpleNamespace(role="adult"), [layout])
        busy.cancel()
        return got

    kinds = ("meals", "shopping", "open_things", "lights_on")
    for k in kinds:
        monkeypatch.setattr(hub.wall_tiles.cards, k, card)
    assert len(asyncio.run(page())) == 4
    assert len(set(made)) == 4, "each card is made in a turn of its own"


def test_a_first_read_that_takes_long_is_left_out_and_follows(tablet, hub, monkeypatch):
    said, fail = [], []

    async def slow(_s, _t):
        await asyncio.sleep(0.4)
        if fail:
            raise ValueError("gone")
        return {"line": "read"}

    monkeypatch.setattr(walltiles, "TILE_FIRST_S", 0.05)
    monkeypatch.setattr(walltiles, "TILE_WAIT_S", 0.05)
    monkeypatch.setattr(hub.wall_tiles, "_changed", lambda: said.append(1))
    monkeypatch.setattr(hub.wall_tiles.cards, "meals", slow)
    began = time.monotonic()
    assert "meals@0,0" not in _show(hub, tablet, {"tile": "meals"}) and time.monotonic() - began < 0.4

    def again():
        return tablet.client.get("/v1/wall/data", headers=tablet.h).json()["tiles"].get("meals@0,0")

    assert again() is None
    time.sleep(0.6)
    assert said == [1], "the tablets are told once, however many asked"
    assert again()["line"] == "read"
    time.sleep(0.6)
    assert said == [1], "a later read tells nobody, so they never ask in circles"
    fail.append(1)
    hub.wall_tiles._last.clear()
    assert again() is None
    time.sleep(0.6)
    assert again()["line"].startswith("The hub couldn't read") and len(said) == 2


def test_kept_posters_belong_to_one_viewer(hub, tablet, monkeypatch):
    s = hub.subject_for(hub.db.device(tablet.device_id), True)
    sc = Screen("Projector", "tv1", who="p:grown")
    monkeypatch.setattr(hub.wall_media, "screen", lambda _s, _p: sc)
    grown = hub.wall_media.viewer(s, {"tile": "media"})
    sc = Screen("Projector", "tv1", who="p:child", kids=True, allowed={"G"})
    assert hub.wall_media.viewer(s, {"tile": "media"}) != grown
    monkeypatch.setattr(hub.wall_media, "now", lambda _s, _sc: {"line": "Off"})
    last = {"title": "Watch", "media": {"now": {"line": "On"}, "items": [1]}}
    got = hub.wall_media.renewed(s, {"tile": "media"}, last)
    assert got == {"title": "Watch", "media": {"now": {"line": "Off"}, "items": [1]}}
