"""Subtitles for titles that have none: both services, Plex titles, the best one first, and what somebody picked."""

from __future__ import annotations

import io
import zipfile

import httpx
import respx

from hub import playersubs, subchoice, subdl
from tests.test_player_hub import OS_SEARCH, SRT, _library, _two_episodes, _with_tmdb
from tests.test_tv_plex import MOVIES, PLEX, plex  # noqa: F401 - the fixture

EPISODE = "episode_id=ep:thomas-creek:901"
LIST = "/v1/tv/phone/subtitles"
CHOICE = "/v1/tv/phone/subtitles/choice"


def _sd(name, path="/subtitle/11-22.zip", **more):
    return {"release_name": name, "url": path + "?api_key=never-kept", "language": "EN", "lang": "english", **more}


def _zip(**files):
    box = io.BytesIO()
    with zipfile.ZipFile(box, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return box.getvalue()


def _line(words):
    return f"1\n00:00:01,000 --> 00:00:02,000\n{words}\n"


def _show(hub, monkeypatch):
    _library(hub)
    _two_episodes(hub)
    _with_tmdb(hub, monkeypatch)


def test_subdl_fills_in_and_a_season_pack_gives_this_episode(hub, people, monkeypatch):
    _show(hub, monkeypatch)
    hub.vault.set(subdl.KEY, "sd-test-key")
    dylan = people["phones"]["Dylan"]
    pack = _zip(**{"Cartoon.S01E01.srt": _line("First" * 50), "Cartoon.S01E02.srt": _line("Second one"),
                   "readme.txt": "hi"})
    with respx.mock(assert_all_called=False) as mock:
        asked = mock.get(subdl.API).mock(return_value=httpx.Response(200, json={"status": True, "subtitles": [
            _sd("Cartoon Show S01 COMPLETE", season=1, full_season=True),
            _sd("Cartoon.Show.S01E03", "/subtitle/1-3.zip", season=1, episode=3),
            _sd("German", "/subtitle/1-4.zip", season=1, episode=2) | {"language": "DE"},
            _sd("elsewhere", "https://evil.example/subtitle/1-5.zip", season=1, episode=2)]}))
        mock.get(subdl.FILES + "/subtitle/11-22.zip").mock(return_value=httpx.Response(200, content=pack))
        got = dylan.client.get(f"{LIST}?{EPISODE}", headers=dylan.h)
        subs = got.json()["subtitles"]
        assert [s["label"] for s in subs] == ["Cartoon Show S01 COMPLETE"]
        assert subs[0]["id"].isdigit() and len(subs[0]["id"]) == 12          # installed apps take digits only
        assert "key" not in got.text and set(subs[0]) == {"id", "lang", "label", "hearing_impaired", "downloads", "url"}
        q = dict(asked.calls.last.request.url.params)
        assert (q["tmdb_id"], q["type"], q["season_number"], q["episode_number"]) == ("1396", "tv", "1", "2")
        text = dylan.client.get(subs[0]["url"], headers=dylan.h).text
        assert "Second one" in text and "First" not in text


def test_both_services_are_one_list_and_one_down_is_asked_again_soon(hub, people, monkeypatch):
    _show(hub, monkeypatch)
    hub.vault.set(playersubs.KEY, "os-test-key")
    hub.vault.set(subdl.KEY, "sd-test-key")
    dylan = people["phones"]["Dylan"]
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{playersubs.API}/subtitles").mock(return_value=httpx.Response(200, json=OS_SEARCH))
        mock.get(subdl.API).mock(side_effect=httpx.ConnectError("down"))
        out = dylan.client.get(f"{LIST}?{EPISODE}", headers=dylan.h).json()
        assert [s["id"] for s in out["subtitles"]] == ["222", "111"] and "reason" not in out
        kept = hub.db.kv_get(playersubs.KV)["ep:thomas-creek:901|en"]["until"]
        import time
        assert kept < time.time() + playersubs.KEEP_FAILED_S + 5


def test_a_used_up_day_puts_the_other_service_first(hub, people, monkeypatch):
    _show(hub, monkeypatch)
    hub.vault.set(playersubs.KEY, "os-test-key")
    hub.vault.set(subdl.KEY, "sd-test-key")
    dylan = people["phones"]["Dylan"]
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{playersubs.API}/subtitles").mock(return_value=httpx.Response(200, json=OS_SEARCH))
        mock.post(f"{playersubs.API}/download").mock(return_value=httpx.Response(406, json={"message": "limit"}))
        mock.get(subdl.API).mock(return_value=httpx.Response(200, json={"status": True, "subtitles": [
            _sd("Cartoon.Show.S01E02.HDTV", season=1, episode=2)]}))
        subs = dylan.client.get(f"{LIST}?{EPISODE}", headers=dylan.h).json()["subtitles"]
        assert subs[0]["id"] == "222"
        no = dylan.client.get(subs[0]["url"], headers=dylan.h)
        assert no.status_code == 429 and "tomorrow" in no.json()["message"]
        again = dylan.client.get(f"{LIST}?{EPISODE}", headers=dylan.h).json()["subtitles"]
        assert again[0]["label"] == "Cartoon.Show.S01E02.HDTV" and len(again) == 3


def test_what_was_picked_comes_up_by_itself_here_and_in_the_next_episode(hub, people, monkeypatch):
    _show(hub, monkeypatch)
    hub.vault.set(playersubs.KEY, "os-test-key")
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]

    def pick(**body):
        return dylan.client.post(CHOICE, headers=dylan.h, json={"episode_id": "ep:thomas-creek:901", **body})

    def start(episode="901", who=dylan, extra=""):
        return who.client.get(f"{LIST}?episode_id=ep:thomas-creek:{episode}&auto=1{extra}", headers=who.h).json()

    with respx.mock(assert_all_called=False) as mock:
        search = mock.get(f"{playersubs.API}/subtitles").mock(return_value=httpx.Response(200, json=OS_SEARCH))
        # Nobody asked for subtitles: starting a title searches nothing.
        assert start() == {"subtitles": []} and search.call_count == 0
        assert pick(what="found", id="111").status_code == 404                  # not offered yet
        listed = dylan.client.get(f"{LIST}?{EPISODE}", headers=dylan.h).json()
        assert "pick" not in listed
        assert pick(what="found", id="111", offset_s=-1.5).status_code == 200
        out = start()
        assert out["pick"] == "111"
        assert {s["id"]: s.get("offset_s") for s in out["subtitles"]} == {"222": None, "111": -1.5}
        assert start(extra="&own=1&on=1")["pick"] == "111" and start("900", extra="&own=1&on=1") == {"subtitles": []}
        assert start("900")["pick"] == "222"                                    # its best one, not the other's file
        assert start(who=theo) == {"subtitles": []}                             # somebody else's screen
        # Off for this one is off for the next, and beats a TV that says always.
        assert pick(what="off").status_code == 200
        assert start(extra="&on=1") == {"subtitles": []} and start("900") == {"subtitles": []}
        assert start(who=theo, extra="&on=1")["pick"] == "222"
        assert pick(what="found", id="111", offset_s=500).status_code == 422
        assert pick(what="found").status_code == 404 and pick(what="loud").status_code == 422


