from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from tests.test_home_alerts import _door
from tests.test_tv_api import KID_TV, TV_ID, Clock, Key, _auth, _enroll, _token


def _tv(hub, client, install_id, **kw):
    key = Key()
    _enroll(client, key, install_id, "TV")
    hub.tv_app.set_tv(install_id, status="approved", **kw)
    return _token(client, key, Clock(), install_id)["access_token"]


def test_the_cameras_screen_lists_and_plays_through_the_hub(hub, home_client, people):
    _door(hub)
    token = _tv(hub, home_client, TV_ID, room="living_room")
    page = home_client.get("/v1/tv/cameras", headers=_auth(token))
    assert page.status_code == 200, page.text
    rows = page.json()["cameras"]
    ids = [row["id"] for row in rows]
    assert "kitchen" in ids and "driveway" in ids
    assert rows[0]["door"] is True  # door cameras first
    kitchen = next(row for row in rows if row["id"] == "kitchen")
    assert kitchen["snapshot_url"] == "/v1/tv/cameras/kitchen/snapshot.jpg"
    assert "10.0." not in page.text and "rtsp" not in page.text

    async def jpg(_cam, height=360):
        return b"\xff\xd8frame"

    async def proxy(_entity):
        return b"\xff\xd8frame"

    hub.frigate.latest_jpg = jpg
    hub.ha.camera_proxy = proxy
    shot = home_client.get(kitchen["snapshot_url"], headers=_auth(token))
    assert shot.status_code == 200 and shot.content == b"\xff\xd8frame"
    assert home_client.get("/v1/tv/cameras/nope/snapshot.jpg", headers=_auth(token)).status_code == 404

    hub.frigate.cfg.go2rtc_url = "http://go2rtc.test:1984"
    hub.frigate._info = {"kitchen": {"name": "Kitchen", "online": True}}  # go2rtc carries Frigate's cameras

    async def playlist(_cam):
        return "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nhls/playlist.m3u8?id=abc\n"

    hub.frigate.hls_playlist = playlist
    live = home_client.get(kitchen["stream_url"], headers=_auth(token))
    assert live.status_code == 200 and "mpegurl" in live.headers["content-type"]
    line = [ln for ln in live.text.splitlines() if ln.startswith("/v1/")][0]
    assert line.startswith("/v1/tv/cameras/kitchen/media?")
    assert parse_qs(urlparse(line).query)["src"][0] == "api/hls/playlist.m3u8?id=abc"
    assert "go2rtc.test" not in live.text


def test_kids_and_phones_do_not_get_the_cameras_screen(hub, home_client, people):
    _door(hub)
    kid = _tv(hub, home_client, KID_TV, profile="kids", room="theo_room", media_entity="media_player.theo_tv")
    assert home_client.get("/v1/tv/cameras", headers=_auth(kid)).status_code == 403
    assert home_client.get("/v1/tv/cameras/kitchen/snapshot.jpg", headers=_auth(kid)).status_code == 403
    dylan = people["phones"]["Dylan"]
    assert home_client.get("/v1/tv/cameras", headers=dylan.h).status_code == 403


def test_one_tile_per_camera_and_no_frigate_placeholder(hub, home_client, people):
    _door(hub)
    # Home Assistant lists Frigate's "140 Front House" again under another entity, plus a camera of its own.
    hub.home.states["camera.front_house_hd"] = {
        "entity_id": "camera.front_house_hd", "state": "idle", "attributes": {"friendly_name": "140 Front House"},
    }
    hub.home.states["camera.garage_3"] = {
        "entity_id": "camera.garage_3", "state": "idle", "attributes": {"friendly_name": "Garage (HA)"},
    }
    hub.frigate._info = {
        "140_front_house": {"name": "140 Front House", "online": True},
        "garage": {"name": "Garage", "online": False},
    }
    hub.frigate.cfg.go2rtc_url = "http://go2rtc.test:1984"
    token = _tv(hub, home_client, TV_ID, room="living_room")
    rows = home_client.get("/v1/tv/cameras", headers=_auth(token)).json()["cameras"]
    ids = [row["id"] for row in rows]
    assert "140_front_house" in ids and "front_house_hd" not in ids
    assert "kitchen" in ids and "garage" in ids and "garage_3" not in ids
    kinds = {row["id"]: row["stream"] for row in rows}
    assert kinds["140_front_house"] == "hls" and kinds["kitchen"] == "mjpeg"
    assert [row["name"] for row in rows].count("140 Front House") == 1

    asked: list[str] = []

    async def jpg(cam, height=360):
        asked.append("frigate:" + cam)
        return b"\xff\xd8frigate"

    async def proxy(entity):
        asked.append("ha:" + entity)
        return b"\xff\xd8ha"

    hub.frigate.latest_jpg = jpg
    hub.ha.camera_proxy = proxy
    hub.frigate.cfg.enabled = True
    hub.frigate.cfg.url = hub.frigate.cfg.url or "http://frigate.test:5000"
    assert home_client.get("/v1/tv/cameras/kitchen/snapshot.jpg", headers=_auth(token)).content == b"\xff\xd8ha"
    front = home_client.get("/v1/tv/cameras/140_front_house/snapshot.jpg", headers=_auth(token))
    assert front.content == b"\xff\xd8frigate"
    # A Frigate camera with no frames: no picture, not Frigate's "No frames have been received" image.
    assert home_client.get("/v1/tv/cameras/garage/snapshot.jpg", headers=_auth(token)).status_code == 404
    assert asked == ["ha:camera.kitchen", "frigate:140_front_house"]


def test_maps_tablets_and_extra_streams_are_not_tiles(hub, home_client, people):
    _door(hub)
    for eid, name in [("camera.robovac_map", "Map"), ("camera.kitchen_wall_tablet", "Kitchen Wall Tablet"),
                      ("camera.creek_ptz_fluent_lens_0", "Creek PTZ Fluent lens 0"),
                      ("camera.breezeway_fluent", "Breezeway Fluent")]:
        hub.home.states[eid] = {"entity_id": eid, "state": "idle", "attributes": {"friendly_name": name}}
    hub.frigate._info = {"140_creek_ptz": {"name": "140 Creek PTZ", "online": True}}
    token = _tv(hub, home_client, TV_ID, room="living_room")
    ids = [row["id"] for row in home_client.get("/v1/tv/cameras", headers=_auth(token)).json()["cameras"]]
    assert ids.count("140_creek_ptz") == 1 and "kitchen" in ids
    for gone in ("robovac_map", "kitchen_wall_tablet", "creek_ptz_fluent_lens_0", "breezeway_fluent"):
        assert gone not in ids
