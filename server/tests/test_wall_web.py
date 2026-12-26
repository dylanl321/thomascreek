"""The Wall tablets page (/admin/wall): tablets with what they show and why, Fully Kiosk tablets from Home Assistant,
setup steps while none run our app, and the screen and theme editors (hub/routes/wall_web.py)."""

from __future__ import annotations

import json
import re

import pytest

from hub import wallphotos
from hub.routes import wall_web
from hub.wallscreens import KV_SCREENS, STARTERS

from .conftest import Phone

pytestmark = pytest.mark.usefixtures("ordinary_day")


def _sign_in(people, client) -> str:
    url = people["phones"]["Dylan"].secure_post("/v1/admin/web-link", {}).json()["url"]
    assert client.get(url, follow_redirects=False).status_code == 303
    page = client.get("/admin").text
    return re.search(r"name=csrf value=([0-9a-f]+)", page).group(1)


def _tablet(hub, client, name: str, area: str = "kitchen", platform: str = "android-wall") -> Phone:
    person = hub.db.add_person(name, "tablet", areas=[area])
    ph = Phone(client, name)
    ph.enroll()
    hub.db.update("devices", "id", ph.device_id, {"person_id": person["id"], "status": "active",
                                                   "platform": platform, "app_version": "0.3.0"})
    ph.sign_in()
    return ph


def _no_fully(monkeypatch, rows=None, fail=False):
    async def render(tpl):
        if fail:
            raise RuntimeError("down")
        return json.dumps(rows or [])
    wall_web._fully.update(at=0.0, rows=None, error=None)
    monkeypatch.setattr(wall_web, "FULLY_TTL_S", 0)
    return render


def test_the_page_is_home_only_and_signed_in(hub, people, home_client, away_client):
    assert away_client.get("/admin/wall").status_code == 403
    assert "Sign in with the app" in home_client.get("/admin/wall").text


def test_empty_state_shows_setup_steps_rooms_and_screens(hub, people, home_client, monkeypatch):
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch, rows=[
        {"name": "Kitchen Tablet", "model": "rk3566", "area": "Kitchen", "battery": "100", "screen": "on"},
        {"name": "Master", "model": "YC-SM08P", "area": "Master", "battery": None, "screen": "unavailable"}]))
    monkeypatch.setattr(type(hub.ha), "enabled", property(lambda self: True), raising=False)
    _sign_in(people, home_client)
    page = home_client.get("/admin/wall").text
    assert "No tablet runs our wall app yet" in page and "Install the wall app" in page
    assert "Wall tablets" in page and "href=/admin/wall class=on" in page.replace("'", "")
    # Fully Kiosk tablets come from Home Assistant, with a state for each.
    assert "Kitchen Tablet" in page and "screen on" in page and "not answering in Home Assistant" in page
    # Every starter screen is drawn, and Right now names the rooms.
    for sid in ("default", "kitchen", "master", "basement"):
        assert f"id='s-{sid}'" in page
    assert page.count("class=wscreen") >= 8 and "A tablet in each room would show" in page
    # Never a photo: the page draws layouts only.
    assert "<img" not in page


def test_fully_kiosk_failure_says_so(hub, people, home_client, monkeypatch):
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch, fail=True))
    monkeypatch.setattr(type(hub.ha), "enabled", property(lambda self: True), raising=False)
    _sign_in(people, home_client)
    text = home_client.get("/admin/wall").text
    assert "answer about the Fully Kiosk tablets" in text