def test_a_tvs_own_setting_switches_them_on_in_its_language(hub, home_client, people, monkeypatch):
    from tests.test_tv_who import _tv

    _show(hub, monkeypatch)
    hub.vault.set(playersubs.KEY, "os-test-key")
    tv = _tv(hub, home_client, profile="kids")
    assert home_client.post("/v1/tv/settings", headers=tv,
                            json={"settings": {"player": {"subtitles": "en"}}}).status_code == 200
    with respx.mock(assert_all_called=False) as mock:
        search = mock.get(f"{playersubs.API}/subtitles").mock(return_value=httpx.Response(200, json=OS_SEARCH))
        out = home_client.get(f"{LIST}?{EPISODE}&auto=1", headers=tv).json()
        assert out["pick"] == "222" and dict(search.calls.last.request.url.params)["languages"] == "en"


def test_a_plex_title_uses_the_file_beside_it_and_keeps_the_rating_rule(plex, hub, people):  # noqa: F811
    film = {**MOVIES["MediaContainer"]["Metadata"][1], "duration": 7000000, "Media": [{"Part": [{
        "key": "/library/parts/10/a.mkv", "file": "/media/Alien (1979)/Alien.1979.BluRay.x264-GRP.mkv", "Stream": [
            {"streamType": 3, "codec": "srt", "languageTag": "en", "key": "/library/streams/77"},
            {"streamType": 3, "codec": "srt", "languageTag": "de", "key": "/library/streams/78"},
            {"streamType": 3, "codec": "pgs", "languageTag": "en"}]}]}]}
    plex.get(f"{PLEX}/library/metadata/43").mock(
        return_value=httpx.Response(200, json={"MediaContainer": {"Metadata": [film]}}))
    plex.get(f"{PLEX}/library/streams/77").mock(return_value=httpx.Response(200, content=SRT.encode("cp1252")))
    hub.vault.set(playersubs.KEY, "os-test-key")
    rows = [{"attributes": {"language": "en", "release": name, "download_count": n, "files": [{"file_id": i}]}}
            for i, name, n in ((1, "Alien.1979.WEB-DL", 900), (2, "Alien.1979.BluRay.x264-GRP", 5))]
    search = plex.get(f"{playersubs.API}/subtitles").mock(return_value=httpx.Response(200, json={"data": rows}))
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    got = dylan.client.get(f"{LIST}?movie_id=vod:plex:43", headers=dylan.h)
    assert got.status_code == 200, got.text
    subs = got.json()["subtitles"]
    # Plex's own file, then the one made for this very release, then the popular one.
    assert [s["label"] for s in subs] == ["From your Plex library", "Alien.1979.BluRay.x264-GRP", "Alien.1979.WEB-DL"]
    assert dict(search.calls.last.request.url.params) == {"languages": "en", "tmdb_id": "348"}
    assert "Hello there" in dylan.client.get(subs[0]["url"], headers=dylan.h).text
    assert dylan.client.post(CHOICE, headers=dylan.h,
                             json={"plex_id": "43", "what": "found", "id": subs[0]["id"]}).status_code == 200
    assert theo.client.get(f"{LIST}?plex_id=43", headers=theo.h).status_code == 404
    assert theo.client.get(subs[0]["url"], headers=theo.h).status_code == 404
    assert theo.client.post(CHOICE, headers=theo.h, json={"plex_id": "43", "what": "off"}).status_code == 404
    assert dylan.client.get(f"{LIST}?plex_id=4x3", headers=dylan.h).status_code == 400


def test_zips_and_kept_choices_stay_small(hub):
    assert subdl.from_zip(b"not a zip", None, None, "en") is None
    both = _zip(**{"film-ger.srt": _line("Hallo" * 40), "film-eng.srt": _line("Hello")})
    assert b"Hello" in (subdl.from_zip(both, None, None, "en") or b"")
    other = _zip(**{"Show.S01E07.srt": _line("seven")})
    assert subdl.from_zip(other, 1, 2, "en") is None                    # never another episode's words
    big = _zip(**{"a.srt": "x" * (subdl.MAX_FILE + 1)})
    assert subdl.from_zip(big, None, None, "en") is None
    for i in range(subchoice.MAX_OWNER + 20):
        subchoice.remember(hub, "tv:x", f"vod:a:{i}", None, what="off", now=float(i))
    kept = hub.db.kv_get(subchoice.KV)["who"]["tv:x"]
    assert len(kept) == subchoice.MAX_OWNER and "t:vod:a:0" not in kept
