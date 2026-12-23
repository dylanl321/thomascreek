"""The TVs admin pages (Dec 23 2026 redesign): a summary strip, what is on the TVs now, filters, health, updates, and
per-TV charts. The cases that misled before: an off TV still listed what it played last as "on screen", Apple TVs
showed Android's "Debugging" signal, and percentages were drawn against their own peak (39 % looked full)."""

from __future__ import annotations

import re
import time

from hub import tvfleet, tvstate

from tests.test_tv_api import TV_ID, Clock, Key, _auth, _enroll, _token
from tests.test_tv_downloads import _sign_in
from tests.test_tv_fleet import BODY

APPLE = "tv_basement_01234567"


def _join(hub, home_client, install_id=TV_ID, name="Living room", room="living_room"):
    key = Key()
    _enroll(home_client, key, install_id, name)
    hub.tv_app.set_tv(install_id, status="approved", room=room)
    return _auth(_token(home_client, key, Clock(), install_id=install_id)["access_token"])


def _patch(hub, install_id, **kw):
    tvs = hub.tv_app.tvs()
    tvs[install_id].update(kw)
    hub.tv_app._save_tvs(tvs)


def test_a_playing_tv_shows_on_the_list_with_progress_and_a_quiet_one_shows_history(hub, people, home_client):
    headers = _join(hub, home_client)
    now = time.time()
    for k in range(6):
        tvfleet.report(hub, TV_ID, dict(BODY, cpu_pct=10 + k), now - (6 - k) * 600)
    home_client.post("/v1/tv/state", headers=headers, json={
        "playing": {"title": "Psych S3 E4", "kind": "episode", "position_s": 1300, "duration_s": 2600},
        "health": {"app_version": "1.4.1-tc.44"}})

    row = tvstate.one(hub, TV_ID)
    assert row["playing"] == "Psych S3 E4"
    assert row["now"]["progress"] == 50 and row["now"]["kind"] == "Episode" and row["now"]["left"] == "21 min left"
    assert row["room_name"] and row["device"]["storage"] == 40 and row["device"]["bars"] == 4

    _sign_in(home_client, people)
    page = home_client.get("/admin/devices").text
    assert "On the TVs now" in page and "class=tv-card" in page and "width:50%" in page
    assert "Need a look" in page and "data-group='attn'" in page and "id=live" in page

    # The app goes quiet for an hour: the title is history, not on screen.
    _patch(hub, TV_ID, state_at=now - 3600, last_seen_at=now - 3600)
    devices = tvfleet._devices(hub)
    devices[TV_ID]["seen"] = now - 3600
    hub.db.kv_set(tvfleet.KV_DEVICES, devices)
    row = tvstate.one(hub, TV_ID)
    assert row["state"] == "off" and row["playing"] is None and row["last_played"] == "Psych S3 E4"
    page = home_client.get("/admin/devices").text
    assert "Nothing is playing on any TV right now." in page and "Last: Psych S3 E4" in page
    assert "tv-meters tv-dim" in page  # an off TV's numbers are from before it went quiet


def test_an_apple_tv_shows_its_home_assistant_signal_and_its_friendly_model(hub, people, home_client):
    _join(hub, home_client, APPLE, "Basement", "basement")
    _patch(hub, APPLE, platform="appletv", model="AppleTV14,1")
    row = tvstate.one(hub, APPLE)
    assert row["apple"] and row["model_name"] == "Apple TV 4K (3rd gen)" and row["control"] == "Apple TV app"
    _sign_in(home_client, people)
    page = home_client.get("/admin/devices").text
    assert "Apple TV 4K (3rd gen)" in page and "Home Assistant</span>" in page and "data-group='on'" in page
    assert "No Android TVs yet" in page  # updates: Apple TVs update from TestFlight
    detail = home_client.get(f"/admin/devices/{APPLE}").text
    assert "Apple TV 4K (3rd gen)" in detail and "Nothing playing" in detail and "?tab=home" not in detail


def test_charts_use_a_fixed_scale_for_percentages_and_mark_the_worry_line(hub, people, home_client):
    _join(hub, home_client)
    now = time.time()
    for k in range(5):
        tvfleet.report(hub, TV_ID, dict(BODY, ram={"used_mb": 800, "total_mb": 2048}), now - (5 - k) * 3600)
    _sign_in(home_client, people)
    page = home_client.get(f"/admin/devices/{TV_ID}").text
    assert "Last 24 hours" in page and "Storage used" in page and "class=limit" in page  # 90 % line on storage
    memory = page[page.index("<span>Memory</span>"):]
    memory = memory[:memory.index("</svg>")]
    ys = {float(y) for y in re.findall(r"[\d.]+,([\d.]+)", memory.split("class=line")[1])}
    assert ys == {round(56 - 39 / 100 * 56, 1)}  # 39 % sits low on a 0-100 scale, not at the top
    assert "Wi-Fi" in page and "House" in page and "Device owner" in page and "Free storage" in page
    assert "img-src 'self'" in home_client.get(f"/admin/devices/{TV_ID}").headers["content-security-policy"]


