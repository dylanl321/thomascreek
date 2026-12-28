"""Android TVs load the provider's lists through the hub with a login of their own (hub/tvxtream.py): the
provider's login never reaches a TV, a kids' TV gets kids' categories only, streams come from the lease pool."""

from __future__ import annotations

import asyncio
import time
import json
import hashlib
import logging
from unittest.mock import AsyncMock

import httpx
import respx
from fastapi.testclient import TestClient

from hub import tvxtream
from hub.iptvplay import KV_SESSIONS, _mark_failed
from hub.main import XTREAM_PATHS, _RedactAccess, feed_only
from tests.conftest import AWAY_IP, HOME_IP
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


def test_a_film_that_only_failed_lately_is_tried_again_and_not_called_in_use(hub, home_client):
    user, password = _ready(hub, home_client)
    path = f"/movie/{user}/{password}/101.mp4"
    assert home_client.get(path, follow_redirects=False).status_code == 302
    (row,) = [row for row in hub.db.kv_get(KV_SESSIONS) if row["tv"] == TV_ID]
    _mark_failed(hub, row, time.time())
    assert home_client.get(path, follow_redirects=False).status_code == 302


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


def test_a_kids_tv_is_filtered_on_info_epg_xmltv_and_streams(hub, home_client):
    user, password = _ready(hub, home_client, KID_TV, profile="kids")
    adult_user, adult_pw = _ready(hub, home_client, TV_ID, profile="adult")
    live_cats = [{"category_id": "1", "category_name": "News"}, {"category_id": "2", "category_name": "Kids"}]
    live_streams = [
        {"stream_id": 10, "name": "News Live", "category_id": "1", "epg_channel_id": "news.tv"},
        {"stream_id": 11, "name": "Cartoon Live", "category_id": "2", "epg_channel_id": "kids.tv"},
    ]
    vod_cats = [{"category_id": "10", "category_name": "Horror"}, {"category_id": "20", "category_name": "Kids"}]
    vod_streams = [
        {"stream_id": 100, "name": "Scary Film", "category_id": "10"},
        {"stream_id": 101, "name": "Fun Film", "category_id": "20"},
    ]
    series_cats = [{"category_id": "30", "category_name": "Drama"}, {"category_id": "40", "category_name": "Kids"}]
    series_list = [
        {"series_id": 200, "name": "Adult Show", "category_id": "30"},
        {"series_id": 201, "name": "Kids Show", "category_id": "40"},
    ]
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<tv>'
        '<channel id="news.tv"><display-name>News</display-name></channel>'
        '<channel id="kids.tv"><display-name>Kids</display-name></channel>'
        '<programme channel="news.tv" start="20261201" stop="20261202"><title>Late News</title></programme>'
        '<programme channel="kids.tv" start="20261201" stop="20261202"><title>Cartoons</title></programme>'
        '</tv>'
    )

    def api_reply(request: httpx.Request) -> httpx.Response:
        action = request.url.params.get("action")
        if action == "get_live_categories":
            return httpx.Response(200, json=live_cats)
        if action == "get_live_streams":
            return httpx.Response(200, json=live_streams)
        if action == "get_vod_categories":
            return httpx.Response(200, json=vod_cats)
        if action == "get_vod_streams":
            return httpx.Response(200, json=vod_streams)
        if action == "get_series_categories":
            return httpx.Response(200, json=series_cats)
        if action == "get_series":
            return httpx.Response(200, json=series_list)
        if action == "get_vod_info":
            return httpx.Response(200, json={"info": {"name": f"vod-{request.url.params['vod_id']}"}})
        if action == "get_series_info":
            sid = request.url.params["series_id"]
            ep_id = "701" if sid == "201" else "700"
            return httpx.Response(
                200, json={"episodes": {"1": [{"id": ep_id, "title": "Ep 1"}]}, "info": {"name": sid}}
            )
        return httpx.Response(200, json={"epg_listings": [{"title": f"epg-{request.url.params['stream_id']}"}]})

    # Seed one episode from the hub catalog for the allowed kids series (702) and one for adult series (799).
    details = hub.tv_catalog._details()
    details["episodes"]["ep:thomas-creek:702"] = {"id": "ep:thomas-creek:702", "series_id": "series:thomas-creek:201"}
    details["episodes"]["ep:thomas-creek:799"] = {"id": "ep:thomas-creek:799", "series_id": "series:thomas-creek:200"}

    def xml_reply(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=xml, headers={"content-type": "application/xml"})

    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{SERVER}/player_api.php").side_effect = api_reply
        mock.get(f"{SERVER}/xmltv.php").side_effect = xml_reply

        # get_vod_info
        bad_vod = home_client.get(
            "/player_api.php",
            params={"username": user, "password": password, "action": "get_vod_info", "vod_id": "100"},
        )
        assert bad_vod.status_code == 404
        ok_vod = home_client.get(
            "/player_api.php",
            params={"username": user, "password": password, "action": "get_vod_info", "vod_id": "101"},
        )
        assert ok_vod.status_code == 200 and ok_vod.json()["info"]["name"] == "vod-101"

        # get_series_info (also learns episode 701)
        bad_sr = home_client.get(
            "/player_api.php",
            params={"username": user, "password": password, "action": "get_series_info", "series_id": "200"},
        )
        assert bad_sr.status_code == 404
        ok_sr = home_client.get(
            "/player_api.php",
            params={"username": user, "password": password, "action": "get_series_info", "series_id": "201"},
        )
        assert ok_sr.status_code == 200 and ok_sr.json()["info"]["name"] == "201"

        # get_short_epg and get_simple_data_table
        for epg_action in ("get_short_epg", "get_simple_data_table"):
            blocked = home_client.get(
                "/player_api.php",
                params={"username": user, "password": password, "action": epg_action, "stream_id": "10"},
            )
            assert blocked.status_code == 200 and blocked.json() == {"epg_listings": []}
            allowed = home_client.get(
                "/player_api.php",
                params={"username": user, "password": password, "action": epg_action, "stream_id": "11"},
            )
            assert allowed.status_code == 200 and allowed.json()["epg_listings"][0]["title"] == "epg-11"

        # xmltv.php: kids get only kids.tv; adult keeps full guide
        kid_xml = home_client.get("/xmltv.php", params={"username": user, "password": password})
        assert kid_xml.status_code == 200
        assert "kids.tv" in kid_xml.text and "Cartoons" in kid_xml.text
        assert "news.tv" not in kid_xml.text and "Late News" not in kid_xml.text
        adult_xml = home_client.get("/xmltv.php", params={"username": adult_user, "password": adult_pw})
        assert adult_xml.status_code == 200 and "news.tv" in adult_xml.text and "kids.tv" in adult_xml.text

        # Streams: blocked before any lease is taken for adult/unknown IDs
        assert home_client.get(f"/live/{user}/{password}/10.ts", follow_redirects=False).status_code == 404
        bad_shift = home_client.get(
            f"/timeshift/{user}/{password}/60/2026-12-02:20-00/10.ts", follow_redirects=False
        )
        assert bad_shift.status_code == 404
        assert home_client.get(f"/movie/{user}/{password}/100.mp4", follow_redirects=False).status_code == 404
        assert home_client.get(f"/series/{user}/{password}/700.mkv", follow_redirects=False).status_code == 404
        assert home_client.get(f"/series/{user}/{password}/799.mkv", follow_redirects=False).status_code == 404
        assert not [r for r in (hub.db.kv_get(KV_SESSIONS) or []) if r["tv"] == KID_TV]

        # Allowed streams redirect normally
        assert home_client.get(f"/live/{user}/{password}/11.ts", follow_redirects=False).status_code == 302
        ok_shift = home_client.get(
            f"/timeshift/{user}/{password}/60/2026-12-02:20-00/11.ts", follow_redirects=False
        )
        assert ok_shift.status_code == 302
        assert home_client.get(f"/movie/{user}/{password}/101.mp4", follow_redirects=False).status_code == 302
        assert home_client.get(f"/series/{user}/{password}/701.mkv", follow_redirects=False).status_code == 302
        assert home_client.get(f"/series/{user}/{password}/702.mkv", follow_redirects=False).status_code == 302

    # Unparseable XMLTV or empty epg_ids yields empty <tv></tv>
    assert b"<tv></tv>" in tvxtream.kids_xmltv(b"<broken", {"kids.tv"})
    assert b"<tv></tv>" in tvxtream.kids_xmltv(xml.encode(), set())


