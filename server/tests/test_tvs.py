"""The phone sees every TV and changes one: /v1/tvs, settings, actions and config_changed."""

from __future__ import annotations

import time

from hub.routes.home import shape_event
from hub.tvapp import AdbResult
from hub.tvfleet import report
from hub.upnext import resume_at, who_key

from tests.test_tv_api import TV_ID, Clock, Key, _auth, _config, _enroll, _token
from tests.test_tv_fleet import BODY


def _tv(hub, home_client, key: Key | None = None):
    key = key or Key()
    _enroll(home_client, key, TV_ID, "Living room")
    hub.tv_app.set_tv(TV_ID, status="approved", room="living_room")
    token = _token(home_client, key, Clock())["access_token"]
    return key, _auth(token)


def _screen(hub):
    subject = hub.tv_app.subject_for(hub.tv_app.tvs()[TV_ID], TV_ID, None)
    return hub.bus.subscribe(lambda ev: shape_event(hub, subject, ev), None, device_id=f"tv:{TV_ID}", tv=True)


def _drain(queue) -> list[dict]:
    out = []
    while not queue.empty():
        out.append(queue.get_nowait())
    return out


def test_the_phone_lists_every_tv_with_what_is_on(hub, home_client, people):
    _, headers = _tv(hub, home_client)
    dylan, avery, theo = (people["phones"][n] for n in ("Dylan", "Avery", "Theo"))
    report(hub, TV_ID, BODY, time.time())
    posted = home_client.post("/v1/tv/state", headers=headers, json={
        "foreground": True,
        "playing": {"channel_key": "xc:thomas-creek:10", "title": "Newsroom", "name": "CNN", "kind": "live"},
        "health": {"app_version": "1.5.0", "last_error": "EPG timed out"},
    })
    assert posted.status_code == 200, posted.text

    assert theo.client.get("/v1/tvs", headers=theo.h).status_code == 403
    page = avery.client.get("/v1/tvs", headers=avery.h)
    assert page.status_code == 200, page.text
    row = page.json()["tvs"][0]
    assert row["id"] == TV_ID and row["name"] == "Living room" and row["room"] == "living_room"
    assert row["online"] is True and row["health"] == "ok" and row["status"] == "approved"
    assert row["app_version"] == "1.5.0" and row["last_error"] == "EPG timed out"
    shown = dict(row["now_playing"])
    assert shown.pop("poster_url")  # the programme's poster or the channel's logo, for the phone's bar
    assert shown == {"kind": "live", "title": "Newsroom", "name": "CNN", "channel_key": "xc:thomas-creek:10"}
    assert row["model"] == "onn. 4K Streaming Box" and row["screenshot"] is None and row["settings_rev"] == 0

    one = dylan.client.get(f"/v1/tvs/{TV_ID}", headers=dylan.h).json()
    assert one["device"]["cpu_pct"] == 12 and one["settings"] == {} and "restart_app" in one["actions"]
    assert dylan.client.get("/v1/tvs/tv_nope_0000000000", headers=dylan.h).status_code == 404


def test_a_quiet_tv_is_offline_and_shows_nothing_playing(hub, home_client, people):
    _tv(hub, home_client)
    tvs = hub.tv_app.tvs()
    tvs[TV_ID].update(playing={"title": "Old"}, state_at=time.time() - 600, last_seen_at=time.time() - 600,
                      last_config_at=time.time() - 600)
    hub.tv_app._save_tvs(tvs)
    dylan = people["phones"]["Dylan"]
    row = dylan.client.get("/v1/tvs", headers=dylan.h).json()["tvs"][0]
    assert row["online"] is False and row["health"] == "offline" and row["now_playing"] is None


