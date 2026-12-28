"""Firewalla's request limit (Dec 25 2026: the Network page stood empty for an hour after a 429, while the hub kept
asking): after a refusal nothing is sent until the time Firewalla gave, and reads are shared between callers."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest
import respx

from hub import netsense, netview, presence
from hub.adapters import firewalla
from hub.adapters.firewalla import CAREFUL, DAY_MAX, KV_HOLD, SHARE_S, Firewalla, RateLimited
from tests.test_netsense import net  # noqa: F401  (fixture)
from tests.test_tv_downloads import _sign_in

BASE = "https://box.example.invalid/v2"


@pytest.fixture
def fw(hub):
    hub.config.firewalla.enabled = True
    hub.config.firewalla.msp_domain = "box.example.invalid"
    hub.vault.set("firewalla.msp_token", "fw-token")
    return hub.firewalla


@pytest.fixture
def msp():
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{BASE}/boxes").mock(return_value=httpx.Response(200, json=[{"gid": "g", "name": "140Thomas"}]))
        mock.devices = mock.get(f"{BASE}/devices").mock(return_value=httpx.Response(200, json=[
            {"mac": "AA:BB:CC:DD:EE:01", "name": "iPad", "gid": "g", "online": True}]))
        mock.rules = mock.get(f"{BASE}/rules").mock(return_value=httpx.Response(200, json=[
            {"id": "r1", "status": "paused"}]))
        mock.alarms = mock.get(f"{BASE}/alarms").mock(return_value=httpx.Response(200, json=[]))
        yield mock


@pytest.mark.asyncio
async def test_a_refusal_stops_every_request_until_the_time_given(hub, fw, msp, caplog):
    await fw.rules()
    refused = msp.get(f"{BASE}/devices").mock(return_value=httpx.Response(429, headers={"Retry-After": "600"}))
    with pytest.raises(RateLimited, match="about 10 minutes"):
        await fw.devices()
    assert "devices 1" in caplog.text and "rules 1" in caplog.text      # the log says who used it up
    sent = len(msp.calls)
    for ask in (fw.devices, fw.alarms, lambda: fw.pause_rule("r1")):
        with pytest.raises(RateLimited):
            await ask()
    assert len(msp.calls) == sent and refused.call_count == 1
    assert fw.health()["error"] == "Firewalla answered 429"             # Home's "service answered" rule reads this
    # A restart in the middle doesn't start asking again.
    again = Firewalla(hub.config.firewalla, hub.vault, hub.db)
    assert again.limited_until == pytest.approx(time.time() + 600, abs=5)
    # Once the time is over it asks, and is fine.
    fw._hold_until = time.time() - 1
    msp.get(f"{BASE}/devices").mock(return_value=httpx.Response(200, json=[]))
    assert await fw.devices() == [] and fw.health()["ok"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("headers", "low", "high"), [
    ({}, 290, 310), ({"Retry-After": "soon"}, 290, 310), ({"Retry-After": "40000"}, 3590, 3610),
    ({"X-RateLimit-Reset": 900}, 890, 910)])
async def test_how_long_to_wait(fw, msp, headers, low, high):
    if "X-RateLimit-Reset" in headers:  # a clock time: worked out here, as a slow run starts minutes after loading
        headers = {"X-RateLimit-Reset": str(int(time.time()) + headers["X-RateLimit-Reset"])}
    msp.get(f"{BASE}/devices").mock(return_value=httpx.Response(429, headers=headers))
    with pytest.raises(RateLimited) as got:
        await fw.devices()
    assert low <= got.value.until - time.time() <= high


@pytest.mark.asyncio
async def test_reads_are_shared_and_a_change_reads_again(fw, msp):
    await asyncio.gather(fw.rules(), fw.rules(), fw.devices(), fw.devices())
    await fw.rules()
    assert msp.rules.call_count == 1 and msp.devices.call_count == 1
    msp.post(f"{BASE}/rules/r1/resume").mock(return_value=httpx.Response(200))
    await fw.resume_rule("r1")
    msp.rules.mock(return_value=httpx.Response(200, json=[{"id": "r1", "status": "active"}]))
    assert (await fw.rules())[0]["status"] == "active"
    for kept in fw._shared.copy():
        fw._shared[kept] = (time.time() - 600, fw._shared[kept][1])
    await fw.devices()
    assert msp.devices.call_count == 2


@pytest.mark.asyncio
async def test_a_childs_internet_still_changes_back_after_the_limit(hub, fw, msp, people):
    hub.config.hub.live_actions = ["network.grant"]
    theo = people["theo"]["id"]
    hub.config.firewalla.person_rules = {theo: ["r1"]}
    until = fw._hold_until = time.time() + 300
    hub.timers.add(0, "network.restore", {"person_id": theo, "to": "off"})
    await hub.timers.tick()
    left = hub.timers.pending("network.restore")
    assert len(left) == 1 and left[0]["due_at"] == pytest.approx(until + 5) and left[0]["payload"]["to"] == "off"
    fw._hold_until = 0.0
    resume = msp.post(f"{BASE}/rules/r1/resume").mock(return_value=httpx.Response(200))
    await hub.timers.tick(now=until + 6)
    assert resume.called and not hub.timers.pending("network.restore")


def test_the_page_says_so_and_keeps_what_it_had(net, hub, fw, msp, people, home_client):  # noqa: F811
    _sign_in(home_client, people)
    hub.db.kv_set(KV_HOLD, {"until": time.time() + 600, "says": time.time() + 40000, "key": fw._key_mark()})
    fw._hold_until = None
    empty = home_client.get("/admin/network/part").text
    assert "limiting how often the hub may ask it" in empty and "fills itself in" in empty
    assert "0 today" not in empty and "Couldn&#x27;t read the alarms" in empty.replace("'", "&#x27;")
    assert "limiting how often" in home_client.get("/admin/network/devices").text
    fw._hold_until = 0.0
    hub._netview_cache = None
    assert asyncio.run(netview.snapshot(hub, fresh=True))["rules"]["total"] == 1
    fw._shared.clear()
    fw._hold_until = time.time() + 600
    snap = asyncio.run(netview.snapshot(hub, fresh=True))
    assert snap["errors"] and snap["rules"]["total"] == 1 and snap["alarms_read"] and snap["kept_at"]
    assert "Some of what's shown is from" in snap["needs"][0]["text"]
    assert "1 of 1" in home_client.get("/admin/network").text     # the devices came with the first good answer
    assert "Firewalla requests used in a day" in home_client.get("/admin/network").text


@pytest.mark.asyncio
async def test_it_says_when_firewalla_said_but_looks_every_hour(fw, msp):
    msp.get(f"{BASE}/devices").mock(return_value=httpx.Response(429, headers={"Retry-After": "40000"}))
    with pytest.raises(RateLimited, match="about 11 hours"):
        await fw.devices()
    assert fw.limited_until - time.time() < 3610 < 39000 < fw.limited_says - time.time()


@pytest.mark.asyncio
async def test_a_new_token_is_used_right_away(hub, fw, msp):
    refused = msp.get(f"{BASE}/devices").mock(return_value=httpx.Response(429, headers={"Retry-After": "40000"}))
    with pytest.raises(RateLimited):
        await fw.devices()
    hub.vault.set("firewalla.msp_token", "second-token")
    again = Firewalla(hub.config.firewalla, hub.vault, hub.db)   # the same after a restart
    assert again.limited_until is None and again.used_today() == 0
    msp.get(f"{BASE}/devices").mock(return_value=httpx.Response(200, json=[]))
    assert await fw.devices() == [] and fw.used_today() == 1
    assert refused.calls.last.request.headers["authorization"] == "Token second-token"
    assert "second-token" not in repr(hub.db.kv_get(firewalla.KV_USED)) + repr(hub.db.kv_get(KV_HOLD))


@pytest.mark.asyncio
async def test_near_the_days_limit_reads_are_shared_longer(fw, msp):
    await fw.devices()
    for kept in fw._shared.copy():
        fw._shared[kept] = (time.time() - 600, fw._shared[kept][1])
    fw._hours()[int(time.time() // 3600) - 2] = CAREFUL
    fw.forget()                                   # Read again doesn't spend the last of them either
    await fw.devices()
    assert msp.devices.call_count == 1
    fw._hours()[int(time.time() // 3600) - 30] = 900
    assert fw.used_today() == CAREFUL + 2         # only the last 24 hours count


def test_a_quiet_day_of_polls_stays_well_under_the_limit():
    """Every loop that asks Firewalla, counted for a day. A new loop, or a faster one, belongs in this sum."""
    day = 86400
    devices = day / min(presence.WIFI_POLL_S, SHARE_S["devices"])     # presence, smart and the device list share it
    rules = day / SHARE_S["rules"]
    alarms = day / SHARE_S["alarms"] + day / netview.STALE_S          # alerts (50 rows) and the overview (500)
    flows = 4 * day / netsense.WARM_S
    boxes = day / firewalla.BOX_S
    assert devices + rules + alarms + flows + boxes < DAY_MAX / 2


@pytest.mark.asyncio
async def test_the_days_count_is_on_the_timing_page_and_survives_a_restart(hub, fw, msp, home_client):
    fw._used = {int(time.time() // 3600) - 3: 40}
    await fw.devices()
    body = home_client.get("/v1/ping/timings").json()["firewalla"]
    assert body["used_24h"] == sum(body["hours"]) == 42 and body["day_max"] == DAY_MAX
    assert len(body["hours"]) == 24 and body["hours"][-4] == 40
    assert body["last_5_min"] == {"boxes": 1, "devices": 1} and body["limited"] is False
    assert Firewalla(hub.config.firewalla, hub.vault, hub.db).tally()["used_24h"] == 42
