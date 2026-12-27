"""Move what's playing to another room, from the same second."""

from __future__ import annotations

import time
from datetime import UTC, datetime

from tests.test_tv_api import KID_TV, TV_ID, Clock, Key, _auth, _enroll, _token

BED = "tv_bed_0123456789abcd"


def _two_tvs(hub, home_client):
    office, bed = Key(), Key()
    _enroll(home_client, office, TV_ID, "Living room")
    _enroll(home_client, bed, BED, "Bedroom")
    hub.tv_app.set_tv(TV_ID, status="approved", room="living_room", media_entity="media_player.living")
    hub.tv_app.set_tv(BED, status="approved", room="bedroom")
    hub.tv_app.set_lineup([
        {"name": "CNN", "source": "thomas-creek", "stream_id": "10", "kids": False},
        {"name": "Cartoon", "source": "thomas-creek", "stream_id": "11", "kids": True},
    ])
    hub.config.hub.live_actions = ["tv.play", "tv.stop"]
    return office, bed


def test_position_is_kept_and_devices_list_the_tvs(hub, home_client, people):
    office, _bed = _two_tvs(hub, home_client)
    clock = Clock()
    auth = _auth(_token(home_client, office, clock)["access_token"])
    reported = home_client.post("/v1/tv/state", headers=auth, json={
        "playing": {"channel_key": "xc:thomas-creek:10", "title": "Newsroom", "name": "CNN", "position_s": 87.4,
                    "movie_id": "not a url"},
    })
    assert reported.status_code == 200, reported.text
    dylan = people["phones"]["Dylan"]
    devices = dylan.client.get("/v1/tv/devices", headers=dylan.h)
    assert devices.status_code == 200, devices.text
    by_id = {row["id"]: row for row in devices.json()["devices"]}
    assert set(by_id) == {TV_ID, BED}
    assert by_id[TV_ID]["playing"]["position_s"] == 87
    assert by_id[TV_ID]["playing"]["title"] == "Newsroom"
    assert "movie_id" not in by_id[TV_ID]["playing"]
    assert by_id[TV_ID]["media_entity"] == "media_player.living"
    assert by_id[TV_ID]["room"] == "living_room" and by_id[TV_ID]["online"] is True
    players = dylan.client.get("/v1/tv/players", headers=dylan.h).json()["tvs"]
    living = next(row for row in players if row["id"] == TV_ID)
    assert living["playing"]["position_s"] == 87
    bad = home_client.post("/v1/tv/state", headers=auth, json={"playing": {"title": "Newsroom", "position_s": 999999}})
    assert bad.status_code == 400 and bad.json()["error"] == "bad_request"


def test_handoff_resumes_on_the_other_tv_then_stops_the_first(hub, home_client, people):
    office, bed = _two_tvs(hub, home_client)
    clock = Clock()
    auth = _auth(_token(home_client, office, clock)["access_token"])
    home_client.post("/v1/tv/state", headers=auth, json={
        "playing": {"channel_key": "xc:thomas-creek:10", "title": "Newsroom", "name": "CNN", "position_s": 125},
    })
    dylan = people["phones"]["Dylan"]
    moved = dylan.client.post("/v1/tv/handoff", headers=dylan.h, json={"from_device": TV_ID, "to_device": BED})
    assert moved.status_code == 200, moved.text
    body = moved.json()
    assert body["ok"] is True and body["moved"] is False and body["pending"] is True
    assert body["from"] == TV_ID and body["to"] == BED
    assert "Newsroom" in body["message"] and "Bedroom" in body["message"]
    play = hub.tv_app.pending_commands(BED)[0]
    assert not hub.tv_app.pending_commands(TV_ID)
    dest = _auth(_token(home_client, bed, clock, BED)["access_token"])
    home_client.post("/v1/tv/commands/ack", headers=dest, json={"ids": [play["id"]]})
    assert not hub.tv_app.pending_commands(TV_ID)
    picture = {"playing": {"channel_key": play["channel_key"], "position_s": 125}}
    for _ in range(2):
        assert home_client.post("/v1/tv/state", headers=dest, json=picture).status_code == 200
    assert len(hub.tv_app.pending_commands(TV_ID)) == 1
    stop = hub.tv_app.pending_commands(TV_ID)[0]
    assert play["action"] == "play" and play["channel_key"] == "xc:thomas-creek:10" and play["resume"] == 125
    assert play["kind"] == "live" and "://" not in str(play)
    assert stop["action"] == "stop"
    assert body["command_id"] == play["id"]

    again = dylan.client.get("/v1/tv/devices", headers=dylan.h).json()["devices"]
    assert again[0]["id"] == BED and again[0]["usual"] is True

    quiet = dylan.client.post("/v1/tv/handoff", headers=dylan.h, json={"from_device": BED, "to_device": BED})
    assert quiet.status_code == 200 and quiet.json()["ok"] is False and "already" in quiet.json()["message"]

    home_client.post("/v1/tv/state", headers=_auth(_token(home_client, bed, clock, BED)["access_token"]),
                     json={"playing": None})
    empty = dylan.client.post("/v1/tv/handoff", headers=dylan.h, json={"from_device": BED, "to_device": TV_ID})
    assert empty.status_code == 200 and empty.json() == {
        "ok": False, "moved": False, "message": "Nothing is playing on Bedroom", "from": BED, "to": TV_ID}
    assert [row["action"] for row in hub.tv_app.pending_commands(TV_ID)] == ["stop"]

    by_player = dylan.client.post("/v1/tv/handoff", headers=dylan.h,
                                  json={"from_device": "media_player.living", "to_device": "no-such-tv"})
    assert by_player.status_code == 404 and by_player.json()["message"]


