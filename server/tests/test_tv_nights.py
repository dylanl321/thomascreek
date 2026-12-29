"""The hub puts the newest TV build on a sleeping TV at night (hub/tvnights.py)."""

import pytest

from hub import tvnights, tvstate
from hub.tvapp_common import KV_LINKS
from tests.test_tv_api import TV_ID
from tests.test_tv_update import _tv
from tests.test_tvapp import FakeAdb

IP = "10.0.0.86"
ASLEEP = "mWakefulness=Asleep\n"
AWAKE = "mWakefulness=Awake\n"
IN_FRONT = "mResumedActivity: ActivityRecord{1 u0 me.dlewis.thomascreek.tv/com.ipvio.stream.MainActivity t9}\n"


class Box(FakeAdb):
    """A TV whose `dumpsys` answers all come at once."""

    def __init__(self, home, have=601, power=ASLEEP, front="", install="Success", connect="connected to x"):
        super().__init__(home, {"connect": connect, "get-state": "device", "install": install,
                                "shell dumpsys": f"versionCode={have} minSdk=24\n{power}{front}"})

    @property
    def installs(self):
        return [c for c in self.calls if "install" in c]


@pytest.fixture
def house(hub, home_client, people, tmp_path):
    headers = _tv(hub, home_client)
    tvs = hub.tv_app.tvs()
    tvs[TV_ID].update(ip=IP, app_version="1.4.1-tc.1", model="SHIELD Android TV")
    hub.tv_app._save_tvs(tvs)
    hub.db.kv_set(KV_LINKS, {IP: {"port": 5555, "at": 1}})

    def use(adb):
        hub.tv_app.adb = adb
        adb.on_ok = hub.tv_app.note_link
        return adb

    hub.use, hub.tv_headers, hub.box = use, headers, lambda **kw: use(Box(tmp_path / "adb", **kw))
    return hub


def _note(hub):
    return tvnights.note(hub, TV_ID, hub.tv_app.tvs()[TV_ID])


async def test_a_sleeping_tv_gets_the_new_build_once(house):
    box = house.box(front=IN_FRONT)  # asleep with the app in front: nobody is watching
    assert _note(house) == ""
    await house.tv_nights.run()
    assert box.installs == [["-s", f"{IP}:5555", "install", "-r", str(house.tv_app.apk_path(602))]]
    assert "Updated overnight" in _note(house)
    await house.tv_nights.run()
    assert len(box.installs) == 1
    assert not any("monkey" in c or "input" in c for c in box.calls)  # nothing is opened or woken


async def test_a_tv_in_use_waits_for_the_next_look(house):
    box = house.box(power=AWAKE, front=IN_FRONT)
    await house.tv_nights.run()
    assert not box.installs and "on screen" in _note(house)
    box = house.box(power=AWAKE)  # another app is in front now
    await house.tv_nights.run()
    assert len(box.installs) == 1


async def test_a_tv_that_never_let_the_hub_in_is_not_knocked_on(house):
    house.db.kv_set(KV_LINKS, {})
    box = house.box()
    await house.tv_nights.run()
    assert not box.calls and "no way in" in _note(house)
    # It says itself what stopped its own update
    said = {"version_code": 602, "blocked": "needs_confirm"}
    assert (await _post(house, said)) == 200 and "confirm" in _note(house)


async def test_a_tv_that_asks_again_is_left_alone(house):
    box = house.box(connect="failed to authenticate to x")
    await house.tv_nights.run()
    assert not box.installs and house.db.kv_get(KV_LINKS) == {} and "Press Allow" in _note(house)
    calls = len(box.calls)
    await house.tv_nights.run()
    assert len(box.calls) == calls


async def test_a_refused_install_is_tried_once_a_night(house):
    box = house.box(install="Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]")
    await house.tv_nights.run()
    await house.tv_nights.run()
    assert len(box.installs) == 1 and "INSTALL_FAILED_INSUFFICIENT_STORAGE" in _note(house)
    [row] = house.tv_nights.due(tvnights.tried(house)[TV_ID]["at"] + 20 * 3600)
    assert row == (TV_ID, 602)


async def test_switched_off_held_back_current_test_and_waiting_tvs_stay(house):
    box = house.box()
    house.tv_app.set_updates(TV_ID, False)
    await house.tv_nights.run()
    assert _note(house) == tvnights.OFF
    house.tv_app.set_updates(TV_ID, True)

    def due(**fields):
        tvs = house.tv_app.tvs()
        old = dict(tvs[TV_ID])
        tvs[TV_ID].update(fields)
        house.tv_app._save_tvs(tvs)
        found = house.tv_nights.due(0)
        tvs[TV_ID] = old
        house.tv_app._save_tvs(tvs)
        return found

    assert due() == [(TV_ID, 602)]
    assert due(app_version="1.4.1-tc.2") == due(status="pending") == due(platform="appletv") == []
    assert due(approved_by="agent:claude") == due(ip=None) == []
    house.db.kv_set("tv.fleet.rollout", {"state": "staging", "version_code": 602, "stage": ["other"], "then": "all"})
    assert due() == []
    assert not box.installs


