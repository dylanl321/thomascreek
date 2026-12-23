"""The network device list, tidied: names, kinds, owners, old entries and new devices (hub/netdevices.py)."""

from __future__ import annotations

import asyncio
import time

from hub import netdevices as nd

NOW = 1_800_000_000.0
DAY = 86400


def row(mac: str, name: str, *, vendor: str = "Unknown", type: str = "", online: bool = True,
        last_seen: float | None = None, ip: str | None = None, group: str | None = None) -> dict:
    return {"mac": mac, "name": name, "vendor": vendor, "type": type, "online": online,
            "last_seen": str(last_seen) if last_seen else None, "ip": ip, "group": group, "gid": "box"}


PEOPLE = [{"id": "d", "name": "Dylan", "role": "admin"}, {"id": "l", "name": "Lauren", "role": "adult"},
          {"id": "t", "name": "Theo", "role": "child"}]


def plan(rows, **kw):
    args = dict(state={}, learned={}, kid_links={}, tvs_by_ip={}, ha={}, dismissed={}, paired={}, now=NOW)
    args.update(kw)
    return nd.plan(rows, PEOPLE, **args)


# -- small rules ---------------------------------------------------------------------------------------------------

def test_generic_names():
    for n in ("iPhone", "espressif", "Unknown (10.0.2.122)", "Apple Device (10.0.1.57)", "HS220 (Smart Switch)",
              "GEModule2032", "DESKTOP-CN99NJQ", "wled-fa7650", "konnected-6083d4", "SLZB-06P7", "Private",
              "Tempest_HB-00185893", "[LG] webOS TV UN8570PUC", "Watch", "iPhone-232"):
        assert nd.generic_name(n), n
    for n in ("Basement Office (Sonos)", "Theo (Tablet)", "Dylan’s MacBook Pro (3)", "Front Door Cam", "Workshop TV",
              "Living Room", "XboxOne - Playroom", "Master (Thermostat)"):
        assert not nd.generic_name(n), n
    assert nd.generic_name("Amazon Technologies Inc.", "Amazon Technologies Inc.")


def test_kinds_follow_the_maker_over_the_router():
    assert nd.kind_of(row("AA:00:00:00:00:01", "Side Door Cam", vendor="Reolink", type="sensor&automation")) == "camera"
    assert nd.kind_of(row("AA:00:00:00:00:02", "Basement Bed", vendor="Sonos, Inc.", type="smart speaker")) == "speaker"
    assert nd.kind_of(row("AA:00:00:00:00:03", "Watch", type="wearable")) == "watch"
    assert nd.kind_of(row("AA:00:00:00:00:04", "Dylan’s MacBook Pro", type="desktop")) == "computer"
    assert nd.kind_of(row("zbqpbUo=", "Dylan Phone")) == "vpn"


# -- the plan ------------------------------------------------------------------------------------------------------

def test_grown_ups_are_sure_children_are_suggestions():
    rows = [row("AA:00:00:00:00:01", "Dylan’s MacBook Pro", type="desktop"),
            row("AA:00:00:00:00:02", "Theo-Phone", vendor="Apple, Inc.", type="phone"),
            row("AA:00:00:00:00:03", "Lauren's TV", type="tv"),          # a TV is a room's, not a person's
            row("AA:00:00:00:00:04", "iPad", type="tablet", group="Theo")]
    sure, sugg = plan(rows)
    assert sure["AA:00:00:00:00:01"]["owner"] == "d"
    assert "AA:00:00:00:00:02" not in sure and sugg["AA:00:00:00:00:02"]["owner"] == "t"
    assert "AA:00:00:00:00:03" not in sure and "AA:00:00:00:00:03" not in sugg
    assert sugg["AA:00:00:00:00:04"]["owner"] == "t" and "group" in sugg["AA:00:00:00:00:04"]["why"]


def test_learned_phone_and_internet_links():
    rows = [row("AA:00:00:00:00:01", "iPhone", type="phone"), row("AA:00:00:00:00:02", "iPad", type="tablet"),
            row("AA:00:00:00:00:03", "iPad", type="tablet")]
    sure, sugg = plan(rows, learned={"AA:00:00:00:00:01": ("l", "Lauren's iPhone"),
                                     "AA:00:00:00:00:02": ("t", "Theo's iPad")},
                      kid_links={"AA:00:00:00:00:03": "t"})
    assert sure["AA:00:00:00:00:01"] == {"owner": "l", "name": "Lauren's iPhone", "why": sure["AA:00:00:00:00:01"]["why"]}
    assert sugg["AA:00:00:00:00:02"]["owner"] == "t"          # a child: asked, never applied
    assert sure["AA:00:00:00:00:03"]["owner"] == "t"          # already has Theo's internet pause


