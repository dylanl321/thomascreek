"""Wall tablet screens: the hub picks a tablet's screen, checks saved layouts, gives a shared tablet full control
(Dylan, Dec 23 2026) and keeps doors and cameras away from children (hub/wallscreens.py, routes/wall.py)."""

from __future__ import annotations

import pytest

from hub.wallscreens import STARTER_THEMES, STARTERS, WallError, check_screen, check_theme

from .conftest import Phone

pytestmark = pytest.mark.usefixtures("ordinary_day")


def _tablet(hub, client, name: str, platform: str, area: str = "kitchen") -> Phone:
    person = hub.db.add_person(name, "tablet", areas=[area])
    ph = Phone(client, name)
    ph.enroll()
    hub.db.update("devices", "id", ph.device_id, {"person_id": person["id"], "status": "active", "platform": platform})
    ph.sign_in()
    return ph


@pytest.fixture
def tablet(hub, home_client, people):
    """Our own wall tablet app (platform android-wall) given to a Shared tablet person."""
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


def test_every_starter_screen_and_theme_passes_its_own_check():
    assert {"default", "kitchen", "master", "basement"} <= set(STARTERS)
    for sid, screen in STARTERS.items():
        assert check_screen(sid, screen)["layout"], sid
        assert screen["theme"] in STARTER_THEMES or screen["theme"] == "creek", sid
    for tid, theme in STARTER_THEMES.items():
        assert check_theme(tid, theme)["colors"], tid


def test_the_test_screen_is_for_an_admins_device_and_no_moment(tablet, hub, people, monkeypatch):
    dylan = people["phones"]["Dylan"]
    r = dylan.client.get("/v1/wall/screen?id=all_tiles", headers=dylan.h)
    assert {"countdown", "chores", "cameras", "tree", "energy"} <= {t["tile"] for t in r.json()["screen"]["layout"]}
    data = dylan.client.get("/v1/wall/data?id=all_tiles", headers=dylan.h)
    assert data.status_code == 200 and len(data.json()["tiles"]) >= 6
    assert tablet.client.get("/v1/wall/screen?id=all_tiles", headers=tablet.h).status_code == 403
    offered = []
    monkeypatch.setattr(hub.housemode, "wall_for", lambda room, screens, own=None: offered.extend(screens))
    tablet.client.get("/v1/wall/screen", headers=tablet.h)
    assert offered and "all_tiles" not in {x["id"] for x in offered}


def test_a_tablet_gets_the_screen_for_its_room_with_full_control(tablet, hub):
    r = tablet.client.get("/v1/wall/screen", headers=tablet.h)
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["screen"]["id"] == "kitchen" and b["grid"] == {"cols": 12, "rows": 8}
    assert b["theme"]["id"] == "calm_dark" and set(b["theme"]["colors"]) >= {"bg", "text", "accent"}
    assert all(t["access"] == "full" for t in b["screen"]["layout"])
    # Nothing unchanged comes twice.
    again = tablet.client.get("/v1/wall/screen", headers={**tablet.h, "If-None-Match": r.headers["etag"]})
    assert again.status_code == 304
    # The master screen has a doors tile on a page of its own: a shared tablet gets full control of it, and
    # the policy agrees.
    hub.wall.assign(tablet.device_id, "master")
    b = tablet.client.get("/v1/wall/screen", headers=tablet.h).json()
    doors = [t for p in b["screen"]["pages"] for t in p["layout"] if t["tile"] == "doors"]
    assert b["screen"]["id"] == "master" and doors and doors[0]["access"] == "full"
    tablet_subject = hub.subject_for(hub.db.device(tablet.device_id), True)
    assert hub.policy.has(tablet_subject, "doors") and hub.policy.has(tablet_subject, "cameras")


def test_full_control_is_only_for_our_wall_app_at_home(hub, home_client, away_client, people):
    """Dylan's full control is for the wall tablets themselves: an iPad or other device given the same Shared tablet
    role keeps the plain list, and so does a wall tablet calling from outside the house."""
    ipad = _tablet(hub, home_client, "Den iPad", "iOS", area="master")
    hub.wall.assign(ipad.device_id, "master")
    b = ipad.client.get("/v1/wall/screen", headers=ipad.h).json()
    assert [t["access"] for p in b["screen"]["pages"] for t in p["layout"] if t["tile"] == "doors"] == ["look"]
    sub = hub.subject_for(hub.db.device(ipad.device_id), True)
    assert not hub.policy.has(sub, "doors") and not hub.policy.has(sub, "cameras")
    wall = _tablet(hub, home_client, "Master Wall Tablet", "android-wall", area="master")
    assert hub.policy.has(hub.subject_for(hub.db.device(wall.device_id), True), "doors")
    assert not hub.policy.has(hub.subject_for(hub.db.device(wall.device_id), False), "doors")