def test_a_tablet_shows_its_screen_version_and_can_be_reassigned(hub, people, home_client, monkeypatch):
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch))
    tab = _tablet(hub, home_client, "Kitchen Wall Tablet")
    tab.client.get("/v1/wall/screen", headers=tab.h)
    csrf = _sign_in(people, home_client)
    page = home_client.get("/admin/wall").text
    assert "Kitchen Wall Tablet" in page and "app 0.3.0" in page and "Showing now:" in page
    assert "no problems reported this week" in page
    r = home_client.post("/admin/wall/assign", follow_redirects=False,
                         data={"csrf": csrf, "device": tab.device_id, "screen": "basement"})
    assert r.status_code == 303 and hub.wall.assignments()[tab.device_id] == "basement"
    assert tab.client.get("/v1/wall/screen", headers=tab.h).json()["screen"]["id"] == "basement"
    home_client.post("/admin/wall/assign", data={"csrf": csrf, "device": tab.device_id, "screen": ""})
    assert tab.device_id not in hub.wall.assignments()
    # A bad csrf is refused.
    assert home_client.post("/admin/wall/assign", data={"csrf": "x", "device": tab.device_id,
                                                        "screen": "basement"}).status_code == 403


def test_another_device_with_the_tablet_role_is_marked(hub, people, home_client, monkeypatch):
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch))
    _tablet(hub, home_client, "Den iPad", area="master", platform="iOS")
    _sign_in(people, home_client)
    assert "not our wall app" in home_client.get("/admin/wall").text


def _save(client, csrf, sid, doc, new_id=None):
    return client.post("/admin/wall/save", data={"csrf": csrf, "id": sid, "new_id": new_id or sid,
                                                 "doc": json.dumps(doc)})


def test_the_editor_saves_checks_copies_and_puts_the_starter_back(hub, people, home_client, monkeypatch):
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch))
    csrf = _sign_in(people, home_client)
    page = home_client.get("/admin/wall?edit=kitchen").text
    assert "id=wecanvas" in page and "id=wetabs" in page
    clock = {"tile": "clock", "x": 0, "y": 0, "w": 4, "h": 2}
    doc = {"name": "Kitchen two", "room": "Kitchen", "theme": "creek", "page_name": "Home",
           "layout": [clock, {"tile": "room", "x": 4, "y": 0, "w": 4, "h": 4, "params": {"area": "kitchen"}}],
           "pages": [{"name": "Week", "layout": [{"tile": "calendar", "x": 0, "y": 0, "w": 6, "h": 8}],
                      "background": {"kind": "sky", "motion": "weather"}}],
           "background": {"kind": "gradient", "colors": ["#0b1430", "#27406b"], "motion": "snow", "glass": 0.5},
           "night": {"from": "22:00", "to": "06:30", "brightness": 0.2},
           "idle": {"after_s": 120, "dim": 0.3, "style": "clock", "shows": ["heads_up", "weather"], "layout": [clock]}}
    r = _save(home_client, csrf, "kitchen", doc)
    assert r.status_code == 200 and "Saved" in r.json()["message"]
    saved = hub.wall.screens()["kitchen"]
    assert saved["name"] == "Kitchen two" and [t["tile"] for t in saved["layout"]] == ["clock", "room"]
    assert saved["layout"][1]["params"] == {"area": "kitchen"} and saved["theme"] == "creek"
    assert saved["night"] == {"from": "22:00", "to": "06:30", "brightness": 0.2}
    assert saved["idle"]["after_s"] == 120 and saved["idle"]["shows"] == ["heads_up", "weather"]
    assert saved["pages"][0]["background"]["kind"] == "sky" and saved["background"]["motion"] == "snow"
    assert saved["moments"] == STARTERS["kitchen"]["moments"]  # what the editor doesn't show stays
    # Overlapping tiles are refused in plain words, and nothing changes.
    bad = {**doc, "name": "Broken", "pages": [{"name": "Week", "layout": [clock, clock]}]}
    r = _save(home_client, csrf, "kitchen", bad)
    assert r.status_code == 400 and "Week" in r.json()["error"] and "overlaps" in r.json()["error"]
    assert hub.wall.screens()["kitchen"]["name"] == "Kitchen two"
    # Taking the pages and the background off again.
    _save(home_client, csrf, "kitchen", {**doc, "pages": [], "background": None})
    plain = hub.wall.screens()["kitchen"]
    assert "pages" not in plain and plain["background"] is None  # not the starter's sky: taken off on purpose
    # A new id saves a copy, never over another screen.
    assert _save(home_client, csrf, "kitchen", doc, "kitchen_copy").json()["url"].endswith("edit=kitchen_copy#editor")
    assert "kitchen_copy" in hub.wall.screens()
    assert _save(home_client, csrf, "kitchen", doc, "basement").status_code == 409
    # Putting the starter back removes the saved one.
    home_client.post("/admin/wall/remove", data={"csrf": csrf, "id": "kitchen"})
    assert "kitchen" not in (hub.db.kv_get(KV_SCREENS) or {}) and hub.wall.screens()["kitchen"]["name"] == "Kitchen"


