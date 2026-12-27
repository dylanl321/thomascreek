"""Room Scanner uploads straight to the hub (hub/scans.py, routes/scans.py, hub/scanvoice.py, Dec 23 2026)."""

from __future__ import annotations

import asyncio
import io
import json
import math
import os
import re
import sys
import types
import zipfile
from typing import Any

import pytest

import hub.roomkit
from hub import agentlogins, scans, scanvoice
from hub.roomkit import fixes as roomkit_fixes
from hub.roomkit.scan import load_package
from tests.roomkit_fixtures import World, room_json, write_package

A = [(0, 0), (4, 0), (4, 4), (0, 4)]
DOOR = (1, 0.5, 0.9, "door")          # in the east wall (x = 4), half way along
OPENING = (2, 0.5, 1.2, "opening")    # in the north wall (z = 4)


# -- helpers ----------------------------------------------------------------------------------------------------------
@pytest.fixture
def fake_convert(monkeypatch):
    """hub.roomkit.pipeline.convert as the contract states it: writes plan.svg and returns a summary."""
    calls: list[dict] = []

    def convert(package_path, out_dir, *, door_links=None, names=None):
        calls.append({"package": package_path, "door_links": door_links, "names": names})
        if os.environ.get("_SCAN_FAIL"):
            raise RuntimeError("no floor found\nsecond line")
        with open(os.path.join(out_dir, "plan.svg"), "w") as fh:
            fh.write("<svg xmlns='http://www.w3.org/2000/svg'></svg>")
        with open(os.path.join(out_dir, "house.json"), "w") as fh:
            fh.write("{}")
        doors = [{"id": x["door_id"], "room_index": x["room_index"], "kind": "door", "leads_to": x["leads_to"],
                  "source": x["source"]} for x in door_links or [] if x.get("door_id")]
        return {"rooms": [{"name": "Entryway", "slug": "entryway", "story": 0, "area_m2": 15.94, "stairs": 1,
                           "doors": doors}], "svg": "plan.svg"}

    mod = types.ModuleType("hub.roomkit.pipeline")
    mod.convert = convert  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "hub.roomkit.pipeline", mod)
    monkeypatch.setattr(hub.roomkit, "pipeline", mod, raising=False)
    return calls


def _package(tmp_path, name="pkg", voice=None, links=None, top=True, client_id="20261223-090000-abc"):
    folder = tmp_path / name
    w = World(angle_deg=0, offset=(0, 0), noise=0.0)
    write_package(str(folder), [("Entryway", "", room_json(w, A, doors=[DOOR, OPENING]))], package_id=client_id)
    manifest = json.loads((folder / "manifest.json").read_text())
    manifest["schemaVersion"] = 3
    if voice is not None:
        (folder / "voicenotes.json").write_text(json.dumps({"notes": voice}))
        manifest["voiceNotesFile"] = "voicenotes.json"
    if links is not None:
        (folder / "doorlinks.json").write_text(json.dumps({"links": links}))
        manifest["doorLinksFile"] = "doorlinks.json"
    (folder / "manifest.json").write_text(json.dumps(manifest))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p in sorted(folder.iterdir()):
            z.write(p, (f"{name}/" if top else "") + p.name)
    return buf.getvalue(), load_package(str(folder))


def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in members.items():
            z.writestr(k, v)
    return buf.getvalue()


def _up(phone, data, scan_id="20261223-090000-abc", name="Main floor"):
    return phone.client.post("/v1/scans", content=data, headers={
        **phone.h, "Content-Type": "application/zip", "X-Scan-Id": scan_id, "X-Scan-Name": name})


def _door(pkg, kind="door"):
    room = pkg.rooms[0]
    return (room.doors if kind == "door" else room.openings)[0]


def _facing(target, back=1.5):
    """A camera 1.5 m in front of `target` (towards the room centre), looking at it."""
    cx, cz = 2.0, 2.0
    dx, dz = target[0] - cx, target[2] - cz
    n = math.hypot(dx, dz)
    ux, uz = dx / n, dz / n
    pos = [target[0] - ux * back, 1.4, target[2] - uz * back]
    f = [target[0] - pos[0], target[1] - 1.4, target[2] - pos[2]]
    fn = math.sqrt(sum(c * c for c in f))
    return pos, [c / fn for c in f]


def _inbox(hub, sid):
    return hub.db.all("SELECT * FROM inbox WHERE group_key=?", [f"scan:{sid}"])


# -- upload -----------------------------------------------------------------------------------------------------------
def test_an_adult_uploads_a_scan_and_it_converts(hub, people, tmp_path, fake_convert):
    avery = people["phones"]["Avery"]
    data, _ = _package(tmp_path)
    r = _up(avery, data)
    assert r.status_code == 200, r.text
    scan = r.json()["scan"]
    assert scan["id"].startswith("scan_") and scan["client_id"] == "20261223-090000-abc"
    assert scan["name"] == "Main floor" and scan["by"] == "Avery" and scan["bytes"] == len(data)
    assert scan["received_at"].endswith("Z") and scan["status"] == "converting"
    assert (scans.scan_dir(hub, scan["id"]) / "upload.zip").read_bytes() == data
    # The background step ran after the answer.
    got = avery.client.get(f"/v1/scans/{scan['id']}", headers=avery.h).json()["scan"]
    assert got["status"] == "ready" and got["plan_url"] == f"/v1/scans/{scan['id']}/plan.svg"
    assert got["rooms"][0] == {"name": "Entryway", "slug": "entryway", "story": 0, "area_m2": 15.94, "stairs": 1,
                               "doors": []}
    svg = avery.client.get(got["plan_url"], headers=avery.h)
    assert svg.status_code == 200 and svg.headers["content-type"].startswith("image/svg+xml")
    assert b"<svg" in svg.content
    listed = avery.client.get("/v1/scans", headers=avery.h).json()["scans"]
    assert [s["id"] for s in listed] == [scan["id"]]
    assert len(fake_convert) == 1 and fake_convert[0]["door_links"] == [] and fake_convert[0]["names"] == []
    notices = _inbox(hub, scan["id"])
    assert len(notices) == 1 and notices[0]["level"] == "fyi"


def test_a_package_at_the_zip_root_is_fine_too(hub, people, tmp_path, fake_convert):
    data, _ = _package(tmp_path, top=False)
    assert _up(people["phones"]["Dylan"], data).status_code == 200


def test_same_scan_id_from_the_same_person_replaces_it(hub, people, tmp_path, fake_convert):
    dylan, avery = people["phones"]["Dylan"], people["phones"]["Avery"]
    data, _ = _package(tmp_path)
    first = _up(dylan, data).json()["scan"]
    again = _up(dylan, data).json()["scan"]
    assert again["id"] == first["id"]
    other = _up(dylan, data, scan_id="another").json()["scan"]
    theirs = _up(avery, data).json()["scan"]
    assert len({first["id"], other["id"], theirs["id"]}) == 3
    assert len(dylan.client.get("/v1/scans", headers=dylan.h).json()["scans"]) == 3


