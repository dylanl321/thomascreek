"""The dollhouse rooms this house keeps on its hub (hub/houserooms.py), and a scan-only room's model on the wall map."""

from __future__ import annotations

import base64
import gzip
import io
import json
import zipfile

import pytest

from hub import agentlogins, wallmodel
from hub import wallmapplan as shapes
from hub.houserooms import RoomError, checked
from tests.test_wall_map import MAP, NOW, _get, _rooms, _state
from tests.test_wall_screens import _tablet

SHOT = {"position": [-6, 5, 6], "target": [-1.5, 0.9, 1.5], "fov": 30}


def sent(rid: str = "den", **row):
    pack = io.BytesIO()
    with zipfile.ZipFile(pack, "w") as z:
        z.writestr(zipfile.ZipInfo("room.usdc"), b"PXR-USDC" + bytes(2000))
    docs = {
        "devices.json": {"presets": {"all_off": {}, "all_on": {"lamp": 1}}, "devices": [
            {"name": "lamp", "label": "Lamp", "type": "light", "anchor_node": "anchor_lamp", "light_nodes": [],
             "light_on_intensity": [], "glow_decals": [], "mesh_nodes": [], "on_state": {"shows": []}}]},
        "hub-mapping.json": {"room_id": rid, "title": "Den", "climate_entity_id": None, "devices": {
            "lamp": {"control": "light", "entities": [{"id": "light.den_lamp", "action": "light.set"}]}}, "also": []},
        "appearance.json": {"nodes": {}, "lights": {}}}
    files = {f"{rid}.usdz": pack.getvalue(), **{k: json.dumps(v).encode() for k, v in docs.items()}}
    return {"room": {"title": "Den", "symbol": "sofa.fill", "model": f"{rid}/{rid}.usdz",
                     "devices": f"{rid}/devices.json", "mapping": f"{rid}/hub-mapping.json",
                     "appearance": f"{rid}/appearance.json",
                     "views": dict.fromkeys(("dollhouse", "close", "top"), SHOT), **row},
            "files": {k: base64.b64encode(v).decode() for k, v in files.items()}}