def test_the_editor_arranges_the_screensaver(hub, people, home_client):
    assert home_client.get("/admin/wall/compose?style=clock").status_code == 401
    _sign_in(people, home_client)
    r = home_client.get("/admin/wall/compose?style=photo&shows=heads_up,weather&cols=8&rows=12&face=analog").json()
    assert [t["tile"] for t in r["layout"]] == ["heads_up", "clock", "weather"]
    assert r["layout"][1]["params"]["face"] == "analog"
    assert home_client.get("/admin/wall/compose?style=nope").status_code == 400


def test_photos_are_kept_shown_to_the_house_and_removed(hub, people, home_client, monkeypatch, tmp_path):
    monkeypatch.setattr(wallphotos, "folder", lambda h: tmp_path / "wall_photos")
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch))
    jpeg = b"\xff\xd8\xff\xe0" + b"x" * 40
    assert home_client.get("/admin/wall/photo/0123456789abcdef").status_code == 401
    csrf = _sign_in(people, home_client)
    r = home_client.post("/admin/wall/photos", data={"csrf": csrf}, headers={"Accept": "application/json"},
                         files=[("photo", ("a.jpg", jpeg)), ("photo", ("b.jpg", jpeg)), ("photo", ("c.txt", b"hi"))])
    assert r.json()["error"] == "That isn't a JPEG, PNG or WebP picture"
    [pid] = wallphotos.files(hub)
    page = home_client.get("/admin/wall")
    assert f"/admin/wall/photo/{pid}" in page.text and "img-src 'self'" in page.headers["content-security-policy"]
    assert home_client.get(f"/admin/wall/photo/{pid}").content == jpeg
    tab = _tablet(hub, home_client, "Kitchen Wall Tablet")
    hub.wall.save_screen("mine", {"layout": [{"tile": "photo", "x": 0, "y": 0, "w": 4, "h": 4}],
                                  "background": {"kind": "album"}, "idle": {"style": "photo", "background": {
                                      "kind": "photo", "photos": [pid]}}})
    hub.wall.assign(tab.device_id, "mine")
    screen = tab.client.get("/v1/wall/screen", headers=tab.h).json()["screen"]
    assert screen["background"]["images"] == screen["idle"]["background"]["images"] == [f"/v1/wall/photos/{pid}"]
    assert "style" not in screen["idle"]
    got = tab.client.get(f"/v1/wall/photos/{pid}", headers=tab.h)
    assert got.content == jpeg and got.headers["content-type"] == "image/jpeg"
    assert home_client.get(f"/v1/wall/photos/{pid}").status_code in (401, 403)
    tiles = tab.client.get("/v1/wall/data", headers=tab.h).json()["tiles"]
    assert tiles["photo@0,0"]["card"]["images"] == [f"/v1/wall/photos/{pid}"]
    home_client.post("/admin/wall/photos/remove", data={"csrf": csrf, "id": pid})
    assert not wallphotos.files(hub)
    assert tab.client.get(f"/v1/wall/photos/{pid}", headers=tab.h).status_code == 404


def test_removing_a_saved_screen_unassigns_its_tablets(hub, people, home_client, monkeypatch):
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch))
    tab = _tablet(hub, home_client, "Kitchen Wall Tablet")
    hub.wall.save_screen("mine", {"layout": [{"tile": "clock", "x": 0, "y": 0, "w": 4, "h": 2}]})
    hub.wall.assign(tab.device_id, "mine")
    csrf = _sign_in(people, home_client)
    home_client.post("/admin/wall/remove", data={"csrf": csrf, "id": "mine"})
    assert "mine" not in hub.wall.screens() and tab.device_id not in hub.wall.assignments()


