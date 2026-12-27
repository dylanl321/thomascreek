"""YouTube ambiance scenes: categories filled by the hub, parents add and remove, clips loop on the TVs."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from hub.ambient_scenes import CATEGORIES, KV_CLIPS, _is_dark, season_category, video_id
from hub.tvfleet import report

from tests.test_tv_fleet import BODY
from tests.test_tv_api import TV_ID
from tests.test_tvs import _drain, _screen, _tv

TZ = ZoneInfo("America/New_York")


def _result(vid: str, title: str, minutes: int = 180, **extra) -> dict:
    return {"id": vid, "title": title, "duration": minutes * 60, "channel": "Cozy Channel", "channel_id": "UCcozy",
            "thumbnails": [{"url": f"https://i.ytimg.com/vi/{vid}/hq720.jpg", "width": 720, "height": 404}], **extra}


def _fake_youtube(hub, results: dict[str, list[dict]]):
    """Search pages answer from `results` by the category's words; anything else answers nothing."""
    calls: list[str] = []

    async def flat(url: str, n: int, timeout: float = 60) -> dict:
        calls.append(url)
        for words, rows in results.items():
            if words in url:
                return {"entries": rows}
        return {"entries": []}

    hub.youtube.find._flat = flat
    return calls


def _fill(hub, now: datetime) -> list[str]:
    cabin = [
        _result("cabinJazz01", "Christmas Cabin Jazz by the Fire 4K"),
        _result("cabinJazz02", "Snowy Cabin Porch Ambience"),
        _result("shortClip03", "Cabin tour", minutes=4),                    # too short for a scene
        _result("liveCabin04", "Live cabin cam", live_status="is_live"),    # can't loop a live stream
        _result("sexyCabin05", "Sexy cabin night"),                         # never shown
        _result("cabinJazz06", "Holiday Cabin Night"),
    ]
    calls = _fake_youtube(hub, {"christmas+cabin": cabin, "crackling+fireplace": [_result("fireplace01", "Crackling Fireplace 10 hours")]})
    asyncio.run(hub.ambient.scenes.refresh(now))
    return calls


def test_categories_fill_from_youtube_and_the_season_comes_first(hub, people):
    hub.config.ambient.save = False   # no clips: everything opens in the YouTube app
    december = datetime(2026, 12, 18, 20, tzinfo=TZ)
    calls = _fill(hub, december)
    # Every category, plus the hub's shelves for the moment (the plain plan without a Claude key: Christmas
    # and New Year's in mid-December).
    assert len(calls) == len(CATEGORIES) + 6 and all("sp=EgIQAQ" in url for url in calls)
    assert season_category(december) == "holiday-cabin"
    assert season_category(datetime(2026, 7, 4, tzinfo=TZ)) == "forest"
    assert season_category(datetime(2026, 10, 30, tzinfo=TZ)) == "halloween"

    page = hub.ambient.scenes.page(None, child=False, can_edit=True, now=december)
    first = page["categories"][0]
    assert first["id"] == "holiday-cabin" and page["reason"] == "For the holidays"
    assert [i["id"] for i in first["items"]] == ["cabinJazz01", "cabinJazz02", "cabinJazz06"]
    item = first["items"][0]
    assert item["state"] == "online" and "stream_url" not in item
    assert item["youtube_url"] == "https://www.youtube.com/watch?v=cabinJazz01"
    assert item["picture_url"].startswith("/v1/youtube/thumb/") and "ytimg" not in item["picture_url"]
    assert item["duration_s"] == 10800 and item["channel"] == "Cozy Channel"
    assert page["featured"]["id"] == "cabinJazz01"
    assert [c["id"] for c in page["categories"]] == ["holiday-cabin", "fireplace"]   # empty searches stay out
    assert page["idle"] == {"enabled": True, "after_min": 10, "sound": False, "choice": "season", "screensaver": True}

    # A second refresh inside the window asks YouTube nothing.
    again: list[str] = []
    hub.youtube.find._flat = lambda url, n, timeout=60: again.append(url)
    asyncio.run(hub.ambient.scenes.refresh(december))
    assert again == []


