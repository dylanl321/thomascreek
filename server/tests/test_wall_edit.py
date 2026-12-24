"""A wall tablet's screen changed on the tablet itself: only after a grown-up's yes, never in a child's room, with the
same rules as the Wall tablets page and a way back (hub/walledit.py, routes/wall_edit.py)."""

from __future__ import annotations

import re
import time

import pytest

from hub.walledit import KV_EDIT
from hub.wallscreens import MAX_VERSIONS, STARTERS

from .test_wall_screens import _tablet
from .test_wall_web import _no_fully, _sign_in

pytestmark = pytest.mark.usefixtures("ordinary_day")


@pytest.fixture
def tablet(hub, home_client, people):
    hub.config.hub.dry_run = False
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


def _call(ph, method, path="", code=200, **kw):
    r = ph.client.request(method, "/v1/wall/edit" + path, headers=ph.h, **kw)
    assert r.status_code == code, r.text
    return r.json()


def _doc(ph, path="", code=200):
    return _call(ph, "GET", path, code)


def _asks(hub, person):
    return hub.db.all("SELECT * FROM inbox WHERE person_id=? AND group_key LIKE 'wall:edit:%' ORDER BY ts",
                      [person["id"]])


def _answer(hub, people, name, action):
    ph, row = people["phones"][name], _asks(hub, people[name.lower()])[-1]
    return ph.client.post(f"/v1/inbox/{row['id']}/act", headers=ph.h, json={"action": action})


@pytest.fixture
def opened(tablet, hub):
    hub.wall_edit.allow(tablet.device_id, None)
    return tablet


def _draft(doc):
    """The doc as the tablet sends it back untouched."""
    return {"rev": doc["rev"], "pages": [
        {"ref": p["ref"], "name": p["name"], "icon": p["icon"],
         "tiles": [{k: t[k] for k in ("ref", "x", "y", "w", "h")} for t in p["tiles"]]} for p in doc["pages"]]}


# ---------------------------------------------------------------- the lock

def test_a_hold_alone_changes_nothing_until_a_grown_up_says_yes(tablet, hub, people):
    assert tablet.client.get("/v1/wall/screen", headers=tablet.h).json()["screen"]["edit"] is True
    assert set(_doc(tablet)) == {"state", "line"} and _doc(tablet)["state"] == "locked"
    for method, path in (("PUT", ""), ("POST", "/previews"), ("POST", "/restore")):
        _call(tablet, method, path, 403, json={})
    for _ in range(3):  # pressing again doesn't ring the phones again
        assert _call(tablet, "POST", "/ask")["state"] == "waiting"
    assert len(_asks(hub, people["avery"])) == 1 and not _asks(hub, people["theo"])
    assert _answer(hub, people, "Avery", "approve").status_code == 200
    assert _doc(tablet)["state"] == "open" and _doc(tablet)["left_s"] > 29 * 60
    assert _answer(hub, people, "Dylan", "approve").status_code == 409
    _call(tablet, "POST", "/done")
    assert _doc(tablet)["state"] == "locked"


def test_not_now_holds_and_an_old_yes_runs_out(tablet, hub, people):
    _call(tablet, "POST", "/ask")
    assert _answer(hub, people, "Avery", "deny").status_code == 200
    _call(tablet, "POST", "/done")
    _call(tablet, "POST", "/ask", 409)
    assert len(_asks(hub, people["avery"])) == 1
    hub.wall_edit.allow(tablet.device_id, None)
    rows = hub.db.kv_get(KV_EDIT)
    hub.db.kv_set(KV_EDIT, {k: {**v, "until": time.time() - 1} for k, v in rows.items()})
    assert _doc(tablet)["state"] == "locked"


def test_an_ask_taken_back_leaves_the_phones(tablet, hub, people):
    _call(tablet, "POST", "/ask")
    _call(tablet, "POST", "/done")
    assert _doc(tablet)["state"] == "locked" and _answer(hub, people, "Avery", "approve").status_code == 409


def test_a_yes_is_for_one_tablet(opened, hub, home_client):
    other = _tablet(hub, home_client, "Basement Wall Tablet", "android-wall", area="basement_main_room")
    assert _doc(opened)["state"] == "open" and _doc(other)["state"] == "locked"


def test_a_childs_room_a_child_and_an_ipad_cannot_even_ask(hub, home_client, people):
    kid = _tablet(hub, home_client, "Bedroom Wall Tablet", "android-wall", area="theo_room")
    ipad = _tablet(hub, home_client, "Den iPad", "iOS")
    for ph in (kid, ipad, people["phones"]["Theo"]):
        assert "edit" not in ph.client.get("/v1/wall/screen", headers=ph.h).json()["screen"]
        assert _doc(ph)["state"] == "off"
        _call(ph, "POST", "/ask", 403)
        _call(ph, "PUT", "", 403, json={})
    hub.wall_edit.allow(kid.device_id, None)
    assert _doc(kid)["state"] == "off"


