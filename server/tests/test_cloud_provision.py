"""TCTV provisioning server (cloud/provision/provision.py): the TVs' signed ask and the admin page."""

from __future__ import annotations

import base64
import hashlib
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
sys.path.insert(0, str(_PATH.parent))
try:
    _spec.loader.exec_module(prov)
finally:
    sys.path.remove(str(_PATH.parent))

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


def test_a_discovered_tv_can_report_a_card_address_without_changing_its_identity(client: TestClient):
    tv = Tv("aid:9774d56d682e549c")
    r = client.post("/v1/device", json={**tv.body(), "mac": "00-04-4B-A5-12-7F",
                                        "model": "Onn 4K", "version_code": 640})
    assert r.status_code == 200 and r.json()["status"] == "waiting"
    assert r.json()["code"] == "90T-23D"  # the signed id is still the system id, not the reported address
    assert "playlists" not in r.json()
    admin(client)
    page = client.get("/admin").text
    assert "90T-23D" in page
    assert "00:04:4B:A5:12:7F" in page  # shown even though the id is aid:...
    assert "address hidden by the TV" not in page
    assert "Onn 4K" in page
    # A later ask repeats the report and updates the same device rather than making another one.
    client.post("/v1/device", json={**tv.body(), "mac": "00:04:4b:a5:12:7f", "model": "Onn 4K Pro"})
    page = client.get("/admin").text
    assert page.count("90T-23D") == 1 and "Onn 4K Pro" in page
    # The optional field is untrusted metadata: a malformed report must not fail the call or erase a good address.
    r = client.post("/v1/device", json={**tv.body(), "mac": {"unexpected": "shape"}, "model": "Onn 4K Pro"})
    assert r.status_code == 200
    assert "00:04:4B:A5:12:7F" in client.get("/admin").text


def test_a_waiting_tv_has_an_explicit_adopt_action(client: TestClient):
    tv = Tv()
    client.post("/v1/device", json=tv.body())
    t = admin(client)
    page = client.get("/admin").text
    assert "Adopt &amp; save" in page
    # Adoption is a real admin action, not a response to the TV's first unsigned hello.
    client.post("/admin/playlist/new", data={"t": t, "name": "Den", "type": "m3u",
                                             "url": "https://lists.example/den.m3u"})
    client.post("/admin/device/1", data={"t": t, "label": "Den TV", "enabled": "1", "playlist": "1"})
    page = client.get("/admin").text
    assert "Adopt &amp; save" not in page and "ready" in page
    assert client.post("/v1/device", json=tv.body()).json()["status"] == "ready"


def test_a_playlist_added_from_a_tv_is_assigned_only_to_that_tv(client: TestClient):
    first, second = Tv("mac:00:04:4b:a5:12:71"), Tv("mac:00:04:4b:a5:12:72")
    assert client.post("/v1/device", json=first.body()).json()["status"] == "waiting"
    assert client.post("/v1/device", json=second.body()).json()["status"] == "waiting"
    t = admin(client)
    page = client.get("/admin").text
    assert "Playlists for this TV" in page
    assert "Add a playlist to this TV" in page
    assert "per TV, not shared with Home" in page
    # The add form lives in a TV's card and carries that TV's id; creating the playlist assigns it there.
    assert "name=device value=1" in page
    client.post("/admin/playlist/new", data={
        "t": t, "device": "1", "main": "1", "name": "Den only", "type": "m3u",
        "url": "https://lists.example/den-only.m3u"})
    got = client.post("/v1/device", json=first.body()).json()
    assert got["status"] == "ready"
    assert got["playlists"] == [{"type": "m3u", "name": "Den only", "main": True,
                                 "url": "https://lists.example/den-only.m3u"}]
    other = client.post("/v1/device", json=second.body()).json()
    assert other["status"] == "waiting" and "playlists" not in other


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