def test_children_cannot_send_or_read_scans_and_only_an_admin_deletes(hub, people, tmp_path, fake_convert):
    theo = people["phones"]["Theo"]
    data, _ = _package(tmp_path)
    assert _up(theo, data).status_code == 403
    assert theo.client.get("/v1/scans", headers=theo.h).status_code == 403
    assert theo.client.get("/v1/scans").status_code == 401
    avery = people["phones"]["Avery"]
    sid = _up(avery, data).json()["scan"]["id"]
    assert theo.client.get(f"/v1/scans/{sid}", headers=theo.h).status_code == 403
    assert theo.client.get(f"/v1/scans/{sid}/plan.svg", headers=theo.h).status_code == 403
    assert avery.client.delete(f"/v1/scans/{sid}", headers=avery.h).status_code == 403
    dylan = people["phones"]["Dylan"]
    assert dylan.client.delete(f"/v1/scans/{sid}", headers=dylan.h).json() == {"ok": True}
    assert not scans.scan_dir(hub, sid).exists()
    assert dylan.client.get(f"/v1/scans/{sid}", headers=dylan.h).status_code == 404


def test_bad_zips_are_refused_and_nothing_is_kept(hub, people, tmp_path, fake_convert, monkeypatch):
    dylan = people["phones"]["Dylan"]
    manifest = json.dumps({"schemaVersion": 3, "rooms": []}).encode()
    cases = {
        "not a zip": b"hello",
        "no manifest": _zip({"photos.json": b"{}"}),
        "two top folders": _zip({"a/manifest.json": manifest, "b/x.json": b"{}"}),
        "zip slip": _zip({"manifest.json": manifest, "../evil.txt": b"x"}),
        "deeper zip slip": _zip({"pkg/manifest.json": manifest, "pkg/../../evil.txt": b"x"}),
        "absolute": _zip({"manifest.json": manifest, "/etc/evil": b"x"}),
        "schema not int": _zip({"manifest.json": json.dumps({"schemaVersion": "3"}).encode()}),
        "schema bool": _zip({"manifest.json": json.dumps({"schemaVersion": True}).encode()}),
    }
    for why, data in cases.items():
        r = _up(dylan, data)
        assert r.status_code == 400, why
        assert r.json()["error"] == "bad_package" and r.json()["message"], why
    assert _up(dylan, b"").status_code == 400
    monkeypatch.setattr(scans, "MAX_MEMBERS", 3)
    assert _up(dylan, _zip({"manifest.json": manifest, **{f"p{i}": b"" for i in range(4)}})).status_code == 400
    monkeypatch.setattr(scans, "MAX_UNPACKED", 100)
    assert _up(dylan, _zip({"manifest.json": manifest, "big": b"x" * 200})).status_code == 400
    assert scans.records(hub) == []
    assert list((scans.root(hub) / ".incoming").iterdir()) == []


