"""A Plex title straight off the NAS (hub/mediafiles.py): one signed address per file, for TVs only."""

from __future__ import annotations

import base64
import hashlib
import re
import time
from urllib.parse import unquote

import httpx
import pytest

from hub.mediafiles import TTL_S, MediaFiles
from tests.test_tv_plex import MOVIES, PLEX, plex  # noqa: F401  the fixture
from tests.test_tv_who import _tv

FILES = "http://files.test:8781"
FILM = "/movies/WALL-E (2008)/It's WALL-E & co.mkv"


@pytest.fixture
def files(hub, plex, tmp_path):  # noqa: F811
    hub.config.media_files.url = FILES
    hub.media_files = MediaFiles(hub.config.media_files, tmp_path / "media-files")
    hub.media_files.prepare()
    for which, (key, path) in enumerate({"42": FILM, "43": "/movies/Alien.mkv"}.items()):
        film = {**MOVIES["MediaContainer"]["Metadata"][which],
                "Media": [{"Part": [{"key": f"/library/parts/{key}/f.mkv", "container": "mkv", "file": path}]}]}
        plex.get(f"{PLEX}/library/metadata/{key}").mock(
            return_value=httpx.Response(200, json={"MediaContainer": {"Metadata": [film]}}))
    return plex.get(url__startswith=FILES).mock(return_value=httpx.Response(206, content=b"x"))


def test_a_tv_gets_the_file_itself_and_the_hubs_stream_as_the_fallback(files, hub, home_client, people, tmp_path):
    play = home_client.post("/v1/tv/plex/42/play", headers=_tv(hub, home_client)).json()
    assert play["url"].startswith("/v1/tv/plex/file/")
    sig, until, path = re.fullmatch(FILES + r"/f/([\w-]{22})/(\d{10})(/.+)", play["direct_url"]).groups()
    assert unquote(path) == FILM and abs(int(until) - time.time() - TTL_S) < 30
    conf = (tmp_path / "media-files" / "nginx.conf").read_text()
    assert "send_timeout 8h;" in conf  # a TV paused for over a minute keeps its stream
    key = re.search(r"# key ([0-9a-f]{64})", conf).group(1)
    made = base64.urlsafe_b64encode(hashlib.md5(f"{until}{FILM} {key}".encode()).digest()).decode().rstrip("=")
    assert sig == made and key not in str(play)
    # The hub tried it first, without any of its own credentials.
    asked = files.calls.last.request
    assert asked.headers["range"] == "bytes=0-0"
    assert not {"authorization", "x-plex-token"} & set(asked.headers)


def test_a_phone_keeps_the_hubs_stream(files, people):
    dylan = people["phones"]["Dylan"]
    assert "direct_url" not in dylan.client.post("/v1/tv/plex/42/play", headers=dylan.h).json()
    assert not files.called


def test_a_kids_tv_gets_its_own_films_only(files, hub, home_client, people):
    kids = _tv(hub, home_client, profile="kids")
    assert home_client.post("/v1/tv/plex/42/play", headers=kids).json()["direct_url"].startswith(FILES)
    refused = home_client.post("/v1/tv/plex/43/play", headers=kids)
    assert refused.status_code == 404 and FILES not in refused.text


@pytest.mark.parametrize("answer", [httpx.Response(404), httpx.Response(200), httpx.ConnectError("no")])
def test_a_file_server_that_fails_leaves_the_hubs_stream(files, hub, home_client, people, answer, caplog):
    if isinstance(answer, Exception):
        files.mock(side_effect=answer)
    else:
        files.mock(return_value=answer)
    play = home_client.post("/v1/tv/plex/42/play", headers=_tv(hub, home_client))
    assert play.status_code == 200 and "direct_url" not in play.json()
    said = [r.getMessage() for r in caplog.records if r.name == "hub.mediafiles"]
    assert len(said) == 1 and "WALL-E" not in said[0] and FILES not in said[0]


def test_only_files_in_the_listed_folders_get_an_address(files, hub):
    ok = hub.media_files
    assert ok.address("/shows/A/b.mkv")
    for bad in (None, "", "movies/a.mkv", "/config/Preferences.xml", "/movies/../config/x", "/movies//a", "/movies/",
                "/movies/a\n.mkv"):
        assert ok.address(bad) is None, bad


def test_the_key_stays_the_same_after_a_restart_and_nobody_else_reads_it(hub, tmp_path):
    hub.config.media_files.url = FILES
    first = MediaFiles(hub.config.media_files, tmp_path / "mf")
    first.prepare()
    conf = tmp_path / "mf" / "nginx.conf"
    text = conf.read_text()
    again = MediaFiles(hub.config.media_files, tmp_path / "mf")
    again.prepare()
    assert conf.read_text() == text and conf.stat().st_mode & 0o777 == 0o600
    assert first.address(FILM, now=1.8e9) == again.address(FILM, now=1.8e9)


def test_off_without_a_url(hub, home_client, people, plex, tmp_path):  # noqa: F811
    off = MediaFiles(hub.config.media_files, tmp_path / "mf")
    off.prepare()
    assert not (tmp_path / "mf").exists() and off.address(FILM) is None
    assert "direct_url" not in home_client.post("/v1/tv/plex/42/play", headers=_tv(hub, home_client)).json()
