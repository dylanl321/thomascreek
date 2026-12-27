"""The house guide's copy on the hub: files by hash, an outage, who may read and change it (hub/houseguide.py)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

import httpx
import pytest

from hub import houseguide
from hub.adapters.base import ServiceError, Unreachable


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class FakeSite:
    def __init__(self) -> None:
        self.files = {"index.html": b"<!DOCTYPE html>", "app.js": b"let a", "img/rack.jpg": b"\xff\xd8photo"}
        self.db: dict[str, Any] = {"questions": {}, "answers": {}, "links": {}, "edits": {"a11": {"label": "Rack"}}}
        self.down = False
        self.asked: list[str] = []

    def listing(self) -> dict[str, Any]:
        return {"files": {n: [sha(b), len(b)] for n, b in self.files.items()}}

    async def request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        self.asked.append(f"{method} {path}")
        if self.down:
            raise Unreachable("cannot reach House guide: ConnectError")
        if path.startswith("/api/db/"):
            _, _, _, kind, item = path.split("/")
            if method == "PUT":
                self.db[kind][item] = kw["json"]
            else:
                self.db[kind].pop(item, None)
            return httpx.Response(200, json={})
        if path == "/api/db":
            return httpx.Response(200, json=self.db)
        if path == "/files.json":
            return httpx.Response(200, json=self.listing())
        if path[1:] not in self.files:
            raise ServiceError("House guide answered 404", 404)
        return httpx.Response(200, content=self.files[path[1:]])


@pytest.fixture
def site(hub, tmp_path, monkeypatch):
    hub.config.hub.dry_run = False
    g = hub.house_guide
    g.cfg.enabled, g.cfg.url, g.folder = True, "https://guide.test", tmp_path / "house_guide"
    fake = FakeSite()
    monkeypatch.setattr(g, "request", fake.request)
    monkeypatch.setattr(houseguide, "RETRY_S", 0.0)
    return fake


def test_a_phone_reads_the_list_and_each_file(people, site):
    ph = people["phones"]["Avery"]
    b = ph.client.get("/v1/house-guide", headers=ph.h).json()
    assert [f["path"] for f in b["files"]] == ["app.js", "img/rack.jpg", "index.html"]
    assert b["can_edit"] is True and b["bytes"] == sum(len(v) for v in site.files.values())
    for f in b["files"]:
        r = ph.client.get("/v1/house-guide/file/" + f["sha"], headers=ph.h)
        assert r.status_code == 200 and r.content == site.files[f["path"]]
        assert r.headers["content-disposition"] == "attachment"
    assert ph.client.get("/v1/house-guide/file/" + "0" * 64, headers=ph.h).status_code == 404


def test_the_whole_guide_still_opens_while_the_internet_is_down(people, site, hub):
    asyncio.run(hub.house_guide.mirror())
    ph = people["phones"]["Avery"]
    assert ph.client.get("/v1/house-guide/notes", headers=ph.h).json()["live"] is True
    site.down = True
    # A restarted hub has only its disk.
    hub.house_guide._files = {}
    b = ph.client.get("/v1/house-guide", headers=ph.h)
    assert b.status_code == 200, b.text
    for f in b.json()["files"]:
        assert ph.client.get("/v1/house-guide/file/" + f["sha"], headers=ph.h).content == site.files[f["path"]]
    n = ph.client.get("/v1/house-guide/notes", headers=ph.h).json()
    assert n["live"] is False and n["notes"]["edits"]["a11"]["label"] == "Rack"
    r = ph.client.put("/v1/house-guide/notes/edits/a11", headers=ph.h, json={"label": "New"})
    assert r.status_code == 503 and r.json()["error"] == "not_saved"


def test_an_outage_is_asked_about_once_not_on_every_read(people, site, monkeypatch):
    monkeypatch.setattr(houseguide, "RETRY_S", 60.0)
    site.down = True
    ph = people["phones"]["Avery"]
    for _ in range(3):
        assert ph.client.get("/v1/house-guide", headers=ph.h).status_code == 503
    assert site.asked == ["GET /files.json"]


def test_a_changed_guide_gets_a_new_version_and_old_files_go(people, site, hub):
    asyncio.run(hub.house_guide.mirror())
    ph = people["phones"]["Avery"]
    old = ph.client.get("/v1/house-guide", headers=ph.h).json()
    gone = sha(site.files["app.js"])
    site.files["app.js"] = b"let b"
    # The list is a moment old: the file no longer matches it, so the phone is told to ask again.
    (hub.house_guide.folder / gone).unlink()
    assert ph.client.get("/v1/house-guide/file/" + gone, headers=ph.h).status_code == 409
    asyncio.run(hub.house_guide.mirror())
    new = ph.client.get("/v1/house-guide", headers=ph.h).json()
    assert new["version"] != old["version"]
    kept = {f.name for f in hub.house_guide.folder.iterdir()}
    assert kept == {"files.json", *(f["sha"] for f in new["files"])}


def test_grown_ups_change_it_kids_only_read(people, site):
    avery, theo = people["phones"]["Avery"], people["phones"]["Theo"]
    r = avery.client.put("/v1/house-guide/notes/edits/b3", headers=avery.h, json={"label": "Oven"})
    assert r.status_code == 200 and site.db["edits"]["b3"] == {"label": "Oven"}
    assert avery.client.delete("/v1/house-guide/notes/edits/b3", headers=avery.h).status_code == 200
    assert "b3" not in site.db["edits"]
    assert avery.client.put("/v1/house-guide/notes/questions/x", headers=avery.h, json={}).status_code == 404
    b = theo.client.get("/v1/house-guide", headers=theo.h)
    assert b.status_code == 200 and b.json()["can_edit"] is False
    assert theo.client.put("/v1/house-guide/notes/edits/b3", headers=theo.h, json={}).status_code == 403


def test_nobody_reads_it_without_signing_in(people, site):
    c = people["phones"]["Avery"].client
    for path in ("", "/notes", "/file/" + sha(site.files["app.js"])):
        assert c.get("/v1/house-guide" + path).status_code == 401


@pytest.mark.parametrize("files", [
    {"../hub.db": ["a" * 64, 5], "index.html": ["b" * 64, 5]}, {"index.html": ["../x", 5]},
    {"index.html": ["b" * 64, 10**9]}, {"app.js": ["b" * 64, 5]}, []])
def test_a_list_that_is_not_a_guide_is_refused(files):
    assert houseguide.clean_list(json.loads(json.dumps({"files": files}))) == {}


def test_the_tile_shows_only_when_it_is_set_up(people, hub, site):
    ph = people["phones"]["Theo"]
    f = ph.client.get("/v1/home", headers=ph.h).json()["features"]["house_guide"]
    assert f["state"] == "ready" and f["hidden"] is False
    hub.house_guide.cfg.enabled = False
    f = ph.client.get("/v1/home", headers=ph.h).json()["features"]["house_guide"]
    assert f == {"state": "off", "title": "House guide", "hidden": True}
    assert ph.client.get("/v1/house-guide", headers=ph.h).status_code == 404


def test_a_hub_on_a_machine_that_just_started_still_reads_the_new_list(people, site, hub, monkeypatch):
    """time.monotonic() counts from the machine's start: 0 is not "long ago" in its first five minutes."""
    monkeypatch.setattr(houseguide.time, "monotonic", lambda: 40.0)
    ph = people["phones"]["Avery"]
    gone = sha(site.files["app.js"])
    ph.client.get("/v1/house-guide", headers=ph.h)
    site.files["app.js"] = b"let b"
    assert ph.client.get("/v1/house-guide/file/" + gone, headers=ph.h).status_code == 409
    files = ph.client.get("/v1/house-guide", headers=ph.h).json()["files"]
    assert gone not in {f["sha"] for f in files}