def test_a_move_with_one_login_frees_it_when_the_other_tv_answers(hub, home_client, people):
    from hub import iptvplay
    from tests.test_tv_phone import _login

    office, bed = _two_tvs(hub, home_client)
    hub.tv_catalog.ingest(vod=[{"stream_id": 101, "name": "Kids Movie", "category_id": "4"}],
                          vod_categories=[{"category_id": "4", "category_name": "Kids"}])
    _login(hub)
    film = "vod:thomas-creek:101"
    clock = Clock()
    source = _auth(_token(home_client, office, clock)["access_token"])
    dest = _auth(_token(home_client, bed, clock, BED)["access_token"])
    dylan = people["phones"]["Dylan"]

    def move():
        home_client.post("/v1/tv/state", headers=source, json={"playing": {"movie_id": film, "position_s": 60}})
        rooms = {"from_device": TV_ID, "to_device": BED}
        said = dylan.client.post("/v1/tv/handoff", headers=dylan.h, json=rooms).json()
        assert said["pending"] is True and not hub.tv_app.pending_commands(TV_ID)
        return said

    assert "stays on until then" in move()["message"], "nobody holds the login: the first TV can wait"
    assert iptvplay.lease(hub, film, TV_ID) and len(iptvplay.logins(hub)) == 1
    said = move()
    assert "takes over" in said["message"]
    assert not iptvplay.tune(hub, film, BED)["ok"]
    acked = home_client.post("/v1/tv/commands/ack", headers=dest, json={"ids": [said["command_id"]]})
    assert acked.json() == {"ok": True, "acked": 1}
    assert [c["action"] for c in hub.tv_app.pending_commands(TV_ID)] == ["stop"]
    assert iptvplay.tune(hub, film, BED)["ok"]


def test_title_only_heartbeat_cannot_identify_a_queued_show(hub, home_client, people):
    _two_tvs(hub, home_client)
    dylan = people["phones"]["Dylan"]
    sent = dylan.client.post("/v1/actions", headers=dylan.h, json={
        "action": "tv.play", "target": TV_ID, "params": {"channel_key": "xc:thomas-creek:10", "title": "Newsroom"}})
    assert sent.status_code == 200, sent.text
    hub.tv_app.record_state(TV_ID, {"playing": {"title": "Newsroom", "name": "CNN", "position_s": 40}})
    moved = dylan.client.post("/v1/tv/handoff", headers=dylan.h, json={"from_device": TV_ID, "to_device": BED})
    assert moved.status_code == 200, moved.text
    assert not moved.json()["moved"]
    assert not hub.tv_app.pending_commands(BED)


