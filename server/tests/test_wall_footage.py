# ruff: noqa: F811  the fixtures come from test_wall_cameras
"""Looking back on a wall tablet: a camera's day, the visits, the small pictures and the recording."""

from __future__ import annotations

import io
import shutil
import subprocess
import time
from datetime import datetime, timedelta

import httpx
import pytest
from PIL import Image

from hub.adapters.base import AdapterError
from hub.wallfootage import STEP_S, playlist

from .test_wall_cameras import cams, tablet  # noqa: F401  fixtures

V = "/v1/wall/cameras"


def _event(i, cam, label, start, seconds=10, **more):
    return {
        "id": f"e{i}",
        "camera": cam,
        "label": label,
        "start_time": start,
        "end_time": start + seconds,
        "has_clip": True,
        **more,
    }


@pytest.fixture
def frigate(hub, monkeypatch):
    """A Frigate with a quiet day: what it was asked, and what it answers."""
    now = time.time()
    f = {"events": [], "previews": [], "frames": [], "asked": [], "summary": []}

    async def events(camera=None, limit=25, before=None, label=None, *, after=None, sub_label=None):
        f["asked"].append({"camera": camera, "label": label, "after": after, "before": before})
        rows = [
            e
            for e in f["events"]
            if e["camera"] in camera.split(",")
            and e["label"] in label.split(",")
            and (before is None or e["start_time"] < before)
            and (after is None or e["start_time"] > after)
        ]
        return sorted(rows, key=lambda e: -e["start_time"])[:limit]

    async def previews(cam, start, end):
        return [p for p in f["previews"] if p["end"] > start and p["start"] < end]

    async def frames(cam, start, end):
        return [x for x in f["frames"] if start <= x[0] <= end]

    async def summary(tz=None):
        return f["summary"]

    for name, fn in (
        ("events", events),
        ("previews", previews),
        ("preview_frames", frames),
        ("events_summary", summary),
    ):
        monkeypatch.setattr(hub.frigate, name, fn)
    f["now"] = now
    return f


def test_one_person_walking_about_is_one_visit(hub, tablet, frigate):
    now = frigate["now"]
    frigate["events"] = [
        _event(1, "garden", "person", now - 300),
        _event(2, "garden", "person", now - 270, sub_label="Sam"),
        _event(3, "garden", "person", now - 200),
        _event(4, "garden", "dog", now - 250),
        _event(5, "garden", "speech", now - 100),
        _event(6, "garden", "person", now - 2000),
        _event(7, "street", "car", now - 260),
    ]
    got = tablet.client.get(f"{V}/visits", headers=tablet.h).json()
    assert [(v["what"], v["count"]) for v in got["visits"]] == [("Sam", 3), ("Dog", 1), ("Car", 1), ("Someone", 1)]
    sam = got["visits"][0]
    assert sam["start"] == pytest.approx(now - 300) and sam["play_from"] == pytest.approx(now - 305)
    assert sam["camera_name"] == "Garden" and sam["thumb_url"].startswith("/v1/") and got["next"] is None
    got = tablet.client.get(f"{V}/visits?kind=car&camera=street", headers=tablet.h).json()
    assert [v["what"] for v in got["visits"]] == ["Car"]


def test_visits_come_a_page_at_a_time_and_none_is_lost(hub, tablet, frigate):
    now = frigate["now"]
    frigate["events"] = [_event(i, "garden", "person", now - 1000 - i * 200) for i in range(95)]
    seen, before = [], None
    for _ in range(3):
        got = tablet.client.get(f"{V}/visits", params={"before": before} if before else {}, headers=tablet.h).json()
        assert ("days" in got) == (before is None), "what there is to pick from comes once"
        seen += [v["id"] for v in got["visits"]]
        before = got["next"]
    assert before is None and seen == [f"e{i}" for i in range(95)]


def test_what_there_is_to_pick_from_is_counted(hub, tablet, frigate):
    today = hub.policy.now().date()
    y = today - timedelta(days=1)
    frigate["summary"] = [
        {"camera": "garden", "day": f"{today}", "label": "person", "count": 3},
        {"camera": "garden", "day": f"{today}", "label": "speech", "count": 90},
        {"camera": "street", "day": f"{y}", "label": "car", "count": 7},
        {"camera": "elsewhere", "day": f"{y}", "label": "car", "count": 50},
    ]
    got = tablet.client.get(f"{V}/visits", headers=tablet.h).json()
    assert [(d["title"], d["count"]) for d in got["days"]] == [("Today", 3), ("Yesterday", 7)]
    assert {k["name"]: k["count"] for k in got["kinds"]} == {"People": 3, "Packages": 0, "Animals": 0, "Cars": 7}
    got = tablet.client.get(f"{V}/visits?day={y}", headers=tablet.h).json()
    assert {c["name"]: c["count"] for c in got["cameras"]}["Street"] == 7
    assert {k["id"]: k["count"] for k in got["kinds"]}["person"] == 0