def test_parents_add_and_remove_and_children_cannot(hub, people, monkeypatch):
    hub.config.ambient.save = False
    december = datetime(2026, 12, 18, 20, tzinfo=TZ)
    _fill(hub, december)
    dylan, avery, theo = (people["phones"][n] for n in ("Dylan", "Avery", "Theo"))

    async def lookup(vid):
        return {"title": "Coffee Shop Jazz Rainy Night", "channel": "Cafe", "duration_s": 7200}

    monkeypatch.setattr(hub.ambient.scenes, "_lookup", lookup)
    added = avery.client.post("/v1/ambient/scenes", headers=avery.h,
                              json={"video": "https://youtu.be/cafeJazz123?si=x", "category": "cafe"})
    assert added.status_code == 200, added.text
    assert added.json()["id"] == "cafeJazz123" and added.json()["added"] is True
    assert theo.client.post("/v1/ambient/scenes", headers=theo.h,
                            json={"video": "cafeJazz123", "category": "cafe"}).status_code == 403
    assert dylan.client.post("/v1/ambient/scenes", headers=dylan.h,
                             json={"video": "not a link", "category": "cafe"}).json()["error"] == "bad_link"
    assert dylan.client.post("/v1/ambient/scenes", headers=dylan.h,
                             json={"video": "cafeJazz123", "category": "disco"}).status_code == 400

    page = theo.client.get("/v1/ambient/scenes", headers=theo.h).json()
    assert page["can_edit"] is False
    cafe = next(c for c in page["categories"] if c["id"] == "cafe")
    assert cafe["items"][0]["title"] == "Coffee Shop Jazz Rainy Night"
    assert "sexyCabin05" not in str(page)
    # A child searches only the hub's own lists, never YouTube.
    found = theo.client.get("/v1/ambient/search", headers=theo.h, params={"q": "jazz"}).json()
    assert found["catalog_only"] is True
    assert "Coffee Shop Jazz Rainy Night" in [i["title"] for i in found["items"]]

    gone = dylan.client.delete("/v1/ambient/scenes/cabinJazz01", headers=dylan.h)
    assert gone.status_code == 200
    asyncio.run(hub.ambient.scenes.refresh(december))
    page = dylan.client.get("/v1/ambient/scenes", headers=dylan.h).json()
    assert page["can_edit"] is True
    assert "cabinJazz01" not in str(page)                 # a removed suggestion stays removed

    found = dylan.client.get("/v1/ambient/search", headers=dylan.h, params={"q": "https://www.youtube.com/watch?v=cafeJazz123"})
    assert found.status_code == 200 and found.json()["items"][0]["id"] == "cafeJazz123"
    assert video_id("dQw4w9WgXcQ") == "dQw4w9WgXcQ" and video_id("https://example.com/x") is None