def test_a_movie_resumes_and_a_kids_room_refuses_the_grown_up_one(hub, home_client, people):
    office, _bed = _two_tvs(hub, home_client)
    _enroll(home_client, Key(), KID_TV, "Theo's TV")
    hub.tv_app.set_tv(KID_TV, status="approved", profile="kids", room="theo_room", media_entity="media_player.theo_tv")
    hub.tv_app.set_kids_categories(["Kids"])
    hub.tv_catalog.ingest(vod=[
        {"stream_id": 100, "name": "Drama Movie", "category_id": "3"},
        {"stream_id": 101, "name": "Kids Movie", "category_id": "4"},
    ], vod_categories=[
        {"category_id": "3", "category_name": "Drama"},
        {"category_id": "4", "category_name": "Kids"},
    ])
    clock = Clock()
    auth = _auth(_token(home_client, office, clock)["access_token"])
    home_client.post("/v1/tv/state", headers=auth, json={
        "playing": {"movie_id": "vod:thomas-creek:101", "title": "Kids Movie", "position_s": 600, "kind": "movie"},
    })
    dylan = people["phones"]["Dylan"]
    moved = dylan.client.post("/v1/tv/handoff", headers=dylan.h, json={"from_device": TV_ID, "to_device": KID_TV})
    assert moved.status_code == 200, moved.text
    play = hub.tv_app.pending_commands(KID_TV)[0]
    assert play["kind"] == "movie" and play["movie_id"] == "vod:thomas-creek:101" and play["resume"] == 600

    home_client.post("/v1/tv/state", headers=auth, json={
        "playing": {"movie_id": "vod:thomas-creek:100", "title": "Drama Movie", "position_s": 10},
    })
    refused = dylan.client.post("/v1/tv/handoff", headers=dylan.h, json={"from_device": TV_ID, "to_device": KID_TV})
    assert refused.status_code == 403, refused.text
    assert refused.json()["message"] == "Theo's TV only plays kids' shows"
    assert "Traceback" not in refused.text

    theo = people["phones"]["Theo"]
    blocked = theo.client.post("/v1/tv/handoff", headers=theo.h, json={"from_device": TV_ID, "to_device": KID_TV})
    assert blocked.status_code == 403
    assert blocked.json()["message"] == "That room isn't one you can use"
    kid_rows = theo.client.get("/v1/tv/devices", headers=theo.h).json()["devices"]
    assert [row["id"] for row in kid_rows] == [KID_TV]


def test_tv_history_is_kept_per_person_and_per_tv(hub, home_client, people):
    from tests.test_upnext import _catalog

    _catalog(hub)
    office, bed = _two_tvs(hub, home_client)
    clock = Clock()
    office_auth = _auth(_token(home_client, office, clock)["access_token"])
    bed_auth = _auth(_token(home_client, bed, clock, BED)["access_token"])
    dylan = people["phones"]["Dylan"]
    dylan_id = hub.db.device(dylan.device_id)["person_id"]
    # Dylan picked himself on the office TV; nobody picked on the bedroom TV.
    home_client.post("/v1/tv/state", headers=office_auth, json={
        "person_id": dylan_id, "playing": {"movie_id": "vod:thomas-creek:100", "title": "Drama Movie", "position_s": 900}})
    home_client.post("/v1/tv/state", headers=bed_auth, json={
        "person_id": "nobody_here", "playing": {"movie_id": "vod:thomas-creek:101", "title": "Kids Movie", "position_s": 600}})

    def cont(client, headers, query=""):
        rows = client.get("/v1/tv/upnext" + query, headers=headers).json()["rows"]
        return [i["title"] for r in rows if r["id"] == "continue" for i in r["items"]]

    assert cont(dylan.client, dylan.h) == ["Drama Movie"]
    assert cont(home_client, office_auth, f"?person={dylan_id}") == ["Drama Movie"]
    assert cont(home_client, bed_auth) == ["Kids Movie"]


def test_devices_leave_out_a_tv_long_gone_a_second_record_and_a_test_tv(hub, home_client, people):
    """"Move to" listed one TV twice and TVs that left the house (#343): it keeps what a phone's send list keeps."""
    import time

    _two_tvs(hub, home_client)
    gone, again, emulator = "tv_gone_0123456789abcd", "tv_again_0123456789abc", "tv_emu_0123456789abcde"
    _enroll(home_client, Key(), gone, "Basement")
    _enroll(home_client, Key(), again, "Bedroom")  # the bedroom TV, paired a second time
    _enroll(home_client, Key(), emulator, "Test TV")
    for install_id in (gone, again, emulator):
        hub.tv_app.set_tv(install_id, status="approved")
    now = time.time()
    tvs = hub.tv_app.tvs()
    tvs[gone]["last_seen_at"] = now - 20 * 86400
    tvs[again]["last_seen_at"] = now - 3 * 86400
    tvs[emulator]["model"] = "sdk_google_atv64_arm64"
    hub.tv_app._save_tvs(tvs)
    dylan = people["phones"]["Dylan"]
    listed = [row["id"] for row in dylan.client.get("/v1/tv/devices", headers=dylan.h).json()["devices"]]
    assert sorted(listed) == sorted([TV_ID, BED])
    # A second record that is playing is listed (it is what "Move to" moves); one gone for weeks is not.
    tvs = hub.tv_app.tvs()
    for install_id in (gone, again):
        tvs[install_id].update(playing={"channel_key": "xc:thomas-creek:10", "title": "Newsroom"},
                               state_at=now if install_id == again else 0)
    hub.tv_app._save_tvs(tvs)
    listed = [row["id"] for row in dylan.client.get("/v1/tv/devices", headers=dylan.h).json()["devices"]]
    assert sorted(listed) == sorted([TV_ID, BED, again])


