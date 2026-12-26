"""The hub's start: its code from one file (hub/startbundle.py) and a time for each step (hub/startlog.py)."""

from __future__ import annotations

import asyncio
import importlib
import os
import subprocess
import sys

import pytest

from hub import startbundle, startlog


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A site-packages of its own with one library, `tcfake`, and the bundle made of it."""
    root = tmp_path / "site"
    (root / "tcfake" / "deep").mkdir(parents=True)
    (root / "tcfake" / "__init__.py").write_text("from .deep import thing\nVALUE = thing.VALUE\n")
    (root / "tcfake" / "deep" / "__init__.py").write_text("")
    (root / "tcfake" / "deep" / "thing.py").write_text("VALUE = 'old'\ndef where(): return __file__\n")
    (root / "tcstray.py").write_text("x = 1\n")
    info = root / "tcfake-1.0.dist-info"
    info.mkdir()
    (info / "RECORD").write_text("tcfake/__init__.py,,\ntcfake/deep/thing.py,,\ntcfake-1.0.dist-info/RECORD,,\n")
    real = startbundle.sysconfig.get_path
    monkeypatch.setattr(startbundle.sysconfig, "get_path", lambda n: str(root) if n == "purelib" else real(n))
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    monkeypatch.syspath_prepend(str(root))
    monkeypatch.setitem(startbundle.STATE, "served", 0)
    monkeypatch.setitem(startbundle.STATE, "modules", 0)
    yield root
    for name in [m for m in sys.modules if m.split(".")[0] == "tcfake"]:
        del sys.modules[name]
    importlib.invalidate_caches()


def bundle(site, folder, **kw):
    startbundle.write(folder / "libs.bundle", startbundle._modules(site, site), **kw)
    return str(folder)


def test_a_library_loads_from_the_bundle_without_its_files(site, tmp_path):
    folder = bundle(site, tmp_path / "b", owners=startbundle._owners(site))
    assert startbundle.install(folder) == 3  # tcstray belongs to no library, so it isn't in
    thing = site / "tcfake" / "deep" / "thing.py"
    thing.unlink()  # not opened: its code comes from the bundle
    fake = importlib.import_module("tcfake")
    assert fake.VALUE == "old"
    assert fake.deep.thing.where() == str(thing)  # and it still knows where it lives, for its data files
    assert startbundle.STATE["served"] == 3


def test_an_upgraded_library_loads_from_its_own_files(site, tmp_path):
    folder = bundle(site, tmp_path / "b", owners=startbundle._owners(site))
    (site / "tcfake-1.0.dist-info").rename(site / "tcfake-1.1.dist-info")  # the yt-dlp step upgraded it
    (site / "tcfake" / "deep" / "thing.py").write_text("VALUE = 'upgraded'\n")
    assert startbundle.install(folder) == 0
    assert importlib.import_module("tcfake").VALUE == "upgraded"


def test_a_hub_file_replaced_after_the_build_wins(site, tmp_path):
    """The NAS app mounts its own hub/threadfin.py over the image's."""
    folder = bundle(site, tmp_path / "b", check=True)
    (site / "tcfake" / "deep" / "thing.py").write_text("VALUE = 'mounted over it'\n")
    startbundle.install(folder)
    assert importlib.import_module("tcfake").VALUE == "mounted over it"
    assert startbundle.STATE["served"] == 2


@pytest.mark.parametrize("spoil", [lambda b: b"", lambda b: b"\0" * 8 + b[8:], lambda b: b[:40]])
def test_a_spoiled_bundle_is_left_alone(site, tmp_path, spoil, capsys):
    folder = bundle(site, tmp_path / "b")
    path = tmp_path / "b" / "libs.bundle"
    path.write_bytes(spoil(path.read_bytes()))
    assert startbundle.install(folder) == 0
    assert "not used" in capsys.readouterr().err
    assert importlib.import_module("tcfake").VALUE == "old"


def test_code_cut_short_falls_back_to_the_file(site, tmp_path):
    folder = bundle(site, tmp_path / "b")
    path = tmp_path / "b" / "libs.bundle"
    path.write_bytes(path.read_bytes()[:-20])
    assert startbundle.install(folder) == 4
    assert importlib.import_module("tcfake").VALUE == "old"


def test_the_hub_itself_starts_from_a_bundle(tmp_path):
    """In a process of its own: the hub's modules come from the bundle, as in the container."""
    from pathlib import Path

    root = Path(startbundle.__file__).parent.parent
    startbundle.write(tmp_path / "hub.bundle", startbundle._modules(root / "hub", root), check=True)
    code = "import hub.wallscreens, hub.startbundle as b; print(b.STATE['served'] > 20)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, cwd=root,
                          env={**os.environ, startbundle.ENV: str(tmp_path)})
    assert done.stdout.strip() == "True", done.stderr


def test_each_start_step_is_timed(monkeypatch, caplog):
    monkeypatch.setattr(startlog, "_STEPS", [])
    monkeypatch.setattr(startlog, "_LAST", {})
    monkeypatch.setattr(startlog, "_process_age", lambda: 2.0)  # a Mac has no /proc to read it from
    startlog.step("before the count")  # an app built in a test counts nothing
    assert startlog.summary()["steps"] == []
    with caplog.at_level("INFO", logger="hub.start"):
        startlog.begin()
        startlog.step("libraries")
        startlog.step("database")
        startlog.done()
        startlog.step("a second app")
    body = startlog.summary()
    assert [r["step"] for r in body["steps"]] == ["libraries", "database"]
    assert body["steps"][0]["s"] >= 2  # from when the process started
    assert body["total_s"] >= body["steps"][0]["s"] - 0.1
    assert "start: database took" in caplog.text


def test_the_plex_feed_is_rebuilt_behind_the_open_port(hub, monkeypatch):
    from hub import threadfin, warm

    calls = []
    monkeypatch.setattr(threadfin, "rewarm", lambda h: calls.append(1))
    asyncio.run(warm.before_serving(hub))
    assert calls == []
    asyncio.run(warm.after_serving(hub))
    assert calls == [1]
