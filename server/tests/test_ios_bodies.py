"""The bodies the iPhone decodes, captured from the hub's own routes into ios/Bodies (#206).

The fixtures in ios/Bodies/Tests/HubBodiesTests/Fixtures are what these routes answer for the test household
(no real names, addresses or keys). The Swift tests there decode each one with the app's own models
(`swift test` in ios/Bodies, run by scripts/premerge.sh). This test fails when a route's shape no longer matches
its fixture, so a hub change that could break the phone is seen here first:

    IOS_FIXTURES=update .venv/bin/python -m pytest -q tests/test_ios_bodies.py   # rewrite them
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from tests.test_upnext import _catalog

FIXTURES = Path(__file__).resolve().parents[2] / "ios" / "Bodies" / "Tests" / "HubBodiesTests" / "Fixtures"

# fixture name -> (path, query). Each is decoded on the phone by the model named in BodyTests.swift.
ROUTES: dict[str, tuple[str, dict[str, str]]] = {
    "home": ("/v1/home", {}),
    "me": ("/v1/me", {}),
    "smart": ("/v1/smart", {"plan": "open"}),
    "inbox": ("/v1/inbox", {}),
    "activity": ("/v1/activity", {"limit": "8"}),
    "search": ("/v1/search", {"q": "kitchen"}),
    # The Ask panel's chips for the screen the person is on (AI off in the test house: only "do" chips).
    "assistant_suggest": ("/v1/assistant/suggest", {"place": "house/room:kitchen"}),
    "tv_explore": ("/v1/tv/explore", {}),
    # Rows this person made by asking ("Ask for a row" on the For you page).
    "tv_rows": ("/v1/tv/rows", {}),
    "tv_upnext": ("/v1/tv/upnext", {}),
    "tv_guide": ("/v1/tv/guide", {}),
    "tv_players": ("/v1/tv/players", {}),
    # A TV's page: the rooms, people and TV sets to pick from (hub/tvplace.py).
    "tv_choices": ("/v1/tvs/tv_office_0123456789/choices", {}),
    "tv_series": ("/v1/tv/series", {}),
    "tv_movies": ("/v1/tv/movies", {}),
    "kids_ratings": ("/v1/kids/ratings", {}),
    # The player on this iPhone: the hub's next episode, the person's "Play next" queue and the Skip sections.
    "tv_phone_next": ("/v1/tv/phone/next", {"episode_id": "ep:thomas-creek:900"}),
    "tv_phone_queue": ("/v1/tv/phone/queue", {}),
    "tv_phone_segments": ("/v1/tv/phone/segments", {"episode_id": "ep:thomas-creek:900", "duration_s": "1200"}),
    # The Christmas tree screen (a fake WLED controller shaped like the real one).
    "tree": ("/v1/tree", {}),
    # The house guide's file list (a fake site, hub/houseguide.py).
    "house_guide": ("/v1/house-guide", {}),
    # The dollhouse rooms this house keeps on its hub (a made-up one, hub/houserooms.py).
    "house_rooms": ("/v1/house-rooms", {}),
    # Dinner's ready: what a tap would do (hub/dinnercall.py).
    "dinner": ("/v1/dinner", {}),
    # Follow my teams: the picker (a whole series needs no ESPN call) and "Your games" (one game, faked below).
    "sport_teams": ("/v1/sport/teams", {}),
    "sport_teams_league": ("/v1/sport/teams", {"league": "Formula 1"}),
    "sport_mine": ("/v1/sport/mine", {}),
    # What the hub learned this person likes to watch (hub/taste.py).
    "taste": ("/v1/me/taste", {}),
    # What the house learned from this person's taps, with one "Quiet it?" offer (hub/uselog.py).
    "use": ("/v1/me/use", {}),
    # The Cameras screen: search in plain words and last night's note (a fake Frigate, hub/camerasense.py).
    "cameras_search": ("/v1/cameras/search", {"q": "when did the package arrive"}),
    "cameras_overnight": ("/v1/cameras/overnight", {}),
    # The media pipeline map and one title's journey (hub/mediapipe.py), from the Dec 23 queue.
    "pipeline_map": ("/v1/pipeline/map", {}),
    "pipeline_title": ("/v1/pipeline/title/radarr:1695", {}),
    "cameras_events": ("/v1/cameras/events", {"kind": "package"}),
    "cameras_days": ("/v1/cameras/days", {}),
    "cameras_recordings": ("/v1/cameras/140_frontdoor/recordings", {}),
    # Profile › Digest and routines: one routine the house runs, one it offers, and tonight's digest.
    "routines": ("/v1/routines", {}),
    "digest": ("/v1/digest", {}),
    # The AI page in Systems > House brain: every AI feature, its cost, its switch and the monthly limit (admins).
    "ai": ("/v1/ai", {}),
    # The hub's web page asking to be signed in (a scanned QR code or "Open the app"): which browser it is (admins).
    "web_signin": ("/v1/admin/web-signin", {"code": "ABCDEFGH"}),
    # Systems > House upkeep: chores off Home, what the hub is fixing and what it fixed (hub/selffix.py, admins).
    "upkeep": ("/v1/upkeep", {}),
    # Home network in plain words (hub/netsense.py): a fake Firewalla, AI off in the test house so rules word it.
    "network_activity": ("/v1/network/activity/summary", {}),
    # Systems > Device names: one plain name the hub suggests and one already approved (admins, hub/devnames.py).
    "devices_tidy": ("/v1/devices/tidy", {}),
    # Places in the Now layout: one line per room, ranked (hub/places.py).
    "places": ("/v1/places", {}),
    # Full app/system directory with live subtitles, pinned items and frequent ordering (hub/apps.py).
    "apps": ("/v1/apps", {}),
}


def shape(value: Any) -> Any:
    """Keys and nesting, not values: what a decoder cares about."""
    if isinstance(value, dict):
        return {k: shape(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [shape(value[0])] if value else []
    return None


# The test household's first names never reach the phone fixtures (AGENTS.md rule 10).
SCRUB = {"Dylan": "Parent", "Avery": "Grown-up", "Theo": "Child"}


def scrub(body: Any) -> Any:
    text = json.dumps(body)
    for name, role in SCRUB.items():
        text = text.replace(name, role)
    return json.loads(text)


# Home and Right now depend on the time of day (the "Lock up for the night" card is a pinned safety card after
# 21:30), so the bodies are captured at one fixed evening moment, whenever the suite runs.
FIXED_NOW = (2026, 11, 17, 22, 0)


def _fake_tree(hub) -> None:
    from tests.test_tree_lights import FakeWled

    hub.config.tree_lights.enabled = True
    hub.config.tree_lights.url = "http://tree.test"
    fake = FakeWled()
    fake.presets["1"] = {"n": "Cozy night", "on": True}

    async def request(method, path, **kw):
        return fake.answer(method, path, kw.get("json"))

    hub.tree_lights.request = request


def _fake_guide(hub) -> None:
    from pathlib import Path
    from tempfile import mkdtemp

    from tests.test_house_guide import FakeSite

    g = hub.house_guide
    g.cfg.enabled, g.cfg.url, g.folder = True, "https://guide.test", Path(mkdtemp())
    g.request = FakeSite().request


def _fake_rooms(hub) -> None:
    import shutil

    from tests.test_house_rooms import sent

    shutil.rmtree(hub.house_rooms.folder, ignore_errors=True)
    hub.house_rooms.keep("den", sent())


def _fake_sport(hub, people, monkeypatch) -> None:
    import time

    from hub import sportfollow, tvsport
    from hub.policy import Subject

    from tests.test_tvsport import _nfl

    async def matched(h, kids, now):
        start = datetime.fromtimestamp(time.time() - 1800, timezone.utc)
        games = tvsport.match(tvsport.parse(_nfl(start), tvsport.LEAGUES[0]), None, None, kids_only=kids, now=now)
        for game in games:  # the shape tvsport.match gives a game it found on the house lineup
            game["channels"] = [{"key": "xc:thomas-creek:10", "name": "NBC 11", "number": 11, "logo_url": None,
                                 "why": "broadcast", "show": None}]
            game["watch"] = "xc:thomas-creek:10"
            for side in ("home", "away"):
                game[side]["logo"] = None  # no outside addresses in the fixtures
        return games

    monkeypatch.setattr(sportfollow, "matched", matched)
    hub.db.kv_set("sport.teams.NFL", {"at": time.time(), "teams": [
        {"id": "NFL|23", "name": "Pittsburgh Steelers", "short": "Steelers", "abbr": "PIT", "color": "000000",
         "logo": None}]})
    who = Subject(person_id=people["dylan"]["id"], role="admin")
    hub.settings.patch(who, {"sport.teams": ["NFL|23", "Formula 1|*"]}, None)
def _fake_cameras(hub) -> None:
    from tests.test_camera_sense import _e, _fake_frigate

    start, end, _ = hub.camera_sense.night()
    _fake_frigate(hub, [_e("140_driveway", "car", start + 600, eid="ev-car"),
                        _e("140_frontdoor", "person", start + 3 * 3600, eid="ev-person", zones=["front_porch"]),
                        _e("140_frontdoor", "package", end - 900, eid="ev-package")])

    async def summary(timezone=None):
        return [{"camera": "140_frontdoor", "day": "2026-11-17", "label": "package", "count": 1},
                {"camera": "140_driveway", "day": "2026-11-16", "label": "car", "count": 2}]

    async def recordings(camera, timezone=None):
        return [{"day": "2026-11-17", "hours": [{"hour": "6", "duration": 3600, "events": 1}]}]

    hub.frigate.events_summary = summary
    hub.frigate.recordings_summary = recordings
def _routines_and_digest(hub, people) -> None:
    on = {"on": False, "days": "daily", "minute": 22 * 60 + 30, "entity_ids": ["light.kitchen"],
          "detail": "That happened on 20 of the last 28 days."}
    hub.db.kv_set("routines.list", [{**on, "id": "rtn_1", "title": "Turn off Kitchen", "enabled": True,
                                     "accepted_by": people["dylan"]["id"], "accepted_by_name": "Dylan",
                                     "accepted_at": 1765000000.0, "last_run": "2026-11-16T22:30:00-05:00",
                                     "last_result": "1 changed, 0 left alone"}])
    hub.db.kv_set("routines.suggested", {"off:weekdays:1380:light.living_room": {
        **on, "id": "rsg_1", "key": "off:weekdays:1380:light.living_room", "days": "weekdays", "minute": 1380,
        "entity_ids": ["light.living_room"], "title": "Turn off Living room at 11 pm?", "days_seen": 14,
        "eligible": 20, "t": 1765000000.0}})
    hub.db.kv_set("digest.last." + people["dylan"]["id"], {
        "day": "2026-11-17", "t": 1765000000.0, "title": "Quiet evening at home", "detail": "",
        "items": [{"title": "Alerts", "value": "Wind advisory tonight"}], "worded_by": "ai", "facts": ["alerts"]})


def _upkeep(hub, monkeypatch) -> None:
    from hub import selffix

    monkeypatch.setattr(selffix, "_SOURCES", {"IT outlook": lambda h, now: [
        {"key": "itoutlook:line", "level": "info", "title": "Storage is fine until May."},
        {"key": "itoutlook:offsite", "level": "warn", "title": "The off-site copy missed last night",
         "ref": "thomascreek://nas", "link": "/admin"}]})

    selffix.log(hub, key="service:mealie", area="house", action="recheck", by="hub", ok=True,
                words="Checked again: it answers now.", title="Recipes is down")
    hub.self_fix._loaded = True
    hub.self_fix.attempts["service:homebox"] = selffix.Attempt(action="nas_start", at=1765000000.0,
                                                               settle_until=9e12, title="Inventory is down")
    hub.needs_you.checked_at = None
def _fake_network(hub, people, monkeypatch) -> None:
    from tests import test_netsense as ns

    hub.firewalla.cfg.enabled, hub.firewalla.cfg.msp_domain = True, "msp.invalid"
    flows = ns._flows(theo_porn=40 * ns.MB)

    async def flows_grouped(group_by, *, start, end, query="", sort_by="", limit=500):
        return flows["blocked"] if query == "status:blocked" else flows[group_by]

    monkeypatch.setattr(hub.firewalla, "flows_grouped", flows_grouped)
    hub.db.kv_set("presence.wifi_devices", {people["dylan"]["id"]: {"d1": {"mac": ns.DYLAN_MAC, "at": 1}},
                                            people["avery"]["id"]: {"d2": {"mac": ns.AVERY_MAC, "at": 1}}})
    hub.db.insert("network_rules", {"rule_id": "r1", "person_id": people["theo"]["id"], "mac": ns.THEO_MAC,
                                    "device_name": "Child's iPad", "gid": "g", "created_at": 1.0})


def _bodies(people, hub, home_client, monkeypatch) -> dict[str, Any]:
    from datetime import datetime

    from hub.upnext import remember

    from tests.test_tvs import _tv

    at = datetime(*FIXED_NOW, tzinfo=hub.policy.tz)
    monkeypatch.setattr(hub.policy, "now", lambda: at)
    _catalog(hub)
    _fake_tree(hub)
    _fake_guide(hub)
    _fake_rooms(hub)
    # Two rooms the wall's map has below ground: the House page draws them as one (`groups`, hub/roomgroups.py).
    hub.wall_map.arrange({"rooms": {"theo_room": {"floor": "basement"}, "living_room": {"floor": "basement"}}})
    _fake_sport(hub, people, monkeypatch)
    _fake_cameras(hub)
    _, tv = _tv(hub, home_client)
    home_client.post("/v1/tv/state", headers=tv, json={"foreground": True, "playing": {
        "channel_key": "xc:thomas-creek:10", "title": "Newsroom"}})
    ph = people["phones"]["Dylan"]
    remember(hub.db, "adult", {"series_id": "series:thomas-creek:50", "episode_id": "ep:thomas-creek:900",
                               "title": "Pilot", "position_s": 230}, person=people["dylan"]["id"])
    for queued in ("vod:thomas-creek:101", "ep:thomas-creek:901"):
        assert ph.client.post("/v1/tv/phone/queue", headers=ph.h, json={"add": queued}).status_code == 200
    ph.client.patch("/v1/me/taste", headers=ph.h, json={"more": ["comedy"], "less": ["horror"]})
    ph.client.post("/v1/me/taste/hide", headers=ph.h, json={"key": "vod:thomas-creek:102", "title": "Some film"})
    _routines_and_digest(hub, people)
    import time as _time

    from tests.test_mediapipe import dec23_reads

    hub.mediapipe.apply(dec23_reads(), _time.time())
    _upkeep(hub, monkeypatch)
    _fake_network(hub, people, monkeypatch)
    _uses(hub, people)
    hub.db.kv_set("devices.tidy", {"water_heater.ntz100487q_lower_oven": {
        "current": "NTZ100487Q Lower Oven", "suggested": "Lower oven", "why": "Model number taken out", "source": "ai",
        "room": "Kitchen", "kind": "oven", "key": "k", "at": 1765000000.0}})
    hub.db.kv_set("devices.tidy_done", {"switch.vv142830_ice_boost": {
        "old": None, "new": "Ice boost", "shown_before": "VV142830 Fridge Ice Boost", "at": 1765000000.0}})
    assert ph.client.post("/v1/tv/rows", headers=ph.h, json={"text": "cartoon shows"}).status_code == 200
    from hub.routes import admin_web

    now = _time.time()
    monkeypatch.setitem(admin_web._pending, "ABCDEFGH", {
        "id": "x", "at": now, "exp": now + 300, "approved": None,
        "seen": {"ip": "192.168.1.77", "browser": "Chrome on Mac"}})
    monkeypatch.setitem(hub.household.wifi.by_ip, "192.168.1.77", "AA:BB:CC:00:11:22")
    monkeypatch.setitem(hub.household.wifi.devices, "AA:BB:CC:00:11:22", {"name": "Study computer"})
    out = {}
    for name, (path, query) in ROUTES.items():
        r = ph.client.get(path, params=query, headers=ph.h)
        assert r.status_code == 200, f"{path}: {r.status_code} {r.text[:200]}"
        out[name] = scrub(r.json())
    return out


def _uses(hub, people) -> None:
    import time as _time

    owner = f"person:{people['dylan']['id']}"
    now = _time.time()
    for i in range(3):
        hub.uselog.record(owner, "device:light.kitchen", "press", now=now - i * 60, label="Kitchen lights")
    hub.uselog.answer(owner, "card:wx_banner", True, now=now)
    for d in range(6):
        for _ in range(2):
            hub.uselog.record(owner, "card:digest", "shown", now=now - d * 86400, label="Evening digest")


def test_the_phone_fixtures_match_what_the_hub_sends(hub, people, home_client, monkeypatch):
    bodies = _bodies(people, hub, home_client, monkeypatch)
    if os.environ.get("IOS_FIXTURES") == "update":
        FIXTURES.mkdir(parents=True, exist_ok=True)
        for name, body in bodies.items():
            (FIXTURES / f"{name}.json").write_text(json.dumps(body, indent=1, sort_keys=True) + "\n")
        return
    if not FIXTURES.exists():
        pytest.skip("no ios/ checkout next to server/")
    stale = [name for name, body in bodies.items()
             if not (FIXTURES / f"{name}.json").exists()
             or shape(json.loads((FIXTURES / f"{name}.json").read_text())) != shape(body)]
    assert not stale, (f"These hub bodies changed shape: {', '.join(stale)}. Rewrite the fixtures with "
                       "IOS_FIXTURES=update and check the iPhone models still decode them (swift test in ios/Bodies).")


def test_fixtures_carry_no_addresses_or_first_names():
    names = tuple(SCRUB)
    for f in FIXTURES.glob("*.json"):
        text = f.read_text()
        assert "://" not in text.replace("thomascreek://", ""), f.name
        for n in names:
            assert n not in text, f"{f.name} carries a first name ({n})"
