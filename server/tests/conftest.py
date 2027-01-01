from __future__ import annotations

import base64
import copy
import os
import secrets
import sys
from collections.abc import Iterator
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.testclient import TestClient

from hub.config import Config
from hub.crypto import confirm_message
from hub.db import DB
from hub.main import build_app
from hub.state import Hub
from hub.vault import Vault

HOME_IP = ("192.168.1.50", 50000)
AWAY_IP = ("203.0.113.9", 50000)

STATES = [
    {"entity_id": "light.kitchen", "state": "on", "attributes": {"friendly_name": "Kitchen", "brightness": 128},
     "last_updated": "2026-11-12T01:00:00+00:00", "last_changed": "2026-11-12T01:00:00+00:00"},
    {"entity_id": "light.theo_room", "state": "off", "attributes": {"friendly_name": "Theo's lamp"},
     "last_updated": "2026-11-12T01:00:00+00:00", "last_changed": "2026-11-12T01:00:00+00:00"},
    {"entity_id": "light.living_room", "state": "off", "attributes": {"friendly_name": "Living room"},
     "last_updated": "2026-11-12T01:00:00+00:00", "last_changed": "2026-11-12T01:00:00+00:00"},
    {"entity_id": "climate.theo_room", "state": "heat", "attributes": {"friendly_name": "Theo's room",
     "current_temperature": 70, "temperature": 70}, "last_updated": "2026-11-12T01:00:00+00:00"},
    {"entity_id": "cover.large_garage", "state": "closed", "attributes": {"friendly_name": "Large garage door",
     "device_class": "garage"}, "last_updated": "2026-11-12T01:00:00+00:00", "last_changed": "2026-11-12T01:00:00+00:00"},
    {"entity_id": "lock.front_door", "state": "locked", "attributes": {"friendly_name": "Front door"},
     "last_updated": "2026-11-12T01:00:00+00:00"},
    {"entity_id": "camera.driveway", "state": "idle", "attributes": {"friendly_name": "Driveway"},
     "last_updated": "2026-11-12T01:00:00+00:00"},
    {"entity_id": "media_player.theo_tv", "state": "off", "attributes": {"friendly_name": "Theo's TV"},
     "last_updated": "2026-11-12T01:00:00+00:00"},
    {"entity_id": "scene.movie_night", "state": "scening", "attributes": {"friendly_name": "Movie night"},
     "last_updated": "2026-11-12T01:00:00+00:00"},
]
AREAS = {
    "kitchen": {"id": "kitchen", "name": "Kitchen", "floor_id": "main", "symbol": "fork.knife", "shared": True},
    "theo_room": {"id": "theo_room", "name": "Theo's room", "floor_id": "up", "symbol": "bed.double", "shared": False},
    "living_room": {"id": "living_room", "name": "Living Room", "floor_id": "main", "symbol": "sofa", "shared": True},
    "garage": {"id": "garage", "name": "Garage", "floor_id": "main", "symbol": "car", "shared": False},
    "front": {"id": "front", "name": "Front", "floor_id": "main", "symbol": "door", "shared": False},
}
ENTITY_AREA = {
    "light.kitchen": "kitchen", "light.theo_room": "theo_room", "light.living_room": "living_room",
    "climate.theo_room": "theo_room", "cover.large_garage": "garage", "lock.front_door": "front",
    "camera.driveway": "front", "media_player.theo_tv": "theo_room", "scene.movie_night": "living_room",
}


