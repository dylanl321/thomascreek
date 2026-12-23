"""Frigate watchdog: a Frigate that answers but stopped pulling pictures is restarted, and an admin is told."""

from __future__ import annotations

import asyncio

import httpx
import pytest
import respx

from hub import frigatewatch as fw
from hub.routes import admin_health
from tests.test_admin_page import _sign_in

URL = "http://frigate.test:5000"
CAMS = ["140_driveway", "140_front_house", "140_garden"]


@pytest.fixture
def watch(hub):
    hub.config.frigate.enabled = True
    hub.config.frigate.url = URL
    told: list[tuple[str, str]] = []
    groups: list[str] = []
    cleared: list[str] = []

    async def send(**kw):
        if str(kw.get("group_key")).startswith("frigate.watch"):
            assert kw["roles"] == ["admin"] and kw["cat"] == "systems"
            told.append((kw["title"], kw["body"]))
            groups.append(kw["group_key"])
        return ["n1"]

    async def clear_group(group, person_ids=None, *, reason="over", except_device=None):
        cleared.append(group)
        return 1

    hub.notify.send = send  # type: ignore[method-assign]
    hub.notify.clear_group = clear_group  # type: ignore[method-assign]
    w = hub.frigate_watch
    w.told = told  # type: ignore[attr-defined]
    w.groups = groups  # type: ignore[attr-defined]
    w.cleared = cleared  # type: ignore[attr-defined]
    return w


def stats(updated: float, fps: dict[str, float] | None = None, uptime: float = 9000) -> dict:
    fps = {c: 5.0 for c in CAMS} if fps is None else fps
    return {"cameras": {c: {"camera_fps": v, "ffmpeg_pid": 1} for c, v in fps.items()},
            "service": {"uptime": uptime, "last_updated": updated}}


CONFIG = {"cameras": {c: {"enabled": True, "detect": {"width": 640, "height": 480}} for c in CAMS}}


def run(watch, body, now, restart_status=200):
    """One watchdog pass at `now` against a fake Frigate answering `body` (None: not answering)."""
    with respx.mock(assert_all_called=False) as mock:
        if body is None:
            mock.get(f"{URL}/api/stats").mock(side_effect=httpx.ConnectError("refused"))
            mock.get(f"{URL}/api/config").mock(side_effect=httpx.ConnectError("refused"))
        else:
            mock.get(f"{URL}/api/stats").mock(return_value=httpx.Response(200, json=body))
            mock.get(f"{URL}/api/config").mock(return_value=httpx.Response(200, json=CONFIG))
        answer = httpx.Response(restart_status, json={"success": True})
        restart = mock.post(f"{URL}/api/restart").mock(return_value=answer)
        state = asyncio.run(watch.check(now=now))
        return state, restart.call_count


def test_assess_counts_live_cameras_and_skips_switched_off_ones():
    seen = fw.assess(stats(10, {"140_driveway": 5.1, "140_front_house": 0, "140_garden": 0}),
                     {"140_garden": False})
    assert seen["cameras"] == {"140_driveway": 5.1, "140_front_house": 0.0}
    assert (seen["live"], seen["total"], seen["updated"]) == (1, 2, 10)
    assert fw.label("140_front_house") == "Front house" and fw.label("140_x", {"140_x": "Porch"}) == "Porch"


def test_frozen_stats_restart_frigate_once_and_tell_when_back(watch):
    t = 1_000_000.0
    # Nov 26 2026: stats kept answering with the same last_updated and old frame rates.
    assert run(watch, stats(500), t) == ("ok", 0)
    assert run(watch, stats(500), t + 120) == ("ok", 0)
    assert run(watch, stats(500), t + 200) == ("frozen", 0)        # stale, but not for long enough yet
    assert run(watch, stats(500), t + 400) == ("frozen", 1)        # FAIL_FOR_S later: restarted
    assert watch.told[-1][0] == "Frigate is frozen" and "restarted it" in watch.told[-1][1]
    # Coming back: no answer, then a young Frigate. Neither is a new restart or a new push.
    assert run(watch, None, t + 460) == ("unreachable", 0)
    assert run(watch, stats(900, uptime=30), t + 600) == ("starting", 0)
    assert len(watch.told) == 1
    assert run(watch, stats(1000), t + 700) == ("ok", 0)
    title, body = watch.told[-1]
    assert title == "Cameras are back" and "3 of 3" in body and "after 1 restart" in body
    assert watch.saved()["incident"] is None
    row = watch.row(now=t + 700)
    assert row["ok"] and "3 of 3 live" in row["note"] and "restarted" in row["note"]