def test_panel_new_m3u_turns_the_returned_address_into_an_xtream_login(monkeypatch):
    seen = {}

    def fake_get(base_url, api_key, **params):
        seen.update(base_url=base_url, api_key=api_key, **params)
        return [{"status": "true", "user_id": "5000", "message": "Add M3U successful",
                 "url": "https://streams.example/get.php?username=paneluser&password=p%40ss%2Bword"
                        "&type=m3u_plus&output=ts"}]

    monkeypatch.setattr(prov.panel_api, "api_get", fake_get)
    got = prov.panel_api.new_m3u("https://panel.example/api.php", "panel-key", "12", "all", "Den TV")
    assert (got.server, got.username, got.password) == ("https://streams.example", "paneluser", "p@ss+word")
    assert seen == {"base_url": "https://panel.example/api.php", "api_key": "panel-key",
                    "action": "new", "type": "m3u", "sub": "12", "pack": "all", "note": "Den TV"}


@pytest.mark.parametrize("payload", [
    [{"status": "false", "message": "bad panel-key secret-pw"}],
    [{"status": "true", "url": "https://streams.example/get.php?username=u"}],
    {"not": "the documented response"},
])
def test_panel_bad_answers_do_not_leak_the_key_or_credentials(monkeypatch, payload):
    monkeypatch.setattr(prov.panel_api, "api_get", lambda *a, **k: payload)
    with pytest.raises(prov.panel_api.PanelError) as bad:
        prov.panel_api.new_m3u("https://panel.example/api.php", "panel-key", "12", "all", "")
    assert "panel-key" not in str(bad.value) and "secret-pw" not in str(bad.value)


def test_admin_can_pull_a_panel_login_and_assign_it_to_a_tv(tmp_path: Path, monkeypatch):
    calls = []

    def fake_new(base_url, api_key, sub, package, note):
        calls.append((base_url, api_key, sub, package, note))
        return prov.panel_api.Login(server="https://streams.example", username="paneluser",
                                    password="panel-password", user_id="5000")

    monkeypatch.setattr(prov.panel_api, "new_m3u", fake_new)
    c = TestClient(prov.create_app(tmp_path / "s", PW, trust_proxy=False,
                                   panel_api_url="https://panel.example/api.php", panel_api_key="panel-key"),
                   base_url="https://testserver")
    tv = Tv("aid:9774d56d682e549c")
    assert c.post("/v1/device", json=tv.body()).json()["status"] == "waiting"
    # A forged form must not spend panel credit or create a playlist.
    c.post("/admin/panel/new", data={"t": "forged", "device": "1", "sub": "12", "pack": "all"})
    assert calls == []
    t = admin(c)
    page = c.get("/admin").text
    assert "Activation panel" in page and "panel-key" not in page
    # Assigning a newly discovered TV is also its adoption, so it takes an explicit tick.
    r = c.post("/admin/panel/new", data={"t": t, "name": "Panel Den", "sub": "12", "pack": "all",
                                         "note": "Den", "device": "1", "main": "1"}, follow_redirects=True)
    assert "Adopt the waiting TV" in r.text and calls == []
    r = c.post("/admin/panel/new", data={"t": t, "name": "Panel Den", "sub": "12", "pack": "all",
                                         "note": "Den", "device": "1", "main": "1", "adopt": "1"},
                follow_redirects=False)
    assert r.status_code == 303
    assert calls == [("https://panel.example/api.php", "panel-key", "12", "all", "Den")]
    page = c.get("/admin").text
    assert "Panel Den" in page and "panel-password" not in page and "panel-key" not in page
    j = c.post("/v1/device", json=tv.body()).json()
    assert j["status"] == "ready" and j["playlists"] == [
        {"type": "xtream", "name": "Panel Den", "main": True, "server": "https://streams.example",
         "username": "paneluser", "password": "panel-password"}]


def test_panel_checks_are_read_only_and_bad_tv_choices_spend_nothing(tmp_path: Path, monkeypatch):
    calls = []
    monkeypatch.setattr(prov.panel_api, "reseller_info", lambda base, key: calls.append((base, key)))
    off = TestClient(prov.create_app(tmp_path / "off", PW, trust_proxy=False), base_url="https://testserver")
    t = admin(off)
    assert "PANEL_API_URL" in off.get("/admin").text
    off.post("/admin/panel/check", data={"t": t})
    assert calls == []

    c = TestClient(prov.create_app(tmp_path / "on", PW, trust_proxy=False,
                                   panel_api_url="https://panel.example/api.php", panel_api_key="panel-key"),
                   base_url="https://testserver")
    t = admin(c)
    c.post("/admin/panel/check", data={"t": t})
    assert calls == [("https://panel.example/api.php", "panel-key")]

    spent = []
    monkeypatch.setattr(prov.panel_api, "new_m3u", lambda *a: spent.append(a))
    for device in ("999", "not-a-tv", "9" * 5000):
        c.post("/admin/panel/new", data={"t": t, "device": device, "sub": "12", "pack": "all"})
    assert spent == []  # a missing TV is rejected before any credit-consuming request


