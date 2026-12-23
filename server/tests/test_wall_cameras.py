"""The wall tablets' camera tile, its pictures and its live video (hub/wallcameras.py, hub/routes/wallcameras.py)."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from hub import wallcameras
from hub.adapters.base import AdapterError
from hub.home import iso
from hub.routes.home import shape_event
from hub.wallcameras import step

from .test_wall_screens import _tablet

CAMS = ("street", "front_door", "garden", "driveway")


@pytest.fixture
def cams(hub, monkeypatch):
    hub.frigate._info = {c: {"name": f"140 {c.replace('_', ' ').title()}", "enabled": True, "online": True,
                             "height": 480, "order": i} for i, c in enumerate(CAMS)}
    hub.frigate._info_at = time.time() + 3600
    monkeypatch.setattr(hub.camera_sense, "cameras", lambda: list(hub.frigate._info))
    return hub.frigate._info


@pytest.fixture
def tablet(hub, home_client, people, cams):
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


def _tile(hub, ph, w=8, h=4, **params):
    hub.wall.save_screen("test", {"layout": [{"tile": "cameras", "x": 0, "y": 0, "w": w, "h": h, "params": params}]})
    hub.wall.assign(ph.device_id, "test")
    return ph.client.get("/v1/wall/data", headers=ph.h).json()["tiles"]["cameras@0,0"]


def _saw(hub, cam, label, ago, ended=None):
    now = time.time()
    hub.frigate.last_event[cam] = {"label": label, "start": iso(now - ago),
                                   "end": iso(now - ended) if ended is not None else None}


def test_the_tile_says_which_cameras_and_how_often(hub, tablet, cams):
    got = _tile(hub, tablet)
    assert got["style"] == "grid" and got["cameras"][0]["id"] == "front_door", "doors first"
    first = got["cameras"][0]
    assert first["name"] == "Front Door" and first["frame_url"] == "/v1/wall/cameras/front_door/frame.jpg"
    assert first["snapshot_url"] == "/v1/cameras/front_door/snapshot.jpg", "the wall app on the tablets now reads this"
    assert first["every_s"] == 10 and first["seen"] is None and first["active"] is False
    cams["front_door"]["online"] = False
    got = _tile(hub, tablet)
    assert got["cameras"][-1]["id"] == "front_door" and got["lead"] != "front_door", "no picture, no first place"
    assert [c["id"] for c in _tile(hub, tablet, cameras=["garden", "Street"])["cameras"]] == ["garden", "street"]


def test_a_visit_takes_the_big_picture_and_traffic_does_not(hub, tablet):
    _saw(hub, "street", "car", 5)
    got = _tile(hub, tablet, style="one_big")
    assert got["lead"] == "front_door"
    street = next(c for c in got["cameras"] if c["id"] == "street")
    assert street["active"] and street["seen"] == "Car, now" and street["every_s"] == 2
    _saw(hub, "garden", "person", 20)
    assert _tile(hub, tablet, style="one_big")["lead"] == "garden"
    _saw(hub, "garden", "person", 400, ended=240)
    got = _tile(hub, tablet, style="one_big")
    assert got["lead"] == "front_door"
    assert next(c for c in got["cameras"] if c["id"] == "garden")["seen"] == "Someone, 4 min ago"
    _saw(hub, "street", "car", 3000)
    assert not any(c["active"] for c in _tile(hub, tablet)["cameras"]), "a parked car isn't news for an hour"


def test_a_small_tile_shows_one_camera_and_a_full_page_shows_many(hub, tablet, cams):
    assert _tile(hub, tablet, w=3, h=2)["style"] == "single"
    for i in range(20):
        cams[f"extra_{i}"] = {"name": f"Extra {i}", "online": True, "order": 50}
    assert len(_tile(hub, tablet)["cameras"]) == 6
    assert len(_tile(hub, tablet, w=12, h=8)["cameras"]) == 12
    _saw(hub, "extra_19", "person", 3)
    got = _tile(hub, tablet, w=3, h=2)
    assert got["lead"] == "extra_19" and got["cameras"][-1]["id"] == "extra_19", "also one past the cut"


async def test_a_picture_comes_at_the_size_of_the_tile_and_is_shared(hub, tablet, cams):
    asked = []

    async def jpg(cam, height=None, quality=None):
        asked.append((cam, height))
        return b"\xff\xd8frame"

    hub.frigate.latest_jpg = jpg
    for h in (150, 170, 9):
        r = tablet.client.get(f"/v1/wall/cameras/garden/frame.jpg?h={h}", headers=tablet.h)
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert asked == [("garden", 180)], "asked again within the second, it is the same picture"
    assert (step(181), step(900, 480), step(5000)) == (270, 480, 1080)
    cams["garden"]["online"] = False
    assert tablet.client.get("/v1/wall/cameras/garden/frame.jpg", headers=tablet.h).status_code == 404
    assert tablet.client.get("/v1/wall/cameras/nope/frame.jpg", headers=tablet.h).status_code == 404


async def test_frigate_is_asked_for_a_size_it_understands(hub, monkeypatch):
    asked = []

    async def request(method, path, params=None):
        asked.append((path, params))
        return SimpleNamespace(content=b"x")

    monkeypatch.setattr(hub.frigate, "request", request)
    await hub.frigate.latest_jpg("garden", height=270, quality=70)
    await hub.frigate.latest_jpg("garden")
    assert asked == [("/api/garden/latest.jpg", {"height": 270, "quality": 70}),
                     ("/api/garden/latest.jpg", {})], "everyone else keeps the full picture"


def test_live_video_goes_through_the_hub(hub, tablet):
    async def playlist(_cam):
        return "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nhls/playlist.m3u8?id=abc\n"

    async def events(cam, limit):
        return [{"id": "e1", "camera": cam, "label": "person", "start_time": time.time() - 60, "end_time": time.time(),
                 "has_clip": True}]

    hub.frigate.cfg.go2rtc_url = "http://go2rtc.test:1984"
    hub.frigate.hls_playlist = playlist
    hub.frigate.events = events
    got = tablet.client.get("/v1/wall/cameras/garden", headers=tablet.h).json()
    assert got["live_url"] == "/v1/wall/cameras/garden/stream" and got["every_s"] == 1
    assert got["recent"][0]["what"] == "Someone" and got["recent"][0]["clip_url"] == "/v1/wall/cameras/garden/clips/e1"
    live = tablet.client.get(got["live_url"], headers=tablet.h)
    line = next(x for x in live.text.splitlines() if x.startswith("/"))
    assert line.startswith("/v1/wall/cameras/garden/media?") and "go2rtc" not in live.text
    assert parse_qs(urlparse(line).query)["src"] == ["api/hls/playlist.m3u8?id=abc"]
    for src in ("api/streams", "api/config", "http://elsewhere/api/hls/x", "api/hls/../streams"):
        r = tablet.client.get("/v1/wall/cameras/garden/media", params={"src": src}, headers=tablet.h)
        assert r.status_code == 404, src


def test_a_clip_is_passed_on_as_it_comes(hub, tablet, monkeypatch):
    closed = []

    class Clip(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"first"
            yield b"rest"

        async def aclose(self):
            closed.append(True)

    def frigate(request):
        if request.url.path == "/api/events/e1":
            return httpx.Response(200, json={"id": "e1", "camera": "garden"})
        if request.url.path == "/api/events/gone":
            return httpx.Response(200, json={"id": "gone", "camera": "garden"})
        if request.url.path == "/api/events/e1/clip.mp4":
            return httpx.Response(200, headers={"content-type": "video/mp4"}, stream=Clip())
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(frigate), base_url="http://frigate.test")
    monkeypatch.setattr(hub.frigate, "client", lambda: client)
    r = tablet.client.get("/v1/wall/cameras/garden/clips/e1", headers=tablet.h)
    assert (r.status_code, r.content, r.headers["content-type"]) == (200, b"firstrest", "video/mp4") and closed
    for path in ("driveway/clips/e1", "garden/clips/gone", "garden/clips/nowhere", "garden/clips/..e1"):
        assert tablet.client.get(f"/v1/wall/cameras/{path}", headers=tablet.h).status_code == 404, path


async def test_a_wall_plays_the_small_stream_when_there_is_one(hub, monkeypatch):
    have = {"garden", "garden_sub", "creek"}

    async def playlist(name):
        if name == "driveway_sub":
            await asyncio.sleep(5)
        return f"#EXTM3U {name}" if name in have | {"driveway"} else None

    monkeypatch.setattr(wallcameras, "SMALL_WAIT_S", 0.05)
    hub.frigate.hls_playlist = playlist
    assert await hub.wall_cameras.playlist("garden") == "#EXTM3U garden_sub"
    assert await hub.wall_cameras.playlist("creek") == "#EXTM3U creek", "no small one: the full one"
    assert await hub.wall_cameras.playlist("driveway") == "#EXTM3U driveway", "a small one that hangs"
    assert await hub.wall_cameras.playlist("nowhere") is None


def test_an_opened_camera_still_answers_when_frigate_does_not(hub, tablet):
    async def events(cam, limit):
        raise AdapterError("away")

    hub.frigate.events = events
    got = tablet.client.get("/v1/wall/cameras/garden", headers=tablet.h).json()
    assert got["recent"] == [] and got["live_url"] is None and got["frame_url"]


def test_only_who_may_see_the_cameras(hub, home_client, people, cams):
    ipad = _tablet(hub, home_client, "Den iPad", "iOS")
    theo = people["phones"]["Theo"]
    for ph in (ipad, theo):
        for path in ("", "/frame.jpg", "/stream", "/media?src=api/hls/x", "/clips/e1"):
            assert ph.client.get(f"/v1/wall/cameras/garden{path}", headers=ph.h).status_code in (403, 404), path
    ev = {"type": "camera_event", "data": {"id": "e", "camera": "garden",
                                            "thumb_url": "/v1/cameras/events/e/thumb.jpg"}}

    def subject(ph):
        device = hub.db.device(ph.device_id)
        return hub.subject_for_person(hub.db.person(device["person_id"]))

    assert shape_event(hub, subject(theo), ev) is None
    assert shape_event(hub, subject(people["phones"]["Dylan"]), ev) == ev


def test_a_visit_tells_the_walls_at_once_but_not_all_the_time(hub, monkeypatch):
    sent = []
    monkeypatch.setattr(hub, "bus", SimpleNamespace(publish=lambda ev, **_: sent.append(ev["type"])))
    hub.wall_cameras.note({"id": "1", "camera": "street", "label": "car"})
    hub.wall_cameras.note({"id": "2", "camera": "garden", "label": "person", "false_positive": True})
    assert sent == []
    hub.wall_cameras.note({"id": "3", "camera": "garden", "label": "person"})
    hub.wall_cameras.note({"id": "4", "camera": "garden", "label": "person"})
    assert sent == ["wall_data"]