def test_a_phone_change_reaches_the_tv_config_at_once(hub, home_client, people):
    key, headers = _tv(hub, home_client)
    dylan = people["phones"]["Dylan"]
    clock = Clock()
    first = _config(home_client, key, clock.next())
    assert first.json()["settings"] == {} and first.json()["settings_rev"] == 0
    tag = first.headers["etag"]
    screen = _screen(hub)

    changed = dylan.client.patch(f"/v1/tvs/{TV_ID}/settings", headers=dylan.h, json={"settings": {
        "favorites": ["xc:thomas-creek:10", "xc:thomas-creek:10", "iptv-org:CNN.us"],
        "hidden_categories": ["Adult"], "parental": {"locked": True, "max_rating": "PG"},
        "home_rows": ["continue", "live_now"], "language": "en-US",
        "player": {"autoplay_next": False, "subtitles": "auto"},
    }})
    assert changed.status_code == 200, changed.text
    assert changed.json()["settings_rev"] == 1
    assert changed.json()["settings"]["favorites"] == ["xc:thomas-creek:10", "iptv-org:CNN.us"]
    events = _drain(screen.queue)
    assert [e["type"] for e in events] == ["config_changed"]
    assert events[0]["data"]["install_id"] == TV_ID and events[0]["data"]["settings_rev"] == 1

    pulled = _config(home_client, key, clock.next(), {"If-None-Match": tag})
    assert pulled.status_code == 200
    assert pulled.json()["settings"]["parental"] == {"locked": True, "max_rating": "PG"}
    assert pulled.json()["settings_rev"] == 1

    # null removes a setting; rename and room in the same call send one event.
    again = dylan.client.patch(f"/v1/tvs/{TV_ID}/settings", headers=dylan.h, json={
        "name": "Family room", "room": "living_room", "settings": {"language": None}})
    assert again.status_code == 200, again.text
    assert "language" not in again.json()["settings"] and again.json()["settings_rev"] == 2
    assert [e["type"] for e in _drain(screen.queue)] == ["config_changed"]
    assert hub.tv_app.tvs()[TV_ID]["name"] == "Family room"

    for bad, message in (
        ({"settings": {"picture": {"mode": "vivid"}}}, "Picture and audio stay on each TV."),
        ({"settings": {"volume": 3}}, "volume isn't a TV setting the hub keeps."),
        ({"settings": {"favorites": ["http://evil.example/x"]}}, "favorites has an entry the hub can't use."),
        ({"settings": {"parental": {"pin": "1234"}}}, "parental takes locked and max_rating. A PIN stays on the TV."),
        ({"profile": "teen"}, "Profile is adult or kids."),
    ):
        refused = dylan.client.patch(f"/v1/tvs/{TV_ID}/settings", headers=dylan.h, json=bad)
        assert refused.status_code == 400 and refused.json()["message"] == message, refused.text
    assert _drain(screen.queue) == []
    theo = people["phones"]["Theo"]
    assert theo.client.patch(f"/v1/tvs/{TV_ID}/settings", headers=theo.h, json={"settings": {}}).status_code == 403


def test_a_change_on_the_tv_is_kept_and_the_last_write_wins(hub, home_client, people):
    _, headers = _tv(hub, home_client)
    dylan = people["phones"]["Dylan"]
    dylan.client.patch(f"/v1/tvs/{TV_ID}/settings", headers=dylan.h, json={"settings": {"hidden_categories": ["Adult"]}})
    from_tv = home_client.post("/v1/tv/settings", headers=headers,
                               json={"settings": {"hidden_categories": ["Adult", "Sports"]}, "base_rev": 0})
    assert from_tv.status_code == 200, from_tv.text
    assert from_tv.json()["settings"]["hidden_categories"] == ["Adult", "Sports"] and from_tv.json()["settings_rev"] == 2
    # The TV can't rename or move itself through this route.
    home_client.post("/v1/tv/settings", headers=headers, json={"settings": {}, "name": "Hacked"})
    assert hub.tv_app.tvs()[TV_ID]["name"] == "Living room"
    assert dylan.client.post("/v1/tv/settings", headers=dylan.h, json={"settings": {}}).status_code == 403


def test_kid_and_lineup_changes_reach_every_tv(hub, home_client):
    _tv(hub, home_client)
    screen = _screen(hub)
    hub.tv_app.set_kids_categories(["Kids"])
    events = _drain(screen.queue)
    assert [e["type"] for e in events] == ["config_changed"] and events[0]["data"]["install_id"] is None


