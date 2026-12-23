"""The home network in plain words: Firewalla's grouped flows summed per person, unusual things flagged by rules,
the model only gets names and sizes (never addresses), and another grown-up's sites stay theirs."""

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


def test_admin_sees_the_house_but_not_another_grown_ups_sites(net, people):
    r = _get(people, "Dylan", "/v1/network/activity")
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["scope"]["kind"] == "house" and v["totals"]["devices"] == 5
    assert v["totals"]["inbound_blocked"] == 900 and v["totals"]["blocked"] == 40
    avery = next(d for d in v["devices"] if d["id"] == AVERY_MAC)
    assert avery["private"] and avery["owner"] == "Avery" and "sites" not in avery and "categories" not in avery
    body = json.dumps(v)
    assert "secret-gift-shop.com" not in body and "Shopping" not in body
    assert "netflix.com" in body and "roblox.com" in body
    cats = {c["id"]: c for c in v["categories"]}
    assert cats["av"]["label"] == "Video and streaming" and cats["_private"]["total"] == 2 * GB
    assert {x["id"] for x in v["views"]} >= {"house", people["dylan"]["id"], people["theo"]["id"]}


def test_adult_sees_own_and_kids_but_never_the_house_or_another_adult(net, people):
    me = _get(people, "Avery", "/v1/network/activity").json()
    assert me["scope"]["kind"] == "person" and [d["id"] for d in me["devices"]] == [AVERY_MAC]
    assert me["devices"][0]["sites"][0]["domain"] == "secret-gift-shop.com"  # their own, in full
    kid = _get(people, "Avery", f"/v1/network/activity?view={people['theo']['id']}").json()
    assert [d["id"] for d in kid["devices"]] == [THEO_MAC]
    assert _get(people, "Avery", "/v1/network/activity?view=house").status_code == 403
    assert _get(people, "Avery", f"/v1/network/activity?view={people['dylan']['id']}").status_code == 403
    assert _get(people, "Dylan", f"/v1/network/activity?view={people['avery']['id']}").status_code == 403
    assert _get(people, "Theo", "/v1/network/activity").status_code == 403


def test_kid_on_adult_sites_and_a_nameless_heavy_device_stand_out(net, people):
    net["flows"] = _flows(theo_porn=40 * MB)
    v = _get(people, "Dylan", "/v1/network/activity").json()
    kinds = {f["kind"]: f for f in v["flags"]}
    assert kinds["kid_porn"]["level"] == "bad" and "Theo" in kinds["kid_porn"]["text"]
    assert v["flags"][0]["kind"] == "kid_porn"  # worst first
    assert "unnamed" in kinds
    # The parent sees the same flag on the child's own view; the child's flag isn't hidden from parents.
    kid = _get(people, "Avery", f"/v1/network/activity?view={people['theo']['id']}").json()
    assert [f["kind"] for f in kid["flags"]] == ["kid_porn"]


def test_upload_far_above_its_usual_is_flagged_after_a_few_days(net, people, hub):
    days = {f"2026-12-{d:02d}": {ODD_MAC: [5 * GB, 100 * MB]} for d in range(10, 15)}
    hub.db.kv_set(netsense.DAILY_KV, days)
    net["flows"] = _flows(odd_up=8 * GB)
    v = _get(people, "Dylan", "/v1/network/activity").json()
    up = [f for f in v["flags"] if f["kind"] == "upload"]
    assert up and up[0]["level"] == "warn" and "sent out" in up[0]["text"]
    assert hub.db.kv_get(netsense.DAILY_KV)[netsense._today(hub)][ODD_MAC][1] == 8 * GB  # today kept


def test_a_failed_side_read_still_answers(net, people, hub, monkeypatch):
    real = hub.firewalla.flows_grouped

    async def flaky(group_by: str, **kw: Any):
        if group_by == "device,domain":
            from hub.adapters.base import AdapterError
            raise AdapterError("Firewalla answered 500")
        return await real(group_by, **kw)

    monkeypatch.setattr(hub.firewalla, "flows_grouped", flaky)
    v = _get(people, "Dylan", "/v1/network/activity?period=7d").json()
    assert v["partial"] and v["totals"]["devices"] == 5 and v["sites"] == []


def test_picture_is_cached(net, people):
    _get(people, "Dylan", "/v1/network/activity")
    n = len(net["calls"])
    _get(people, "Dylan", f"/v1/network/activity?view={people['theo']['id']}")
    assert len(net["calls"]) == n == 4


def test_summary_sends_names_not_addresses_and_keeps_private_detail_out(net, people, brain):  # noqa: F811
    fake = brain.use({"headline": "Busy TV night", "summary": "The living room TV streamed most of it.",
                      "points": ["A device with no name used 5 GB."], "unsure": False})
    v = _get(people, "Dylan", "/v1/network/activity/summary").json()
    assert v["summary"]["by"] == "ai" and v["summary"]["headline"] == "Busy TV night"
    sent = fake.requests[0]["prompt"]
    for leak in (DYLAN_MAC, "10.0.0.11", "secret-gift-shop.com", AVERY_MAC):
        assert leak not in sent
    assert "Living Room TV" in sent and "private" in sent
    # Same facts: no second model call.
    _get(people, "Dylan", "/v1/network/activity/summary")
    assert len(fake.requests) == 1


def test_summary_falls_back_to_rules_when_ai_is_off(net, people, brain, hub):  # noqa: F811
    from hub import aiusage

    brain.use({"headline": "x", "summary": "y", "points": [], "unsure": False})
    aiusage.set_on(hub, netsense.SUMMARY.id, False)
    s = _get(people, "Dylan", "/v1/network/activity/summary").json()["summary"]
    assert s["by"] == "rules" and "used" in s["text"] and "switched off" in s.get("note", "")


def test_ask_answers_within_the_askers_view(net, people, brain):  # noqa: F811
    fake = brain.use({"answer": "Your iPhone used 2 GB, mostly shopping."})
    r = people["phones"]["Avery"].client.post("/v1/network/ask", json={"question": "What did I use?"},
                                              headers=people["phones"]["Avery"].h)
    assert r.status_code == 200 and r.json()["by"] == "ai"
    sent = fake.requests[0]["prompt"]
    assert "Living Room TV" not in sent and "Avery's iPhone" in sent


def test_no_firewalla_says_so(hub, people):
    r = _get(people, "Dylan", "/v1/network/activity")
    assert r.status_code == 503 and r.json()["error"] == "not_set_up"


def test_admin_page_shows_network(net, people, home_client, brain):  # noqa: F811
    brain.use({"headline": "Quiet day", "summary": "Not much happened.", "points": [], "unsure": False})
    csrf = _sign_in(home_client, people)
    page = home_client.get("/admin/network")
    assert page.status_code == 200 and "Quiet day" in page.text and "Living Room TV" in page.text
    assert "secret-gift-shop.com" not in page.text and 'href=/admin/network class=on' in page.text
    brain.use({"answer": "The unnamed device pulled 5 GB."})
    r = home_client.post("/admin/network/ask", data={"csrf": csrf, "q": "What was the unnamed thing?",
                                                     "period": "24h", "view": "house"})
    assert r.status_code == 200 and "pulled 5 GB" in r.text


def test_size_words():
    assert netsense.size(1536) == "1.5 KB" and netsense.size(5 * GB) == "5.0 GB" and netsense.size(0) == "0 B"