def test_the_room_name_finds_its_screen(hub, home_client, people):
    ph = _tablet(hub, home_client, "Basement Wall Tablet", "android-wall", area="basement_main_room")
    assert ph.client.get("/v1/wall/screen", headers=ph.h).json()["screen"]["id"] == "basement"


def test_a_child_never_gets_doors_or_cameras(people, hub):
    hub.wall.save_screen("kids", {"layout": [{"tile": "clock", "x": 0, "y": 0, "w": 4, "h": 2},
                                             {"tile": "doors", "x": 4, "y": 0, "w": 4, "h": 2},
                                             {"tile": "cameras", "x": 8, "y": 0, "w": 4, "h": 2}]})
    theo = people["phones"]["Theo"]
    hub.wall.assign(theo.device_id, "kids")
    b = theo.client.get("/v1/wall/screen", headers=theo.h).json()
    assert [t["tile"] for t in b["screen"]["layout"]] == ["clock"]


def test_only_an_admin_saves_and_a_save_reaches_the_tablets(people, tablet, hub):
    body = {"name": "Kitchen", "room": "kitchen", "layout": [{"tile": "clock", "x": 0, "y": 0, "w": 12, "h": 8}]}
    avery = people["phones"]["Avery"]
    assert avery.client.put("/v1/wall/screens/kitchen", headers=avery.h, json=body).status_code == 403
    assert tablet.client.put("/v1/wall/screens/kitchen", headers=tablet.h, json=body).status_code == 403
    seen = []
    sub = hub.bus.subscribe(lambda ev: ev if ev.get("type") == "wall_screen" else None, None, None)
    dylan = people["phones"]["Dylan"]
    r = dylan.client.put("/v1/wall/screens/kitchen", headers=dylan.h, json=body)
    assert r.status_code == 200, r.text
    while not sub.queue.empty():
        seen.append(sub.queue.get_nowait())
    hub.bus.unsubscribe(sub)
    assert seen and seen[0]["data"]["id"] == "kitchen"
    b = tablet.client.get("/v1/wall/screen", headers=tablet.h).json()
    assert [t["tile"] for t in b["screen"]["layout"]] == ["clock"]
    listing = dylan.client.get("/v1/wall/screens", headers=dylan.h).json()
    assert [t["name"] for t in listing["tablets"]] == ["Kitchen Wall Tablet"]


def test_a_tablet_cannot_preview_other_screens_but_an_admin_can(people, tablet):
    assert tablet.client.get("/v1/wall/screen?id=basement", headers=tablet.h).status_code == 403
    shown = tablet.client.get("/v1/wall/screen", headers=tablet.h).json()["screen"]
    own = shown.get("home_screen") or shown["id"]
    r = tablet.client.get(f"/v1/wall/screen?id={own}", headers=tablet.h)  # "Stay on home"
    assert r.status_code == 200 and r.json()["screen"]["id"] == own
    dylan = people["phones"]["Dylan"]
    r = dylan.client.get("/v1/wall/screen?id=basement", headers=dylan.h)
    assert r.status_code == 200 and r.json()["screen"]["id"] == "basement"


@pytest.mark.parametrize("layout,why", [
    ([{"tile": "toaster", "x": 0, "y": 0, "w": 1, "h": 1}], "isn't one of"),
    ([{"tile": "clock", "x": 10, "y": 0, "w": 4, "h": 1}], "width"),
    ([{"tile": "clock", "x": 0, "y": 0, "w": 4, "h": 4}, {"tile": "weather", "x": 3, "y": 3, "w": 2, "h": 2}],
     "overlaps"),
    ([], "at least one"),
])
def test_a_bad_layout_says_what_is_wrong(layout, why):
    with pytest.raises(WallError) as e:
        check_screen("x", {"layout": layout})
    assert why in e.value.message


def test_a_theme_is_tokens_only():
    good = {"colors": {k: "#112233" for k in ("bg", "surface", "text", "muted", "accent", "ok", "warn", "alert")}}
    assert check_theme("dark", good)["radius"] == 16
    with pytest.raises(WallError):
        check_theme("dark", {"colors": {**good["colors"], "bg": "red"}})
    with pytest.raises(WallError):
        check_theme("dark", {**good, "background": {"image": "http://plain.example/x.png"}})


def test_guests_get_nothing(hub, home_client):
    guest = hub.db.add_person("Guest", "guest")
    ph = Phone(home_client, "Guest phone")
    ph.enroll()
    hub.db.update("devices", "id", ph.device_id, {"person_id": guest["id"], "status": "active"})
    ph.sign_in()
    assert ph.client.get("/v1/wall/screen", headers=ph.h).status_code == 403