def test_actions_go_through_the_tv_app_when_it_is_online(hub, home_client, people, monkeypatch):
    # As on a hub without adb, even where the test machine has it installed.
    from hub import tvapp_common
    monkeypatch.setattr(tvapp_common.Adb, "available", property(lambda self: False))
    _, headers = _tv(hub, home_client)
    dylan = people["phones"]["Dylan"]
    report(hub, TV_ID, BODY, time.time())
    screen = _screen(hub)

    restart = dylan.client.post(f"/v1/tvs/{TV_ID}/actions", headers=dylan.h, json={"action": "restart_app"})
    assert restart.status_code == 200, restart.text
    assert restart.json()["via"] == "app"
    basic = dylan.client.post(f"/v1/tvs/{TV_ID}/actions", headers=dylan.h, json={"action": "screenshot"})
    assert basic.status_code == 409 and basic.json()["error"] in ("no_adb", "no_address")
    assert dylan.client.get(f"/v1/tvs/{TV_ID}", headers=dylan.h).json()["can_screenshot"] is False
    report(hub, TV_ID, dict(BODY, capability="root"), time.time())
    shot = dylan.client.post(f"/v1/tvs/{TV_ID}/actions", headers=dylan.h, json={"action": "screenshot"})
    assert shot.json()["via"] == "app"
    events = _drain(screen.queue)
    assert [e["data"]["action"] for e in events] == ["restart_app", "screenshot"]

    png = b"\x89PNG\r\n\x1a\nfake"
    saved = home_client.post(f"/v1/tv/fleet/screenshot?command={shot.json()['id']}", headers=headers, content=png)
    assert saved.status_code == 200, saved.text
    row = dylan.client.get(f"/v1/tvs/{TV_ID}", headers=dylan.h).json()
    assert row["screenshot"]["url"].startswith(f"/v1/tvs/{TV_ID}/screenshot?t=")
    picture = dylan.client.get(row["screenshot"]["url"], headers=dylan.h)
    assert picture.status_code == 200 and picture.content == png

    play = dylan.client.post(f"/v1/tvs/{TV_ID}/actions", headers=dylan.h,
                             json={"action": "play", "channel_key": "xc:thomas-creek:10"})
    assert play.status_code == 200, play.text
    sent = _drain(screen.queue)
    assert sent[0]["type"] == "tv_command" and sent[0]["data"]["channel_key"] == "xc:thomas-creek:10"
    bad = dylan.client.post(f"/v1/tvs/{TV_ID}/actions", headers=dylan.h, json={"action": "self_destruct"})
    assert bad.status_code == 400
    no_build = dylan.client.post(f"/v1/tvs/{TV_ID}/actions", headers=dylan.h, json={"action": "update"})
    assert no_build.status_code == 409 and no_build.json()["message"] == "The hub doesn't have a TV app build yet."


def test_an_offline_tv_is_restarted_over_adb(hub, home_client, people):
    _tv(hub, home_client)
    tvs = hub.tv_app.tvs()
    tvs[TV_ID].update(ip="10.0.1.21", state_at=0, last_seen_at=0, last_config_at=0)
    hub.tv_app._save_tvs(tvs)
    calls: list[list[str]] = []
    replies = {"connect": "connected to 10.0.1.21:5555", "get-state": "device"}

    async def fake(args, timeout):
        calls.append(args)
        if args[0] == "connect":
            return AdbResult(0, replies["connect"])
        if "get-state" in args:
            return AdbResult(0, replies["get-state"])
        return AdbResult(0, "Events injected: 1")

    hub.tv_app.adb._run = fake
    hub.tv_app.adb.binary = "sh"  # anything on PATH, so `available` is true
    dylan = people["phones"]["Dylan"]
    restart = dylan.client.post(f"/v1/tvs/{TV_ID}/actions", headers=dylan.h, json={"action": "restart_app"})
    assert restart.status_code == 200, restart.text
    assert restart.json()["via"] == "adb"
    assert any("force-stop" in call for call in calls) and any("monkey" in call for call in calls)

    png = b"\x89PNG\r\n\x1a\nscreen"

    async def raw(args, timeout):
        calls.append(args)
        return png

    hub.tv_app.adb.raw_runner = raw
    assert dylan.client.get(f"/v1/tvs/{TV_ID}", headers=dylan.h).json()["can_screenshot"] is True
    taken = dylan.client.post(f"/v1/tvs/{TV_ID}/actions", headers=dylan.h, json={"action": "screenshot"})
    assert taken.status_code == 200, taken.text
    assert taken.json()["via"] == "adb" and ["-s", "10.0.1.21:5555", "exec-out", "screencap", "-p"] in calls
    url = dylan.client.get(f"/v1/tvs/{TV_ID}", headers=dylan.h).json()["screenshot"]["url"]
    assert dylan.client.get(url, headers=dylan.h).content == png

    replies["get-state"] = "unauthorized"
    blocked = dylan.client.post(f"/v1/tvs/{TV_ID}/actions", headers=dylan.h, json={"action": "open_app"})
    assert blocked.status_code == 409
    assert blocked.json()["message"] == "Living room needs one Allow for the hub: press Allow on the TV, then try again."
    shot = dylan.client.post(f"/v1/tvs/{TV_ID}/actions", headers=dylan.h, json={"action": "screenshot"})
    assert shot.status_code == 409 and shot.json()["error"] == "needs_allow"