def test_sure_names_only_replace_names_that_say_nothing():
    rows = [row("AA:00:00:00:00:01", "HS220 (Smart Switch)", vendor="TP-LINK"),
            row("AA:00:00:00:00:02", "Kitchen Island", vendor="TP-LINK"),
            row("AA:00:00:00:00:03", "Apple TV", ip="10.0.0.5", type="tv")]
    ha = {"AA:00:00:00:00:01": {"name": "HS220", "by_user": "Pantry lights", "area": "Kitchen"},
          "AA:00:00:00:00:02": {"name": "Island pendants", "by_user": None, "area": "Kitchen"}}
    sure, _ = plan(rows, ha=ha, tvs_by_ip={"10.0.0.5": {"name": "Basement", "room": "Basement"}})
    assert sure["AA:00:00:00:00:01"]["name"] == "Pantry lights" and sure["AA:00:00:00:00:01"]["room"] == "Kitchen"
    assert "name" not in sure["AA:00:00:00:00:02"] and sure["AA:00:00:00:00:02"]["room"] == "Kitchen"
    assert sure["AA:00:00:00:00:03"]["name"] == "Basement"


def test_a_persons_choice_is_kept():
    rows = [row("AA:00:00:00:00:01", "HS220 (Smart Switch)")]
    state = {"AA:00:00:00:00:01": {"name": "Porch", "set_by": {"name": "person"}}}
    sure, _ = plan(rows, state=state, ha={"AA:00:00:00:00:01": {"by_user": "Front lights", "area": None}})
    assert "AA:00:00:00:00:01" not in sure


def test_old_entries_and_older_copies():
    rows = [row("AA:00:00:00:00:01", "ESP Test Sensor", online=False, last_seen=NOW - 200 * DAY),
            row("AA:00:00:00:00:02", "Living Room (TV)", vendor="Apple, Inc.", online=False, last_seen=NOW - 9 * DAY),
            row("AA:00:00:00:00:03", "Living Room (TV) (2)", vendor="Apple, Inc."),
            row("AA:00:00:00:00:04", "Garage", online=False, last_seen=NOW - 2 * DAY)]
    _, sugg = plan(rows)
    assert sugg["AA:00:00:00:00:01"]["hidden"] is True and "200 days" in sugg["AA:00:00:00:00:01"]["why"]
    assert sugg["AA:00:00:00:00:02"]["hidden"] is True and "older copy" in sugg["AA:00:00:00:00:02"]["why"]
    assert "AA:00:00:00:00:04" not in sugg
    # Turned down once: not offered again.
    _, sugg = plan(rows, dismissed={"AA:00:00:00:00:01": {"hidden": True}})
    assert "AA:00:00:00:00:01" not in sugg


def test_devices_that_come_and_go_with_a_phone():
    away = "1" * 40 + "0" * 20 + "1" * 40 + "0" * 16 + "1" * 20
    seen = {"P1": away, "W1": away.replace("0" * 16, "0" * 14 + "11"), "W2": "1" * len(away),
            "W3": "".join("0" if i % 3 == 0 else "1" for i in range(len(away)))}
    got = nd.together(seen, {"l": {"P1"}}, ["W1", "W2", "W3"])
    assert got["W1"][0] == "l" and got["W1"][1] >= 0.85
    assert "W2" not in got and "W3" not in got


# -- the worker on the hub -----------------------------------------------------------------------------------------

class FakeFirewalla:
    enabled = True

    def __init__(self, rows):
        self.rows = rows
        self.renamed: list[tuple[str, str]] = []
        self.rules: list[str] = []
        self.paused: list[str] = []

    async def devices(self):
        return [dict(r) for r in self.rows]

    async def rename_device(self, mac, name):
        self.renamed.append((mac, name))

    async def gid(self):
        return "box"

    async def create_block_rule(self, mac, gid, note):
        self.rules.append(mac)
        return f"rule-{len(self.rules)}"

    async def pause_rule(self, rule_id):
        self.paused.append(rule_id)


def _hub_with(hub, monkeypatch, rows):
    fw = FakeFirewalla(rows)
    monkeypatch.setattr(hub, "firewalla", fw)
    sent = []

    async def send(**kw):
        sent.append(kw)

    monkeypatch.setattr(hub.notify, "send", send)
    hub.config.hub.live_actions = ["network.names", "network.setup"]
    return fw, sent