def test_getting_ready_for_school_and_dinner_swap_the_screen(tablet, hub):
    hub.wall.assign(tablet.device_id, "default")

    class Mode:
        now = "morning_rush"

        def current(self):
            return {"id": self.now}

    hub.housemode = Mode()  # type: ignore[attr-defined]
    b = tablet.client.get("/v1/wall/screen", headers=tablet.h).json()
    assert b["screen"]["id"] == "family_day" and b["screen"]["moment"] == "morning_rush"
    assert b["screen"]["home_screen"] == "default" and b["screen"]["room"] == "Kitchen"
    hub.housemode.now = "dinner"
    assert tablet.client.get("/v1/wall/screen", headers=tablet.h).json()["screen"]["id"] == "dinner"
    hub.housemode.now = "wind_down"
    assert tablet.client.get("/v1/wall/screen", headers=tablet.h).json()["screen"]["id"] == "default"

    class Broken:
        def current(self):
            raise RuntimeError("no mode")

    hub.housemode = Broken()  # type: ignore[attr-defined]
    assert tablet.client.get("/v1/wall/screen", headers=tablet.h).json()["screen"]["id"] == "default"


def test_house_mode_picks_the_screen_and_the_light(tablet, hub):
    hub.wall.save_screen("kitchen", {**STARTERS["default"], "room": "Kitchen", "moments": {}})
    seen = {}

    class Mode:
        def wall_for(self, room, screens, own=None):
            seen.update(room=room, own=own, ids={s["id"] for s in screens})
            return {"screen": "family_day", "why": "School morning", "by": "rules",
                    "light": {"color": "#FFAA00", "level": 0.5, "pulse": True},
                    "house_mode": {"id": "morning_rush", "name": "Morning rush"}}

    hub.housemode = Mode()  # type: ignore[attr-defined]
    r = tablet.client.get("/v1/wall/screen", headers=tablet.h)
    b = r.json()
    assert seen["own"] == "kitchen" and seen["room"] == "Kitchen" and "family_day" in seen["ids"]
    assert b["screen"]["id"] == "family_day" and b["screen"]["moment"] == "morning_rush"
    assert b["picked"] == {"screen": "family_day", "why": "School morning", "by": "rules"}
    assert b["light"] == {"color": "#FFAA00", "level": 0.5, "pulse": True}
    assert b["house_mode"]["id"] == "morning_rush"
    etag = r.headers["etag"]

    class Own(Mode):
        def wall_for(self, room, screens, own=None):
            return {"screen": own, "why": None, "by": "rules", "light": None}

    hub.housemode = Own()  # type: ignore[attr-defined]
    r2 = tablet.client.get("/v1/wall/screen", headers={**tablet.h, "If-None-Match": etag})
    assert r2.status_code == 200 and r2.json()["screen"]["id"] == "kitchen" and "light" not in r2.json()


def test_a_wall_tablet_unlocks_without_face_id_but_an_ipad_tablet_cannot(tablet, hub, home_client, people):
    hub.actions.is_live = lambda *_a, **_k: True  # type: ignore[method-assign]
    body = {"action": "lock.set", "target": "lock.front_door", "params": {"locked": False}}
    r = tablet.client.post("/v1/actions", headers=tablet.h, json=body)
    assert r.status_code == 200, r.text
    assert ("lock", "unlock", {"entity_id": "lock.front_door"}) in hub.calls
    ipad = _tablet(hub, home_client, "Den iPad", "iOS", area="kitchen")
    r = ipad.client.post("/v1/actions", headers=ipad.h, json=body)
    assert r.status_code == 403, r.text


def test_a_landscape_moment_never_lands_on_an_upright_panel(hub, home_client, people):
    class Mode:
        def wall_for(self, room, screens, own=None):
            return {"screen": "family_day", "why": "School morning", "by": "rules"}

    hub.housemode = Mode()  # type: ignore[attr-defined]
    ph = _tablet(hub, home_client, "Master Wall Tablet", "android-wall", area="master")
    hub.wall.assign(ph.device_id, "master_upright")
    b = ph.client.get("/v1/wall/screen", headers=ph.h).json()
    assert b["screen"]["id"] == "master_upright" and b["grid"] == {"cols": 8, "rows": 12}


def test_the_master_bedroom_keeps_its_own_lying_screen_at_dinner(hub, home_client, people):
    class Mode:
        def wall_for(self, room, screens, own=None):
            return {"screen": "dinner", "why": "Dinner", "by": "rules"}

    hub.housemode = Mode()  # type: ignore[attr-defined]
    ph = _tablet(hub, home_client, "Master Wall Tablet", "android-wall", area="master")
    b = ph.client.get("/v1/wall/screen", headers=ph.h).json()
    assert b["screen"]["id"] == "master" and b["grid"] == {"cols": 12, "rows": 8}
    assert [p["name"] for p in b["screen"]["pages"]] == ["Music", "This week", "House", "Weather", "Cameras"]


def test_the_wall_gets_the_house_time_zone(tablet):
    body = tablet.client.get("/v1/wall/screen", headers=tablet.h).json()
    assert body["tz"] == "America/New_York"