def test_a_saved_clip_loops_on_the_idle_screen(hub, people, tmp_path):
    hub.youtube.root = tmp_path / "youtube"
    hub.config.ambient.save = True
    december = datetime(2026, 12, 18, 20, tzinfo=TZ)
    _fill(hub, december)
    scenes = hub.ambient.scenes
    clips = hub.db.kv_get(KV_CLIPS)
    assert sorted(clips) == ["cabinJazz01", "cabinJazz02"]       # the season's top two are saved on their own
    assert {c["status"] for c in clips.values()} == {"queued"}
    assert scenes.idle_scene(None, december) is None            # nothing to loop yet
    assert "video" not in hub.ambient.view(None, december)

    async def fake_save(vid):
        scenes.root.mkdir(parents=True, exist_ok=True)
        (scenes.root / f"{vid}.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 64)
        (scenes.root / f"{vid}.jpg").write_bytes(b"\xff\xd8pic")
        scenes._set_clip(vid, status="ready", bytes=80, ready_at=time.time())

    scenes.save = fake_save
    while asyncio.run(scenes.save_next()):
        pass
    view = hub.ambient.view(None, december)
    assert view["video"]["id"] == "cabinJazz01" and view["video"]["stream_url"] == "/v1/ambient/videos/cabinJazz01.mp4"
    assert view["video"]["picture_url"] == "/v1/ambient/pictures/cabinJazz01.jpg"
    assert view["idle"]["after_min"] == 10 and view["ambience"]["id"] == "christmas"   # the old fields stay

    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    clip = theo.client.get("/v1/ambient/videos/cabinJazz01.mp4", headers={**theo.h, "Range": "bytes=0-7"})
    assert clip.status_code == 206 and clip.content == b"\x00\x00\x00\x18ftyp"
    assert dylan.client.get("/v1/ambient/videos/fireplace01.mp4", headers=dylan.h).status_code == 404
    assert dylan.client.get("/v1/ambient/videos/..%2Fhub.mp4", headers=dylan.h).status_code == 404

    # Idle settings: house-wide, then one TV picks its own scene and waits longer.
    assert theo.client.put("/v1/ambient/idle", headers=theo.h, json={"after_min": 1}).status_code == 403
    assert dylan.client.put("/v1/ambient/idle", headers=dylan.h, json={"after_min": 0}).status_code == 400
    assert dylan.client.put("/v1/ambient/idle", headers=dylan.h, json={"choice": "nope"}).status_code == 400
    house = dylan.client.put("/v1/ambient/idle", headers=dylan.h, json={"after_min": 5, "sound": True})
    assert house.json() == {"enabled": True, "after_min": 5, "sound": True, "choice": "season", "screensaver": True}
    den = dylan.client.put("/v1/ambient/idle", headers=dylan.h,
                           json={"device": "den", "choice": "cabinJazz02", "after_min": 20}).json()
    assert den == {"enabled": True, "after_min": 20, "sound": True, "choice": "cabinJazz02", "screensaver": True}
    assert hub.ambient.view("den", december)["video"]["id"] == "cabinJazz02"
    assert hub.ambient.view(None, december)["video"]["id"] == "cabinJazz01"
    dylan.client.put("/v1/ambient/idle", headers=dylan.h, json={"enabled": False})
    assert "video" not in hub.ambient.view(None, december)

    # A press on an unsaved scene asks for it; the TV opens YouTube meanwhile.
    want = theo.client.post("/v1/ambient/scenes/fireplace01/save", headers=theo.h)
    assert want.json()["state"] == "queued"
    assert theo.client.post("/v1/ambient/scenes/zzzzzzzzzzz/save", headers=theo.h).status_code == 404

    # Removing a scene deletes its clip.
    dylan.client.delete("/v1/ambient/scenes/cabinJazz02", headers=dylan.h)
    assert not (scenes.root / "cabinJazz02.mp4").exists()
    assert hub.ambient.scenes.idle("den")["choice"] == "season"


def test_trim_keeps_added_scenes(hub, tmp_path):
    hub.youtube.root = tmp_path / "youtube"
    scenes = hub.ambient.scenes
    scenes.root.mkdir(parents=True)
    hub.config.ambient.cap_gb = 1
    hub.db.kv_set("tv.ambient.scenes", {"added": {"keepMe12345": {"id": "keepMe12345", "category": "cafe"}}})
    for vid, played in (("keepMe12345", 1), ("oldOne12345", 2), ("newOne12345", 3)):
        (scenes.root / f"{vid}.mp4").write_bytes(b"0")
        scenes._set_clip(vid, status="ready", bytes=600_000_000, played_at=played)
    assert scenes.trim() == 2
    assert sorted(hub.db.kv_get(KV_CLIPS)) == ["keepMe12345"]


def test_a_phone_plays_a_scene_on_a_tv(hub, home_client, people):
    hub.config.ambient.save = False
    _fill(hub, datetime(2026, 12, 18, 20, tzinfo=TZ))
    _tv(hub, home_client)
    report(hub, TV_ID, BODY, time.time())
    screen = _screen(hub)
    dylan = people["phones"]["Dylan"]
    play = dylan.client.post(f"/v1/tvs/{TV_ID}/actions", headers=dylan.h,
                             json={"action": "play", "ambience_id": "cabinJazz02"})
    assert play.status_code == 200, play.text
    sent = _drain(screen.queue)[0]["data"]
    assert sent["kind"] == "ambience" and sent["ambience_id"] == "cabinJazz02"
    assert sent["title"] == "Snowy Cabin Porch Ambience"
    missing = dylan.client.post(f"/v1/tvs/{TV_ID}/actions", headers=dylan.h,
                                json={"action": "play", "ambience_id": "zzzzzzzzzzz"})
    assert missing.status_code == 404


def test_a_black_screen_is_never_offered_as_a_scene(hub, tmp_path, monkeypatch):
    """"[Black Screen] Tent in Blizzard" is a sound to sleep to: on a TV it is a clock on black."""
    december = datetime(2026, 12, 18, 20, tzinfo=TZ)
    scenes = hub.ambient.scenes
    monkeypatch.setattr(type(scenes), "root", property(lambda self: tmp_path))
    rows = [_result("blackTent01", "[Black Screen] Tent in Blizzard"),
            _result("fadeCabin02", "Cabin Jazz, fades to black"),
            _result("darkClip003", "Cabin at Night"), _result("goodCabin04", "Snowy Cabin, Black Cat by the Fire")]
    _fake_youtube(hub, {"christmas+cabin": rows})
    asyncio.run(scenes.refresh(december))
    ids = [i["id"] for i in scenes.page(None, False, True, december)["categories"][0]["items"]]
    assert ids == ["darkClip003", "goodCabin04"]

    # A list kept from before, and a clip whose picture turned out black, stay out too.
    saved = scenes._saved()
    saved["suggested"]["holiday-cabin"]["items"].insert(
        0, {"id": "blackTent01", "title": "[Black Screen] Tent in Blizzard"})
    scenes._store(saved)
    hub.db.kv_set(KV_CLIPS, {v: {"status": "ready", "dark": v == "darkClip003"} for v in
                             ("blackTent01", "darkClip003", "goodCabin04")})
    for v in ("blackTent01", "darkClip003", "goodCabin04"):
        (tmp_path / f"{v}.mp4").write_bytes(b"x")
    assert scenes.idle_scene(None, december)["id"] == "goodCabin04"
    # Someone who searches for one by hand still finds it.
    _fake_youtube(hub, {"blizzard": rows[:1]})
    assert [i["id"] for i in asyncio.run(scenes.search("tent blizzard"))] == ["blackTent01"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_the_hub_looks_at_a_saved_clip(tmp_path):
    def clip(name: str, source: str) -> Path:
        path = tmp_path / name
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", source, "-pix_fmt", "yuv420p",
                        str(path)], check=True)
        return path

    assert asyncio.run(_is_dark(clip("black.mp4", "color=black:s=320x180:d=5"), 5)) is True
    assert asyncio.run(_is_dark(clip("night.mp4", "color=0x181420:s=320x180:d=5"), 5)) is False
    # A picture for the first fifth, then black
    fades = clip("fades.mp4", "color=orange:s=320x180:d=5,drawbox=c=black:t=fill:enable='gt(t,1)'")
    assert asyncio.run(_is_dark(fades, 5)) is True
    (tmp_path / "broken.mp4").write_bytes(b"x")
    assert asyncio.run(_is_dark(tmp_path / "broken.mp4", 5)) is None


