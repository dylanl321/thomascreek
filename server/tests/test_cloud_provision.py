"""TCTV provisioning server (cloud/provision/provision.py): the TVs' signed ask and the admin page."""

from __future__ import annotations

import base64
import importlib.util
import re
import sys
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

_PATH = Path(__file__).resolve().parents[2] / "cloud" / "provision" / "provision.py"
_spec = importlib.util.spec_from_file_location("cloud_provision", _PATH)
assert _spec and _spec.loader
prov = importlib.util.module_from_spec(_spec)
sys.modules["cloud_provision"] = prov
_spec.loader.exec_module(prov)

MAC = "mac:00:04:4b:a5:12:7f"
PW = "admin-test-password"


class Tv:
    def __init__(self, device_id: str = MAC):
        self.id = device_id
        self.key = ec.generate_private_key(ec.SECP256R1())
        der = self.key.public_key().public_bytes(serialization.Encoding.DER,
                                                 serialization.PublicFormat.SubjectPublicKeyInfo)
        self.pub = base64.b64encode(der).decode()
        self.n = 0

    def body(self, ts: int | None = None) -> dict:
        self.n += 1
        ts = ts if ts is not None else int(time.time()) - self.n  # a fresh signature every call
        sig = self.key.sign(prov.proof(self.id, ts).encode(), ec.ECDSA(hashes.SHA256()))
        return {"device_id": self.id, "name": "Den TV", "model": "SHIELD", "app_version": "1.4.1-tctv.1",
                "public_key": self.pub, "ts": ts, "signature": base64.b64encode(sig).decode()}


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    return TestClient(prov.create_app(tmp_path, PW, trust_proxy=False, max_waiting=3), base_url="https://testserver")


def admin(c: TestClient) -> str:
    r = c.post("/admin/login", data={"password": PW}, follow_redirects=False)
    assert r.status_code == 303
    page = c.get("/admin").text
    m = re.search(r"name=t value=([0-9a-f]+)", page)
    assert m
    return m.group(1)


def test_codes_and_addresses_match_the_tv():
    # Same values as tc-shared ProvisionTest.kt in the TV repository.
    assert prov.code_for("mac:00:04:4b:a5:12:7f") == "Z1R-4QY"
    assert prov.code_for("aid:9774d56d682e549c") == "90T-23D"
    assert prov.normalize_device_id("00-04-4B-A5-12-7F") == MAC
    assert prov.normalize_device_id("MAC:00044ba5127f") == MAC
    assert prov.normalize_device_id("02:00:00:00:00:00") is None
    assert prov.normalize_device_id("aid:9774D56D682E549C") == "aid:9774d56d682e549c"
    assert prov.normalize_device_id("aid:xyz") is None


def test_a_new_tv_waits_with_its_code_then_loads_what_the_admin_gave_it(client: TestClient):
    tv = Tv()
    r = client.post("/v1/device", json=tv.body())
    assert r.status_code == 200 and r.json()["status"] == "waiting"
    assert r.json()["code"] == "Z1R-4QY" and "Z1R-4QY" in r.json()["message"]
    t = admin(client)
    assert "Z1R-4QY" in client.get("/admin").text
    client.post("/admin/playlist/new", data={"t": t, "name": "Main", "type": "xtream", "server": "http://iptv.example:8080/",
                                             "username": "u1", "password": "secret-pw",
                                             "servers": "http://backup.example\nnot-a-url", "epg_url": "https://g.example/x.xml"})
    client.post("/admin/playlist/new", data={"t": t, "name": "Extra", "type": "m3u", "url": "https://lists.example/a.m3u"})
    page = client.get("/admin").text
    assert "secret-pw" not in page and "lists.example/a.m3u" not in page  # never shown again
    client.post("/admin/device/1",
                data={"t": t, "label": "Grandma", "enabled": "1", "playlist": ["1", "2"], "main": "1"})
    r = client.post("/v1/device", json=tv.body())
    j = r.json()
    assert j["status"] == "ready" and j["label"] == "Grandma" and j["epg_url"] == "https://g.example/x.xml"
    main, extra = j["playlists"]
    assert main == {"type": "xtream", "name": "Main", "main": True, "server": "http://iptv.example:8080",
                    "username": "u1", "password": "secret-pw",
                    "servers": ["http://iptv.example:8080", "http://backup.example"]}
    assert extra == {"type": "m3u", "name": "Extra", "main": False, "url": "https://lists.example/a.m3u"}
    assert r.headers["cache-control"] == "no-store"