def test_the_theme_editor_saves_day_and_night_colours(hub, people, home_client, monkeypatch):
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch))
    csrf = _sign_in(people, home_client)
    assert "type=color" in home_client.get("/admin/wall?theme=creek").text
    data = {"csrf": csrf, "id": "creek", "name": "Creek", "radius": "12", "scale": "1.1",
            **{f"c_{k}": "#112233" for k in ("bg", "surface", "text", "muted", "accent", "ok", "warn", "alert")},
            "n_bg": "#000000"}
    r = home_client.post("/admin/wall/theme", data=data, follow_redirects=False)
    assert r.status_code == 303
    t = hub.wall.themes()["creek"]
    assert t["colors"]["accent"] == "#112233" and t["radius"] == 12 and t["night"]["colors"]["bg"] == "#000000"
    bad = home_client.post("/admin/wall/theme", data={**data, "c_bg": "red"}, follow_redirects=False)
    assert "Not%20saved" in bad.headers["location"]


def test_a_waiting_wall_tablet_is_approved_for_a_room_without_a_person(hub, people, home_client, monkeypatch):
    """Dylan (Dec 23 2026): a tablet is the house and a room, not a person. It waits on the Wall tablets page,
    approving it is picking its room, and the People page doesn't list it."""
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch))
    ph = Phone(home_client, "Wall tablet")
    ph.enroll()
    hub.db.update("devices", "id", ph.device_id, {"platform": "android-wall", "status": "pending",
                                                   "model": "rk3566_t", "enrolled_ip": "10.0.0.29"})
    csrf = _sign_in(people, home_client)
    page = home_client.get("/admin/wall").text
    assert "Waiting to join" in page and "10.0.0.29" in page and "Approve for this room" in page
    people_page = home_client.get("/admin/people").text
    assert "rk3566_t" not in people_page and "Wall tablets</a> page" in people_page
    # A room that isn't known is refused; Kitchen (a starter screen's room) works.
    r = home_client.post("/admin/wall/approve", follow_redirects=False,
                         data={"csrf": csrf, "device": ph.device_id, "room": "nowhere"})
    assert "Pick" in r.headers["location"] and hub.db.device(ph.device_id)["status"] == "pending"
    r = home_client.post("/admin/wall/approve", follow_redirects=False,
                         data={"csrf": csrf, "device": ph.device_id, "room": "kitchen"})
    assert r.status_code == 303 and "Approved" in r.headers["location"]
    d = hub.db.device(ph.device_id)
    rec = hub.db.person(d["person_id"])
    assert d["status"] == "active" and rec["role"] == "tablet" and rec["areas"] == ["kitchen"]
    # It gets the kitchen screen with full control, and the house record is on no person list.
    ph.sign_in()
    b = ph.client.get("/v1/wall/screen", headers=ph.h).json()
    assert b["screen"]["id"] == "kitchen" and all(t["access"] == "full" for t in b["screen"]["layout"])
    people_page = home_client.get("/admin/people").text
    assert "Kitchen wall tablet" not in people_page
    # A second tablet in the same room shares the record; moving makes or reuses another room's record.
    r = home_client.post("/admin/wall/move", data={"csrf": csrf, "device": ph.device_id,
                                                   "room": "basement_main_room"})
    assert hub.db.person(hub.db.device(ph.device_id)["person_id"])["areas"] == ["basement_main_room"]
    assert ph.client.get("/v1/wall/screen", headers=ph.h).json()["screen"]["id"] == "basement"
    assert set(wall_web.room_records(hub)) == {"kitchen", "basement_main_room"}