class Phone:
    """A fake iPhone: a Secure Enclave-style key and a biometric key."""

    def __init__(self, client: TestClient, name: str = "iPhone"):
        self.client = client
        self.name = name
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.secure = ec.generate_private_key(ec.SECP256R1())
        self.device_id: str | None = None
        self.token: str | None = None

    @staticmethod
    def pub(k: ec.EllipticCurvePrivateKey) -> str:
        raw = k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        return base64.b64encode(raw).decode()

    def enroll(self) -> dict[str, Any]:
        r = self.client.post("/v1/enroll", json={
            "device_name": self.name, "model": "iPhone", "platform": "iOS", "app_version": "1.0",
            "public_key": self.pub(self.key), "secure_public_key": self.pub(self.secure),
        })
        assert r.status_code == 200, r.text
        self.device_id = r.json()["device_id"]
        return r.json()

    def sign_in(self) -> dict[str, Any]:
        nonce = self.client.post("/v1/auth/challenge", json={"device_id": self.device_id}).json()["nonce"]
        sig = self.key.sign(nonce.encode(), ec.ECDSA(hashes.SHA256()))
        r = self.client.post("/v1/auth/token", json={"device_id": self.device_id, "nonce": nonce,
                                                      "signature": base64.b64encode(sig).decode()})
        assert r.status_code == 200, r.text
        self.token = r.json()["access_token"]
        return r.json()

    @property
    def h(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def confirm(self, nonce: str, body: bytes) -> str:
        sig = self.secure.sign(confirm_message(nonce, body), ec.ECDSA(hashes.SHA256()))
        return f"{nonce}.{base64.b64encode(sig).decode()}"

    def secure_post(self, path: str, body: dict[str, Any]) -> Any:
        import json as _json

        raw = _json.dumps(body).encode()
        r = self.client.post(path, content=raw, headers={**self.h, "Content-Type": "application/json"})
        if r.status_code != 428:
            return r
        nonce = r.json()["nonce"]
        return self.client.post(path, content=raw, headers={**self.h, "Content-Type": "application/json",
                                                            "X-TC-Confirm": self.confirm(nonce, raw)})


@pytest.fixture
def config() -> Config:
    cfg = Config()
    cfg.hub.home_networks = ["192.168.0.0/16"]
    cfg.hub.bonjour = False
    cfg.home_assistant.url = "http://ha.test"
    return cfg


@pytest.fixture
def hub(tmp_path, config) -> Iterator[Hub]:
    vault = Vault(tmp_path / "vault.json", secrets.token_bytes(32))
    h = Hub(config, vault, DB(tmp_path / "hub.db"))
    h.home.states = {s["entity_id"]: copy.deepcopy(s) for s in STATES}
    h.home.areas = copy.deepcopy(AREAS)
    h.home.entity_area = dict(ENTITY_AREA)
    h.home.floors = [{"id": "main", "name": "Main Floor"}, {"id": "up", "name": "Upstairs"}]
    h.home.ha_ok_at = 1.0
    h.holidays.always = True  # Christmas features are out whatever day the tests run (tests/test_holidays.py)
    h.ha.last_ok = 1.0
    h.calls = []  # type: ignore[attr-defined]

    async def call_service(domain, service, data):
        h.calls.append((domain, service, data))  # type: ignore[attr-defined]

    h.ha.call_service = call_service  # type: ignore[method-assign]
    yield h
    # Close what the hub opened: an unclosed hub kept a dozen files open each, and closing them all at interpreter
    # exit took 1.5 to 16 minutes after the suite had passed (Dec 23 2026).
    metrics = getattr(getattr(h, "metrics", None), "store", None)
    stores = (metrics, getattr(getattr(h, "tv_catalog", None), "index", None), h.db)
    for store in stores:
        if store is not None and hasattr(store, "close"):
            store.close()

    _forget_in_fastapi()


def _forget_in_fastapi() -> None:
    """FastAPI remembers up to 4096 route functions per cache, and each of ours holds its hub: no test's hub was ever
    freed, and a full run ended with millions of objects that every garbage collection had to walk (issue #617)."""
    from fastapi.dependencies import models

    for kept in vars(models).values():
        if callable(clear := getattr(kept, "cache_clear", None)):
            clear()


@pytest.fixture
def ordinary_day(hub, monkeypatch):
    """An ordinary day at home whatever the clock says: at dinner or bedtime the house mode swaps the wall tablets'
    screens and holds quiet notices, so a test about neither failed every evening (Dec 23 2026)."""
    mode = hub.housemode
    monkeypatch.setattr(mode, "_compute", lambda n: mode._shape("home_day", "An ordinary day", "auto", n, nxt=False))
    monkeypatch.setattr(mode, "_cache", None)  # the hub's start kept what the real clock said


@pytest.fixture
def no_bedtime_near(monkeypatch):
    """No child is about to go to bed, whatever the clock says. In the last half hour a child's TV keeps only what
    ends in time, and the Lock Screen counts down, so tests about neither failed from 8 PM (Dec 23 2026)."""
    from hub import kidbedtime, lockscreen
    monkeypatch.setattr(kidbedtime, "for_screen", lambda *_a, **_k: None)
    monkeypatch.setattr(lockscreen, "_bedtimes", lambda *_a, **_k: [])


@pytest.fixture
def app(hub):
    return build_app(hub, start_background=False)


@pytest.fixture
def home_client(app):
    with TestClient(app, client=HOME_IP, base_url="https://hub.test") as c:
        yield c


@pytest.fixture
def away_client(app):
    with TestClient(app, client=AWAY_IP, base_url="https://hub.test") as c:
        yield c


@pytest.fixture
def people(hub, home_client):
    """Dylan (admin), an adult, and Theo (child) with enrolled, assigned phones."""
    db = hub.db
    dylan = db.add_person("Dylan", "admin")
    avery = db.add_person("Avery", "adult")
    theo = db.add_person("Theo", "child", areas=["theo_room"], shared_areas=["living_room"],
                         tv_device="media_player.theo_tv", ui_style="kid")
    phones = {}
    for person in (dylan, avery, theo):
        ph = Phone(home_client, f"{person['name']}'s iPhone")
        ph.enroll()
        db.update("devices", "id", ph.device_id, {"person_id": person["id"], "status": "active"})
        ph.sign_in()
        phones[person["name"]] = ph
    return {"dylan": dylan, "avery": avery, "theo": theo, "phones": phones}


@pytest.fixture(autouse=True)
def _no_real_adb():
    """Tests never run the real `adb`. On a Mac with adb installed (the pre-merge check), a test TV's made-up home
    address made `adb connect` wait on the LAN and the suite hung at 5% (Dec 22 2026). A test that needs adb answers
    sets its own runner, as before; everything else sees adb fail at once, as on a machine without it."""
    from hub.tvapp_common import Adb, AdbResult

    async def _absent(self, args, _timeout):
        return AdbResult(127, "adb is not run in tests")

    # Its own MonkeyPatch, not the shared fixture: requesting `monkeypatch` here would make a test's own patches
    # (a fake brain, say) outlive the app's shutdown.
    patch = pytest.MonkeyPatch()
    patch.setattr(Adb, "_exec", _absent)
    yield
    patch.undo()


@pytest.fixture(autouse=True)
def _menu_badges_count_every_page():
    """The live hub keeps the admin menu's badges 20 s; tests change state between pages and check each one."""
    from hub.routes import admin_web
    saved = admin_web._COUNTS_TTL_S
    admin_web._COUNTS_TTL_S = 0.0
    yield
    admin_web._COUNTS_TTL_S = saved


@pytest.fixture(autouse=True)
def _fold_index_rebuilds_at_once():
    """The live hub rebuilds the folded-title index at most every few minutes; tests check each rebuild. (Not
    through `monkeypatch`: an autouse request would make its undo run after other fixtures' teardown.)"""
    from hub import iptvcanon
    saved = iptvcanon.REFRESH_EVERY_S
    iptvcanon.REFRESH_EVERY_S = 0.0
    yield
    iptvcanon.REFRESH_EVERY_S = saved


# The suite leaves a few GB of objects behind (module caches that outlive each test's hub), and freeing them after the
# summary line took 1.5 minutes in the cloud and up to 16 on a busy Mac before premerge saw the exit (Dec 23 2026).
# The results are written by then, so the process ends at once with pytest's own status. HUB_TESTS_FULL_EXIT=1 keeps
# the normal exit (to look for objects that warn while being freed).
_SESSION: dict[str, int] = {}


def pytest_sessionfinish(session, exitstatus):
    _SESSION["status"] = int(exitstatus)


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    if "status" in _SESSION and not os.environ.get("HUB_TESTS_FULL_EXIT"):
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(_SESSION["status"])
