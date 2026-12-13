"""Android TVs load the provider's lists through the hub with a login of their own (hub/tvxtream.py): the
provider's login never reaches a TV, a kids' TV gets kids' categories only, streams come from the lease pool."""

from __future__ import annotations

import hashlib
import logging

import httpx
import respx
from fastapi.testclient import TestClient

from hub import tvxtream
from hub.iptvplay import KV_SESSIONS
from hub.main import XTREAM_PATHS, _RedactAccess, feed_only
from tests.conftest import AWAY_IP
from tests.test_tv_api import KID_TV, PASSWORD, TV_ID, Clock, Key, _enroll, _library
from tests.test_tv_phone import SERVER, _login


def _config(client, key: Key, ts: int, caps: list[str] | None = None, install_id: str = TV_ID):
    body = {"install_id": install_id, "ts": ts, "signature": key.sign(f"tvconfig:{install_id}:{ts}".encode())}
    if caps is not None:
        body["caps"] = caps
    return client.post("/v1/tv/config", json=body)


def _ready(hub, home_client, install_id: str = TV_ID, profile: str = "adult") -> tuple[str, str]:
    _library(hub)
    _login(hub)
    key, clock = Key(), Clock()
    _enroll(home_client, key, install_id, "Living room")
    hub.tv_app.set_tv(install_id, status="approved", room="living_room", profile=profile)
    got = _config(home_client, key, clock.next(), caps=[tvxtream.CAP], install_id=install_id)
    assert got.status_code == 200, got.text
    (entry,) = got.json()["playlists"]
    return entry["username"], entry["password"]


def test_a_tv_that_can_gets_its_own_login_and_never_the_providers(hub, home_client):
    _library(hub)
    _login(hub)
    key, clock = Key(), Clock()
    _enroll(home_client, key, TV_ID, "Living room")
    hub.tv_app.set_tv(TV_ID, status="approved", room="living_room")
    old = _config(home_client, key, clock.next()).json()
    assert old["playlists"][0]["password"] == PASSWORD  # an older TV build still loads as before
    new = _config(home_client, key, clock.next(), caps=[tvxtream.CAP])
    text = new.text
    assert PASSWORD not in text and "iptv.example" not in text and "household" not in text
    (entry,) = new.json()["playlists"]
    assert entry["type"] == tvxtream.CAP and entry["port"] == hub.config.hub.feed_port
    assert entry["username"] == f"{TV_ID}~thomas-creek" and len(entry["password"]) == 32
    # The TV finds the list it saved under the provider's login by its hash, and drops it.
    legacy = f"{SERVER}/get.php?username=household&password={PASSWORD}&type=m3u_plus&output=ts"
    assert hashlib.sha256(legacy.encode()).hexdigest()[:24] in entry["replaces"]
    # The same login every time, so the TV keeps its list; another TV gets another.
    again = _config(home_client, key, clock.next(), caps=[tvxtream.CAP]).json()["playlists"][0]
    assert again["password"] == entry["password"]
    assert tvxtream.password_for(hub, "tv_other_1234567890", "thomas-creek") != entry["password"]


def test_lists_come_from_the_provider_with_the_login_swapped(hub, home_client):
    user, password = _ready(hub, home_client)
    login = {"user_info": {"username": "household", "password": PASSWORD, "status": "Active", "exp_date": "1900000000",
                           "max_connections": "2", "auth": 1},
             "server_info": {"url": "iptv.example", "port": "8080", "timezone": "America/New_York"}}
    info = {"episodes": {"1": [{"id": "77", "title": "Pilot", "container_extension": "mkv",
                                "direct_source": f"{SERVER}/series/household/{PASSWORD}/77.mkv"}]},
            "info": {"name": "household drama"}}
    with respx.mock(assert_all_called=False) as mock:
        api = mock.get(f"{SERVER}/player_api.php")
        api.side_effect = lambda request: httpx.Response(200, json=(
            login if "action" not in request.url.params else
            info if request.url.params["action"] == "get_series_info" else
            [{"category_id": "1", "category_name": "News"}, {"category_id": "2", "category_name": "Kids"}]))
        first = home_client.get("/player_api.php", params={"username": user, "password": password})
        assert first.status_code == 200
        body = first.json()
        assert body["user_info"]["username"] == user and body["user_info"]["password"] == password
        assert body["user_info"]["exp_date"] == "1900000000"
        assert body["server_info"]["url"] == "" and body["server_info"]["timezone"] == "America/New_York"
        series = home_client.get("/player_api.php", params={"username": user, "password": password,
                                                            "action": "get_series_info", "series_id": "5"})
        assert PASSWORD not in series.text and "/household/" not in series.text
        assert f"/series/{user}/{password}/77.mkv" in series.json()["episodes"]["1"][0]["direct_source"]
        assert series.json()["info"]["name"] == "household drama"  # a title that holds the name stays
        sent = [call.request.url.params for call in api.calls]
        assert all(p["username"] == "household" and p["password"] == PASSWORD for p in sent)
        assert sent[-1]["series_id"] == "5"
        # Kept a minute or two: a second TV starting up doesn't ask the provider again.
        home_client.get("/player_api.php", params={"username": user, "password": password,
                                                   "action": "get_series_info", "series_id": "5"})
        assert api.call_count == 2
        bad = home_client.get("/player_api.php", params={"username": user, "password": password,
                                                         "action": "create_line"})
        assert bad.status_code == 400