def test_not_ours_removes_a_waiting_tablet(hub, people, home_client, monkeypatch):
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch))
    ph = Phone(home_client, "Stranger")
    ph.enroll()
    hub.db.update("devices", "id", ph.device_id, {"platform": "android-wall", "status": "pending"})
    csrf = _sign_in(people, home_client)
    home_client.post("/admin/wall/forget", data={"csrf": csrf, "device": ph.device_id})
    assert hub.db.device(ph.device_id)["status"] == "revoked"


def test_a_joined_tablet_can_be_removed_and_loses_its_access(hub, people, home_client, monkeypatch):
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch))
    old = _tablet(hub, home_client, "Old test tablet')+x('")
    keep = _tablet(hub, home_client, "Kitchen tablet")
    csrf = _sign_in(people, home_client)
    page = home_client.get("/admin/wall").text
    assert page.count("Remove this tablet</button>") == 2
    assert not [q for q in page.split("confirm(")[1:] if "Old test" in q[:120]]  # its own name stays out of the script
    r = home_client.post("/admin/wall/forget", data={"csrf": csrf, "device": old.device_id}, follow_redirects=False)
    assert r.status_code == 303
    assert hub.db.device(old.device_id)["status"] == "revoked"
    assert old.client.get("/v1/wall/screen", headers=old.h).status_code == 401
    assert keep.client.get("/v1/wall/screen", headers=keep.h).status_code == 200
    assert home_client.get("/admin/wall").text.count("Remove this tablet</button>") == 1


def test_two_tablets_of_one_model_are_told_apart_by_room_and_address(hub, people, home_client, monkeypatch):
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch))
    ids = [_tablet(hub, home_client, "Same model", area).device_id for area in ("kitchen", "basement_main_room")]
    for n, did in enumerate(ids):
        hub.db.update("devices", "id", did, {"enrolled_ip": f"192.0.2.{n + 1}"})
    hub.db.update("people", "id", hub.db.device(ids[1])["person_id"], {"areas": "[]"})
    _sign_in(people, home_client)
    page = home_client.get("/admin/wall").text
    first, second = (page.split(f"id='t-{did}'>")[1][:400] for did in ids)
    assert first.startswith("<h3>Kitchen ") and "Same model, joined" in first and "from 192.0.2.1" in first
    assert second.startswith("<h3>No room yet ") and "from 192.0.2.2" in second


def test_a_wall_tablet_approved_as_a_persons_device_moves_to_a_room_and_loses_their_rights(
        hub, people, home_client, monkeypatch):
    """The first tablet was approved as Dylan's own phone (admin rights) before the room step existed. The page says
    so and one step makes it the house's, dropping the admin rights at once."""
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch))
    dylan = hub.db.people_with_role("admin")[0]
    ph = Phone(home_client, "Wall tablet")
    ph.enroll()
    hub.db.update("devices", "id", ph.device_id, {"platform": "android-wall", "status": "active",
                                                   "person_id": dylan["id"]})
    ph.sign_in()
    assert hub.policy.has(hub.subject_for(hub.db.device(ph.device_id), True), "systems")
    assert ph.client.get("/v1/wall/screens", headers=ph.h).status_code == 200  # admin-only today
    csrf = _sign_in(people, home_client)
    page = home_client.get("/admin/wall").text
    assert "Approved as Dylan" in page and "admin rights" in page and "Move to this room" in page
    r = home_client.post("/admin/wall/move", follow_redirects=False,
                         data={"csrf": csrf, "device": ph.device_id, "room": "kitchen"})
    assert "no%20longer%20has%20Dylan" in r.headers["location"]
    sub = hub.subject_for(hub.db.device(ph.device_id), True)
    assert sub.role == "tablet" and not hub.policy.has(sub, "systems") and hub.policy.has(sub, "doors")
    assert ph.client.get("/v1/wall/screens", headers=ph.h).status_code == 403
    assert ph.client.get("/v1/wall/screen", headers=ph.h).json()["screen"]["id"] == "kitchen"
    # Dylan himself is untouched.
    assert hub.db.person(dylan["id"])["role"] == "admin"