def test_an_idle_tv_has_a_scene_on_the_day_the_category_changes(hub, tmp_path, monkeypatch):
    scenes = hub.ambient.scenes
    monkeypatch.setattr(type(scenes), "root", property(lambda self: tmp_path))
    _fill(hub, datetime(2026, 12, 18, 20, tzinfo=TZ))
    hub.db.kv_set(KV_CLIPS, {"cabinJazz02": {"status": "ready", "dark": False}})
    (tmp_path / "cabinJazz02.mp4").write_bytes(b"x")
    after = datetime(2026, 12, 27, 0, 5, tzinfo=TZ)
    assert season_category(after) == "fireplace"
    assert scenes.idle_scene(None, after)["id"] == "cabinJazz02"       # nothing saved for the fireplace yet
    assert scenes.idle_scene(None, datetime(2026, 7, 4, tzinfo=TZ)) is None
    # The hub asks for the new category's clips by itself, and shows them once they are there.
    scenes.auto_save(after)
    assert hub.db.kv_get(KV_CLIPS)["fireplace01"]["status"] == "queued"
    hub.db.kv_set(KV_CLIPS, {v: {"status": "ready", "dark": False} for v in ("cabinJazz02", "fireplace01")})
    (tmp_path / "fireplace01.mp4").write_bytes(b"x")
    assert scenes.idle_scene(None, after)["id"] == "fireplace01"


def test_a_stuck_download_is_given_up_and_the_next_scene_saves(hub, tmp_path, monkeypatch):
    import hub.ambient_scenes as module
    import hub.youtube as youtube

    scenes = hub.ambient.scenes
    stuck, slow = "stuckscene1", "slowscene01"
    # Like yt-dlp: a child of its own does the reading. The stuck one writes once and then waits for ever.
    script = tmp_path / "ytdlp.py"
    script.write_text(
        "import subprocess, sys, time\n"
        "out = sys.argv[sys.argv.index('-o') + 1].replace('%(ext)s', 'mp4')\n"
        "if 'stuckscene1' in out:\n"
        "    subprocess.run([sys.executable, '-c',\n"
        "        'import sys, time; time.sleep(4); open(sys.argv[1], \"w\").write(\"late\")', out + '.late'])\n"
        "with open(out, 'ab', buffering=0) as f:\n"
        "    for _ in range(12):\n"
        "        f.write(b'x'); time.sleep(0.25)\n")
    monkeypatch.setattr(hub.youtube, "_cmd", lambda: [sys.executable, str(script)])
    monkeypatch.setattr(module, "STALLED_S", 1.5)

    async def probe(path):
        return {"video": "h264"}

    async def dark(path, duration):
        return False

    monkeypatch.setattr(youtube, "_probe", probe)
    monkeypatch.setattr(module, "_is_dark", dark)
    scenes._store_clips({stuck: {"status": "queued", "at": 1}, slow: {"status": "queued", "at": 2}})

    async def run() -> None:
        saving = asyncio.create_task(scenes.save_next())
        await asyncio.sleep(0.5)
        assert scenes.current["id"] == stuck and "progress" not in scenes.current
        await saving
        assert await scenes.save_next()
        await asyncio.sleep(2)

    asyncio.run(run())
    clips = scenes._clips()
    assert clips[stuck]["status"] == "failed" and clips[stuck]["error"] == "YouTube stopped sending it."
    assert clips[slow]["status"] == "ready"         # it took longer than the limit, but kept growing
    assert not list(scenes.root.glob(f"{stuck}.*"))  # what it had started is stopped too