def test_a_day_has_its_films_its_gaps_and_its_visits(hub, tablet, frigate):
    tz = hub.policy.tz
    y = (hub.policy.now() - timedelta(days=1)).date()
    at = datetime(y.year, y.month, y.day, tzinfo=tz).timestamp()
    frigate["previews"] = [
        {"src": "a", "start": at - 86400, "end": at - 82800},
        {"src": "b", "start": at + 0.4, "end": at + 3600},
        {"src": "c", "start": at + 7200, "end": at + 10800},
    ]
    frigate["events"] = [_event(1, "garden", "person", at + 100), _event(2, "garden", "person", at - 100)]
    got = tablet.client.get(f"{V}/garden/day?day={y}", headers=tablet.h).json()
    assert got["title"] == "Yesterday" and got["start"] == at and got["later"] and got["earlier"]
    assert [(f["url"], f["columns"], f["rows"]) for f in got["films"]] == [
        (f"{V}/garden/film/{int(at)}.jpg", 12, 10),
        (f"{V}/garden/film/{int(at + 7200)}.jpg", 12, 10),
    ], "nothing for the hour between"
    assert [v["id"] for v in got["visits"]] == ["e1"]
    assert frigate["asked"][-1]["after"] == at
    assert [d["title"] for d in got["days"]][-2:] == ["Yesterday", "Today"] and len(got["days"]) == 3
    today = tablet.client.get(f"{V}/garden/day", headers=tablet.h).json()
    assert today["title"] == "Today" and today["later"] is None and today["end"] <= time.time()
    for bad in ("tomorrow", "2099-01-01"):
        assert tablet.client.get(f"{V}/garden/day?day={bad}", headers=tablet.h).status_code == 400


def _shade(sheet, n):
    """How bright picture n of a sheet is."""
    w, h = sheet.width // 12, 120
    return sheet.convert("L").getpixel((n % 12 * w + w // 2, n // 12 * h + h // 2))


def _jpeg(shade):
    out = io.BytesIO()
    Image.new("RGB", (264, 180), (shade,) * 3).save(out, "JPEG")
    return out.getvalue()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="no ffmpeg")
def test_a_finished_hour_becomes_one_sheet_in_step_with_the_clock(hub, tablet, frigate, tmp_path, monkeypatch):
    """Frigate's previews are sparse: this one has a picture at 0, 100 and 200 seconds, and ends at 240."""
    listing = tmp_path / "list.txt"
    for i, shade in enumerate((30, 120, 220)):
        (tmp_path / f"{i}.jpg").write_bytes(_jpeg(shade))
    listing.write_text(
        "".join(f"file '{tmp_path}/{i}.jpg'\nduration {d}\n" for i, d in ((0, 100), (1, 100), (2, 40)))
        + f"file '{tmp_path}/2.jpg'\n"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(listing),
            "-fps_mode",
            "vfr",
            "-pix_fmt",
            "yuv420p",
            str(tmp_path / "p.mp4"),
        ],
        check=True,
    )
    start = int(time.time()) - 9000
    frigate["previews"] = [{"src": "/clips/previews/garden/p.mp4", "start": start + 0.2, "end": start + 240.2}]
    reads = []

    async def preview_file(src):
        reads.append(src)
        return (tmp_path / "p.mp4").read_bytes()

    monkeypatch.setattr(hub.frigate, "preview_file", preview_file)
    r = tablet.client.get(f"{V}/garden/film/{start}.jpg", headers=tablet.h)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    sheet = Image.open(io.BytesIO(r.content))
    assert sheet.size == (12 * 176, 120)
    shades = [round(_shade(sheet, n) / 10) for n in range(8)]
    assert shades == [3, 3, 3, 3, 12, 12, 12, 22], "0-90 s, 120-180 s, 210 s"
    tablet.client.get(f"{V}/garden/film/{start}.jpg", headers=tablet.h)
    assert len(reads) == 1, "kept in memory"
    assert tablet.client.get(f"{V}/garden/film/{start + 900}.jpg", headers=tablet.h).status_code == 404