@pytest.fixture(autouse=True)
def folder(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(type(hub.house_rooms), "folder", tmp_path / "house_rooms")
    hub.house_rooms._rows = None


@pytest.fixture
def key(hub):
    return {"Authorization": f"Bearer {agentlogins.create(hub.db, 'Mac tools')[1]}"}


def test_a_room_reaches_the_family_and_a_new_one_takes_its_place(hub, home_client, people, key):
    phone, path = people["phones"]["Theo"], "/v1/agent/house-rooms/den"
    assert phone.client.get("/v1/house-rooms", headers=phone.h).json()["rooms"] == []
    assert home_client.put(path, headers=key, json=sent()).status_code == 200
    assert home_client.put("/v1/agent/house-rooms/attic", headers=key, json=sent("attic", title="Attic", order=-1)
                           ).status_code == 200
    got = phone.client.get("/v1/house-rooms", headers=phone.h).json()
    assert [r["title"] for r in got["rooms"]] == ["Attic", "Den"]
    model = next(f for f in got["rooms"][1]["files"] if f["path"] == "den/den.usdz")
    url = f"/v1/house-rooms/file/{model['sha']}"
    whole = phone.client.get(url, headers={**phone.h, "Accept-Encoding": "identity"})
    assert len(whole.content) == model["bytes"] and whole.content[:2] == b"PK"
    small = phone.client.get(url, headers={**phone.h, "Accept-Encoding": "gzip"})
    assert small.headers["content-encoding"] == "gzip" and small.content == whole.content
    assert len(gzip.compress(whole.content)) < len(whole.content) / 2
    hub.house_rooms._rows = None        # as after a restart
    assert hub.house_rooms.listing() == got
    assert home_client.put(path, headers=key, json=sent(title="Study")).status_code == 200
    now = phone.client.get("/v1/house-rooms", headers=phone.h).json()
    assert now["version"] != got["version"] and [r["title"] for r in now["rooms"]] == ["Attic", "Study"]
    assert home_client.delete(path, headers=key).status_code == 200
    assert home_client.delete(path, headers=key).status_code == 404
    assert [r["id"] for r in hub.house_rooms.listing()["rooms"]] == ["attic"]


def test_only_the_family_sees_the_rooms_and_only_a_tool_at_home_sends_one(hub, home_client, away_client, key):
    _, reader = agentlogins.create(hub.db, "Reader", scopes=("scans.read",))
    path = "/v1/agent/house-rooms/den"
    assert home_client.get("/v1/house-rooms").status_code == 401
    assert home_client.get(f"/v1/house-rooms/file/{'0' * 64}").status_code == 401
    assert away_client.put(path, headers=key, json=sent()).status_code == 403
    assert home_client.put(path, headers={"Authorization": f"Bearer {reader}"}, json=sent()).status_code == 401
    assert hub.house_rooms.listing()["rooms"] == []


def test_an_unknown_file_says_what_to_do(people):
    phone = people["phones"]["Theo"]
    r = phone.client.get("/v1/house-rooms/file/..%2F..%2Fhub.db", headers=phone.h)
    assert r.status_code == 404
    r = phone.client.get(f"/v1/house-rooms/file/{'0' * 64}", headers=phone.h)
    assert r.status_code == 404 and "Open it again" in r.text


def _without(name):
    doc = sent()
    del doc["files"][name]
    return doc


def _with(name, body):
    doc = sent()
    doc["files"][name] = base64.b64encode(body).decode()
    return doc


@pytest.mark.parametrize("rid,doc", [
    ("../den", sent()), ("Den", sent()), ("den", {}), ("den", _without("den.usdz")), ("den", _without("devices.json")),
    ("den", _with("../../hub.db", b"x")), ("den", _with("run.sh", b"x")), ("den", _with("den.usdz", b"not a zip")),
    ("den", _with("appearance.json", b"{}")), ("den", _with("devices.json", b'{"presets": {}, "devices": []}')),
    ("den", sent(model="hall/hall.usdz")), ("den", sent(views={})), ("den", _with("textures/a.png", bytes(17 << 20)))])
def test_a_room_the_app_could_not_open_is_refused(rid, doc):
    with pytest.raises(RoomError):
        checked(rid, doc)


# ------------------------------------------------------------------- a room only the scan knows, on the wall tablets

def test_a_hallway_has_its_own_model_on_the_map(hub, home_client, key, monkeypatch, tmp_path):
    tablet = _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")
    monkeypatch.setattr(wallmodel, "own_folder", lambda h: tmp_path / "wall_model")
    of = hub.wall_map.models["dylans"]
    x0, z0, x1, z1 = of.about["floor"]
    scan = {"outline": shapes.box(3, 2, x1 - x0, z1 - z0), "walls": [], "doors": [], "windows": [], "furniture": [],
            "stairs": [], "name": "Back Hall", "story": 0}
    monkeypatch.setattr(hub.wall_map, "_scanned", lambda: [scan])
    lamp = {"name": "hall", "entities": ["light.back_hall"], "color": "#ffce92"}
    doc = {"about": {**of.about, "lamps": [lamp], "turn": 180}, "mesh": base64.b64encode(of.body).decode()}
    path = "/v1/agent/wall/map/model/"
    assert home_client.put(path + "scan:attic", headers=key, json=doc).status_code == 400
    assert home_client.put(path + "scan:backhall", headers=key,
                           json={**doc, "about": {**doc["about"], "turn": 45}}).status_code == 400
    r = home_client.put(path + "scan:backhall", headers=key, json=doc)
    assert r.status_code == 200, r.text
    _state(hub, "light.back_hall", "on", None, brightness=128)
    room = _rooms(_get(tablet, MAP))["scan:backhall"]
    assert room["drawn"] == "model" and room["model"]["turn"] == 2, "it stands as it was drawn"
    assert ":" not in room["model"]["url"]
    assert tablet.client.get(room["model"]["url"], headers=tablet.h).status_code == 200
    assert _get(tablet, NOW)["lamps"]["scan:backhall"][0][0] == pytest.approx(0.5, abs=0.02)
    assert "scan:backhall" in wallmodel.load(wallmodel.FOLDER, tmp_path / "wall_model"), "still there after a restart"