def test_saving_a_playlist_with_an_empty_password_keeps_the_old_one(client: TestClient):
    t = admin(client)
    client.post("/admin/playlist/new", data={"t": t, "name": "Main", "type": "xtream", "server": "http://a.example",
                                             "username": "u", "password": "keep-me"})
    client.post("/admin/playlist/1", data={"t": t, "name": "Main 2", "type": "xtream", "server": "http://a.example",
                                           "username": "u", "password": ""})
    tv = Tv()
    client.post("/admin/device/new", data={"t": t, "device_id": "00:04:4B:A5:12:7F", "label": "Den"})
    client.post("/admin/device/1", data={"t": t, "label": "Den", "enabled": "1", "playlist": "1"})
    j = client.post("/v1/device", json=tv.body()).json()
    assert j["playlists"][0]["password"] == "keep-me" and j["playlists"][0]["name"] == "Main 2"
    assert j["playlists"][0]["main"] is True


def test_the_first_key_holds_the_id_until_the_admin_resets_it(client: TestClient):
    tv, thief = Tv(), Tv()
    assert client.post("/v1/device", json=tv.body()).status_code == 200
    r = client.post("/v1/device", json=thief.body())
    assert r.status_code == 403 and r.json()["status"] == "refused"
    t = admin(client)
    client.post("/admin/device/1/reset", data={"t": t})
    assert client.post("/v1/device", json=thief.body()).status_code == 200
    assert client.post("/v1/device", json=tv.body()).status_code == 403


def test_bad_signatures_old_clocks_and_replays_are_refused(client: TestClient):
    tv = Tv()
    body = tv.body()
    assert client.post("/v1/device", json={**body, "signature": Tv().body()["signature"]}).status_code == 400
    assert client.post("/v1/device", json={**body, "device_id": "mac:00:04:4b:a5:12:70"}).status_code == 400
    late = client.post("/v1/device", json=tv.body(ts=int(time.time()) - 3600))
    assert late.json()["message"].startswith("This TV's clock")
    assert client.post("/v1/device", json=body).status_code == 200
    assert client.post("/v1/device", json=body).status_code == 400  # the same signature twice
    junk = client.post("/v1/device", content=b"not json", headers={"content-type": "application/json"})
    assert junk.status_code == 400


def test_a_switched_off_tv_hears_off_and_unknown_tvs_are_capped(client: TestClient):
    tv = Tv()
    client.post("/v1/device", json=tv.body())
    t = admin(client)
    client.post("/admin/device/1", data={"t": t, "label": "x"})  # no "enabled" box: off
    assert client.post("/v1/device", json=tv.body()).json()["status"] == "off"
    for i in range(2):
        assert client.post("/v1/device", json=Tv(f"aid:00000000000{i}").body()).status_code == 200
    assert client.post("/v1/device", json=Tv("aid:0000000000099").body()).status_code == 429


def test_the_admin_page_needs_the_password_and_its_form_token(client: TestClient):
    assert "Password" in client.get("/admin").text
    r = client.post("/admin/login", data={"password": "wrong"}, follow_redirects=False)
    assert r.status_code == 200 and "not right" in r.text
    client.post("/admin/device/new", data={"t": "forged", "device_id": "00:04:4b:a5:12:7f"})
    t = admin(client)
    assert "00:04:4B:A5:12:7F" not in client.get("/admin").text
    r = client.post("/admin/device/new", data={"t": t, "device_id": "00:04:4b:a5:12:7f", "label": "<b>x</b>"})
    assert "00:04:4B:A5:12:7F" in r.text and "<b>x</b>" not in r.text and "&lt;b&gt;x&lt;/b&gt;" in r.text
    for _ in range(4):
        client.post("/admin/login", data={"password": "wrong"})
    assert "Too many tries" in client.post("/admin/login", data={"password": PW}).text


def test_without_an_admin_password_the_page_says_how_to_set_it(tmp_path: Path):
    c = TestClient(prov.create_app(tmp_path, "", trust_proxy=False))
    assert "ADMIN_PASSWORD" in c.get("/admin").text
    assert c.get("/health").json()["ok"] is True