def test_the_hour_still_going_is_laid_out_from_loose_pictures(hub, tablet, frigate, monkeypatch):
    now = time.time()
    start = now - 200
    frigate["frames"] = [(start, "a"), (start + 70, "b"), (start + 130, "gone")]

    async def frame(name):
        if name == "gone":
            raise AdapterError("no")
        return _jpeg({"a": 40, "b": 200}[name])

    monkeypatch.setattr(hub.frigate, "preview_frame", frame)
    film = tablet.client.get(f"{V}/garden/day", headers=tablet.h).json()["films"][-1]
    assert film["start"] == pytest.approx(start) and film["rows"] == 1
    r = tablet.client.get(film["url"], headers=tablet.h)
    sheet = Image.open(io.BytesIO(r.content))
    assert [round(_shade(sheet, n) / 40) for n in range(6)] == [1, 1, 1, 5, 5, 0], (
        f"one each {STEP_S} s, black where one is missing"
    )


def test_the_recording_goes_through_the_hub(hub, tablet, monkeypatch):
    asked = []

    async def vod(cam, start, end, name):
        asked.append((cam, start, end, name))
        body = (
            b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,FRAME-RATE=432.692,CODECS="avc1"\nindex-v1-a1.m3u8\n'
            b'#EXT-X-MAP:URI="http://elsewhere/x.mp4"\nhttp://elsewhere/seg.m4s\n'
        )
        kind = "video/mp4" if name.endswith("m4s") else "application/vnd.apple.mpegurl"
        return httpx.Response(200, headers={"content-type": kind}, stream=httpx.ByteStream(body))

    monkeypatch.setattr(hub.frigate, "open_vod", vod)
    r = tablet.client.get(f"{V}/garden/footage/1000/2800/master.m3u8", headers=tablet.h)
    assert r.text == '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,CODECS="avc1"\nindex-v1-a1.m3u8\n'
    r = tablet.client.get(f"{V}/garden/footage/1000/2800/seg-1-v1-a1.m4s", headers=tablet.h)
    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
    assert len(asked) == 2
    for bad in ("1000/900/master.m3u8", "1000/99999/master.m3u8", "1000/2800/x.txt", "1000/2800/..%2Fmaster.m3u8"):
        assert tablet.client.get(f"{V}/garden/footage/{bad}", headers=tablet.h).status_code == 404, bad
    assert len(asked) == 2


def test_a_playlist_keeps_only_names():
    assert (
        playlist('#EXTM3U\n#EXT-X-MAP:URI="init-v1-a1.mp4"\nseg-1-v1-a1.m4s\n/etc/x.ts\n')
        == '#EXTM3U\n#EXT-X-MAP:URI="init-v1-a1.mp4"\nseg-1-v1-a1.m4s\n'
    )


async def test_only_a_preview_is_read(hub):
    for src in ("/api/config/raw", "/clips/previews/garden/../../x.mp4", "http://elsewhere/clips/previews/a/b.mp4"):
        assert await hub.frigate.preview_file(src) is None


def test_nobody_else_looks_back(hub, tablet, people, frigate):
    """A child, and a camera that was taken away: no day, no pictures, no recording."""
    paths = (
        "/garden/day",
        "/garden/film/1.jpg",
        "/garden/at.jpg?t=1",
        "/garden/footage/1000/2000/master.m3u8",
        "/visits",
        "/visits?camera=garden",
    )
    kid = next(
        p
        for p in people["phones"].values()
        if hub.db.person(hub.db.device(p.device_id)["person_id"])["role"] == "child"
    )
    for path in paths:
        assert kid.client.get(V + path, headers=kid.h).status_code == 403, path
    person = hub.db.device(tablet.device_id)["person_id"]
    hub.db.update("people", "id", person, {"denies": [{"action": "camera.view", "areas": ["yard"]}]})
    hub.home.entity_area["camera.garden"] = "yard"
    for path in paths[:4] + paths[5:]:
        assert tablet.client.get(V + path, headers=tablet.h).status_code == 404, path
    frigate["events"] = [
        _event(1, "garden", "person", time.time() - 100),
        _event(2, "street", "person", time.time() - 90),
    ]
    assert [v["camera"] for v in tablet.client.get(f"{V}/visits", headers=tablet.h).json()["visits"]] == ["street"]


def test_a_child_is_never_offered_a_camera_or_its_visits(hub):
    assert {"camera", "visits"} <= set(hub.wall_pages.kinds)
    assert not {"camera", "visits"} & hub.wall_pages.children