def test_sweep_applies_sure_answers_and_undo_restores(hub, people, monkeypatch):
    rows = [row("AA:00:00:00:00:01", "Dylan’s MacBook Pro", type="desktop"),
            row("AA:00:00:00:00:02", "Theo-Phone", type="phone"),
            row("AA:00:00:00:00:03", "iPhone", type="phone", ip="10.0.0.9")]
    fw, _ = _hub_with(hub, monkeypatch, rows)
    # Avery's app was seen on the third device.
    hub.db.kv_set("presence.wifi_devices", {people["avery"]["id"]: {people["phones"]["Avery"].device_id:
                                                                    {"mac": "AA:00:00:00:00:03", "at": time.time()}}})
    out = asyncio.run(hub.netdevices.sweep(ai=False))
    assert out["applied"] == 2 and out["suggested"] == 1
    info = nd.device_info(hub, "AA:00:00:00:00:03")
    assert info["owner"] == people["avery"]["id"] and info["name"] == "Avery's iPhone"
    assert fw.renamed == [("AA:00:00:00:00:03", "Avery's iPhone")]
    assert nd.display_name(hub, "AA:00:00:00:00:03", "iPhone") == "Avery's iPhone"
    assert nd.owners(hub)["AA:00:00:00:00:01"] == people["dylan"]["id"]
    # The phone now counts for Avery's presence through the list too.
    assert "AA:00:00:00:00:03" in hub.household.wifi.macs_for(people["avery"])
    # Undo everything the hub did: the old name goes back to the Firewalla and isn't applied again.
    assert asyncio.run(hub.netdevices.undo_all_hub(by="test")) == 2
    assert fw.renamed[-1] == ("AA:00:00:00:00:03", "iPhone")
    assert (nd.device_info(hub, "AA:00:00:00:00:03") or {}).get("name") is None
    asyncio.run(hub.netdevices.sweep(ai=False))
    assert (nd.device_info(hub, "AA:00:00:00:00:01") or {}).get("owner") is None


def test_practice_mode_never_writes_to_the_firewalla(hub, people, monkeypatch):
    fw, _ = _hub_with(hub, monkeypatch, [row("AA:00:00:00:00:03", "iPhone", type="phone")])
    hub.config.hub.live_actions = []
    hub.config.hub.dry_run = True
    hub.db.kv_set("presence.wifi_devices", {people["avery"]["id"]: {people["phones"]["Avery"].device_id:
                                                                    {"mac": "AA:00:00:00:00:03", "at": time.time()}}})
    asyncio.run(hub.netdevices.sweep(ai=False))
    assert nd.device_info(hub, "AA:00:00:00:00:03")["name"] == "Avery's iPhone" and fw.renamed == []
    assert "practice" in hub.netdevices.history()[-1]["before"]["_note"]


def test_accepting_a_child_device_adds_the_internet_pause(hub, people, monkeypatch):
    fw, _ = _hub_with(hub, monkeypatch, [row("AA:00:00:00:00:02", "Theo-Phone", type="phone")])
    asyncio.run(hub.netdevices.sweep(ai=False))
    res = asyncio.run(hub.netdevices.accept(["AA:00:00:00:00:02"], by="test"))
    assert res["internet_linked"] == ["AA:00:00:00:00:02"] and fw.paused == ["rule-1"]
    assert hub.db.one("SELECT person_id FROM network_rules WHERE mac=?", ["AA:00:00:00:00:02"])["person_id"] == \
        people["theo"]["id"]
    assert hub.netdevices.suggestions() == {}
    # Alerts and presence see it as Theo's.
    assert hub.alerts.kid_for_device({"mac": "AA:00:00:00:00:02", "name": "Phone"})["id"] == people["theo"]["id"]


def test_tidy_routes(hub, people, home_client, monkeypatch):
    _hub_with(hub, monkeypatch, [row("AA:00:00:00:00:01", "ESP Test Sensor", online=False,
                                     last_seen=time.time() - 90 * DAY),
                                 row("AA:00:00:00:00:02", "Theo-Phone", type="phone")])
    admin = people["phones"]["Dylan"]
    r = home_client.get("/v1/network/tidy", headers=admin.h)
    assert r.status_code == 200
    by = {d["id"]: d for d in r.json()["devices"]}
    assert by["AA:00:00:00:00:01"]["suggestion"]["hidden"] is True
    assert by["AA:00:00:00:00:02"]["suggestion"]["child"] is True
    # A child's suggestion needs Face ID.
    r = home_client.post("/v1/network/tidy/accept", json={"ids": ["AA:00:00:00:00:02"]}, headers=admin.h)
    assert r.status_code == 428
    r = home_client.post("/v1/network/tidy/accept", json={"ids": ["AA:00:00:00:00:01"]}, headers=admin.h)
    assert r.status_code == 200 and r.json()["accepted"] == ["AA:00:00:00:00:01"]
    r = home_client.patch("/v1/network/tidy/AA:00:00:00:00:01", json={"name": "Old sensor"}, headers=admin.h)
    assert r.status_code == 200 and nd.device_info(hub, "AA:00:00:00:00:01")["name"] == "Old sensor"
    # Grown-ups only.
    assert home_client.get("/v1/network/tidy", headers=people["phones"]["Theo"].h).status_code == 403
    # The device picker gets the clear name too.
    devs = {d["mac"]: d for d in home_client.get("/v1/network/devices", headers=admin.h).json()["devices"]}
    assert devs["AA:00:00:00:00:01"]["display_name"] == "Old sensor" and devs["AA:00:00:00:00:01"]["hidden"] is True


