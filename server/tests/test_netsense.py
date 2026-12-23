"""The kids online in plain words: Firewalla's grouped flows summed for the children's devices only (Dylan: "Just
kids for now. No adults anything"), unusual things flagged by rules, and the model only gets the kids' names and
sizes, never addresses and never a grown-up's, shared or unassigned device."""

from __future__ import annotations

import json
from typing import Any

import pytest

from hub import netsense
from tests.test_brain import brain  # noqa: F401  (fixture)
from tests.test_tv_downloads import _sign_in

GB = 1024 ** 3
MB = 1024 ** 2
DYLAN_MAC, AVERY_MAC, THEO_MAC, TV_MAC, ODD_MAC = (
    "AA:00:00:00:00:01", "AA:00:00:00:00:02", "AA:00:00:00:00:03", "AA:00:00:00:00:04", "AA:00:00:00:00:05")


def _dev(mac: str, name: str, ip: str = "10.0.9.9") -> dict[str, Any]:
    return {"id": mac, "ip": ip, "name": name, "mac_vendor": "Apple", "device_type": "phone"}


DEVICES = {DYLAN_MAC: _dev(DYLAN_MAC, "Dylan's iPhone", "10.0.0.11"), AVERY_MAC: _dev(AVERY_MAC, "Avery's iPhone"),
           THEO_MAC: _dev(THEO_MAC, "Theo's iPad"), TV_MAC: _dev(TV_MAC, "Living Room TV"),
           ODD_MAC: _dev(ODD_MAC, "Unknown (10.0.2.122)")}


def _g(mac: str, total: int, up: int = 0, **key: Any) -> dict[str, Any]:
    return {"device": DEVICES[mac], "category": key.get("category"), "domain": key.get("domain"), "region": "US",
            "count": 10, "download": total - up, "upload": up, "total": total}


def _flows(theo_porn: int = 0, odd_up: int = 0) -> dict[str, list[dict[str, Any]]]:
    return {
        "device": [_g(TV_MAC, 6 * GB), _g(DYLAN_MAC, 3 * GB), _g(AVERY_MAC, 2 * GB),
                   _g(THEO_MAC, GB + theo_porn), _g(ODD_MAC, 5 * GB + odd_up, up=odd_up)],
        "device,category": [_g(TV_MAC, 5 * GB, category="av"), _g(DYLAN_MAC, GB, category="social"),
                            _g(AVERY_MAC, GB, category="shopping"), _g(THEO_MAC, 500 * MB, category="games")]
        + ([_g(THEO_MAC, theo_porn, category="porn")] if theo_porn else []),
        "device,domain": [_g(TV_MAC, 5 * GB, domain="netflix.com"), _g(DYLAN_MAC, GB, domain="instagram.com"),
                          _g(AVERY_MAC, GB, domain="secret-gift-shop.com"),
                          _g(THEO_MAC, 400 * MB, domain="roblox.com")],
        "blocked": [{"device": {"id": "if:wan-1"}, "category": None, "domain": "", "region": "ZA", "count": 900,
                     "download": 0, "upload": 0, "total": 0},
                    {**_g(TV_MAC, 0, domain="ads.example"), "count": 40}],
    }


@pytest.fixture
def net(hub, people, monkeypatch):
    hub.firewalla.cfg.enabled, hub.firewalla.cfg.msp_domain = True, "msp.invalid"
    state = {"flows": _flows(), "calls": []}

    async def flows_grouped(group_by: str, *, start: float, end: float, query: str = "", sort_by: str = "",
                            limit: int = 500) -> list[dict[str, Any]]:
        state["calls"].append((group_by, query))
        if query == "status:blocked":
            return state["flows"]["blocked"]
        return state["flows"][group_by]

    monkeypatch.setattr(hub.firewalla, "flows_grouped", flows_grouped)
    hub.db.kv_set("presence.wifi_devices", {
        people["dylan"]["id"]: {"d1": {"mac": DYLAN_MAC, "at": 1}},
        people["avery"]["id"]: {"d2": {"mac": AVERY_MAC, "at": 1}},
    })
    hub.db.insert("network_rules", {"rule_id": "r1", "person_id": people["theo"]["id"], "mac": THEO_MAC,
                                    "device_name": "Theo's iPad", "gid": "g", "created_at": 1.0})
    return state


def _get(people, who: str, path: str) -> Any:
    ph = people["phones"][who]
    return ph.client.get(path, headers=ph.h)


