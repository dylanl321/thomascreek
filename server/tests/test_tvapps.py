"""An agent puts another app on an Android TV through the hub (hub/tvapps.py, docs/tv-apps.md, Dec 27 2026)."""

from __future__ import annotations

import io
import json
import struct
import time
import zipfile

import pytest

from hub import agentlogins, apkinfo
from hub.tvapp import Adb, AdbResult
from hub.tvfleet import KV_KILL

from tests.test_tv_api import TV_ID, Key
from tests.test_tv_downloads import _sign_in
from tests.test_tvapp import CERT_A, make_apk

URL = "/v1/agent/tv-apps"
PAGE = "/admin/devices/apps"
PKG = "me.example.workshop"


def manifest(package=PKG, code=1, name="1.0", permissions=("android.permission.INTERNET",), utf8=False) -> bytes:
    """A compiled AndroidManifest.xml with what the hub reads."""
    words = ["versionCode", "versionName", "name", "package", "manifest", "uses-permission", package, name,
             *permissions]
    data, offs = b"", []
    for w in words:
        offs.append(len(data))
        raw = w.encode() if utf8 else w.encode("utf-16-le")
        data += (bytes([len(w), len(raw)]) + raw + b"\0") if utf8 else struct.pack("<H", len(w)) + raw + b"\0\0"
    data += bytes(-len(data) % 4)
    start = 28 + 4 * len(words)
    pool = struct.pack("<HHIIIIII", 1, 28, start + len(data), len(words), 0, 0x100 if utf8 else 0, start, 0)
    pool += struct.pack(f"<{len(words)}I", *offs) + data
    ids = struct.pack("<HHI3I", 0x0180, 8, 20, 0x0101021B, 0x0101021C, 0x01010003)

    def tag(label, attrs):
        body = struct.pack("<IIHHHHHH", 0xFFFFFFFF, words.index(label), 20, 20, len(attrs), 0, 0, 0)
        for key, kind, value in attrs:
            raw = value if kind == 3 else 0xFFFFFFFF
            body += struct.pack("<IIIHBBI", 0xFFFFFFFF, words.index(key), raw, 8, 0, kind, value)
        return struct.pack("<HHIII", 0x0102, 16, 16 + len(body), 1, 0xFFFFFFFF) + body

    body = pool + ids + tag("manifest", [("versionCode", 0x10, code), ("versionName", 3, 7), ("package", 3, 6)])
    for i in range(len(permissions)):
        body += tag("uses-permission", [("name", 3, 8 + i)])
    return struct.pack("<HHI", 3, 8, 8 + len(body)) + body


def app(package=PKG, code=1, name="1.0", cert=CERT_A) -> bytes:
    """A signed APK (tests.test_tvapp.make_apk) carrying a real manifest."""
    real, writestr = manifest(package, code, name), zipfile.ZipFile.writestr

    def swap(self, path, data, *a, **k):
        return writestr(self, path, real if path == "AndroidManifest.xml" else data, *a, **k)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(zipfile.ZipFile, "writestr", swap)
        return make_apk(cert)


def _bytes(path) -> bytes:
    with open(path, "rb") as f:
        return f.read()


class Box(Adb):
    """A TV answering adb: it keeps what is installed and what is open."""

    def __init__(self, home):
        super().__init__(home, runner=self._answer)
        self.online, self.refuse = True, ""
        self.has: dict[str, int] = {}
        self.open: str | None = None
        self.sent: list[str] = []

    @property
    def available(self) -> bool:
        return True

    async def _answer(self, args, _timeout):
        if args[0] == "connect":
            return AdbResult(0, f"connected to {args[1]}" if self.online else "failed to connect")
        if args[0] != "-s":
            return AdbResult(0, "")
        what = args[2:]
        if what[0] == "get-state":
            return AdbResult(0 if self.online else 1, "device" if self.online else "error: not found")
        if what[0] == "install":
            self.sent.append(what[-1])
            if self.refuse:
                return AdbResult(1, self.refuse)
            info = apkinfo.read(_bytes(what[-1]))
            self.has[info.package], self.open = info.version_code, None
            return AdbResult(0, "Success")
        if what[0] == "uninstall":
            self.has.pop(what[1], None)
            return AdbResult(0, "Success")
        if what[:3] == ["shell", "dumpsys", "package"]:
            return AdbResult(0, f"versionCode={self.has[what[3]]} minSdk=21" if what[3] in self.has else "")
        if what[:3] == ["shell", "dumpsys", "activity"]:
            return AdbResult(0, f"mFocusedApp=ActivityRecord{{1 u0 {self.open}/.Main}}" if self.open else "")
        if what[:2] == ["shell", "monkey"]:
            self.open = what[3]
        return AdbResult(0, "")