def _kids_shows(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={
        "get_series_categories": [{"category_id": "30", "category_name": "Drama"},
                                  {"category_id": "40", "category_name": "Kids"}],
        "get_series": [{"series_id": 200, "name": "Adult Show", "category_id": "30"},
                       {"series_id": 201, "name": "Kids Show", "category_id": "40"}],
        "get_series_info": {"episodes": {"1": [{"id": "701", "title": "Ep 1"}]}},
    }.get(str(request.url.params.get("action")), []))


def test_an_episode_the_hub_reads_later_plays_at_once_on_a_kids_tv(hub, home_client):
    user, password = _ready(hub, home_client, KID_TV, profile="kids")

    def press(episode: int) -> int:
        return home_client.get(f"/series/{user}/{password}/{episode}.mkv", follow_redirects=False).status_code

    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{SERVER}/player_api.php").side_effect = _kids_shows
        assert press(900) == 404  # nobody has read the show yet; the kids' lists are kept from here on
        hub.tv_catalog.store_series({"episodes": {"1": [{"id": 900}]}}, "series:thomas-creek:201")
        hub.tv_catalog.store_series({"episodes": {"1": [{"id": 901}]}}, "series:thomas-creek:200")
        assert press(900) == 302
        assert press(901) == 404


def test_a_kids_tvs_episodes_are_still_known_after_a_hub_restart(hub, home_client):
    user, password = _ready(hub, home_client, KID_TV, profile="kids")
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{SERVER}/player_api.php").side_effect = _kids_shows
        assert home_client.get("/player_api.php", params={
            "username": user, "password": password, "action": "get_series_info", "series_id": "201"}).status_code == 200
        for name in [n for n in hub.__dict__ if n.startswith("_xtream_")]:
            del hub.__dict__[name]  # what a restart forgets
        got = home_client.get(f"/series/{user}/{password}/701.mkv", follow_redirects=False)
        assert got.status_code == 302