ADULT_THINGS = ("secret-gift-shop.com", "instagram.com", "netflix.com", "Living Room TV", "Unknown (10.0.2.122)",
                DYLAN_MAC, AVERY_MAC, TV_MAC, ODD_MAC, "Shopping", "Social media", "Video and streaming")


def test_parents_see_only_the_kids(net, people):
    for who in ("Dylan", "Avery"):
        r = _get(people, who, "/v1/network/activity")
        assert r.status_code == 200, r.text
        v = r.json()
        assert v["scope"] == {"kind": "kids", "id": "kids", "title": "The kids"}
        assert [d["id"] for d in v["devices"]] == [THEO_MAC] and v["devices"][0]["owner"] == "Theo"
        assert v["totals"]["total"] == 1 * GB and v["totals"]["inbound_blocked"] is None
        body = json.dumps(v)
        for leak in ADULT_THINGS:
            assert leak not in body, (who, leak)
        assert "roblox.com" in body
        assert [x["id"] for x in v["views"]] == ["kids", people["theo"]["id"]]
    one = _get(people, "Avery", f"/v1/network/activity?view={people['theo']['id']}").json()
    assert one["scope"]["title"] == "Theo's devices" and [d["id"] for d in one["devices"]] == [THEO_MAC]


def test_no_grown_up_or_house_view_for_anyone(net, people):
    for who, view in (("Dylan", "house"), ("Dylan", people["dylan"]["id"]), ("Dylan", people["avery"]["id"]),
                      ("Avery", people["avery"]["id"]), ("Avery", "house")):
        r = _get(people, who, f"/v1/network/activity?view={view}")
        assert r.status_code in (403, 404), (who, view, r.status_code)
    assert _get(people, "Theo", "/v1/network/activity").status_code == 403


def test_kid_on_adult_sites_stands_out_and_nothing_about_other_devices(net, people):
    net["flows"] = _flows(theo_porn=40 * MB, odd_up=20 * GB)
    v = _get(people, "Dylan", "/v1/network/activity").json()
    assert [f["kind"] for f in v["flags"]] == ["kid_porn"]
    assert v["flags"][0]["level"] == "bad" and "Theo" in v["flags"][0]["text"]
    assert "Adult sites" in {c["label"] for c in v["categories"]}


def test_upload_far_above_its_usual_is_flagged_after_a_few_days(net, people, hub):
    days = {f"2026-12-{d:02d}": {THEO_MAC: [GB, 50 * MB]} for d in range(10, 15)}
    hub.db.kv_set(netsense.DAILY_KV, days)
    net["flows"]["device"] = [_g(THEO_MAC, 4 * GB, up=3 * GB)] + net["flows"]["device"][:3]
    v = _get(people, "Dylan", "/v1/network/activity").json()
    up = [f for f in v["flags"] if f["kind"] == "upload"]
    assert up and up[0]["level"] == "warn" and "sent out" in up[0]["text"]
    today = hub.db.kv_get(netsense.DAILY_KV)[netsense._today(hub)]
    assert today == {THEO_MAC: [4 * GB, 3 * GB]}  # only the child's device is remembered


def test_a_failed_side_read_still_answers(net, people, hub, monkeypatch):
    real = hub.firewalla.flows_grouped

    async def flaky(group_by: str, **kw: Any):
        if group_by == "device,domain":
            from hub.adapters.base import AdapterError
            raise AdapterError("Firewalla answered 500")
        return await real(group_by, **kw)

    monkeypatch.setattr(hub.firewalla, "flows_grouped", flaky)
    v = _get(people, "Dylan", "/v1/network/activity?period=7d").json()
    assert v["partial"] and v["totals"]["devices"] == 1 and v["sites"] == []


def test_picture_is_cached(net, people):
    _get(people, "Dylan", "/v1/network/activity")
    n = len(net["calls"])
    _get(people, "Dylan", f"/v1/network/activity?view={people['theo']['id']}")
    assert len(net["calls"]) == n == 4


def test_summary_gets_only_the_kids_and_no_addresses(net, people, brain):  # noqa: F811
    fake = brain.use({"headline": "Roblox evening", "summary": "Theo's iPad was mostly Roblox.",
                      "points": [], "unsure": False})
    v = _get(people, "Dylan", "/v1/network/activity/summary").json()
    assert v["summary"]["by"] == "ai" and v["summary"]["headline"] == "Roblox evening"
    sent = fake.requests[0]["system"] + fake.requests[0]["prompt"]
    for leak in ADULT_THINGS + ("10.0.0.11", THEO_MAC):
        assert leak not in fake.requests[0]["prompt"], leak
    assert "Theo's iPad" in sent and "roblox.com" in sent
    _get(people, "Dylan", "/v1/network/activity/summary")
    assert len(fake.requests) == 1  # same facts: no second model call