def test_updates_say_who_is_behind_and_never_claim_newest_without_a_build(hub, people, home_client):
    headers = _join(hub, home_client)
    home_client.post("/v1/tv/state", headers=headers, json={"playing": None, "health": {"app_version": "1.4.1-tc.40"}})
    _sign_in(home_client, people)
    page = home_client.get("/admin/devices").text
    assert "No TV build is stored on the hub yet" in page and "run the newest build" not in page
    assert "No TV builds are stored on the hub yet" in page  # the rollout form is not an empty select

    hub.db.kv_set("tvapp.latest", {"versionCode": 642, "versionName": "1.4.1-tc.42"})
    assert tvstate.one(hub, TV_ID)["behind"] == 2
    page = home_client.get("/admin/devices").text
    assert "1 of 1 Android TVs are behind." in page and "class='warn'" in page and "2 behind" in page


def test_the_screenshot_is_for_signed_in_admins_and_known_tvs_only(hub, people, home_client):
    _join(hub, home_client)
    assert home_client.get(f"/admin/devices/{TV_ID}/screenshot").status_code == 200  # the sign-in page, no picture
    assert "image/png" not in home_client.get(f"/admin/devices/{TV_ID}/screenshot").headers.get("content-type", "")
    _sign_in(home_client, people)
    assert home_client.get(f"/admin/devices/{TV_ID}/screenshot").status_code == 404
    assert home_client.get("/admin/devices/..%2F..%2Fetc/screenshot").status_code == 404
    path = tvfleet._shot_path(hub, TV_ID)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n")
    shot = home_client.get(f"/admin/devices/{TV_ID}/screenshot")
    assert shot.status_code == 200 and shot.headers["content-type"] == "image/png"
    remote = home_client.get(f"/admin/devices/{TV_ID}?tab=remote").text
    assert "Last screenshot" in remote and f"/admin/devices/{TV_ID}/screenshot?t=" in remote
    path.unlink()


def test_the_week_names_channels_instead_of_their_keys(hub, people, home_client):
    headers = _join(hub, home_client)
    for _ in range(3):
        home_client.post("/v1/tv/state", headers=headers, json={
            "playing": {"channel_key": "xc:thomas-creek:10", "name": "ESPN", "number": 206, "kind": "live"},
            "health": {"app_version": "1.4.1-tc.44"}})
    _sign_in(home_client, people)
    page = home_client.get(f"/admin/devices/{TV_ID}?tab=week").text
    assert "ESPN" in page and "xc:thomas-creek:10" not in page


def test_test_tvs_and_stale_copies_fold_away_and_out_of_every_count(hub, people, home_client):
    _join(hub, home_client)
    _join(hub, home_client, "tv_sim_0123456789ab", "Walk test Apple TV sim", "office")
    _patch(hub, "tv_sim_0123456789ab", model="Apple TV Simulator", platform="appletv")
    _join(hub, home_client, "tv_agent_0123456789a", "Claude check", "office")
    _patch(hub, "tv_agent_0123456789a", approved_by="agent:qa")
    _join(hub, home_client, "tv_old_01234567890ab", "Living room", "living_room")
    week_ago = time.time() - 7 * 86400
    _patch(hub, "tv_old_01234567890ab", state_at=week_ago, last_seen_at=week_ago)

    house = tvstate.rows(hub)
    assert [r["id"] for r in house] == [TV_ID]
    every = {r["id"]: r for r in tvstate.rows(hub, include_test=True)}
    assert every["tv_sim_0123456789ab"]["test"] and every["tv_agent_0123456789a"]["test"]
    assert every["tv_old_01234567890ab"]["copy_of"] == TV_ID and not every[TV_ID]["copy_of"]
    titles = [a["title"] for a in tvstate.attention(hub)]
    assert not any("Walk test" in t for t in titles)  # a simulator never asks for attention

    csrf = _sign_in(home_client, people)
    page = home_client.get("/admin/devices").text
    assert "2 test TVs and 1 older copy, not counted above" in page and "Older copy of the live Living room" in page
    tiles = page[page.index("<div class=stats>"):page.index("On the TVs now")]
    assert ">1<" in tiles and ">4<" not in tiles

    kept = home_client.post(f"/admin/devices/{TV_ID}/remove", data={"csrf": csrf}, follow_redirects=False)
    assert "stays" in kept.headers["location"] and hub.tv_app.tvs()[TV_ID]["status"] == "approved"
    gone = home_client.post("/admin/devices/tv_old_01234567890ab/remove", data={"csrf": csrf}, follow_redirects=False)
    assert gone.status_code == 303 and hub.tv_app.tvs()["tv_old_01234567890ab"]["status"] == "revoked"


def test_a_walk_test_sim_and_a_mac_script_are_test_tvs():
    assert tvstate.is_test({"name": "Walk test Apple TV sim", "model": "AppleTV14,1"}, {})
    assert tvstate.is_test({"name": "Claude adult-filter check", "model": "Mac script"}, {})
    assert not tvstate.is_test({"name": "Basement Office TV", "model": "SmartTV 4K"}, {})
    assert not tvstate.is_test({"name": "Simpsons room", "model": "Hisense 55A6"}, {})