def test_a_kids_tv_does_not_wait_for_old_lists_to_be_read_again(hub, monkeypatch):
    from hub.routes import tvxtream as routes

    calls = 0
    gate = asyncio.Event()

    async def slow(_h, _provider, action):
        nonlocal calls
        calls += 1
        if calls > 6:
            await gate.wait()
        if action.endswith("_categories"):
            return json.dumps([{"category_id": "40", "category_name": "Kids"}]).encode()
        new = calls > 6
        return json.dumps([{"stream_id": 2 if new else 1, "series_id": 2 if new else 1, "category_id": "40"}]).encode()

    async def run():
        first = await routes._kid_sets(hub, "thomas-creek")
        assert first["vod_ids"] == {"1"} and calls == 6
        cache = routes._kid_sets_cache(hub)
        key = next(iter(cache))
        cache[key] = (time.time() - tvxtream.KEPT_S - 1, first)
        # Two presses while the lists are read again: both get the kept answer, one read runs.
        for _ in range(2):
            assert await asyncio.wait_for(routes._kid_sets(hub, "thomas-creek"), 1) is first
        await asyncio.sleep(0.05)
        assert calls == 7
        gate.set()
        await hub.__dict__["_xtream_kid_building"][key]
        assert (await routes._kid_sets(hub, "thomas-creek"))["vod_ids"] == {"2"} and calls == 12
        # Sets older than the lists may be are never used.
        cache[key] = (time.time() - tvxtream.SHELF_KEEP_S - 1, {**first, "vod_ids": {"9"}})
        assert (await routes._kid_sets(hub, "thomas-creek"))["vod_ids"] == {"2"}

    monkeypatch.setattr(routes, "_whole_or_ask", slow)
    monkeypatch.setattr(hub.tv_catalog, "_kid_names", lambda: {"kids"})
    asyncio.run(run())