def test_phones_never_see_config_changed(hub, people):
    dylan = hub.subject_for(hub.db.device(people["phones"]["Dylan"].device_id), True)
    assert shape_event(hub, dylan, {"type": "config_changed", "data": {"install_id": None}}) is None



def test_a_kids_tv_is_sent_only_kids_titles(hub, home_client, people, monkeypatch):
    _tv(hub, home_client)
    hub.tv_app.set_tv(TV_ID, profile="kids")
    report(hub, TV_ID, BODY, time.time())
    dylan = people["phones"]["Dylan"]
    catalog = hub.tv_catalog
    films = {"vod:1": {"id": "vod:1", "name": "Bluey Movie", "category": "Kids", "rating": "G"},
             "vod:2": {"id": "vod:2", "name": "Heat", "category": "Action", "rating": "R"},
             "vod:3": {"id": "vod:3", "name": "Scary Cartoon", "category": "Kids", "rating": "PG-13"}}
    monkeypatch.setattr(catalog, "known_row", lambda bucket, ref: films.get(ref))
    monkeypatch.setattr(catalog, "_is_kids", lambda category: category == "Kids")
    monkeypatch.setattr(catalog, "channel", lambda key: {"key": key, "kids": key.endswith(":1")})

    def send(**body):
        return dylan.client.post(f"/v1/tvs/{TV_ID}/actions", headers=dylan.h, json={"action": "play", **body})

    assert send(movie_id="vod:1").status_code == 200
    for refused in (send(movie_id="vod:2"), send(movie_id="vod:3"), send(movie_id="vod:9"),
                    send(channel_key="xc:thomas-creek:10"), send(episode_id="ep:5")):
        assert refused.status_code == 403 and refused.json()["error"] == "kids_tv", refused.text
    assert send(channel_key="xc:thomas-creek:1").status_code == 200


def test_the_cast_list_leaves_out_test_and_old_tvs(hub, home_client, people):
    _tv(hub, home_client)
    dylan = people["phones"]["Dylan"]
    assert [row["id"] for row in dylan.client.get("/v1/tvs?send=true", headers=dylan.h).json()["tvs"]] == [TV_ID]
    tvs = hub.tv_app.tvs()
    old = time.time() - 30 * 86400
    tvs[TV_ID].update(state_at=old, last_seen_at=old, last_config_at=old)
    hub.tv_app._save_tvs(tvs)
    assert dylan.client.get("/v1/tvs?send=true", headers=dylan.h).json()["tvs"] == []
    assert len(dylan.client.get("/v1/tvs", headers=dylan.h).json()["tvs"]) == 1


def test_the_cast_list_shows_a_tv_paired_twice_once_and_no_emulators(hub, home_client, people):
    _tv(hub, home_client)
    tvs = hub.tv_app.tvs()
    now = time.time()
    base = dict(tvs[TV_ID])
    tvs[TV_ID].update(name="Apple TV", model="AppleTV14,1", last_seen_at=now - 3 * 86400)
    tvs["tv_again_000000000001"] = {**base, "name": "Apple TV", "model": "AppleTV14,1", "last_seen_at": now - 60}
    tvs["tv_emulator_00000001"] = {**base, "name": "sdk_google_atv64_arm64", "model": "sdk_google_atv64_arm64",
                                   "last_seen_at": now - 60}
    tvs["tv_simulator_0000001"] = {**base, "name": "Apple TV", "model": "arm64", "last_seen_at": now - 60}
    hub.tv_app._save_tvs(tvs)
    dylan = people["phones"]["Dylan"]
    listed = [row["id"] for row in dylan.client.get("/v1/tvs?send=true", headers=dylan.h).json()["tvs"]]
    assert listed == ["tv_again_000000000001"]
    assert len(dylan.client.get("/v1/tvs", headers=dylan.h).json()["tvs"]) == 4