def test_a_wall_tablet_that_is_still_an_admins_own_asks_too(hub, home_client, people):
    ph = _tablet(hub, home_client, "New Tablet", "android-wall")
    hub.db.update("devices", "id", ph.device_id, {"person_id": people["dylan"]["id"]})
    assert _doc(ph)["state"] == "locked"


# ---------------------------------------------------------------- saving

def test_saving_it_untouched_keeps_every_starter_as_it_was(hub, people):
    dylan = people["phones"]["Dylan"]
    for sid in ("kitchen", "basement", "master", "default", "all_tiles"):
        before = hub.wall.screens()[sid]
        _call(dylan, "PUT", f"?id={sid}", json=_draft(_doc(dylan, f"?id={sid}")))
        after = hub.wall.screens()[sid]
        for k in ("layout", "theme", "room"):
            assert after.get(k) == before.get(k), (sid, k)
        assert [p["layout"] for p in after.get("pages") or []] == [p["layout"] for p in before.get("pages") or []], sid
        assert after["idle"]["layout"] == before["idle"]["layout"], sid


def test_move_add_choose_a_page_and_put_it_back(opened, hub):
    doc = _doc(opened)
    assert doc["id"] == "kitchen" and doc["note"] is None and doc["versions"] == []
    draft = _draft(doc)
    first = draft["pages"][0]["tiles"][0]
    kind = doc["pages"][0]["tiles"][0]["tile"]
    draft["pages"][0]["tiles"] = [{**first, "x": 0, "y": 6, "w": 4, "h": 2}, {"key": "clock", "x": 0, "y": 0, "w": 4,
                                                                          "h": 2, "set": {"face": "analog"}}]
    draft["pages"].insert(1, {"name": "Living", "icon": "💡", "background": "preset:Snowy night",
                              "tiles": [{"key": "room:living_room", "x": 0, "y": 0, "w": 4, "h": 4}]})
    out = _call(opened, "PUT", json=draft)
    body = opened.client.get("/v1/wall/screen", headers=opened.h).json()["screen"]
    assert body["id"] == out["id"] == "kitchen"
    assert [(t["tile"], t["x"], t["y"]) for t in body["layout"]] == [(kind, 0, 6), ("clock", 0, 0)]
    assert body["layout"][1]["params"] == {"face": "analog"}
    page = body["pages"][0]
    assert page["name"] == "Living" and page["icon"] == "💡" and page["background"]["motion"] == "snow"
    assert page["layout"][0]["params"] == {"area": "living_room"}
    # The way back is the starter, and going back can itself be undone.
    doc = _doc(opened)
    assert doc["rev"] == out["rev"] and doc["versions"][0]["by"] == "Kitchen Wall Tablet"
    _call(opened, "POST", "/restore", json={"version": doc["versions"][0]["id"]})
    assert hub.wall.screens()["kitchen"] == STARTERS["kitchen"]
    _call(opened, "POST", "/restore", json={"version": _doc(opened)["versions"][0]["id"]})
    assert hub.wall.screens()["kitchen"]["layout"][1]["tile"] == "clock"


def test_the_hub_refuses_what_does_not_fit_in_plain_words(opened):
    doc = _doc(opened)

    def tried(code, tiles, **page):
        draft = {**_draft(doc), "pages": [{"name": "", "tiles": tiles, **page}]}
        return _call(opened, "PUT", "", code, json=draft)["message"]

    clock = {"key": "clock", "x": 0, "y": 0, "w": 4, "h": 2}
    assert "overlaps" in tried(400, [clock, {**clock, "x": 2}])
    assert "empty" in tried(400, [])
    assert "doesn't have that tile" in tried(400, [{**clock, "key": "doorbell_cannon"}])
    assert "can't be set" in tried(400, [{**clock, "set": {"face": "melting"}}])
    assert "can't be set" in tried(400, [{**clock, "set": {"player": "x"}}])
    assert "isn't on the screen" in tried(409, [{**clock, "key": None, "ref": "0:99"}])
    assert "isn't on the screen" in tried(409, [{**clock, "key": None, "ref": "0:-1"}])
    assert "background" in tried(400, [clock], background="photo:gone")
    assert tried(400, [{**clock, "w": 40}])
    assert _call(opened, "PUT", "", 409, json={**_draft(doc), "rev": "old"})["error"] == "changed"