def test_xtream_key_lives_in_vault_and_migrates_from_legacy_kv(hub):
    # Fresh key lands in vault, not SQLite kv.
    pw1 = tvxtream.password_for(hub, TV_ID, "thomas-creek")
    assert hub.vault.has(tvxtream.KEY)
    assert not hub.db.kv_get(tvxtream.KEY)
    assert tvxtream.password_for(hub, TV_ID, "thomas-creek") == pw1

    # Legacy key in SQLite kv migrates seamlessly into vault with identical derived passwords.
    legacy = "a" * 64
    hub.vault.delete(tvxtream.KEY)
    hub.db.kv_set(tvxtream.KEY, legacy)
    migrated_pw = tvxtream.password_for(hub, TV_ID, "thomas-creek")
    assert hub.vault.get(tvxtream.KEY) == legacy
    assert hub.db.kv_get(tvxtream.KEY) == ""
    assert tvxtream.password_for(hub, TV_ID, "thomas-creek") == migrated_pw


def test_the_login_a_tv_is_given_works_whoever_asked_first(hub, home_client):
    """Dec 27 2026: once one TV had used its login, the next settings any TV read carried a login that was refused."""
    hub.db.kv_set(tvxtream.KEY, "b" * 64)  # as it was kept before the vault
    before = tvxtream.hmac.new(b"b" * 64, f"xt:{TV_ID}:thomas-creek".encode(), hashlib.sha256).hexdigest()[:32]
    keys = {}
    for tv in (TV_ID, KID_TV):
        _library(hub)
        _login(hub)
        keys[tv] = (Key(), Clock())
        _enroll(home_client, keys[tv][0], tv, "A room")
        hub.tv_app.set_tv(tv, status="approved", room="living_room", profile="adult")

    def given(tv):
        key, clock = keys[tv]
        (row,) = _config(home_client, key, clock.next(), caps=[tvxtream.CAP], install_id=tv).json()["playlists"]
        return row["username"], row["password"]

    logins = {}
    for tv in (TV_ID, KID_TV, TV_ID, KID_TV):
        user, password = given(tv)
        assert tvxtream.check(hub, user, password, HOME_IP[0])[0] == tv, "the login it was just given"
        assert logins.setdefault(tv, password) == password, "and the same one every time"
    assert logins[TV_ID] == before, "a login saved on a TV before the key moved still works"
    # A second key left in the database by the hub that had this bug is cleared, and never used.
    hub.db.kv_set(tvxtream.KEY, "c" * 64)
    assert given(TV_ID)[1] == before and not hub.db.kv_get(tvxtream.KEY)


def test_shelf_put_cleans_up_temp_files_on_failure(tmp_path, monkeypatch):
    from pathlib import Path

    shelf = tvxtream.Shelf(tmp_path / "shelf")

    def boom(_self, _target):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", boom)
    try:
        shelf.put("thomas-creek", "get_vod_streams", b"[]")
    except OSError:
        pass
    assert not list((tmp_path / "shelf").glob("*.part"))