def test_panel_request_address_requires_https_and_replaces_an_old_key():
    with pytest.raises(prov.panel_api.PanelError):
        prov.panel_api.api_get("http://panel.example/api.php", "panel-key", action="reseller_info")
    url = prov.panel_api._endpoint("https://panel.example/api.php?api_key=old&fixed=1", "panel-key",
                                   {"action": "reseller_info"})
    assert "api_key=old" not in url and "fixed=1" in url and "api_key=panel-key" in url


def test_a_new_key_for_a_known_id_waits_until_the_admin_accepts_it(client: TestClient):
    t = admin(client)
    client.post("/admin/playlist/new", data={"t": t, "name": "Main", "type": "xtream", "server": "http://a.example",
                                             "username": "u", "password": "secret-pw"})
    tv, again = Tv(), Tv()
    assert client.post("/v1/device", json=tv.body()).status_code == 200
    client.post("/admin/device/1", data={"t": t, "label": "Den", "enabled": "1", "playlist": "1"})
    assert client.post("/v1/device", json=tv.body()).json()["status"] == "ready"
    # Reinstalled (or someone who knows the address): a new key waits, without the lists.
    r = client.post("/v1/device", json=again.body())
    assert r.status_code == 200 and r.json()["status"] == "waiting" and "playlists" not in r.json()
    assert "secret-pw" not in r.text and "installed again" in r.json()["message"]
    assert client.post("/v1/device", json=tv.body()).json()["status"] == "ready"
    page = client.get("/admin").text
    assert "Accept new key" in page and "new key" in page
    client.post("/admin/device/1/accept", data={"t": t})
    assert client.post("/v1/device", json=again.body()).json()["status"] == "ready"
    assert client.post("/v1/device", json=tv.body()).json()["status"] == "waiting"
    assert "Accept new key" in client.get("/admin").text
    # Reset forgets both keys: the next TV to ask keeps the id.
    client.post("/admin/device/1/reset", data={"t": t})
    assert "Accept new key" not in client.get("/admin").text
    assert client.post("/v1/device", json=tv.body()).json()["status"] == "ready"
    assert client.post("/v1/device", json=again.body()).json()["status"] == "waiting"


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


# ---------------------------------------------------------------- apps, updates, launcher

def _axml(package: str, code: int, name: str) -> bytes:
    """A compiled AndroidManifest.xml with just <manifest package versionCode versionName> (UTF-16 strings)."""
    import struct

    strings = ["versionCode", "versionName", "package", "manifest", name, package]
    offs, blob = [], b""
    for t in strings:
        offs.append(len(blob))
        blob += struct.pack("<H", len(t)) + t.encode("utf-16-le") + b"\0\0"
    blob += b"\0" * (-len(blob) % 4)
    header = 28
    pool_size = header + 4 * len(strings) + len(blob)
    pool = struct.pack("<HHIIIIII", 0x0001, header, pool_size, len(strings), 0, 0, header + 4 * len(strings), 0)
    pool += b"".join(struct.pack("<I", o) for o in offs) + blob
    resmap = struct.pack("<HHI", 0x0180, 8, 16) + struct.pack("<II", 0x0101021B, 0x0101021C)
    none = 0xFFFFFFFF
    attrs = (struct.pack("<IIIHBBI", none, 0, none, 8, 0, 0x10, code)       # versionCode (int)
             + struct.pack("<IIIHBBI", none, 1, 4, 8, 0, 0x03, 4)           # versionName (string)
             + struct.pack("<IIIHBBI", none, 2, 5, 8, 0, 0x03, 5))          # package (string)
    elem_body = struct.pack("<IIIIHHHHHH", 1, none, none, 3, 20, 20, 3, 0, 0, 0)
    elem = struct.pack("<HHI", 0x0102, 16, 8 + len(elem_body) + len(attrs)) + elem_body + attrs
    body = pool + resmap + elem
    return struct.pack("<HHI", 0x0003, 8, 8 + len(body)) + body