def test_the_phone_that_cast_something_can_pause_skip_and_stop_it(hub, home_client, people):
    _, headers = _tv(hub, home_client)
    home_client.post("/v1/tv/state", headers=headers, json={"foreground": True, "playing": {
        "kind": "movie", "movie_id": "vod:thomas-creek:7", "title": "Paddington", "position_s": 600, "duration_s": 5400}})
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    now = dylan.client.get("/v1/tvs?send=true", headers=dylan.h).json()["tvs"][0]["now_playing"]
    assert now["title"] == "Paddington" and now["position_s"] == 600 and now["duration_s"] == 5400
    assert now["poster_url"]  # the bar shows the film's poster
    screen = _screen(hub)

    def act(**body):
        return dylan.client.post(f"/v1/tvs/{TV_ID}/actions", headers=dylan.h, json=body)

    assert act(action="pause").json()["message"] == "Pause sent to Living room."
    assert act(action="resume").status_code == 200
    assert act(action="seek", position_s=630).status_code == 200
    assert act(action="seek", position_s="soon").status_code == 400
    assert act(action="stop").json()["message"] == "Stop sent to Living room."
    events = _drain(screen.queue)
    presses = [e["data"] for e in events if e["type"] == "tv_remote"]
    assert [(p["command"], p.get("position_s")) for p in presses] == [("pause", None), ("play", None), ("seek", 630)]
    assert [e["data"]["action"] for e in events if e["type"] == "tv_command"] == ["stop"]
    # A child can't drive the house's TVs from this list.
    assert theo.client.post(f"/v1/tvs/{TV_ID}/actions", headers=theo.h, json={"action": "stop"}).status_code == 403

    tvs = hub.tv_app.tvs()
    gone = time.time() - 600
    tvs[TV_ID].update(state_at=gone, last_seen_at=gone, last_config_at=gone)
    hub.tv_app._save_tvs(tvs)
    off = act(action="pause")
    assert off.status_code == 409 and off.json()["message"] == "Living room is offline."


def test_a_film_sent_without_a_place_goes_on_where_the_sender_stopped(hub, home_client, people):
    """A film sent to a TV whose app was closed began at 0:00 (Dec 28 2026): the TV only knew the place once its own
    lists had loaded, and the first beat then wiped the saved one."""
    _, headers = _tv(hub, home_client)
    dylan, me_id = people["phones"]["Dylan"], people["dylan"]["id"]
    film = {"kind": "movie", "movie_id": "vod:thomas-creek:7", "title": "Paddington"}
    me = who_key(person=me_id)

    def beat(position, person=None):
        body = {"foreground": True, "playing": {**film, "position_s": position, "duration_s": 5400}}
        if person:
            body["person_id"] = person
        assert home_client.post("/v1/tv/state", headers=headers, json=body).status_code == 200

    def send(**more):
        sent = dylan.client.post(f"/v1/tvs/{TV_ID}/actions", headers=dylan.h,
                                 json={"action": "play", "movie_id": film["movie_id"], **more})
        assert sent.status_code == 200, sent.text
        return hub.tv_app.pending_commands(TV_ID)[-1].get("resume")

    beat(1500)
    assert send() == 1500  # nobody was named: the TV's own place
    beat(272, me_id)
    assert send() == 272  # Dylan's own
    beat(4, me_id)  # began at the beginning after all, and stopped at once
    assert resume_at(hub, me, movie_id=film["movie_id"])["position_s"] == 272
    beat(31, me_id)
    assert resume_at(hub, me, movie_id=film["movie_id"])["position_s"] == 31
    beat(5390, me_id)
    assert send() is None  # watched to the end: from the beginning
    beat(1500, people["avery"]["id"])  # Dylan has seen it: someone else half way through changes nothing for him
    assert send() is None
    assert hub.tv_app.enqueue_command(TV_ID, {"action": "play", **film, "resume": 0}, me)["resume"] == 0


def test_an_episode_keeps_its_place_only_for_itself(hub, home_client, people):
    _, headers = _tv(hub, home_client)
    first, second = ({"kind": "episode", "series_id": "series:thomas-creek:50", "episode_id": f"ep:thomas-creek:{n}"}
                     for n in (900, 901))

    def beat(episode, position):
        home_client.post("/v1/tv/state", headers=headers, json={"playing": {**episode, "position_s": position}})

    def place(episode):
        return hub.tv_app.enqueue_command(TV_ID, {"action": "play", **episode}).get("resume")

    beat(first, 600)
    beat(first, 3)
    assert place(first) == 600 and place(second) is None
    beat(second, 3)
    assert place(second) is None and place(first) is None
