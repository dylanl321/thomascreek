"""The Playlists lab's stream test: one title played on every provider through the lease pool (Dec 6 2026)."""

from __future__ import annotations

import asyncio
import sys
import textwrap

from hub import iptvcanon, iptvplay, streamtest

from .test_admin_page import _sign_in


def test_ffmpeg_header_lines_and_labels():
    text = ("  Stream #0:0: Video: h264 (High), yuv420p(tv, bt709), 1920x1080 [SAR 1:1 DAR 16:9], 59.94 fps, 60 tbr\n"
            "  Stream #0:1(eng): Audio: aac (LC), 48000 Hz, stereo, fltp\n")
    assert streamtest.parse_stream_lines(text) == {"codec": "H264", "width": 1920, "height": 1080, "fps": 60,
                                                   "audio": "AAC"}
    assert streamtest.label_check("|EN| Gladiator (2000) 4K", 1080) == "says 4K, plays 1080p"
    assert streamtest.label_check("ESPN FHD", 1080) is None
    assert streamtest.label_check("Movie HD", 576) == "says HD, plays 576p"
    assert streamtest.label_check("Plain name", 480) is None


FAKE = textwrap.dedent('''
    import sys, time
    sys.stderr.write("Input #0, mpegts, from 'x':\\n  Stream #0:0: Video: h264, yuv420p, 1280x720, 25 fps\\n")
    sys.stderr.flush()
    for i in range(1, 6):
        time.sleep(0.2)
        print(f"total_size={i * 250000}\\nout_time_us={i * 1000000}\\nprogress=continue", flush=True)
''')


def test_measure_reads_ffmpeg_progress(tmp_path):
    script = tmp_path / "fake_ffmpeg.py"
    script.write_text(FAKE)
    got = asyncio.run(streamtest.measure([sys.executable, str(script)], "live", 5))
    assert got["ok"] and got["height"] == 720 and got["codec"] == "H264"
    assert got["kbps"] == 2000 and got["first_ms"] < got["opened_ms"] + 2000 and got["speed"] > 1
    assert got["stalls"] == 0


def test_a_test_takes_a_free_login_for_that_copy_only_and_frees_it(hub, monkeypatch):
    iptvplay.add_provider(hub, "Main TV", "http://main.test", "mainuser", "pw-main")
    iptvplay.add_provider(hub, "Beta TV", "http://beta.test", "betauser", "pw-beta")
    item = {"id": "m1", "kind": "movie", "title": "Gladiator", "sources": [
        {"provider": "thomas-creek", "ref": "vod:thomas-creek:1", "name": "Gladiator 4K", "quality": "4K"},
        {"provider": "Beta-TV", "ref": "vod:Beta-TV:4", "name": "Gladiator HD", "quality": None}]}

    class Found:
        items = [item]
        by_ref = {s["ref"]: item for s in item["sources"]}

    monkeypatch.setattr(iptvcanon, "recent", lambda db: Found)
    monkeypatch.setattr(streamtest.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(iptvplay, "_file_type", lambda h, kind, ref: "mp4")
    seen = []

    async def measure(args, kind, seconds, keep_alive=None):
        source = args[args.index("-i") + 1]
        held = iptvplay.held_by(hub, streamtest.HOLDER)
        seen.append((held["provider"], held["ref"], "betauser" in source or "mainuser" in source))
        return {"ok": True, "opened_ms": 300, "first_ms": 900, "height": 1080, "codec": "H264"}

    monkeypatch.setattr(streamtest, "measure", measure)
    # Someone is watching on the only Beta login: the test must not take it.
    iptvplay.lease(hub, "vod:Beta-TV:4", "tv-living", exact=True)
    out = asyncio.run(streamtest.run(hub, "m1"))
    assert out["ok"]
    assert seen == [("thomas-creek", "vod:thomas-creek:1", True)]
    got = streamtest.last(hub, "m1")
    main, beta = got["results"]
    assert main["state"] == "ok" and main["label"] == "says 4K, plays 1080p"
    assert beta["state"] == "busy" and "nobody was moved" in beta["why"]
    assert iptvplay.held_by(hub, streamtest.HOLDER) is None
    assert iptvplay.held_by(hub, "tv-living")["provider"] == "Beta-TV"
    assert "pw-main" not in str(hub.db.kv_get(streamtest.KV)) and "main.test" not in str(hub.db.kv_get(streamtest.KV))


def test_the_test_tab_draws_results_for_an_admin(hub, people, home_client, monkeypatch):
    hub.db.kv_set(streamtest.KV, {"m1": {"at": 1, "done": True, "title": "Gladiator", "kind": "movie", "results": [
        {"provider": "thomas-creek", "provider_name": "Main TV", "name": "Gladiator 4K", "state": "ok", "ok": True,
         "opened_ms": 300, "first_ms": 900, "width": 1920, "height": 1080, "codec": "H264", "kbps": 5200,
         "speed": 3.1, "login": "main", "label": "says 4K, plays 1080p"},
        {"provider": "Beta-TV", "provider_name": "Beta TV", "name": "Gladiator HD", "state": "busy", "ok": False,
         "why": "every login of this provider is in use; nobody was moved"}]}})
    _sign_in(people, home_client)
    page = home_client.get("/admin/playlists?tab=test&id=m1").text
    assert "1920x1080 H264" in page and "0.9 s" in page and "5.2 Mb/s" in page and "says 4K, plays 1080p" in page
    assert "nobody was moved" in page
    assert home_client.get("/admin/playlists/test?id=m1").status_code == 200
    home_client.cookies.clear()
    assert home_client.get("/admin/playlists/test?id=m1").status_code == 401