def test_restarts_back_off_and_give_up(watch):
    t = 2_000_000.0
    run(watch, stats(1), t)
    assert run(watch, stats(1), t + fw.STALE_S) == ("frozen", 0)
    first = t + fw.STALE_S + fw.FAIL_FOR_S
    assert run(watch, stats(1), first)[1] == 1
    # Still frozen once the grace period ends: the next restart waits BACKOFF_S[1] after the first.
    run(watch, stats(1), first + fw.GRACE_S + 1)
    assert run(watch, stats(1), first + fw.GRACE_S + fw.STALE_S + 1) == ("frozen", 0)
    assert run(watch, stats(1), first + fw.BACKOFF_S[1] + 1)[1] == 1
    assert watch.saved()["incident"]["restarts"] == 2
    # One push for the incident so far, not one per restart.
    assert [x[0] for x in watch.told] == ["Frigate is frozen"]
    # After every backoff step, it stops and says so once.
    inc = watch.saved()["incident"]
    inc["restarts"] = len(fw.BACKOFF_S)
    watch._save(incident=inc, restarted_at=0)
    now = t + 10 * 3600
    assert run(watch, stats(1), now)[1] == 0
    assert run(watch, stats(1), now + fw.STALE_S)[1] == 0
    assert run(watch, stats(1), now + fw.STALE_S + 60)[1] == 0
    assert [x[0] for x in watch.told] == ["Frigate is frozen", "Frigate still isn't recording"]
    err = watch.row(now=now + fw.STALE_S + 60)["error"]
    assert "frozen" in err and "restarting" not in err


def test_every_camera_dark_is_a_frigate_problem_but_one_camera_is_not(watch):
    t = 3_000_000.0
    dark = {c: 0.0 for c in CAMS}
    assert run(watch, stats(1, dark), t) == ("no_feeds", 0)
    assert run(watch, stats(2, dark), t + fw.FAIL_FOR_S) == ("no_feeds", 1)
    watch._save(incident=None, restarted_at=0, restarts=[])
    # One camera off the network (Front House moved address): no restart, one push after CAMERA_DOWN_S.
    one = {"140_driveway": 5.0, "140_front_house": 0.0, "140_garden": 5.0}
    watch.told.clear()
    t = 4_000_000.0
    assert run(watch, stats(10, one), t) == ("ok", 0)
    assert run(watch, stats(11, one), t + fw.CAMERA_DOWN_S - 1)[1] == 0 and not watch.told
    assert run(watch, stats(12, one), t + fw.CAMERA_DOWN_S + 1)[1] == 0
    assert watch.told == [("Front house camera has no picture", watch.told[0][1])]
    assert "Front house" in watch.row(now=t + fw.CAMERA_DOWN_S + 1)["error"]
    # Needs you names the camera as a "check soon", not "Camera feeds is down" (Dec 23 2026).
    assert watch.row(now=t + fw.CAMERA_DOWN_S - 1)["attention"] is None
    item = watch.row(now=t + fw.CAMERA_DOWN_S + 1)["attention"]
    assert item["level"] == "warn" and item["key"] == "camera_dark:140_front_house"
    assert item["text"].startswith("Front house camera has no picture: Front house for 15 min; the other 2 cameras")
    run(watch, stats(13, one), t + fw.CAMERA_DOWN_S + 120)
    assert len(watch.told) == 1                                    # told once, not every minute
    assert watch.groups[-1] == "frigate.watch:140_front_house"   # its own Inbox row, not the shared group
    run(watch, stats(14), t + fw.CAMERA_DOWN_S + 180)
    # Back: its notice is cleared, and no "is back" row is added that would hide another camera's notice.
    assert len(watch.told) == 1 and watch.cleared == ["frigate.watch:140_front_house"]
    assert watch.saved()["told"] == {}