def test_the_switch_reaches_the_tv_and_its_page(house, home_client):
    first = home_client.get("/v1/tv/update", headers=house.tv_headers).json()
    house.tv_app.set_updates(TV_ID, False)
    second = home_client.get("/v1/tv/update", headers=house.tv_headers).json()
    assert first["silent"] is True and second["silent"] is False
    [row] = [r for r in tvstate.rows(house) if r["id"] == TV_ID]
    assert row["behind"] == 1 and row["signals"]["link"]["state"] == "ok"


async def _post(hub, body):
    from hub import tvupdate

    tvupdate.record(hub.tv_app, TV_ID, body)
    return 200


def test_an_unknown_reason_is_refused(house, home_client):
    url = "/v1/tv/update/health"
    bad = home_client.post(url, headers=house.tv_headers, json={"version_code": 602, "blocked": "x"})
    assert bad.status_code == 400
    ok = home_client.post(url, headers=house.tv_headers, json={"version_code": 602, "blocked": "needs_confirm"})
    assert ok.json() == {"ok": True}


def test_only_a_build_with_the_button_is_told_to_press_install(house):
    house.db.kv_set(KV_LINKS, {})
    tv = house.tv_app.tvs()[TV_ID]
    old = tvnights.note(house, TV_ID, {**tv, "app_version": "1.4.1-tc.37"})
    new = tvnights.note(house, TV_ID, {**tv, "app_version": "1.4.1-tc.52"})
    assert "press Allow once" in old and "Install" not in old
    assert "press Allow once" in new and "press Install" in new


async def test_an_updated_tv_counts_as_waiting_to_be_opened_not_as_behind(house):
    from hub import tvstate
    from hub.routes.fleet_web import _summary, _updates_html

    def page():
        return _updates_html(house, "", tvstate.rows(house, include_test=True))

    assert "1 of 1 Android TVs are behind." in page()
    house.box()
    await house.tv_nights.run()
    row = tvstate.one(house, TV_ID)
    assert row["behind"] == 1 and row["updated"] and row["state"] != "warn"
    assert "1 updated, waiting to be opened." in page() and "are behind" not in page()
    assert "all up to date" in _summary([row])
    assert not [a for a in tvstate.attention(house) if "update" in a["title"]]
    # A newer build on the hub: behind again
    house.db.kv_set("tvapp.latest", {**house.tv_app.latest(), "versionCode": 603, "versionName": "1.4.1-tc.3"})
    assert not tvstate.one(house, TV_ID)["updated"] and "are behind" in page()


async def test_a_background_report_says_whether_the_update_took(house):
    import time

    from hub import tvfleet, tvstate

    box = house.box()
    await house.tv_nights.run()
    after = time.time() + tvnights.SETTLED_S + 60

    def heard(version, at):
        tvfleet.report(house, TV_ID, {"capability": "basic", "app_version": version}, now=at)
        return tvstate.one(house, TV_ID)

    # In the minutes around the install the old app may still be heard
    assert heard("1.4.1-tc.1", time.time())["updated"]
    # Well after it the old build is what runs: nobody is told it was updated, and the next night tries again
    old = heard("1.4.1-tc.1", after)
    assert old["behind"] == 1 and not old["updated"] and "still reports the old one" in _note(house)
    assert house.tv_nights.due(after) == []
    assert house.tv_nights.due(after + tvnights.RETRY_S) == [(TV_ID, 602)]
    assert len(box.installs) == 1
    # The new one counts without anybody opening the app
    new = heard("1.4.1-tc.2", after + 900)
    assert (new["version"], new["behind"], new["updated"]) == ("1.4.1-tc.2", 0, False)
    assert house.tv_nights.due(after + tvnights.RETRY_S) == []


def test_the_newer_word_about_the_build_counts():
    from hub.tvstate import version

    tv = {"app_version": "tc.2", "version_at": 100}
    assert version(tv, {"app_version": "tc.1", "seen": 90}) == ("tc.2", 100)
    assert version(tv, {"app_version": "tc.3", "seen": 110}) == ("tc.3", 110)
    assert version(tv, {"seen": 110}) == ("tc.2", 100) and version({}, {}) == (None, 0)