def test_no_kids_devices_says_so(net, people, hub, brain):  # noqa: F811
    hub.db.execute("DELETE FROM network_rules")
    fake = brain.use({"headline": "x", "summary": "y", "points": [], "unsure": False})
    v = _get(people, "Dylan", "/v1/network/activity/summary").json()
    assert v["devices"] == [] and "assigned to the kids" in v["summary"]["text"] and not fake.requests


def test_summary_falls_back_to_rules_when_ai_is_off(net, people, brain, hub):  # noqa: F811
    from hub import aiusage

    brain.use({"headline": "x", "summary": "y", "points": [], "unsure": False})
    aiusage.set_on(hub, netsense.SUMMARY.id, False)
    s = _get(people, "Dylan", "/v1/network/activity/summary").json()["summary"]
    assert s["by"] == "rules" and "The kids used" in s["text"] and "switched off" in s.get("note", "")


def test_ask_answers_within_the_askers_view(net, people, brain):  # noqa: F811
    fake = brain.use({"answer": "Theo's iPad used 1 GB, mostly games."})
    r = people["phones"]["Avery"].client.post("/v1/network/ask", json={"question": "What did Theo use?"},
                                              headers=people["phones"]["Avery"].h)
    assert r.status_code == 200 and r.json()["by"] == "ai"
    sent = fake.requests[0]["prompt"]
    for leak in ADULT_THINGS:
        assert leak not in sent, leak
    assert "Theo's iPad" in sent
    mine = people["phones"]["Avery"].client.post("/v1/network/ask",
                                                 json={"question": "Me?", "view": people["avery"]["id"]},
                                                 headers=people["phones"]["Avery"].h)
    assert mine.status_code == 403


def test_no_firewalla_says_so(hub, people):
    r = _get(people, "Dylan", "/v1/network/activity")
    assert r.status_code == 503 and r.json()["error"] == "not_set_up"


def test_admin_page_shows_network(net, people, home_client, brain):  # noqa: F811
    brain.use({"headline": "Quiet day", "summary": "Not much happened.", "points": [], "unsure": False})
    csrf = _sign_in(home_client, people)
    page = home_client.get("/admin/network/kids")
    assert page.status_code == 200 and "Quiet day" in page.text and "Theo&#x27;s iPad" in page.text
    for leak in ADULT_THINGS:
        assert leak not in page.text, leak
    assert 'href=/admin/network class=on' in page.text and 'href=/admin/network/kids class=on' in page.text
    brain.use({"answer": "Theo played Roblox."})
    r = home_client.post("/admin/network/ask", data={"csrf": csrf, "q": "What did Theo do?", "period": "24h",
                                                     "view": "kids"})
    assert r.status_code == 200 and "Theo played Roblox." in r.text
    house = home_client.get("/admin/network?view=house").text  # no house view: an error card, no devices
    assert "show this:" in house and "Theo&#x27;s iPad" not in house


def test_size_words():
    assert netsense.size(1536) == "1.5 KB" and netsense.size(5 * GB) == "5.0 GB" and netsense.size(0) == "0 B"


def test_no_kids_devices_means_firewalla_is_not_asked(net, people, hub):
    hub.db.execute("DELETE FROM network_rules")
    r = _get(people, "Dylan", "/v1/network/activity")
    assert r.status_code == 200 and r.json()["devices"] == [] and net["calls"] == []


def test_house_is_refused_as_kids_only(net, people):
    r = _get(people, "Dylan", "/v1/network/activity?view=house")
    assert r.status_code == 403 and r.json()["error"] == "kids_only"


async def test_keep_warm_reads_the_day_and_only_recently_opened_periods(net, people, hub):
    s = netsense.sense(hub)
    assert await s.warm_once() == ["24h"]
    assert s.pictures["24h"].devices and len(net["calls"]) == 4
    assert await s.warm_once() == []  # still fresh
    s._looked["7d"] = __import__("time").time()
    assert await s.warm_once() == ["7d"]
    hub.db.execute("DELETE FROM network_rules")
    s.pictures.clear()
    assert await s.warm_once() == []  # no child's device: nothing read