def test_a_kids_tv_leaves_out_what_the_provider_files_under_kids_but_is_rated_for_teens(hub, home_client, people,
                                                                                       monkeypatch):
    from hub import kidcerts, kidratings

    user, password = _ready(hub, home_client, KID_TV, profile="kids")
    children = kidratings.children(hub)
    kidratings.set_level(hub, children[0]["id"], "kid")
    for other in children[1:]:
        kidratings.set_level(hub, other["id"], "little")
    certs = kidcerts.store(hub)
    monkeypatch.setattr(certs, "can_look_up", lambda: True)
    monkeypatch.setattr(certs, "kick", lambda: None)
    now = time.time()
    certs.known = {"tv:1": {"c": "TV-14", "t": now}, "tv:2": {"c": "TV-Y7", "t": now}, "tv:3": {"c": "TV-Y", "t": now},
                   "movie:9": {"c": "PG-13", "t": now}, "movie:8": {"c": "G", "t": now}}
    cats = [{"category_id": "40", "category_name": "Kids"}]
    series = [{"series_id": n, "name": f"Show {n}", "category_id": "40", "tmdb": str(n), "rating": "8.1"}
              for n in (1, 2, 3, 4)]
    films = [{"stream_id": n, "name": f"Film {n}", "category_id": "40", "tmdb": str(n)} for n in (8, 9)]
    live = [{"stream_id": 11, "name": "Cartoon Live", "category_id": "40"},
            {"stream_id": 12, "name": "24/7 HAPPY TREE FRIENDS", "category_id": "40"}]

    def reply(request: httpx.Request) -> httpx.Response:
        action = str(request.url.params.get("action"))
        return httpx.Response(200, json=cats if action.endswith("_categories") else {
            "get_series": series, "get_vod_streams": films, "get_live_streams": live}.get(action, {"info": {}}))

    def ask(action: str, **more: str):
        return home_client.get("/player_api.php",
                               params={"username": user, "password": password, "action": action, **more})

    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{SERVER}/player_api.php").side_effect = reply
        assert [r["series_id"] for r in ask("get_series").json()] == [2, 3]  # not the teen one, nor the unknown one
        assert "tv:4" in certs.pending  # the unknown one is looked up for the next time
        assert [r["stream_id"] for r in ask("get_vod_streams").json()] == [8]
        assert [r["stream_id"] for r in ask("get_live_streams").json()] == [11]
        assert ask("get_series_info", series_id="1").status_code == 404
        assert ask("get_series_info", series_id="2").status_code == 200
        assert home_client.get(f"/movie/{user}/{password}/9.mp4", follow_redirects=False).status_code == 404
        # A TV that opens as the little one holds only what that child may watch.
        tvs = hub.tv_app.tvs()
        little = next((c for c in children[1:]), children[0])
        kidratings.set_level(hub, little["id"], "little")
        tvs[KID_TV]["opens_as"] = little["id"]
        hub.tv_app._save_tvs(tvs)
        assert [r["series_id"] for r in ask("get_series").json()] == [3]
        assert ask("get_series_info", series_id="2").status_code == 404


def test_a_family_tv_learns_what_each_child_may_see_of_its_whole_lists(hub, home_client, people, monkeypatch):
    from hub import kidcerts, kidratings

    _ready(hub, home_client)
    theo, dylan = people["phones"]["Theo"], people["phones"]["Dylan"]
    child = next(p for p in kidratings.children(hub) if p["name"] == "Theo")
    kidratings.set_level(hub, child["id"], "kid")
    certs = kidcerts.store(hub)
    monkeypatch.setattr(certs, "can_look_up", lambda: True)
    monkeypatch.setattr(certs, "kick", lambda: None)
    now = time.time()
    certs.known = {"tv:1": {"c": "TV-14", "t": now}, "tv:2": {"c": "TV-Y7", "t": now}, "tv:3": {"c": "TV-Y", "t": now},
                   "movie:9": {"c": "PG-13", "t": now}, "movie:8": {"c": "G", "t": now}}
    cats = [{"category_id": "40", "category_name": "Kids"}, {"category_id": "41", "category_name": "Drama"}]
    answers = {
        "get_series": [{"series_id": n, "name": f"Show {n}", "category_id": "40", "tmdb": str(n)} for n in (1, 2, 3)],
        "get_vod_streams": [{"stream_id": n, "name": f"Film {n}", "category_id": c, "tmdb": str(n)}
                            for n, c in ((8, "40"), (9, "40"), (7, "41"))],
        "get_live_streams": [{"stream_id": 11, "name": "Cartoon Live", "category_id": "40"},
                             {"stream_id": 12, "name": "News", "category_id": "41"}],
    }
    path = "/v1/tv/kids/titles"
    with respx.mock(assert_all_called=False) as mock:
        api = mock.get(f"{SERVER}/player_api.php")
        api.side_effect = httpx.ConnectError("down")
        # Nothing read yet: said so, and not an empty list, which would leave the child's TV blank.
        first = dylan.client.get(path, headers=dylan.h, params={"person": child["id"]}).json()
        assert first["providers"] == {} and first["waiting"] == ["thomas-creek"]
        api.side_effect = lambda request: (
            httpx.Response(500) if request.url.params.get("action") == "get_series" else
            httpx.Response(200, json=answers.get(str(request.url.params.get("action")), cats)))
        half = dylan.client.get(path, headers=dylan.h, params={"person": child["id"]}).json()
        assert half["waiting"] == ["thomas-creek"]  # the shows couldn't be read: not "no shows"
        api.side_effect = lambda request: httpx.Response(
            200, json=answers.get(str(request.url.params.get("action")), cats))
        got = dylan.client.get(path, headers=dylan.h, params={"person": child["id"]})
        assert got.json()["providers"] == {"thomas-creek": {"live": ["11"], "movies": ["8"], "series": ["2", "3"]}}
        assert got.json()["waiting"] == [] and got.json()["level"] == "G,PG,TV-G,TV-Y,TV-Y7,TV-Y7-FV"
        same = dylan.client.get(path, headers={**dylan.h, "If-None-Match": got.headers["etag"]},
                                params={"person": child["id"]})
        assert same.status_code == 304
        # A stricter level answers at once, not when the kept answer is old.
        told = hub.tv_app.config_version()
        kidratings.set_level(hub, child["id"], "little")
        assert hub.tv_app.config_version() == told + 1  # and the TVs hear that they should ask again
        less = theo.client.get(path, headers=theo.h).json()
        assert less["providers"]["thomas-creek"]["series"] == ["3"] and less["version"] != got.json()["version"]
        # A grown-up watching as themselves has no such list.
        assert dylan.client.get(path, headers=dylan.h).status_code == 400
        assert PASSWORD not in got.text