def test_the_addresses_of_the_devices_go_to_grown_ups_only(people, site):
    site.files["addresses.json"] = b'{"devices": []}'
    at = "/v1/house-guide/file/" + sha(site.files["addresses.json"])
    grown, kid = people["phones"]["Avery"], people["phones"]["Theo"]
    full = grown.client.get("/v1/house-guide", headers=grown.h).json()
    assert "addresses.json" in [f["path"] for f in full["files"]]
    assert grown.client.get(at, headers=grown.h).status_code == 200
    part = kid.client.get("/v1/house-guide", headers=kid.h).json()
    assert [f["path"] for f in part["files"]] == ["app.js", "img/rack.jpg", "index.html"]
    assert part["version"] != full["version"]
    assert kid.client.get(at, headers=kid.h).status_code == 404


def test_concurrent_file_fetches_share_one_lock_and_clean_up(hub, site, monkeypatch):
    async def run() -> None:
        target = sha(site.files["img/rack.jpg"])
        await hub.house_guide.listing()
        started = asyncio.Event()
        release = asyncio.Event()
        fetches = 0
        orig_request = site.request

        async def slow_request(method: str, path: str, **kw: Any) -> httpx.Response:
            nonlocal fetches
            if path == "/img/rack.jpg":
                fetches += 1
                started.set()
                await release.wait()
            return await orig_request(method, path, **kw)

        monkeypatch.setattr(hub.house_guide, "request", slow_request)
        t1 = asyncio.create_task(hub.house_guide.file(target))
        await started.wait()
        t2 = asyncio.create_task(hub.house_guide.file(target))
        await asyncio.sleep(0)
        assert hub.house_guide._fetching_refs[target] == 2
        release.set()
        t3 = asyncio.create_task(hub.house_guide.file(target))
        results = await asyncio.gather(t1, t2, t3)
        assert fetches == 1
        assert all(data == site.files["img/rack.jpg"] for data, _ in results)
        assert not hub.house_guide._fetching
        assert not hub.house_guide._fetching_refs

    asyncio.run(run())