@pytest.fixture
def tv(hub, home_client, people):
    box = Box(hub.tv_app.dir)
    hub.tv_app.adb = box
    home_client.post("/v1/tv/enroll", json={"install_id": TV_ID, "name": "Workshop TV", "model": "onn 4K",
                                           "public_key": Key().pub})
    hub.tv_app.set_tv(TV_ID, status="approved")
    return box


@pytest.fixture
def login(hub):
    _, key = agentlogins.create(hub.db, "workshop", scopes=("tv.apps",))
    return {"authorization": f"Bearer {key}"}


def _send(client, login, data, **params):
    return client.post(URL, headers=login, params={"tv": "workshop tv", "name": "Workshop", **params}, content=data)


def _settled(client, login, state, seconds=5.0):
    end = time.time() + seconds
    while True:
        row = client.get(URL, headers=login).json()["apps"][0]
        if row["state"] == state or time.time() > end:
            assert row["state"] == state, row
            return row
        time.sleep(0.02)


def test_the_manifest_is_read_in_both_string_encodings():
    for utf8 in (False, True):
        with zipfile.ZipFile(buf := io.BytesIO(), "w") as z:
            z.writestr("AndroidManifest.xml", manifest(code=7, name="1.7", utf8=utf8))
        info = apkinfo.read(buf.getvalue())
        assert (info.package, info.version_code, info.version_name) == (PKG, 7, "1.7")
        assert info.permissions == ("android.permission.INTERNET",)


def test_a_damaged_manifest_is_only_ever_a_valueerror():
    good = manifest()
    for cut in range(0, len(good), 3):
        for raw in (good[:cut], good[:cut] + b"\xff\xff\xff\xff" + good[cut + 4:]):
            with zipfile.ZipFile(buf := io.BytesIO(), "w") as z:
                z.writestr("AndroidManifest.xml", raw)
            try:
                apkinfo.read(buf.getvalue())
            except ValueError:
                pass


def test_an_agent_puts_an_app_on_a_tv_and_updates_it_without_asking(hub, home_client, tv, login):
    seen = home_client.get(URL, headers=login).json()
    assert [t["name"] for t in seen["tvs"]] == ["Workshop TV"] and seen["apps"] == []
    r = _send(home_client, login, app())
    assert r.status_code == 202 and r.json()["app"]["state"] == "queued", r.text
    row = _settled(home_client, login, "installed")
    assert tv.has == {PKG: 1} and row["installed"]["version_name"] == "1.0" and row["name"] == "Workshop"
    assert hub.tv_apps.packages_on(TV_ID) == [PKG]
    assert _send(home_client, login, app(code=2, name="1.1")).status_code == 202
    end = time.time() + 5
    while tv.has[PKG] != 2 and time.time() < end:
        time.sleep(0.02)
    assert _settled(home_client, login, "installed")["installed"]["version_code"] == 2
    old = _send(home_client, login, app(code=1))
    assert old.status_code == 409 and old.json()["error"] == "older"
    log = [dict(e) for e in hub.db.execute("SELECT * FROM activity").fetchall()]
    entry = next(e for e in log if e["action"] == "agent.tv_app")
    assert entry["source"] == "agent" and json.loads(entry["params"])["agent"] == "workshop"
    assert any(e["action"] == "tvapps.install" and e["outcome"] == "ok" for e in log)
    assert not list(hub.tv_apps.dir.glob("*.part"))