def test_a_tv_that_went_off_no_longer_lists_what_it_played(hub, home_client, people):
    """The house app showed an episode on a TV that had been off for days (Dec 27 2026)."""
    from hub import nowplaying_live, tvfleet

    _two_tvs(hub, home_client)
    dylan = people["phones"]["Dylan"]

    def listed():
        rows = [*dylan.client.get("/v1/tv/devices", headers=dylan.h).json()["devices"],
                *dylan.client.get("/v1/tv/players", headers=dylan.h).json()["tvs"]]
        return [bool(row["playing"]) for row in rows if row["id"] == TV_ID]

    def set_(**values):
        tvs = hub.tv_app.tvs()
        tvs[TV_ID].update(values)
        hub.tv_app._save_tvs(tvs)

    hub.tv_app.record_state(TV_ID, {"playing": {"title": "Late film"}})
    assert listed() == [True, True] and nowplaying_live.tally(hub)["tvs_playing"] == 1
    set_(state_at=time.time() - 3 * 86400)
    tvfleet._touch(hub, TV_ID, time.time())     # its device report goes on with the app closed
    assert listed() == [False, False] and nowplaying_live.tally(hub)["tvs_playing"] == 0
    said = dylan.client.post("/v1/tv/handoff", headers=dylan.h, json={"from_device": TV_ID, "to_device": BED}).json()
    assert said["ok"] is False and "Nothing is playing" in said["message"]
    # Home Assistant sees it go off long before two reports are missed.
    now = time.time()
    set_(state_at=now)
    player = {"state": "off", "last_changed": datetime.fromtimestamp(now - 5, UTC).isoformat(), "attributes": {}}
    hub.home.states["media_player.living"] = player
    assert listed() == [False, False]
    player["last_changed"] = datetime.fromtimestamp(now - 600, UTC).isoformat()
    assert listed() == [True, True], "it only lost its connection: the app goes on playing in front"
    set_(foreground=False)
    assert listed() == [False, False]


def test_an_apple_tv_on_a_live_channel_goes_on_playing_between_its_reports(hub, home_client, people):
    """tvOS reports a live channel at its start only; its calls to the hub say that the app is still in front."""
    from hub.tvonnow import on_now, seen

    now = time.time()
    entity = "media_player.den"
    hub.home.states[entity] = {"state": "playing", "attributes": {}}
    tv = {"platform": "appletv", "media_entity": entity, "foreground": True, "state_at": now - 600,
          "last_seen_at": now - 40, "playing": {"channel_key": "xc:thomas-creek:10", "title": "The game"}}
    seen(tv, now - 10)
    assert "away_at" not in tv and on_now(hub, tv, now)
    assert on_now(hub, {**tv, "platform": "android"}, now) is None, "Android says so every minute"
    film = {**tv, "playing": {"movie_id": "vod:thomas-creek:100", "title": "Drama Movie"}}
    assert on_now(hub, film, now) is None, "and an Apple TV does for a film"
    assert on_now(hub, {**tv, "last_seen_at": now - 200}, now) is None, "the app was stopped"
    off = {"state": "off", "last_changed": datetime.fromtimestamp(now - 20, UTC).isoformat(), "attributes": {}}
    hub.home.states[entity] = off
    assert on_now(hub, tv, now) is None
    # Opened again after a night: what it played then is over until it says otherwise.
    hub.home.states[entity] = {"state": "idle", "attributes": {}}
    seen(tv, now + 9 * 3600)
    seen(tv, now + 9 * 3600 + 30)
    assert on_now(hub, tv, now + 9 * 3600 + 31) is None
    tv.update(state_at=now + 9 * 3600 + 40)
    assert on_now(hub, tv, now + 9 * 3600 + 41)