def test_a_wrong_login_an_old_tv_or_another_network_get_nothing(hub, home_client, app):
    user, password = _ready(hub, home_client)
    assert home_client.get("/player_api.php", params={"username": user, "password": "x" * 32}).status_code == 401
    assert home_client.get("/player_api.php", params={"username": "nobody", "password": password}).status_code == 401
    assert home_client.get(f"/live/{user}/nope/10.ts", follow_redirects=False).status_code == 401
    with TestClient(app, client=AWAY_IP, base_url="https://hub.test") as away:
        assert away.get("/player_api.php", params={"username": user, "password": password}).status_code == 404
    hub.tv_app.set_tv(TV_ID, status="revoked")
    assert home_client.get("/player_api.php", params={"username": user, "password": password}).status_code == 401


def test_a_kids_tv_only_sees_the_kids_categories(hub, home_client):
    user, password = _ready(hub, home_client, KID_TV, profile="kids")
    cats = [{"category_id": "1", "category_name": "News"}, {"category_id": "2", "category_name": "Kids"}]
    streams = [{"stream_id": 10, "name": "CNN", "category_id": "1"},
               {"stream_id": 11, "name": "Cartoon", "category_id": "2"},
               {"stream_id": 12, "name": "Both", "category_id": "1", "category_ids": [1, 2]}]
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{SERVER}/player_api.php").side_effect = lambda request: httpx.Response(
            200, json=cats if request.url.params["action"].endswith("categories") else streams)
        got = home_client.get("/player_api.php", params={"username": user, "password": password,
                                                         "action": "get_live_categories"}).json()
        assert [c["category_name"] for c in got] == ["Kids"]
        got = home_client.get("/player_api.php", params={"username": user, "password": password,
                                                         "action": "get_live_streams"}).json()
        assert [s["name"] for s in got] == ["Cartoon", "Both"]


def test_a_stream_takes_a_login_from_the_pool_and_goes_to_the_provider(hub, home_client):
    user, password = _ready(hub, home_client)
    live = home_client.get(f"/live/{user}/{password}/10.ts", follow_redirects=False)
    assert live.status_code == 302
    assert live.headers["location"] == f"{SERVER}/live/household/{PASSWORD}/10.ts"
    held = [row for row in hub.db.kv_get(KV_SESSIONS) if row["tv"] == TV_ID]
    assert len(held) == 1 and held[0]["ref"] == "live:thomas-creek:10"
    hls = home_client.get(f"/live/{user}/{password}/10.m3u8", follow_redirects=False)
    assert hls.headers["location"].endswith("/10.m3u8")
    assert len([row for row in hub.db.kv_get(KV_SESSIONS) if row["tv"] == TV_ID]) == 1  # one stream per TV
    shift = home_client.get(f"/timeshift/{user}/{password}/60/2026-12-02:20-00/10.ts", follow_redirects=False)
    assert shift.headers["location"] == f"{SERVER}/timeshift/household/{PASSWORD}/60/2026-12-02:20-00/10.ts"
    assert home_client.get(f"/live/{user}/{password}/10.exe", follow_redirects=False).status_code == 404


def test_only_the_feed_paths_open_on_the_plain_port_and_the_log_never_holds_a_login(hub, app):
    with TestClient(feed_only(app), client=("192.168.1.50", 5000), base_url="http://hub.test") as plain:
        assert plain.get("/player_api.php").status_code == 401  # answered by the facade (no login)
        assert plain.get("/v1/tv/explore").status_code == 404
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("1.2.3.4:5", "GET", "/live/tv~p/secretpw/10.ts", "1.1", 302), None)
    _RedactAccess().filter(record)
    assert "secretpw" not in record.getMessage() and "/live/" in record.getMessage()
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("1.2.3.4:5", "GET", "/player_api.php?username=a&password=b", "1.1", 200), None)
    _RedactAccess().filter(record)
    assert "password=b" not in record.getMessage()
    assert "/live/" in XTREAM_PATHS