def test_a_screen_for_every_room_is_copied_for_this_one(hub, home_client, people):
    den, office = (_tablet(hub, home_client, f"{n} Wall Tablet", "android-wall", area=n.lower())
                   for n in ("Den", "Office"))
    hub.wall_edit.allow(den.device_id, None)
    doc = _doc(den)
    assert doc["id"] == "default" and "own screen" in doc["note"]
    out = _call(den, "PUT", json=_draft(doc))
    assert out["id"] == "den" and "default" not in (hub.db.kv_get("wall.screens") or {})

    def shown(ph):
        return ph.client.get("/v1/wall/screen", headers=ph.h).json()["screen"]["id"]

    assert shown(den) == "den" and shown(office) == "default" and not hub.wall.assignments()
    # Changing it again changes that one.
    assert _call(den, "PUT", json=_draft(_doc(den)))["id"] == "den"


def test_another_rooms_screen_is_copied_with_what_it_opens(hub, home_client, people):
    den = _tablet(hub, home_client, "Den Wall Tablet", "android-wall", area="den")
    hub.wall.assign(den.device_id, "basement")
    hub.wall_edit.allow(den.device_id, None)
    assert _call(den, "PUT", json=_draft(_doc(den)))["id"] == "den"
    new = hub.wall.screens()["den"]
    assert hub.wall.assignments() == {den.device_id: "den"}
    assert new["links"] == STARTERS["basement"]["links"] and new["activities"] == STARTERS["basement"]["activities"]
    assert "basement" not in new["moments"].values(), "it stays up as itself, not as the basement"


# ---------------------------------------------------------------- the gallery

def test_everything_in_the_gallery_can_be_put_on_the_screen(opened, hub):
    doc = _doc(opened)
    items = [it for g in doc["gallery"] for it in g["items"]]
    assert len({it["key"] for it in items}) == len(items) > 40
    assert not {"my_day", "note", "my_lights"} & {it["tile"] for it in items}
    assert "steam" not in {it["tile"] for it in items}, "this house has none"
    for it in items:
        _call(opened, "PUT", json={"rev": _doc(opened)["rev"], "pages": [
            {"name": "", "tiles": [{"key": it["key"], "x": 0, "y": 0, "w": it["w"], "h": it["h"]}]}]})
    for b in doc["backgrounds"]:
        _call(opened, "PUT", json={"rev": _doc(opened)["rev"], "pages": [
            {"name": "", "background": b["key"], "tiles": [{"key": "clock", "x": 0, "y": 0, "w": 4, "h": 2}]}]})
    assert len(hub.wall.versions("kitchen")) == MAX_VERSIONS


def test_previews_show_what_the_tiles_will_say(opened):
    ref = next(t["ref"] for t in _doc(opened)["pages"][0]["tiles"])
    got = _call(opened, "POST", "/previews", json={"tiles": [
        {"id": "a", "key": "moon", "w": 3, "h": 2}, {"id": "b", "key": "countdown:school_bus", "w": 3, "h": 2},
        {"id": "c", "ref": ref, "w": 3, "h": 2}]})["tiles"]
    assert got["a"]["card"] and got["b"]["title"]
    _call(opened, "POST", "/previews", 400, json={"tiles": [{"id": "a", "key": "moon", "w": 3}]})
    _call(opened, "POST", "/previews", 400, json={"tiles": [{"id": str(i), "key": "moon", "w": 3, "h": 2}
                                                            for i in range(25)]})


# ---------------------------------------------------------------- the Wall tablets page

def test_the_page_allows_it_and_puts_a_version_back(tablet, hub, people, home_client, monkeypatch):
    monkeypatch.setattr(hub.ha, "render", _no_fully(monkeypatch))
    csrf = _sign_in(people, home_client)
    assert "Allow changes at the tablet" in home_client.get("/admin/wall").text
    r = home_client.post("/admin/wall/allow-edit", data={"csrf": csrf, "device": tablet.device_id},
                         follow_redirects=False)
    assert r.status_code == 303 and _doc(tablet)["state"] == "open"
    _call(tablet, "PUT", json={"rev": _doc(tablet)["rev"], "pages": [
        {"name": "", "tiles": [{"key": "clock", "x": 0, "y": 0, "w": 4, "h": 2}]}]})
    page = home_client.get("/admin/wall?edit=kitchen").text
    assert "Earlier versions" in page and "changed on Kitchen Wall Tablet" in page
    version = re.search(r"name=version value='([^']+)'", page).group(1)
    r = home_client.post("/admin/wall/restore", data={"csrf": csrf, "id": "kitchen", "version": version},
                         follow_redirects=False)
    assert r.status_code == 303 and hub.wall.screens()["kitchen"] == STARTERS["kitchen"]
    kid = _tablet(hub, home_client, "Bedroom Wall Tablet", "android-wall", area="theo_room")
    home_client.post("/admin/wall/allow-edit", data={"csrf": csrf, "device": kid.device_id}, follow_redirects=False)
    assert _doc(kid)["state"] == "off"