def test_who_may_send_and_what_is_turned_away(hub, home_client, away_client, tv, login):
    assert away_client.get(URL, headers=login).status_code == 403
    _, reader = agentlogins.create(hub.db, "reader", scopes=("admin.read",))
    assert _send(home_client, {"authorization": f"Bearer {reader}"}, app()).status_code == 401
    assert home_client.post(URL, headers=login, params={"tv": "Attic"}, content=app()).status_code == 404

    def code(data, **params):
        r = _send(home_client, login, data, **params)
        return r.status_code, r.json()["error"]

    assert code(b"not an app") == (400, "bad_apk")
    assert code(make_apk(CERT_A)) == (400, "bad_apk")  # signed, but no readable manifest
    assert code(app(), sha256="0" * 64) == (400, "bad_hash")
    assert code(app(package="me.dlewis.thomascreek.tv")) == (409, "own_app")
    assert code(app(package="com.android.settings")) == (409, "system_app")
    hub.db.kv_set(KV_KILL, [PKG])
    assert code(app()) == (409, "blocked")
    assert tv.sent == [] and not list(hub.tv_apps.dir.glob("*"))


def test_an_open_app_waits_unless_told_and_comes_back(home_client, tv, login):
    tv.has[PKG], tv.open = 1, PKG
    _send(home_client, login, app(code=2))
    row = _settled(home_client, login, "waiting_tv")
    assert "open on the TV" in row["message"] and tv.has[PKG] == 1
    _send(home_client, login, app(code=2), now="true")
    _settled(home_client, login, "installed")
    assert tv.has[PKG] == 2 and tv.open == PKG


def test_a_tv_that_is_off_is_tried_again_and_a_refusal_is_in_plain_words(hub, home_client, tv, login):
    tv.online = False
    _send(home_client, login, app())
    assert "doesn't answer" in _settled(home_client, login, "waiting_tv")["message"]
    key = f"{PKG}@{TV_ID}"
    tv.online, tv.refuse = True, "Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: signatures do not match]"
    home_client.portal.call(hub.tv_apps.retry, key)
    assert "another key" in _settled(home_client, login, "failed")["message"]
    assert "uninstall" not in tv.sent


def test_an_admin_blocks_an_app_and_takes_it_off(hub, home_client, people, tv, login):
    _send(home_client, login, app())
    _settled(home_client, login, "installed")
    csrf = _sign_in(home_client, people)
    page = home_client.get(PAGE).text
    assert "Workshop on Workshop TV" in page and "sent by workshop" in page
    key = f"{PKG}@{TV_ID}"

    def press(action, token=csrf):
        return home_client.post(f"{PAGE}/{action}", data={"csrf": token, "key": key},
                                follow_redirects=False).status_code

    assert press("block", "wrong") == 403
    assert press("block") == 303
    assert _send(home_client, login, app(code=2)).status_code == 403 and tv.has == {PKG: 1}
    assert press("unblock") == 303 and _send(home_client, login, app(code=2)).status_code == 202
    _settled(home_client, login, "installed")
    assert press("remove") == 303 and tv.has == {} and hub.tv_apps.listing() == []
    # An agent login opens the page, and can't press anything on it.
    _, reader = agentlogins.create(hub.db, "reader", scopes=("admin.read",))
    home_client.cookies.clear()
    r = home_client.post(f"{PAGE}/block", headers={"authorization": f"Bearer {reader}"}, data={"key": key})
    assert r.status_code == 401


def test_a_login_from_the_nas_can_be_narrow_and_stays_so(hub):
    key = agentlogins.PREFIX + "workshop-for-tests"
    env = f"workshop=tv.apps:{agentlogins._hash(key)},odd=nope:{'a' * 64},blank=:{'b' * 64}"
    assert len(agentlogins.seed_from_env(hub.db, env)) == 1
    assert agentlogins.check(hub.db, key, "tv.apps") and agentlogins.check(hub.db, key, "admin.read") is None
    agentlogins.seed_from_env(hub.db, env)
    agentlogins.seed_from_env(hub.db, f"workshop:{agentlogins._hash(key)}")
    assert agentlogins.check(hub.db, key, "admin.read") is None
