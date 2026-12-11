"""Ambiance as an Android TV's own screen saver (hub/tvscreensaver.py)."""

from __future__ import annotations

from hub import tvscreensaver

from tests.test_tv_launcher import _tv
from tests.test_tvsetup import ScriptAdb, _replies

DREAM = "me.dlewis.thomascreek.tv/com.ipvio.stream.TcDream"
OLD = "com.google.android.backdrop/.Backdrop"


def _box(hub):
    boxes = hub.tv_app.boxes()
    boxes["10.0.0.86"] = {"name": "Office TV", "auto": True}
    hub.tv_app._save_boxes(boxes)
    tvs = hub.tv_app.tvs()
    from tests.test_tv_api import TV_ID

    tvs[TV_ID]["ip"] = "10.0.0.86"
    hub.tv_app._save_tvs(tvs)
    return TV_ID


def _adb(listed: bool):
    adb = ScriptAdb(_replies())
    saver = [OLD]

    async def run(args, timeout):  # noqa: ASYNC109 - the Adb runner's own signature
        adb.calls.append(args)
        joined = " ".join(args)
        from hub.tvapp_common import AdbResult

        if "query-services" in joined:
            return AdbResult(0, DREAM if listed else "com.google.android.backdrop/.Backdrop")
        if "settings get secure screensaver_components" in joined:
            return AdbResult(0, saver[0] or "null")
        if "settings put secure screensaver_components" in joined:
            saver[0] = args[-1]
        if "settings delete secure screensaver_components" in joined:
            saver[0] = ""
        return await ScriptAdb._fake(adb, args, timeout)

    adb._run = run
    return adb, saver


async def test_ambiance_becomes_the_screen_saver_and_gives_the_old_one_back(hub, people, home_client):
    _tv(hub, home_client)
    tv = _box(hub)
    adb, saver = _adb(listed=True)
    hub.tv_app.adb = adb
    # On by default: the TV's idle settings say so
    assert hub.ambient.scenes.idle(tv)["screensaver"] is True
    state = await tvscreensaver.apply(hub, tv)
    assert state["on"] is True and saver[0] == DREAM and state["previous"] == OLD
    lines = [" ".join(c[2:]) for c in adb.calls if c[0] == "-s"]
    assert "shell settings put secure screensaver_enabled 1" in lines

    # Turned off for this TV: the screen saver it had before is back
    dylan = people["phones"]["Dylan"]
    off = dylan.client.put("/v1/ambient/idle", headers=dylan.h, json={"device": tv, "screensaver": False})
    assert off.status_code == 200 and off.json()["screensaver"] is False
    back = await tvscreensaver.apply(hub, tv)
    assert back["on"] is False and saver[0] == OLD
    assert dylan.client.put("/v1/ambient/idle", headers=dylan.h, json={"screensaver": "yes"}).status_code == 400


async def test_an_old_build_without_the_screen_saver_is_left_alone(hub, home_client):
    _tv(hub, home_client)
    tv = _box(hub)
    adb, saver = _adb(listed=False)
    hub.tv_app.adb = adb
    state = await tvscreensaver.apply(hub, tv)
    assert state["on"] is False and saver[0] == OLD
    assert "no ambiance screen saver" in state["note"]


async def test_a_tv_the_hub_cannot_reach_is_told_where_to_pick_it(hub, home_client):
    _tv(hub, home_client)
    from tests.test_tv_api import TV_ID

    state = await tvscreensaver.apply(hub, TV_ID)
    assert state["on"] is None and "Screen saver" in state["note"]