def test_new_device_on_the_wifi_is_told_once_with_a_guess(hub, people, monkeypatch):
    fw, sent = _hub_with(hub, monkeypatch, [row("AA:00:00:00:00:01", "Garage", type="ap")])
    asyncio.run(hub.netdevices.sweep(ai=False))
    assert sent == []  # the first read learns the house, it doesn't announce 170 devices
    fw.rows.append(row("AA:00:00:00:00:09", "Theo's iPad", type="tablet"))
    asyncio.run(hub.netdevices.sweep(ai=False))
    assert len(sent) == 1 and sent[0]["roles"] == ["admin"]
    assert "Theo's tablet" in sent[0]["body"] and "internet pause" in sent[0]["body"]
    asyncio.run(hub.netdevices.sweep(ai=False))
    assert len(sent) == 1
    assert next(d for d in hub.netdevices.listing()["devices"] if d["id"] == "AA:00:00:00:00:09")["new"] is True


def test_ai_only_suggests(hub, people, monkeypatch):
    fw, _ = _hub_with(hub, monkeypatch, [row("AA:00:00:00:00:05", "HS220 (Smart Switch)", vendor="TP-LINK")])

    class T:
        error = None
        data = {"devices": [{"k": 0, "name": "Smart switch", "type": "smart_home", "room": None, "owner": None,
                             "why": "TP-Link HS220 is a dimmer switch"}]}

    async def think(**kw):
        assert "10.0." not in str(kw["payload"])  # never an address
        return T()

    monkeypatch.setattr(hub.brain.router, "think", think)
    asyncio.run(hub.netdevices.sweep(ai=True))
    assert nd.device_info(hub, "AA:00:00:00:00:05") is None
    s = hub.netdevices.suggestions()["AA:00:00:00:00:05"]
    assert s["name"] == "Smart switch" and s["by"] == "ai"


def test_the_web_page_accepts_in_bulk_edits_and_undoes(hub, people, home_client, away_client, monkeypatch):
    from urllib.parse import unquote

    from tests.test_tv_downloads import _sign_in

    fw, _ = _hub_with(hub, monkeypatch, [
        row("AA:00:00:00:00:01", "Dylan’s MacBook Pro", type="desktop"),
        row("AA:00:00:00:00:02", "Theo-Phone", type="phone"),
        row("AA:00:00:00:00:03", "ESP Test Sensor", online=False, last_seen=time.time() - 90 * DAY)])
    assert away_client.get("/admin/network/devices").status_code == 403
    csrf = _sign_in(home_client, people)
    page = home_client.get("/admin/network/devices")
    assert page.status_code == 200 and "Accept selected" in page.text
    assert "adds Theo&#x27;s internet pause" in page.text or "adds Theo's internet pause" in page.text
    assert "not seen for 90 days" in page.text and "Undo everything the hub did" in page.text
    done = home_client.post("/admin/network/devices/decide", follow_redirects=False,
                            data={"csrf": csrf, "act": "accept", "id": ["AA:00:00:00:00:02", "AA:00:00:00:00:03"]})
    msg = unquote(done.headers["location"])
    assert "Accepted 2" in msg and "internet pause" in msg and fw.paused == ["rule-1"]
    edited = home_client.post("/admin/network/devices/edit", follow_redirects=False, data={
        "csrf": csrf, "id": "AA:00:00:00:00:01", "name": "Dylan's work laptop", "type": "computer",
        "owner": people["dylan"]["id"], "room": "Office"})
    assert "Saved Dylan's work laptop" in unquote(edited.headers["location"])
    assert fw.renamed[-1] == ("AA:00:00:00:00:01", "Dylan's work laptop")
    change = hub.netdevices.history()[-1]["id"]
    home_client.post("/admin/network/devices/undo", data={"csrf": csrf, "change": change})
    assert fw.renamed[-1] == ("AA:00:00:00:00:01", "Dylan’s MacBook Pro")
    assert "Network devices" in home_client.get("/admin/people").text