def _apk(tmp: Path, package: str, code: int, name: str = "1.0") -> Path:
    import zipfile

    path = tmp / f"{package}-{code}.apk"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("AndroidManifest.xml", _axml(package, code, name))
        z.writestr("classes.dex", b"dex\n" + bytes(range(256)))
    return path


def test_the_apk_reader_finds_package_and_version(tmp_path: Path):
    got = prov.apk_info(_apk(tmp_path, "me.dlewis.tctv", 640, "1.4.1-tctv.40"))
    assert got == ("me.dlewis.tctv", 640, "1.4.1-tctv.40")
    junk = tmp_path / "junk.apk"
    junk.write_bytes(b"not a zip")
    assert prov.apk_info(junk) is None
    assert prov.manifest_info(b"\x03\x00\x08\x00garbage") is None


def test_uploads_become_updates_installs_and_a_launcher(tmp_path: Path):
    c = TestClient(prov.create_app(tmp_path / "s", PW, trust_proxy=False, release_token="rt"),
                   base_url="https://testserver")
    tv = Tv()
    c.post("/v1/device", json={**tv.body(), "version_code": 639})
    t = admin(c)
    with _apk(tmp_path, "me.dlewis.tctv", 640, "1.4.1-tctv.40").open("rb") as f:
        r = c.post("/admin/apk", data={"t": t}, files={"file": ("tctv.apk", f, "application/octet-stream")})
    assert "version 640" in r.text
    # Waiting TVs get the update too; nothing else yet.
    j = c.post("/v1/device", json={**tv.body(), "version_code": 639}).json()
    assert j["status"] == "waiting" and j["update"]["version_code"] == 640 and "launcher" not in j
    sha = j["update"]["sha256"]
    assert j["update"]["url"] == f"https://testserver/apk/{sha}.apk"
    got = c.get(f"/apk/{sha}.apk")
    assert got.status_code == 200 and hashlib.sha256(got.content).hexdigest() == sha
    assert c.get("/apk/" + "0" * 64 + ".apk").status_code == 404 and c.get("/apk/../provision.db").status_code == 404
    # The release script uploads another app; the admin ticks it, a launcher and a tile.
    with _apk(tmp_path, "com.plexapp.android", 9).open("rb") as f:
        assert c.post("/v1/release", files={"file": ("p.apk", f)}).status_code == 401
        f.seek(0)
        rel = c.post("/v1/release", files={"file": ("p.apk", f)}, headers={"Authorization": "Bearer rt"})
    assert rel.json()["package"] == "com.plexapp.android"
    c.post("/v1/device", json={**tv.body(), "version_code": 640,
                               "installed": [{"package": "com.netflix.ninja", "label": "Netflix"}, {"package": "bad"}]})
    page = c.get("/admin").text
    assert "Netflix" in page and "Plex" not in page.split("Apps</h2>")[0].split("Install these apps")[0]
    c.post("/admin/device/1", data={"t": t, "label": "Den", "enabled": "1", "install": ["com.plexapp.android", "x.y"],
                                    "launcher_on": "1", "tile": ["com.netflix.ninja", "not valid"]})
    j = c.post("/v1/device", json={**tv.body(), "version_code": 640}).json()
    assert j["status"] == "ready" and j["playlists"] == [] and "update" not in j  # already on 640
    assert [a["package"] for a in j["apps"]] == ["com.plexapp.android"]
    assert j["launcher"] == {"on": True, "guard": False, "apps": ["com.netflix.ninja"]}
    # Held back: no update even when behind.
    c.post("/admin/device/1", data={"t": t, "label": "Den", "enabled": "1", "hold_updates": "1"})
    assert "update" not in c.post("/v1/device", json={**tv.body(), "version_code": 1}).json()


def test_uploads_that_are_not_apps_are_refused(tmp_path: Path):
    c = TestClient(prov.create_app(tmp_path / "s", PW, trust_proxy=False), base_url="https://testserver")
    t = admin(c)
    r = c.post("/admin/apk", data={"t": t}, files={"file": ("x.apk", b"hello", "application/octet-stream")})
    assert "not an Android app" in r.text
    assert list((tmp_path / "s" / "apks").iterdir()) == []