def test_too_big_is_413(hub, people, tmp_path, fake_convert, monkeypatch):
    dylan = people["phones"]["Dylan"]
    data, _ = _package(tmp_path)
    monkeypatch.setattr(scans, "MAX_UPLOAD", len(data) - 1)
    r = _up(dylan, data)
    assert r.status_code == 413 and r.json()["error"] == "too_large"

    def chunks():  # no Content-Length: the stream itself is counted
        yield data[: len(data) // 2]
        yield data[len(data) // 2:]

    r = dylan.client.post("/v1/scans", content=chunks(), headers={**dylan.h, "X-Scan-Id": "x"})
    assert r.status_code == 413
    assert scans.records(hub) == [] and list((scans.root(hub) / ".incoming").iterdir()) == []


# -- status, doors, voice ---------------------------------------------------------------------------------------------
def test_a_failed_conversion_says_so_in_one_line(hub, people, tmp_path, fake_convert, monkeypatch):
    monkeypatch.setenv("_SCAN_FAIL", "1")
    dylan = people["phones"]["Dylan"]
    data, _ = _package(tmp_path)
    sid = _up(dylan, data).json()["scan"]["id"]
    scan = dylan.client.get(f"/v1/scans/{sid}", headers=dylan.h).json()["scan"]
    assert scan["status"] == "failed" and "\n" not in scan["message"] and "no floor found" in scan["message"]
    assert scan["plan_url"] is None
    assert dylan.client.get(f"/v1/scans/{sid}/plan.svg", headers=dylan.h).status_code == 404
    assert _inbox(hub, sid) == []


def test_voice_and_file_links_reach_the_converter_and_a_door_edit_wins(hub, people, tmp_path, fake_convert):
    dylan = people["phones"]["Dylan"]
    _, pkg = _package(tmp_path, name="probe")
    door, opening = _door(pkg), _door(pkg, "opening")
    pos, fwd = _facing(door.center)
    opos, ofwd = _facing(opening.center)
    voice = [
        {"id": "v1", "roomIndex": 0, "text": "This door leads to the basement stairs.", "start": 3.0, "end": 5.0,
         "position": pos, "forward": fwd, "target": {"kind": "none"}},
        {"id": "v2", "roomIndex": 0, "text": "This is the entryway.", "start": 5.0, "position": [2, 1.4, 2],
         "forward": [1, 0, 0], "audioFile": "voice/v2.m4a"},
        {"id": "v3", "roomIndex": 0, "text": "This is two glass doors.", "start": 8.0, "position": opos,
         "forward": ofwd},
    ]
    links = [{"roomIndex": 0, "doorId": opening.id, "leadsTo": "Kitchen", "source": "marked"},
             {"roomIndex": 0, "leadsTo": "Porch", "outside": True, "position": [4.0, 0.0, 1.0], "source": "user"}]
    data, _ = _package(tmp_path, voice=voice, links=links)
    sid = _up(dylan, data).json()["scan"]["id"]
    sent = fake_convert[-1]
    by_door = {x["door_id"]: x for x in sent["door_links"] if x.get("door_id")}
    assert by_door[door.id]["leads_to"] == "Basement stairs" and by_door[door.id]["source"] == "voice"
    assert by_door[opening.id]["leads_to"] == "Kitchen" and by_door[opening.id]["source"] == "marked"
    loose = [x for x in sent["door_links"] if not x.get("door_id")]
    assert loose == [{"room_index": 0, "door_id": None, "leads_to": "Porch", "source": "user", "outside": True,
                      "position": [4.0, 0.0, 1.0]}]
    assert sent["names"] == [{"room_index": 0, "position": [2.0, 1.4, 2.0], "name": "Entryway"}]
    scan = dylan.client.get(f"/v1/scans/{sid}", headers=dylan.h).json()["scan"]
    assert scan["voice_notes"] == 3
    doors = {d["id"]: d for d in scan["rooms"][0]["doors"]}
    assert doors[opening.id]["note"] == "Two glass doors"

    r = dylan.client.put(f"/v1/scans/{sid}/doors", headers=dylan.h,
                         json={"links": [{"room_index": 0, "door_id": door.id, "leads_to": "Garage"}]})
    assert r.status_code == 200, r.text
    assert r.json()["scan"]["status"] == "converting"
    sent = fake_convert[-1]
    by_door = {x["door_id"]: x for x in sent["door_links"] if x.get("door_id")}
    assert by_door[door.id] == {"room_index": 0, "door_id": door.id, "leads_to": "Garage", "source": "user"}
    assert by_door[opening.id]["leads_to"] == "Kitchen"   # marked links stay
    assert not [x for x in sent["door_links"] if not x.get("door_id")]  # the package's "user" links are replaced
    assert dylan.client.get(f"/v1/scans/{sid}", headers=dylan.h).json()["scan"]["status"] == "ready"
    # An edit with no place clears that door, even of a spoken link.
    dylan.client.put(f"/v1/scans/{sid}/doors", headers=dylan.h,
                     json={"links": [{"room_index": 0, "door_id": door.id, "leads_to": ""}]})
    assert door.id not in {x["door_id"] for x in fake_convert[-1]["door_links"]}
    # Only one notice, however often it converts.
    assert len(_inbox(hub, sid)) == 1
    theo = people["phones"]["Theo"]
    assert theo.client.put(f"/v1/scans/{sid}/doors", headers=theo.h, json={"links": []}).status_code == 403
    assert dylan.client.put("/v1/scans/scan_nope/doors", headers=dylan.h, json={"links": []}).status_code == 404


# -- agent logins -----------------------------------------------------------------------------------------------------
def test_an_agent_with_scans_read_lists_and_downloads(hub, people, tmp_path, fake_convert, home_client, away_client):
    data, _ = _package(tmp_path)
    sid = _up(people["phones"]["Dylan"], data).json()["scan"]["id"]
    _, key = agentlogins.create(hub.db, "claude-mac")
    h = {"authorization": f"Bearer {key}"}
    listed = home_client.get("/v1/agent/scans", headers=h)
    assert listed.status_code == 200 and listed.json()["scans"][0]["id"] == sid
    z = home_client.get(f"/v1/agent/scans/{sid}/zip", headers=h)
    assert z.status_code == 200 and z.content == data
    res = home_client.get(f"/v1/agent/scans/{sid}/result.zip", headers=h)
    assert res.status_code == 200
    assert set(zipfile.ZipFile(io.BytesIO(res.content)).namelist()) == {"plan.svg", "house.json"}
    _, other = agentlogins.create(hub.db, "rooms only", scopes=("home.rooms",))
    assert home_client.get("/v1/agent/scans", headers={"authorization": f"Bearer {other}"}).status_code == 401
    assert home_client.get("/v1/agent/scans").status_code == 401
    assert away_client.get("/v1/agent/scans", headers=h).status_code == 403
    assert home_client.get("/v1/agent/scans/scan_nope/zip", headers=h).status_code == 404


def test_a_login_named_by_the_env_gets_scans_read(hub):
    import hashlib

    digest = hashlib.sha256(b"tcagent_x").hexdigest()
    hub.db.kv_set(agentlogins.KV, [{"id": "ag_1", "name": "mac", "hash": digest, "scopes": ["admin.read"],
                                    "created_at": 1.0, "expires_at": None, "revoked_at": None}])
    assert agentlogins.check(hub.db, "tcagent_x", "scans.read") is None
    agentlogins.seed_from_env(hub.db, f"mac:{digest}")
    assert agentlogins.check(hub.db, "tcagent_x", "scans.read") is not None


def test_the_admin_page_lists_scans(hub, people, tmp_path, fake_convert):
    data, _ = _package(tmp_path)
    _up(people["phones"]["Avery"], data)
    page = scans.admin_html(hub)
    assert "Room scans" in page and "Main floor" in page and "Avery" in page and "/plan.svg" in page


# -- spoken notes, alone ----------------------------------------------------------------------------------------------
def _doors():
    return [scanvoice.Door("D1", 0, "door", (4.0, 1.0, 2.0)), scanvoice.Door("D2", 0, "door", (2.0, 1.0, 4.0)),
            scanvoice.Door("O1", 1, "opening", (0.0, 1.0, 2.0)), scanvoice.Door("W1", 0, "window", (2.0, 1.4, 0.0))]


def _note(text, pos=(2.0, 1.4, 2.0), fwd=(1.0, 0.0, 0.0), target=None, nid="n"):
    raw = {"id": nid, "text": text, "roomIndex": 0, "position": list(pos), "forward": list(fwd)}
    if target is not None:
        raw["target"] = target
    return scanvoice.notes_of({"notes": [raw]})[0]


@pytest.mark.parametrize("text,want", [
    ("This door leads to the basement stairs.", ("link", "Basement stairs")),
    ("door to the garage", ("link", "Garage")),
    ("It goes to the kitchen.", ("link", "Kitchen")),
    ("This doorway opens into our mudroom", ("link", "Mudroom")),
    ("This is the entryway.", ("name", "Entryway")),
    ("Okay, this is the guest bathroom!", ("name", "Guest bathroom")),
    ("These are two glass doors.", ("note", "Two glass doors")),
    ("This is two glass doors.", ("note", "Two glass doors")),
    ("This is a big bay window.", ("note", "A big bay window")),
    ("This is the basement stairs.", None),
    ("Hmm, the light is weird.", None),
    # tuned against the phone's transcripts
    ("Um, this is the mud room.", ("name", "Mud room")),
    ("That's the pantry.", ("name", "Pantry")),
    ("We're in the living room.", ("name", "Living room")),
    ("This room is the office.", ("name", "Office")),
    ("This is the fireplace.", None),
    ("This door goes outside.", ("link", "Outside")),
    ("This goes outside to the deck.", ("link", "Deck")),
    ("This opening is to the kitchen.", ("link", "Kitchen")),
    ("Through here is the kitchen.", ("link", "Kitchen")),
    ("Behind this door is the laundry room.", ("link", "Laundry room")),
    ("Laundry room is through here.", ("link", "Laundry room")),
    ("This door is the basement door.", ("note", "Basement door")),
    ("This is the front door.", ("note", "Front door")),
    ("These stairs go down to the basement.", None),
])
def test_the_plain_patterns(text, want):
    assert scanvoice.classify(text) == want


def test_two_thoughts_in_one_note_are_both_read():
    assert scanvoice.classify_all("This is the entryway, and these are two glass doors.") == [
        ("name", "Entryway"), ("note", "Two glass doors")]
    assert scanvoice.classify_all("This is the entryway. This door leads to the basement stairs.") == [
        ("name", "Entryway"), ("link", "Basement stairs")]
    doors = _doors()
    r = scanvoice.read([_note("This is the hall, and this door leads to the garage.", nid="b")], doors)
    assert [x["name"] for x in r.names] == ["Hall"]
    assert [x["leads_to"] for x in r.links] == ["Garage"] and not r.unread


def test_a_door_to_outside_is_marked_outside():
    r = scanvoice.read([_note("This door goes outside.")], _doors())
    assert r.links[0]["leads_to"] == "Outside" and r.links[0]["outside"] is True


def test_a_door_phrase_lands_on_the_door_in_sight():
    doors = _doors()
    r = scanvoice.read([_note("This door leads to the garage.", nid="a")], doors)
    assert r.links == [{"room_index": 0, "door_id": "D1", "leads_to": "Garage", "source": "voice"}]
    # Looking north instead: the other door.
    r = scanvoice.read([_note("door to the porch", fwd=(0.0, 0.0, 1.0))], doors)
    assert r.links[0]["door_id"] == "D2"
    # Too far off the line of sight (45 degrees) or too far away: unread, for the model.
    r = scanvoice.read([_note("door to the porch", fwd=(math.sqrt(0.5), 0.0, math.sqrt(0.5)))], doors)
    assert r.links == [] and len(r.unread) == 1
    r = scanvoice.read([_note("door to the porch", pos=(-4.0, 1.4, 2.0), fwd=(1.0, 0.0, 0.0))], doors)
    assert r.links == [] and len(r.unread) == 1
    # A window never takes a link, but takes a note.
    r = scanvoice.read([_note("door to the yard", fwd=(0.0, 0.0, -1.0))], doors)
    assert r.links == []
    r = scanvoice.read([_note("This is a bay window.", fwd=(0.0, 0.0, -1.0))], doors)
    assert r.notes == [{"room_index": 0, "door_id": "W1", "note": "A bay window"}]


def test_the_phones_target_point_wins_over_the_ray():
    doors = _doors()
    # Looking east at D1, but the phone's target was the opening on the west wall.
    n = _note("This door leads to the hall.", target={"kind": "opening", "id": "live", "point": [0.1, 1.0, 2.1]})
    assert scanvoice.read([n], doors).links[0]["door_id"] == "O1"
    n = _note("This door leads to the hall.", target={"kind": "door", "center": [0.1, 1.0, 2.1]})
    assert scanvoice.read([n], doors).links[0]["door_id"] == "O1"
    # A target of "none" is no hint.
    n = _note("This door leads to the hall.", target={"kind": "none", "point": [0.1, 1.0, 2.1]})
    assert scanvoice.read([n], doors).links[0]["door_id"] == "D1"


class FakeModel:
    def __init__(self, answer):
        self.answer = answer
        self.requests: list[dict] = []

    async def complete(self, *, model, system, prompt, schema, max_tokens, effort, **_):
        from hub.brain.models import Completion

        self.requests.append(json.loads(prompt))
        return Completion(text=json.dumps(self.answer), model="claude-haiku-5-5", tokens_in=200, tokens_out=40)


def _ai_on(hub, fake):
    hub.brain.router.provider = fake
    hub.config.brain.enabled = True
    hub.vault.set(hub.config.brain.key_secret, "test-not-a-key")


def test_the_model_reads_what_the_patterns_cannot(hub):
    doors = _doors()
    notes = [_note("The stairs down are right through there.", nid="x1"), _note("Nice weather.", nid="x2")]
    fake = FakeModel({"notes": [
        {"i": 0, "kind": "door_link", "door_id": "D1", "name": "Basement stairs", "note": None},
        {"i": 1, "kind": "door_link", "door_id": "NOT-OFFERED", "name": "x", "note": None}]})
    _ai_on(hub, fake)
    assert scanvoice.ai_ready(hub)
    answers = asyncio.run(scanvoice.ask(hub, notes, doors, "scan_t"))
    sent = fake.requests[0]["notes"]
    assert sent[0]["text"] == notes[0]["text"] and sent[0]["doors"][0]["id"] == "D1"
    assert {"id", "kind", "distance_m", "angle_deg"} <= set(sent[0]["doors"][0])
    reading = scanvoice.read(notes, doors)
    scanvoice.apply_answers(answers, reading.unread, doors, reading)
    assert reading.links == [{"room_index": 0, "door_id": "D1", "leads_to": "Basement stairs", "source": "voice"}]
    assert [n["id"] for n in reading.unread] == ["x2"]
    run = hub.db.one("SELECT * FROM ai_runs WHERE job='room_scan_voice'")
    assert run and run["cost_usd"] > 0
    # Switched off on the AI page: no call, and nothing breaks.
    from hub import aiusage

    aiusage.set_on(hub, scanvoice.FEATURE.id, False)
    assert not scanvoice.ai_ready(hub)
    assert asyncio.run(scanvoice.ask(hub, notes, doors, "scan_t")) == {}
    assert len(fake.requests) == 1


def test_a_conversion_asks_the_model_once_and_never_fails_on_it(hub, people, tmp_path, fake_convert):
    dylan = people["phones"]["Dylan"]
    _, pkg = _package(tmp_path, name="probe")
    door = _door(pkg)
    pos, fwd = _facing(door.center)
    text = "You get to the basement down there somewhere."
    voice = [{"id": "q1", "roomIndex": 0, "text": text, "position": pos, "forward": fwd}]
    fake = FakeModel({"notes": [{"i": 0, "kind": "door_link", "door_id": door.id, "name": "Basement",
                                 "note": None}]})
    _ai_on(hub, fake)
    data, _ = _package(tmp_path, voice=voice)
    sid = _up(dylan, data).json()["scan"]["id"]
    assert {x["door_id"]: x["leads_to"] for x in fake_convert[-1]["door_links"]} == {door.id: "Basement"}
    dylan.client.put(f"/v1/scans/{sid}/doors", headers=dylan.h, json={"links": []})
    assert len(fake.requests) == 1   # the kept answer is reused
    assert {x["door_id"]: x["leads_to"] for x in fake_convert[-1]["door_links"]} == {door.id: "Basement"}

    class Broken:
        async def complete(self, **_):
            raise RuntimeError("down")

    hub.brain.router.provider = Broken()
    sid2 = _up(dylan, data, scan_id="other").json()["scan"]["id"]
    assert dylan.client.get(f"/v1/scans/{sid2}", headers=dylan.h).json()["scan"]["status"] == "ready"


# -- end to end with the real converter -------------------------------------------------------------------------------
def _walk_scan(tmp_path, phone, name, client_id):
    """One pass through three rooms nobody named."""
    from tests.test_roomkit_rooms import three_room_walk

    folder = tmp_path / client_id
    write_package(str(folder), [("Walk", "", three_room_walk(World(angle_deg=-17, noise=0.01)))],
                  package_id=client_id, extra={"schemaVersion": 3, "scanMode": "walkthrough"})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p in sorted(folder.iterdir()):
            z.write(p, f"walk/{p.name}")
    r = _up(phone, buf.getvalue(), scan_id=client_id, name=name)
    assert r.status_code == 200, r.text
    return r.json()["scan"]["id"]


def test_a_walkthrough_upload_comes_back_as_separate_rooms_and_a_door_edit_sticks(hub, people, tmp_path):
    """No fake converter: one pass through three rooms, no markers, is split by hub.roomkit, and a door the person
    names afterwards ("Basement stairs") is in the next answer."""
    avery = people["phones"]["Avery"]
    sid = _walk_scan(tmp_path, avery, "Downstairs", "20261223-100000-walk")
    got = avery.client.get(f"/v1/scans/{sid}", headers=avery.h).json()["scan"]
    assert got["status"] == "ready", got
    assert [room["name"] for room in got["rooms"]] == ["Living room", "Bedroom", "Bathroom"]
    svg = avery.client.get(got["plan_url"], headers=avery.h)
    assert svg.status_code == 200 and b"<svg" in svg.content
    # The bathroom's back door goes nowhere scanned; say where.
    bath = got["rooms"][2]
    shared = {d["id"] for d in got["rooms"][1]["doors"]}
    back = next(d for d in bath["doors"] if d["id"] not in shared)
    r = avery.client.put(f"/v1/scans/{sid}/doors", headers=avery.h, json={"links": [
        {"room_index": back["room_index"], "door_id": back["id"], "leads_to": "Basement stairs"}]})
    assert r.status_code == 200, r.text
    again = avery.client.get(f"/v1/scans/{sid}", headers=avery.h).json()["scan"]
    assert again["status"] == "ready"
    door = next(d for d in again["rooms"][2]["doors"] if d["id"] == back["id"])
    assert door["leads_to"] == "Basement stairs" and door["source"] == "user"


def test_a_scan_drawn_into_rooms_by_hand(hub, people, tmp_path, home_client):
    """Real converter. A grown-up or an agent with scans.layout draws the rooms; the scan and the house follow, all on
    the basement floor because one of them is; an empty list goes back; a new upload forgets the drawing."""
    avery, kid = people["phones"]["Avery"], people["phones"]["Theo"]
    world = World(angle_deg=0, offset=(0, 0), noise=0.0)
    sid = _one_room_scan(tmp_path, avery, "Basement Office", A, [DOOR], world, "20261224-090000-base")
    areas = [{"name": "Basement Office", "outline": [[-1, -1], [2, -1], [2, 5], [-1, 5]]},
             {"name": "Library", "outline": [[2, -1], [5, -1], [5, 5], [2, 5]]}]
    assert kid.client.put(f"/v1/scans/{sid}/areas", headers=kid.h, json={"areas": areas}).status_code == 403
    r = avery.client.put(f"/v1/scans/{sid}/areas", headers=avery.h, json={"areas": areas})
    assert r.status_code == 200, r.text
    got = avery.client.get(f"/v1/scans/{sid}", headers=avery.h).json()["scan"]
    assert got["status"] == "ready" and [x["name"] for x in got["rooms"]] == ["Basement Office", "Library"], got
    assert [a["name"] for a in got["areas"]] == ["Basement Office", "Library"]
    rooms = avery.client.get("/v1/scans/house", headers=avery.h).json()["house"]["rooms"]
    assert {x["name"]: x["story"] for x in rooms} == {"Basement Office": -1, "Library": -1}

    bad = avery.client.put(f"/v1/scans/{sid}/areas", headers=avery.h,
                           json={"areas": [{"name": "Far", "outline": [[0, 0], [9000, 0], [9000, 1]]}]})
    assert bad.status_code == 400 and "off the plan" in bad.text
    assert avery.client.put(f"/v1/scans/{sid}/areas", headers=avery.h,
                            json={"areas": [{"name": " ", "outline": [[0, 0], [1, 0], [1, 1]]}]}).status_code == 400
    _, reader = agentlogins.create(hub.db, "reader", scopes=("scans.read",))
    _, placer = agentlogins.create(hub.db, "placer", scopes=("scans.layout",))
    url = f"/v1/agent/scans/{sid}/areas"
    assert home_client.put(url, headers={"authorization": f"Bearer {reader}"}, json={"areas": []}).status_code == 401
    r = home_client.put(url, headers={"authorization": f"Bearer {placer}"}, json={"areas": []})
    assert r.status_code == 200, r.text
    assert [x["name"] for x in scans.get(hub, sid)["rooms"]] == ["Basement Office"]

    avery.client.put(f"/v1/scans/{sid}/areas", headers=avery.h, json={"areas": areas})
    assert scans.get(hub, sid)["user_areas"]
    data = scans.upload_path(hub, sid).read_bytes()
    assert _up(avery, data, scan_id="20261224-090000-base", name="Basement Office").status_code == 200
    assert "user_areas" not in scans.get(hub, sid)


def test_an_agent_names_doors_and_the_persons_own_edits_win(hub, people, tmp_path, fake_convert, home_client):
    avery = people["phones"]["Avery"]
    package = {"links": [{"roomIndex": 0, "doorId": "D1", "leadsTo": "Another room", "source": "user"},
                         {"roomIndex": 0, "doorId": "D2", "leadsTo": "Hall", "source": "user"}]}
    data, _ = _package(tmp_path, links=package["links"])
    sid = _up(avery, data).json()["scan"]["id"]
    _, reader = agentlogins.create(hub.db, "reader", scopes=("scans.read",))
    _, placer = agentlogins.create(hub.db, "placer", scopes=("scans.layout",))
    url, auth = f"/v1/agent/scans/{sid}/doors", {"authorization": f"Bearer {placer}"}

    def names():
        return {x["door_id"]: x["leads_to"] for x in fake_convert[-1]["door_links"]}

    assert home_client.put(url, headers={"authorization": f"Bearer {reader}"}, json={"links": []}).status_code == 401
    assert home_client.put(url, headers=auth, json={"links": [{"leads_to": "Closet"}]}).status_code == 400
    r = home_client.put(url, headers=auth, json={"links": [{"door_id": "D1", "leads_to": "Library"}]})
    assert r.status_code == 200 and names() == {"D1": "Library", "D2": "Hall"}, r.text
    home_client.put(url, headers=auth, json={"links": [{"door_id": "D3", "leads_to": "Closet"}]})
    assert names() == {"D1": "Library", "D2": "Hall", "D3": "Closet"}   # adds, door by door
    avery.client.put(f"/v1/scans/{sid}/doors", headers=avery.h, json={"links": [{"door_id": "D1", "leads_to": "Den"}]})
    assert names()["D1"] == "Den" and names()["D3"] == "Closet"
    home_client.put(url, headers=auth, json={"links": [{"door_id": "D3"}]})
    assert "D3" not in names()


def test_scans_from_an_older_converter_are_converted_again(hub, people, tmp_path, fake_convert):
    avery = people["phones"]["Avery"]
    data, _ = _package(tmp_path)
    sid = _up(avery, data).json()["scan"]["id"]
    assert scans.get(hub, sid)["converter"] == scans.CONVERTER and len(fake_convert) == 1
    scans._update(hub, sid, converter=None)  # made before the converter was stamped
    assert scans.stale(hub) == [sid]
    assert avery.client.get("/v1/scans", headers=avery.h).status_code == 200
    assert len(fake_convert) == 2 and scans.get(hub, sid)["converter"] == scans.CONVERTER
    assert scans.stale(hub) == []
    avery.client.get("/v1/scans", headers=avery.h)
    assert len(fake_convert) == 2
    # Reading one scan, the house or the agent list starts it too (the app polls one scan, not the list).
    scans._update(hub, sid, converter=None)
    avery.client.get(f"/v1/scans/{sid}", headers=avery.h)
    assert len(fake_convert) == 3
    scans._update(hub, sid, converter=None)
    avery.client.get("/v1/scans/house", headers=avery.h)
    assert len(fake_convert) == 4

# -- the whole house --------------------------------------------------------------------------------------------------
def _one_room_scan(tmp_path, phone, name, poly, doors, world, client_id):
    folder = tmp_path / client_id
    write_package(str(folder), [(name, "", room_json(world, poly, doors=doors))], package_id=client_id)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p in sorted(folder.iterdir()):
            z.write(p, f"{client_id}/{p.name}")
    r = _up(phone, buf.getvalue(), scan_id=client_id, name=name)
    assert r.status_code == 200, r.text
    return r.json()["scan"]["id"]


def test_scans_from_different_days_join_into_one_house(hub, people, tmp_path, home_client):
    """Real converter. Two old-style one-room scans (schema 2, each in its own session frame) become one house once
    the entry's door says it leads to the Library; a rescan of a room replaces the older one; deleting a scan takes
    its rooms out."""
    avery = people["phones"]["Avery"]
    empty = avery.client.get("/v1/scans/house", headers=avery.h)
    assert empty.status_code == 200 and empty.json()["house"]["rooms"] == [] and empty.json()["plan_url"] is None
    assert avery.client.get("/v1/scans/house/plan.svg", headers=avery.h).status_code == 404

    entry = _one_room_scan(tmp_path, avery, "Basement Entry", A, [DOOR], World(angle_deg=12, offset=(0.4, 2)),
                           "20261115-090000-entry")
    lib = _one_room_scan(tmp_path, avery, "Library", [(0, 0), (5, 0), (5, 4), (0, 4)], [(3, 0.5, 0.9, "door")],
                         World(angle_deg=-70, offset=(-3, 1)), "20261115-091500-lib")
    whole = avery.client.get("/v1/scans/house", headers=avery.h).json()
    assert {r["name"] for r in whole["house"]["rooms"]} == {"Basement Entry", "Library"}
    assert whole["house"]["scans"] == 2 and whole["plan_url"] == "/v1/scans/house/plan.svg"

    # Say the entry's door goes to the Library: the house joins them through that door.
    got = avery.client.get(f"/v1/scans/{entry}", headers=avery.h).json()["scan"]
    door = next(d for d in got["rooms"][0]["doors"] if d["kind"] == "door")
    r = avery.client.put(f"/v1/scans/{entry}/doors", headers=avery.h, json={"links": [
        {"room_index": 0, "door_id": door["id"], "leads_to": "Library"}]})
    assert r.status_code == 200, r.text
    rooms = {r["name"]: r for r in avery.client.get("/v1/scans/house", headers=avery.h).json()["house"]["rooms"]}
    assert {r["story"] for r in rooms.values()} == {-1}, rooms  # the Library goes down with the basement entry
    assert "door link" in {r["placed_by"] for r in rooms.values()}, rooms
    svg = avery.client.get("/v1/scans/house/plan.svg", headers=avery.h)
    assert svg.status_code == 200 and b"Library" in svg.content and b"Basement Entry" in svg.content

    # A rescan of the Library (a newer scan with the same room name) replaces the old one in the house.
    lib2 = _one_room_scan(tmp_path, avery, "Library", [(0, 0), (5, 0), (5, 4.2), (0, 4.2)], [(3, 0.5, 0.9, "door")],
                          World(angle_deg=30, offset=(2, 2)), "20261223-120000-lib")
    rooms = avery.client.get("/v1/scans/house", headers=avery.h).json()["house"]["rooms"]
    assert [r["scan_id"] for r in rooms if r["name"] == "Library"] == [lib2]

    # The agent login and the admin card see it too; a child doesn't.
    _, key = agentlogins.create(hub.db, "Mac tools")
    hdr = {"authorization": f"Bearer {key}"}
    a = home_client.get("/v1/agent/scans/house", headers=hdr)
    assert a.status_code == 200 and len(a.json()["house"]["rooms"]) == 2
    assert home_client.get("/v1/agent/scans/house/plan.svg", headers=hdr).status_code == 200
    assert "Whole house" in scans.admin_html(hub)
    kid = people["phones"]["Theo"]
    assert kid.client.get("/v1/scans/house", headers=kid.h).status_code == 403

    # Deleting the scans takes their rooms out; with none left there's no plan.
    admin = people["phones"]["Dylan"]
    for sid in (entry, lib, lib2):
        assert admin.client.delete(f"/v1/scans/{sid}", headers=admin.h).status_code == 200
    assert avery.client.get("/v1/scans/house", headers=avery.h).json()["house"]["rooms"] == []
    assert avery.client.get("/v1/scans/house/plan.svg", headers=avery.h).status_code == 404


def test_a_room_placed_by_hand_goes_where_it_was_put(hub, people, tmp_path, home_client):
    """A room with no door to join it by (the basement bath) goes below another, lined up with its left edge, on its
    floor; an agent with scans.layout can do it too, scans.read alone can't; None puts it back."""
    avery = people["phones"]["Avery"]
    _one_room_scan(tmp_path, avery, "Basement Office", A, [DOOR], World(angle_deg=12, offset=(0.4, 2)),
                   "20261115-090000-office")
    _one_room_scan(tmp_path, avery, "Basement Bath", [(0, 0), (2, 0), (2, 1.5), (0, 1.5)], [],
                   World(angle_deg=-70, offset=(-3, 1)), "20261115-091500-bath")
    rooms = {r["name"]: r for r in avery.client.get("/v1/scans/house", headers=avery.h).json()["house"]["rooms"]}
    assert rooms["Basement Bath"]["placed_by"] == "unplaced"

    r = avery.client.put("/v1/scans/house/layout", headers=avery.h,
                         json={"rooms": {"basement bath": {"beside": "Basement office", "side": "below"}}})
    assert r.status_code == 200, r.text
    rooms = {x["name"]: x for x in r.json()["house"]["rooms"]}
    bath = rooms["Basement Bath"]
    assert bath["placed_by"] == "placed by hand" and bath["story"] == rooms["Basement Office"]["story"]
    built = json.loads((scans.house_dir(hub) / "house.json").read_text())
    out = {x["name"]: x["outline"] for x in built["rooms"]}
    ox = [p[0] for p in out["Basement Office"]]
    oz = [p[1] for p in out["Basement Office"]]
    bx = [p[0] for p in out["Basement Bath"]]
    bz = oz2 = [p[1] for p in out["Basement Bath"]]
    assert abs(min(bx) - min(ox)) < 0.05 and abs(min(bz) - (max(oz) + 0.15)) < 0.05, out

    bad = avery.client.put("/v1/scans/house/layout", headers=avery.h,
                           json={"rooms": {"Basement Bath": {"beside": "Office", "side": "beneath"}}})
    assert bad.status_code == 400 and "above, below" in bad.text

    # The biggest room can be put beside a smaller one, and a room can be turned to face the right way.
    r = avery.client.put("/v1/scans/house/layout", headers=avery.h, json={"rooms": {
        "Basement Bath": {"turn": 90},
        "Basement Office": {"beside": "Basement Bath", "side": "left", "align": "end", "turn": 180}}})
    assert r.status_code == 200, r.text
    assert r.json()["layout"]["rooms"]["Basement Bath"] == {"turn": 90}
    built = {x["name"]: x for x in json.loads((scans.house_dir(hub) / "house.json").read_text())["rooms"]}
    bath, office = built["Basement Bath"], built["Basement Office"]
    assert bath["method"] == "root" and office["method"] == "placed by hand"
    assert (bath["placement"]["quarter_turns"], office["placement"]["quarter_turns"]) == (1, 2)
    bx, bz = [p[0] for p in bath["outline"]], [p[1] for p in bath["outline"]]
    assert abs((max(bx) - min(bx)) - (max(oz2) - min(oz2))) < 0.05  # as wide now as it was deep
    ox, oz = [p[0] for p in office["outline"]], [p[1] for p in office["outline"]]
    assert abs(max(ox) - (min(bx) - 0.15)) < 0.05 and abs(max(oz) - max(bz)) < 0.05, built
    bad = avery.client.put("/v1/scans/house/layout", headers=avery.h, json={"rooms": {"Basement Bath": {"story": 9}}})
    assert bad.status_code == 400
    bad = avery.client.put("/v1/scans/house/layout", headers=avery.h, json={"rooms": {"Basement Bath": {"turn": 45}}})
    assert bad.status_code == 400 and "90" in bad.text
    assert avery.client.put("/v1/scans/house/layout", headers=avery.h,
                            json={"rooms": {"Basement Office": None}}).status_code == 200

    _, reader = agentlogins.create(hub.db, "reader", scopes=("scans.read",))
    assert home_client.put("/v1/agent/scans/house/layout", headers={"authorization": f"Bearer {reader}"},
                           json={"rooms": {"Basement Bath": None}}).status_code == 401
    _, placer = agentlogins.create(hub.db, "placer", scopes=("scans.layout",))
    r = home_client.put("/v1/agent/scans/house/layout", headers={"authorization": f"Bearer {placer}"},
                        json={"rooms": {"Basement Bath": None}})
    assert r.status_code == 200 and r.json()["layout"]["rooms"] == {}
    rooms = {x["name"]: x for x in r.json()["house"]["rooms"]}
    assert rooms["Basement Bath"]["placed_by"] == "unplaced"
    kid = people["phones"]["Theo"]
    assert kid.client.put("/v1/scans/house/layout", headers=kid.h, json={"rooms": {}}).status_code == 403


def test_a_garage_apart_from_the_house_with_rooms_over_it(hub, people, tmp_path):
    """The garage stands some metres from the house, and the flat is on the next floor, over it. A bigger room put
    down later doesn't turn the floor round: the room a person turned is still where it starts."""
    avery = people["phones"]["Avery"]
    for i, (name, poly) in enumerate((("Hall", A), ("Garage", [(0, 0), (8, 0), (8, 9), (0, 9)]),
                                      ("Flat", [(0, 0), (6, 0), (6, 7), (0, 7)]),
                                      ("Den", [(0, 0), (5, 0), (5, 6), (0, 6)]))):
        _one_room_scan(tmp_path, avery, name, poly, [], World(angle_deg=0, offset=(i, 0)), f"20261227-09000{i}-x")
    url = "/v1/scans/house/layout"
    r = avery.client.put(url, headers=avery.h, json={"rooms": {
        "Hall": {"turn": 0},
        "Den": {"beside": "Hall", "side": "left"},
        "Garage": {"beside": "Hall", "side": "right", "align": "end", "gap": 8.5},
        "Flat": {"beside": "Garage", "side": "over", "align": "end"}}})
    assert r.status_code == 200, r.text
    assert r.json()["layout"]["rooms"]["Garage"]["gap"] == 8.5
    built = json.loads((scans.house_dir(hub) / "house.json").read_text())
    rooms = {x["name"]: x for x in built["rooms"]}
    box = {n: (min(p[0] for p in x["outline"]), min(p[1] for p in x["outline"]),
               max(p[0] for p in x["outline"]), max(p[1] for p in x["outline"])) for n, x in rooms.items()}
    assert rooms["Hall"]["method"] == "root"
    assert box["Garage"][0] - box["Hall"][2] == pytest.approx(8.65, abs=0.05)
    assert box["Garage"][3] == pytest.approx(box["Hall"][3], abs=0.05)
    assert {n: x["story"] for n, x in rooms.items()} == {"Hall": 0, "Garage": 0, "Den": 0, "Flat": 1}
    assert box["Flat"][2:] == pytest.approx(box["Garage"][2:], abs=0.05)
    assert [st["aligned_by"] for st in built["stories"] if st["level"] == 1] == ["placed by hand"]
    for gap in (-1, 90):
        bad = avery.client.put(url, headers=avery.h, json={"rooms": {
            "Garage": {"beside": "Hall", "side": "right", "gap": gap}}})
        assert bad.status_code == 400 and "gap" in bad.text
    avery.client.put(url, headers=avery.h, json={"rooms": {"Hall": None, "Den": None, "Garage": {"turn": 0}}})
    built = json.loads((scans.house_dir(hub) / "house.json").read_text())
    assert next(x for x in built["rooms"] if x["story"] == 0 and x["method"] == "root")["name"] == "Garage"


def test_a_guessed_name_never_replaces_a_room_somebody_named(hub, monkeypatch, tmp_path):
    """A garage with a fridge in it comes in as "Kitchen", newer than the real one. The real Kitchen stays, and the
    garage's own door leads to the room next door, not to the house's kitchen."""
    def plan(name: str, how: str | None, to: str | None = None) -> dict[str, Any]:
        doors = [{"id": "door_1", "kind": "door", "leads_to": to, "leads_to_source": "scan"}] if to else []
        return {"name": name, "slug": name.lower(), "named_by": how, "openings": doors}

    def saved(sid: str, *found: dict[str, Any]) -> None:
        for p in found:
            d = tmp_path / sid / p["slug"]
            d.mkdir(parents=True, exist_ok=True)
            (d / "plan.json").write_text(json.dumps(p))

    monkeypatch.setattr(scans, "result_dir", lambda h, sid: tmp_path / sid)
    saved("house", plan("Kitchen", "hand"), plan("Hall", "capture"), plan("Bedroom", "contents"))
    saved("garage", plan("Garage", "start", "Kitchen"), plan("Kitchen", "section", "Garage"))
    saved("flat", plan("Bedroom", "section"), plan("Hall", "capture"))
    ready = [{"id": "flat", "name": "Flat"}, {"id": "garage", "name": "Garage"}, {"id": "house", "name": "House"}]
    found = {(p["scan_id"], p["name"]): p for p in scans._gather_plans(hub, ready)}
    assert set(found) == {("house", "Kitchen"), ("garage", "Garage"), ("garage", "Kitchen (Garage)"),
                          ("flat", "Bedroom"), ("flat", "Hall")}  # named again by a person: the newer scan wins
    assert found["garage", "Garage"]["openings"][0]["leads_to"] == "Kitchen (Garage)"
    assert found["garage", "Kitchen (Garage)"]["openings"][0]["leads_to"] == "Garage"


def test_a_floor_given_by_hand_moves_the_whole_scan():
    def plan(name: str, scan: str, **more: Any) -> dict[str, Any]:
        return {"name": name, "slug": name.lower(), "scan_id": scan, "openings": [], **more}

    plans = [plan("Guest Room", "a", story=0), plan("Guest Bath", "a", story=0), plan("Attic", "a", story=1),
             plan("Kitchen", "b", story=0)]
    scans._set_floors(plans, {"guest room": {"story": 1}, "Guest Bath": {"story": 1}, "Kitchen": {"turn": 90}})
    assert [p["story"] for p in plans] == [1, 1, 2, 0]


def test_corrections_by_hand_are_drawn_on_the_house_plan(hub, people, tmp_path, home_client):
    """What a scan missed is drawn on the whole-house plan, in the plan's metres, and turns with its room. A new scan
    of the room sets the corrections aside and says so. A child and a read-only agent can't correct anything."""
    avery = people["phones"]["Avery"]
    _one_room_scan(tmp_path, avery, "Basement Office", A, [DOOR], World(angle_deg=12, offset=(0.4, 2)),
                   "20261115-090000-office")
    url = "/v1/scans/house/fixes"

    def svg():
        return avery.client.get("/v1/scans/house/plan.svg", headers=avery.h).text

    got = avery.client.get(url, headers=avery.h).json()
    assert got["fixes"] == {} and [r["name"] for r in got["rooms"]] == ["Basement Office"]
    room = got["rooms"][0]
    door = next(o for o in room["openings"] if o["kind"] == "door")
    xs, zs = [p[0] for p in room["outline"]], [p[1] for p in room["outline"]]
    x0, x1, z0, z1 = min(xs), max(xs), min(zs), max(zs)
    plain = svg()
    garage = [[x1 + 0.15, z0], [x1 + 4, z0], [x1 + 4, z1], [x1 + 0.15, z1]]
    fix = {"hide": [door["id"]],
           "openings": [{"a": door["a"], "b": door["b"], "leads_to": "Closet", "double": True}],
           "stairs": [{"a": [x0 + 0.5, z0 + 0.3], "b": [x0 + 0.5, z0 + 2.3], "width": 0.8}],
           "items": [{"name": "Desk & chair", "outline": [[x0, z0], [x0 + 1, z0], [x0 + 1, z0 + 1]]},
                     {"name": "Riser", "outline": [[x0, z0], [x0 + 2, z0], [x0 + 2, z0 + 2]], "under": True}],
           "spaces": [{"name": "Garage", "outline": garage}], "label": [x0 + 1, z1 - 0.5], "title": "Office"}
    r = avery.client.put(url, headers=avery.h, json={"rooms": {"basement office": fix}})
    assert r.status_code == 200, r.text
    assert r.json()["house"]["rooms"][0]["corrected"] is True
    drawn = svg()
    for text in ("→ Closet", "Desk &amp; chair", "Riser", "Garage", "not scanned", ">UP<"):
        assert text in drawn and text not in plain, text
    assert drawn.index('fill="#ddd0bd"') < drawn.index('fill="#c9b79c"')  # the riser lies under the rest

    assert ">Office<" in drawn and "Basement Office" not in drawn
    r2 = avery.client.put(url, headers=avery.h, json={"rooms": {"Basement Office": {
        **fix, "openings": [{**fix["openings"][0], "leads_to": "garage"}]}}})
    assert r2.status_code == 200 and "→" not in svg()  # the garage is drawn with its name on it

    def width(s):
        return int(re.search(r'width="(\d+)"', s)[1])
    assert abs(width(drawn) - width(plain) - 4 * 45) <= 1  # room for the garage beside it
    kept = r.json()["fixes"]["Basement Office"]
    for p, want in zip(kept["spaces"][0]["outline"], garage, strict=True):
        assert p == pytest.approx(want, abs=0.002)

    # Turning the room takes the corrections along: the garage is on its other side now.
    assert avery.client.put("/v1/scans/house/layout", headers=avery.h,
                            json={"rooms": {"Basement Office": {"turn": 180}}}).status_code == 200
    turned = avery.client.get(url, headers=avery.h).json()
    room = turned["rooms"][0]
    space = turned["fixes"]["Basement Office"]["spaces"][0]["outline"]
    assert max(p[0] for p in space) < min(p[0] for p in room["outline"])

    # A wall the scan missed on a side drawn open: closed, in the plan's own metres, and only on a real side.
    plan = {"name": "Den", "openings": [], "objects": [],
            "walls": [{"id": "wall_1", "a": [0, 0], "b": [3, 0], "open": True},
                      {"id": "wall_2", "a": [3, 0], "b": [3, 3], "open": True}]}
    shut = {"walls": [{"a": [0.2, 0.1], "b": [2.8, 0.1]}], "openings": [{"kind": "door", "a": [1, 0], "b": [1.8, 0]}]}
    fixed = roomkit_fixes.apply(plan, shut, {})
    assert [w["open"] for w in fixed["walls"]] == [False, True] and fixed["openings"][0]["wall"] == "wall_1"
    assert plan["walls"][0]["open"] is True
    side = {"walls": [{"a": [x0, z0], "b": [x1, z0]}]}
    assert avery.client.put(url, headers=avery.h, json={"rooms": {"Basement Office": side}}).status_code == 400
    assert roomkit_fixes.moved(shut, lambda q: (q[0] + 1, q[1]))["walls"] == [{"a": [1.2, 0.1], "b": [3.8, 0.1]}]

    # Mistakes are refused with a reason, and nothing changes.
    far = {"openings": [{"a": [x1 + 9, z1 + 9], "b": [x1 + 10, z1 + 9]}]}
    for bad, word in ((far, "walls"), ({"hide": ["sofa_9"]}, "sofa_9"), ({"label": [9999, 0]}, "metres"),
                      ({"stairs": [{"a": [0, 0], "b": [0, 0.6], "width": 1}]}, "stairs")):
        r = avery.client.put(url, headers=avery.h, json={"rooms": {"Basement Office": bad}})
        assert r.status_code == 400 and word in r.text, r.text
    assert avery.client.put(url, headers=avery.h, json={"rooms": {"Attic": {}}}).status_code == 400
    assert "Garage" in svg()

    kid = people["phones"]["Theo"]
    assert kid.client.get(url, headers=kid.h).status_code == 403
    assert kid.client.put(url, headers=kid.h, json={"rooms": {}}).status_code == 403
    _, reader = agentlogins.create(hub.db, "reader", scopes=("scans.read",))
    _, placer = agentlogins.create(hub.db, "placer", scopes=("scans.layout",))
    agent = "/v1/agent/scans/house/fixes"
    read = {"authorization": f"Bearer {reader}"}
    assert "Basement Office" in home_client.get(agent, headers=read).json()["fixes"]
    assert home_client.put(agent, headers=read, json={"rooms": {"Basement Office": None}}).status_code == 401

    # Scanned again: the old corrections may not fit, so they are set aside and the plan says so.
    _one_room_scan(tmp_path, avery, "Basement Office", A, [DOOR], World(angle_deg=30, offset=(1, 1)),
                   "20261223-120000-office")
    whole = avery.client.get("/v1/scans/house", headers=avery.h).json()["house"]
    assert whole["rooms"][0]["corrected"] is False and any("set aside" in n for n in whole["notes"]), whole
    assert "Garage" not in svg()
    r = home_client.put(agent, headers={"authorization": f"Bearer {placer}"}, json={"rooms": {"Basement Office": None}})
    assert r.status_code == 200 and r.json()["fixes"] == {} and r.json()["house"]["notes"] == []