def test_a_childs_titles_are_the_ones_a_kids_tv_is_sent_and_are_made_before_a_tv_asks(hub, home_client, people,
                                                                                     monkeypatch):
    """The two must never drift: a family TV with the child picked shows what the kids' TV shows."""
    from hub import kidcerts, kidratings
    from hub.routes import tvxtream as routes

    user, password = _ready(hub, home_client, KID_TV, profile="kids")
    child = next(p for p in kidratings.children(hub) if p["name"] == "Theo")
    kidratings.set_level(hub, child["id"], "kid")
    tvs = hub.tv_app.tvs()
    tvs[KID_TV].update(opens_as=child["id"], caps=["hub_xtream"])
    hub.tv_app._save_tvs(tvs)
    certs = kidcerts.store(hub)
    monkeypatch.setattr(certs, "can_look_up", lambda: True)
    monkeypatch.setattr(certs, "kick", lambda: None)
    now = time.time()
    ratings = ["G", "PG", "PG-13", "R", "", None]
    certs.known = {f"{kind}:{n}": {"c": ratings[n % 6], "t": now} for kind in ("movie", "tv") for n in range(60)
                   if ratings[n % 6] is not None}
    cats = [{"category_id": "40", "category_name": "Kids"}, {"category_id": "41", "category_name": "Drama"}]
    where = [{"category_id": "40"}, {"category_id": "41"}, {"category_id": "41", "category_ids": [41, 40]}]
    answers = {
        "get_series": [{"series_id": n, "name": f"Show {n}", "tmdb": str(n), **where[n % 7 % 3]} for n in range(60)],
        "get_vod_streams": [{"stream_id": n, "name": f"Film {n}", "tmdb": str(n), **where[n % 7 % 3]}
                            for n in range(60)],
        "get_live_streams": [{"stream_id": n, "name": f"Channel {n}", **where[n % 3]} for n in range(9)],
    }
    dylan = people["phones"]["Dylan"]
    with respx.mock(assert_all_called=False) as mock:
        api = mock.get(f"{SERVER}/player_api.php")
        api.side_effect = lambda request: httpx.Response(
            200, json=answers.get(str(request.url.params.get("action")), cats))
        asyncio.run(routes.warm(hub))
        made = AsyncMock(side_effect=AssertionError("made while a TV waits"))
        monkeypatch.setattr(routes, "_build_kid_sets", made)
        got = dylan.client.get("/v1/tv/kids/titles", headers=dylan.h, params={"person": child["id"]}).json()
        mine = got["providers"]["thomas-creek"]
        for action, field, name in (("get_live_streams", "stream_id", "live"),
                                    ("get_vod_streams", "stream_id", "movies"), ("get_series", "series_id", "series")):
            sent = home_client.get("/player_api.php",
                                   params={"username": user, "password": password, "action": action}).json()
            assert sent and sorted(str(row[field]) for row in sent) == mine[name]