def test_a_tv_that_pairs_saying_it_can_never_gets_the_providers_login(hub, home_client):
    _library(hub)
    _login(hub)
    key = Key()
    paired = home_client.post("/v1/tv/pair", json={"install_id": TV_ID, "name": "Den", "model": "Shield",
                                                   "public_key": key.pub, "caps": [tvxtream.CAP]})
    assert paired.status_code in (200, 202), paired.text
    hub.tv_app.set_tv(TV_ID, status="approved", room="living_room")
    assert hub.tv_app.tvs()[TV_ID]["caps"] == [tvxtream.CAP]
    body = hub.tv_app.approved_config(TV_ID)  # what pairing hands back with the token
    assert PASSWORD not in str(body)
    assert [p["type"] for p in body["playlists"]] == [tvxtream.CAP]


def test_the_main_list_is_marked_so_a_tv_shows_the_one_the_lineup_uses(hub, home_client):
    """Dec 12 2026: a TV showed the second provider's list (first by name) and Your TV matched 0 of 90 channels."""
    from hub import iptvplay

    _library(hub)
    _login(hub)
    iptvplay.add_login(hub, "Dream-4k", "http://dream.example", "one", "dreamer", "dream-pass")
    key, clock = Key(), Clock()
    _enroll(home_client, key, TV_ID, "Living room")
    hub.tv_app.set_tv(TV_ID, status="approved", room="living_room")
    for caps in ([tvxtream.CAP], None):
        lists = _config(home_client, key, clock.next(), caps=caps).json()["playlists"]
        assert len(lists) == 2
        marked = [p for p in lists if p.get("main")]
        assert len(marked) == 1
        if caps:
            assert marked[0]["provider"] == "thomas-creek"
            assert next(p for p in lists if p["provider"] == "Dream-4k").get("main") is None
        else:
            assert marked[0]["username"] == "household"


def test_whole_lists_are_kept_packed_so_a_new_tv_gets_them_at_once(hub, home_client):
    """Dec 13 2026: a new TV sat on "Loading your channels" while the provider built every list for it, unpacked."""
    import gzip
    import os

    user, password = _ready(hub, home_client)
    films = [{"stream_id": i, "name": f"Film {i}", "category_id": "1"} for i in range(3000)]
    with respx.mock(assert_all_called=False) as mock:
        api = mock.get(f"{SERVER}/player_api.php")
        api.side_effect = lambda request: httpx.Response(200, json=films)
        ask = {"username": user, "password": password, "action": "get_vod_streams"}
        first = home_client.get("/player_api.php", params=ask, headers={"Accept-Encoding": "gzip"})
        assert first.status_code == 200 and first.headers["content-encoding"] == "gzip"
        assert len(first.json()) == 3000
        assert api.call_count == 1
        # Kept on the hub's disk, packed: a second TV (or this one after a restart of the hub) needs no provider call.
        hub.__dict__.pop("_xtream_kept", None)
        again = home_client.get("/player_api.php", params=ask)
        assert again.json() == first.json() and api.call_count == 1
        kept = list((hub.tv_app.dir / "xtream_lists").glob("*.json.gz"))
        assert len(kept) == 1 and PASSWORD.encode() not in gzip.decompress(kept[0].read_bytes())
        # Old: still handed out at once, and read again behind it.
        old = os.stat(kept[0]).st_mtime - tvxtream.SHELF_FRESH_S - 60
        os.utime(kept[0], (old, old))
        assert home_client.get("/player_api.php", params=ask).status_code == 200
        import time

        for _ in range(50):  # the new copy lands behind the answer
            if api.call_count == 2 and os.stat(kept[0]).st_mtime > old:
                break
            time.sleep(0.05)
        assert api.call_count == 2 and os.stat(kept[0]).st_mtime > old


def test_a_list_that_carries_the_login_is_never_kept_on_disk(hub, home_client):
    user, password = _ready(hub, home_client)
    rows = [{"stream_id": 1, "name": "One", "direct_source": f"{SERVER}/live/household/{PASSWORD}/1.ts"}]
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{SERVER}/player_api.php").side_effect = lambda request: httpx.Response(200, json=rows)
        got = home_client.get("/player_api.php", params={"username": user, "password": password,
                                                         "action": "get_live_streams"})
        assert PASSWORD not in got.text and f"/live/{user}/{password}/1.ts" in got.text
    assert not list((hub.tv_app.dir / "xtream_lists").glob("*.json.gz"))