def test_auto_restart_off_only_tells(watch, hub):
    hub.config.frigate.auto_restart = False
    t = 5_000_000.0
    run(watch, stats(1), t)
    run(watch, stats(1), t + fw.STALE_S)
    assert run(watch, stats(1), t + fw.STALE_S + fw.FAIL_FOR_S)[1] == 0
    run(watch, stats(1), t + fw.STALE_S + fw.FAIL_FOR_S + 60)
    assert len(watch.told) == 1 and "Automatic restarts are off" in watch.told[0][1]


def test_no_watchdog_without_frigate(hub):
    assert hub.frigate_watch.row() is None
    assert asyncio.run(hub.frigate_watch.check()) == "off"


def test_admin_page_shows_camera_feeds_and_restarts_frigate(watch, hub, people, home_client):
    t = 6_000_000.0
    run(watch, stats(1), t)
    run(watch, stats(1), t + fw.STALE_S + 1)
    rows = {r["id"]: r for r in admin_health.service_rows(hub)}
    assert rows["frigate_feeds"]["error"].startswith("Frigate is frozen")
    page = admin_health.services_html(hub, "c")
    assert "Camera feeds" in page and "/admin/frigate/restart" in page
    csrf = _sign_in(people, home_client)
    with respx.mock(assert_all_called=False) as mock:
        restart = mock.post(f"{URL}/api/restart").mock(return_value=httpx.Response(200, json={"success": True}))
        r = home_client.post("/admin/frigate/restart", data={"csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303 and "restarting" in r.headers["location"] and restart.call_count == 1
    assert hub.db.one("SELECT outcome FROM activity WHERE action='frigate.restart'")["outcome"] == "ok"


def test_one_dark_camera_is_a_check_soon_on_needs_you(watch, hub):
    from hub import needsyou

    t = 7_000_000.0
    one = {"140_driveway": 5.0, "140_front_house": 0.0, "140_garden": 5.0}
    run(watch, stats(1, one), t)
    run(watch, stats(2, one), t + fw.CAMERA_DOWN_S + 1)
    items = admin_health.attention_items(hub)
    cams = [i for i in items if "camera" in i["text"].lower()]
    assert len(cams) == 1 and cams[0]["kind"] == "camera" and cams[0]["level"] == "warn"
    assert not any(i["text"].startswith("Camera feeds is down") for i in items)
    found = [i for i in needsyou.items(hub) if i["kind"] == "camera"]
    assert found[0]["title"] == "Front house camera has no picture" and found[0]["short"] == "Check soon"


def test_each_dark_camera_has_its_own_notice_group(watch):
    t = 8_000_000.0
    two = {"140_driveway": 5.0, "140_front_house": 0.0, "140_garden": 0.0}
    run(watch, stats(1, two), t)
    run(watch, stats(2, two), t + fw.CAMERA_DOWN_S + 1)
    assert sorted(watch.groups) == ["frigate.watch:140_front_house", "frigate.watch:140_garden"]
    # Garden comes back; Front House's notice stays open.
    run(watch, stats(3, {"140_driveway": 5.0, "140_front_house": 0.0, "140_garden": 5.0}), t + fw.CAMERA_DOWN_S + 60)
    assert watch.cleared == ["frigate.watch:140_garden"] and watch.saved()["told"].keys() == {"140_front_house"}
    # A camera taken out of Frigate while dark has its notice cleared too.
    run(watch, stats(4, {"140_driveway": 5.0, "140_garden": 5.0}), t + fw.CAMERA_DOWN_S + 120)
    assert watch.cleared == ["frigate.watch:140_garden", "frigate.watch:140_front_house"]
