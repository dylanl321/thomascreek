"""Watch on the wall: a film or a show picked on a tablet plays on the room's TV (hub/wallmedia.py)."""

from __future__ import annotations

import asyncio
import time

import pytest

from hub import tvfind, upnext

from .test_tv_api import Key, _enroll
from .test_wall_screens import _tablet

ATV = "tv_wall_media_theater_01"
EID = "media_player.theater_box"
ROOM = "basement_main_room"
FILM = "vod:thomas-creek:1"
SHOW = "series:thomas-creek:9"


class Plex:
    enabled = True

    async def metadata(self, ident):
        return {"70": {"id": "70", "title": "Up", "kind": "movie", "rating": "PG", "year": 2009, "duration_s": 5760},
                "71": {"id": "71", "title": "Heat", "kind": "movie", "rating": "R", "year": 1995},
                "80": {"id": "80", "title": "Bluey", "kind": "show", "rating": "TV-Y"},
                "81": {"id": "81", "title": "Bluey: Camping", "kind": "episode", "rating": "TV-Y", "show": "Bluey",
                       "show_id": "80", "season": 1, "episode": 4}}.get(ident)

    async def episodes(self, _show):
        return [{"id": "81", "kind": "episode", "title": "Bluey: Camping", "season": 1, "episode": 4}]


@pytest.fixture
def tablet(hub, home_client, people, monkeypatch):
    hub.config.hub.dry_run = False
    _enroll(home_client, Key(), ATV, "Theater box")
    hub.tv_app.set_tv(ATV, status="approved", media_entity=EID)
    rows = hub.tv_app.tvs()
    rows[ATV]["model"] = "AppleTV14,1"
    hub.tv_app._save_tvs(rows)
    hub.home.states[EID] = {"entity_id": EID, "state": "off", "attributes": {
        "friendly_name": "Theater Box", "supported_features": 0xFFFFF,
        "source_list": ["Plex", "Thomas Creek TV"]}}
    hub.home.entity_area[EID] = ROOM
    hub.tv_catalog.ingest(
        vod=[{"stream_id": 1, "name": "EN - Dune (2021)", "category_id": "6"},
                {"stream_id": 2, "name": "Dune After Dark", "category_id": "7"},
                {"stream_id": 3, "name": "Dune Buggies", "category_id": "5"}],
        vod_categories=[{"category_id": "6", "category_name": "Drama"},
                        {"category_id": "7", "category_name": "FOR ADULTS"},
                          {"category_id": "5", "category_name": "Kids"}],
        series=[{"series_id": 9, "name": "Monk", "category_id": "6"}],
        series_categories=[{"category_id": "6", "category_name": "Drama"}])
    hub.tv_app.set_kids_categories(["Kids"])
    hub.tv_catalog.store_series({"info": {"name": "Monk"}, "episodes": {"1": [
        {"id": "501", "episode_num": 1, "title": "Pilot"}, {"id": "502", "episode_num": 2, "title": "Two"}]}}, SHOW)
    monkeypatch.setattr(hub, "plex", Plex())

    async def no_check():
        return None

    monkeypatch.setattr(hub.tv_catalog, "ensure", no_check)
    hub.wall_media.pause = lambda _s: asyncio.sleep(0.003)
    hub.wall.save_screen("theater", {"layout": [{"tile": "clock", "x": 0, "y": 0, "w": 4, "h": 2}], "pages": [
        {"name": "Watch", "layout": [{"tile": "media", "x": 0, "y": 0, "w": 12, "h": 8,
                                      "params": {"player": "Theater Box", "name": "Projector"}}]}]})
    ph = _tablet(hub, home_client, "Theater Wall", "android-wall", area=ROOM)
    hub.wall.assign(ph.device_id, "theater")
    return ph


def _get(ph, path, **params):
    return ph.client.get(f"/v1/wall/media{path}", headers=ph.h, params=params)


def _play(ph, ref):
    return ph.client.post("/v1/wall/media/play", headers=ph.h, json={"ref": ref})


def _plays(hub, **playing):
    hub.tv_app.record_state(ATV, {"playing": playing or None})
    rows = hub.tv_app.tvs()
    rows[ATV].update(playing=playing or None, foreground=True, state_at=time.time() + 1)
    hub.tv_app._save_tvs(rows)


def _until(ph, state):
    for _ in range(200):
        now = _get(ph, "/now").json()
        if now["state"] == state:
            return now
        time.sleep(0.01)
    raise AssertionError(now)


def _box(hub, takes=True, plays=True):
    """The Apple TV as the hub meets it: Home Assistant turns it on and opens the app, which takes the title."""

    async def call(domain, service, data):
        hub.calls.append((domain, service, data))
        if service == "turn_on":
            hub.home.states[EID]["state"] = "idle"
        if service in ("select_source", "play_media") and takes:
            asyncio.get_running_loop().call_later(0.01, take)

    def take():
        for c in hub.tv_app.pending_commands(ATV):
            hub.tv_app.ack_commands(ATV, [c["id"]])
            if plays:
                # The synthetic player has rendered this selection, even when replaying the same film.
                item = {k: c[k] for k in ("title", "movie_id", "series_id", "episode_id") if c.get(k)}
                hub.tv_app.record_state(ATV, {"command_id": c["id"], "command_ok": True,
                                              "command_observed": True, "playing": item})

    hub.ha.call_service = call


def test_a_film_starts_on_a_tv_that_was_off(hub, tablet):
    _box(hub)
    r = _play(tablet, FILM)
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "Starting Dune" and r.json()["now"]["state"] == "working"
    now = _until(tablet, "playing")
    assert now["title"] == "Dune" and now["name"] == "Projector"
    services = [c[1] for c in hub.calls]
    assert services.index("turn_on") < services.index("select_source")
    assert next(c[2] for c in hub.calls if c[1] == "select_source") == {"entity_id": EID, "source": "Thomas Creek TV"}
    assert "play_media" not in services, "a link makes tvOS ask before it opens the app"


@pytest.mark.parametrize("apps", [[], ["Plex"]])
def test_without_the_app_in_its_list_the_link_is_tried(hub, tablet, apps):
    hub.home.states[EID]["attributes"]["source_list"] = apps
    _box(hub)
    _play(tablet, FILM)
    assert _until(tablet, "playing")["title"] == "Dune"
    link = next(c[2] for c in hub.calls if c[1] == "play_media")
    assert link["media_content_type"] == "url" and link["media_content_id"].startswith("thomascreek://")


def test_an_episode_names_its_show(hub, tablet):
    _box(hub)
    assert _play(tablet, "ep:thomas-creek:502").json()["message"] == "Starting Monk · S1 E2 · Two"
    now = _until(tablet, "playing")
    assert now["title"] == "Monk" and now["episode_line"] == "S1 E2 · Two"
    assert _play(tablet, "81").json()["message"] == "Starting Bluey · S1 E4 · Camping"


def test_an_app_that_never_opens_says_so_and_plays_nothing_later(hub, tablet):
    _box(hub, takes=False)
    _play(tablet, FILM)
    now = _until(tablet, "failed")
    assert "didn't open on" in now["line"]
    assert [c[1] for c in hub.calls].count("select_source") == 2, "opened once more before giving up"
    assert hub.tv_app.pending_commands(ATV) == []


def test_a_title_the_app_took_but_does_not_play(hub, tablet):
    _box(hub, plays=False)
    _play(tablet, FILM)
    assert "isn't playing it" in _until(tablet, "failed")["line"]


def test_the_last_press_wins_and_stop_ends_a_start(hub, tablet):
    hub.wall_media.pause = lambda _s: asyncio.sleep(0.05)
    _plays(hub, title="Old", movie_id="vod:thomas-creek:3")
    hub.home.states[EID]["state"] = "playing"
    _play(tablet, FILM)
    _play(tablet, "vod:plex:70")
    for _ in range(50):
        waiting = [c["title"] for c in hub.tv_app.pending_commands(ATV)]
        if waiting:
            break
        time.sleep(0.01)
    assert waiting == ["Up"]
    assert tablet.client.post("/v1/wall/media/press", headers=tablet.h, json={"key": "stop"}).status_code == 200
    assert [c["action"] for c in hub.tv_app.pending_commands(ATV)] == ["stop"]
    assert _get(tablet, "/now").json()["state"] != "working"


def test_search_finds_both_libraries_and_never_the_grown_up_section(hub, tablet):
    hub.db.kv_set("tv.plex.index", [{"kind": "movie", "id": "72", "title": "Dune", "year": 2021, "rating": "PG-13"}])
    got = _get(tablet, "/search", q="dune").json()["items"]
    assert [(i["id"], i["title"]) for i in got] == [("vod:plex:72", "Dune"), ("vod:thomas-creek:3", "Dune Buggies")]
    assert _get(tablet, "/search", q="for adults dune").json()["items"] == []
    assert _play(tablet, "vod:thomas-creek:2").status_code == 404
    assert _get(tablet, "/search", q="d").status_code == 400


def test_a_year_written_as_a_date_is_the_same_show(hub, tablet):
    hub.db.kv_set("tv.plex.index", [{"kind": "movie", "id": "72", "title": "Ice", "year": 2006, "rating": "PG"},
                                    {"kind": "movie", "id": "73", "title": "Ice", "year": "2006-07-07",
                                     "rating": "PG"}])
    assert [i["line"] for i in _get(tablet, "/search", q="ice").json()["items"]] == ["2006"]


def test_a_show_goes_on_where_that_tv_stopped(hub, tablet, monkeypatch):
    page = _get(tablet, "/title", ref=SHOW).json()
    assert page["title"] == "Monk" and page["play"] == {"id": "ep:thomas-creek:501", "label": "Play S1 E1"}
    assert [e["number"] for e in page["seasons"][0]["episodes"]] == [1, 2]
    history = {"series": {SHOW: {"episode_id": "ep:thomas-creek:501", "position_s": 600, "duration_s": 2400}}}
    monkeypatch.setattr(upnext, "_history", lambda _h, _who: history)
    page = _get(tablet, "/title", ref=SHOW).json()
    assert page["play"]["label"] == "Resume S1 E1" and page["seasons"][0]["episodes"][0]["progress"] == 0.25
    history["series"][SHOW]["position_s"] = 2390
    assert _get(tablet, "/title", ref=SHOW).json()["play"]["label"] == "Play S1 E2"
    rows = _get(tablet, "").json()["rows"]
    assert rows[0]["id"] == "continue"
    assert _get(tablet, "/title", ref="series:plex:80").json()["play"]["id"] == "81"


def test_a_childs_tv_offers_and_plays_only_what_a_child_may_have(hub, tablet):
    _box(hub)
    hub.tv_app.set_tv(ATV, profile="kids")
    hub.db.kv_set("tv.plex.index", [{"kind": "movie", "id": "71", "title": "Dune Heat", "year": 1995, "rating": "R"}])
    found = {i["id"] for i in _get(tablet, "/search", q="dune").json()["items"]}
    assert FILM not in found and "vod:plex:71" not in found
    for ref in (FILM, "vod:plex:71", "ep:thomas-creek:501"):
        assert _play(tablet, ref).status_code == 404, ref
    assert _get(tablet, "/title", ref=SHOW).status_code == 404
    assert _play(tablet, "81").status_code == 200


def test_who_may_and_what_is_missing(hub, tablet, home_client, people):
    kitchen = _tablet(hub, home_client, "Kitchen Wall", "android-wall")
    assert _get(kitchen, "").status_code == 404, "no Watch tile on its screen"
    assert _get(kitchen, "", id="theater").status_code == 403
    theo = people["phones"]["Theo"]
    assert _get(theo, "", id="theater").status_code in (403, 404)
    hub.tv_app.set_tv(ATV, media_entity=None)
    hub.tv_app.set_tv(ATV, name="Another box")
    r = _play(tablet, FILM)
    assert r.status_code == 409 and "hasn't joined" in r.text
    tile = tablet.client.get("/v1/wall/data", headers=tablet.h).json()["tiles"]["media@0,0"]
    assert "hasn't joined" in tile["line"] and tile["media"]["now"]["ready"] is False


def test_only_a_wall_app_that_draws_it_gets_the_page(hub, tablet):
    def pages(version):
        b = tablet.client.get(f"/v1/wall/screen?app={version}", headers=tablet.h).json()
        return [p["name"] for p in b["screen"].get("pages") or []]

    assert pages("0.3.0") == [] and pages("0.4.0") == ["Watch"]
    tile = tablet.client.get("/v1/wall/data", headers=tablet.h).json()["tiles"]["media@0,0"]
    assert tile["title"] == "Watch on the projector" and tile["media"]["now"]["state"] == "off"


def test_a_view_for_what_is_on_has_its_buttons_and_nothing_to_pick(hub, tablet):
    screen = {"layout": [{"tile": "media", "x": 0, "y": 0, "w": 12, "h": 4,
                          "params": {"player": "Theater Box", "name": "Projector", "style": "now"}}]}
    hub.wall.save_screen("theater", screen)
    hub.home.states[EID]["state"] = "on"
    _plays(hub, title="Ice", kind="movie", movie_id="vod:plex:72")
    tablet.client.get("/v1/wall/screen?app=0.4.0", headers=tablet.h)
    tile = tablet.client.get("/v1/wall/data", headers=tablet.h).json()["tiles"]["media@0,0"]
    assert tile["style"] == "now" and tile["media"]["items"] == []
    assert tile["media"]["now"]["title"] == "Ice" and tile["media"]["now"]["buttons"]


def test_practice_mode_starts_nothing(hub, tablet):
    hub.config.hub.dry_run = True
    r = _play(tablet, FILM)
    assert r.json()["dry_run"] and not hub.tv_app.pending_commands(ATV) and not hub.calls


def _press(ph, key, **more):
    return ph.client.post("/v1/wall/media/press", headers=ph.h, json={"key": key, **more})


def _reports(hub, tablet, **playing):
    """The TV app's own report, as its heartbeat sends it."""
    hub.home.states[EID]["state"] = "on"
    hub.tv_app.record_state(ATV, {"playing": playing, "foreground": True})
    return _get(tablet, "/now").json()


def _sent(hub, monkeypatch):
    out = []
    publish = hub.bus.publish

    def note(event, **kw):
        if event.get("type") == "tv_remote":
            out.append({k: v for k, v in event["data"].items() if k in ("command", "position_s", "track_id")})
        return publish(event, **kw)

    monkeypatch.setattr(hub.bus, "publish", note)
    return out


TRACKS = [{"id": "a0", "name": "English", "detail": "Dolby 5.1", "on": True}, {"id": "a1", "name": "Spanish"},
          {"id": "s-off", "name": "Subtitles off", "on": True}, {"id": "s0", "name": "English"},
          {"id": "x9", "name": "Not a track"}, {"id": "s1"}]


def test_the_remote_skips_pauses_and_picks_a_language(hub, tablet, monkeypatch):
    sent = _sent(hub, monkeypatch)
    film = {"title": "Dune", "kind": "movie", "movie_id": FILM, "duration_s": 7200, "paused": False}
    now = _reports(hub, tablet, **film, position_s=600, tracks=TRACKS)
    keys = [b["key"] for b in now["buttons"]]
    assert now["seek"] and {"skip_back", "pause", "skip_forward"} <= set(keys)
    assert not {"play", "play_pause", "rewind", "fast_forward", "next"} & set(keys)
    assert [t["id"] for t in now["audio"]] == ["a0", "a1"] and [t["id"] for t in now["subtitles"]] == ["s-off", "s0"]

    now = _press(tablet, "skip_forward").json()["now"]
    assert 630 <= now["position_s"] <= 632, "the wall shows the new place before the TV reports"
    assert _press(tablet, "seek", position_s=9000).json()["now"]["position_s"] == 7195, "never past the end"
    now = _press(tablet, "pause").json()["now"]
    assert now["state"] == "paused" and "play" in [b["key"] for b in now["buttons"]] and now["position_age_s"] == 0
    now = _press(tablet, "track", track="s0").json()["now"]
    assert [t["id"] for t in now["subtitles"] if t["on"]] == ["s0"] and now["audio"][0]["on"]
    assert _press(tablet, "track", track="s7").status_code == 409
    assert _press(tablet, "seek").status_code == 400
    assert [c["command"] for c in sent] == ["seek", "seek", "pause", "track"]
    assert sent[-1]["track_id"] == "s0" and 630 <= sent[0]["position_s"] <= 632
    # The TV's own word wins again.
    now = _reports(hub, tablet, **film, position_s=100)
    assert now["state"] == "playing" and now["position_s"] == 100 and "audio" not in now


def test_an_app_that_never_says_paused_keeps_the_one_button(hub, tablet):
    now = _reports(hub, tablet, title="Dune", kind="movie", movie_id=FILM, position_s=600, duration_s=7200)
    assert now["state"] == "playing"
    assert _press(tablet, "pause").json()["now"]["state"] == "playing"


def test_next_episode(hub, tablet):
    def next_of(ep, **more):
        now = {}
        for _ in range(50):
            now = _reports(hub, tablet, title="Monk", kind="episode", episode_id=ep, series_id=SHOW, position_s=60,
                           duration_s=2400, **more)
            if now.get("next"):
                break
            time.sleep(0.01)
        return now

    now = next_of("ep:thomas-creek:501")
    assert now["next"] == {"id": "ep:thomas-creek:502", "title": "S1 E2 · Two"}
    assert "next" in [b["key"] for b in now["buttons"]]
    assert now["about"] == {"id": SHOW, "kind": "series", "episode": "ep:thomas-creek:501"}, "nothing about a shuffle"
    page = _get(tablet, "/title", ref=now["about"]["id"]).json()
    # A press on its picture opens this
    assert "ep:thomas-creek:501" in [e["id"] for x in page["seasons"] for e in x["episodes"]]
    _box(hub)
    assert _press(tablet, "next").json()["message"] == "Starting Monk · S1 E2 · Two"
    assert "next" not in next_of("ep:thomas-creek:502"), "the last one"
    assert _press(tablet, "next").status_code == 409


def test_an_episode_says_its_show_and_its_name(hub, tablet):
    """Dylan, Dec 26 2026: only "S3E9" showed, on the tablet and on the TV."""
    episode = {"kind": "episode", "episode_id": "ep:thomas-creek:502", "series_id": SHOW, "position_s": 60,
               "duration_s": 2400}
    now = _reports(hub, tablet, title="Monk · S1E2", **episode)
    assert now["title"] == "Monk" and now["line"] == "Monk · S1 E2 · Two"
    assert (now["show"], now["season"], now["episode"], now["episode_title"], now["episode_line"]) == \
        ("Monk", 1, 2, "Two", "S1 E2 · Two")
    assert now["service"] == "house"
    assert _reports(hub, tablet, title="Monk · S1E2", paused=True, **episode)["line"] == "Paused: Monk · S1 E2 · Two"
    # One the hub doesn't know keeps the TV's words.
    now = _reports(hub, tablet, title="Monk · S7E1", **{**episode, "episode_id": "ep:thomas-creek:999"})
    assert now["title"] == "Monk · S7E1" and now["line"] == "Playing Monk · S7E1" and "show" not in now


def test_a_shows_page_lists_episodes_by_their_own_names(hub, tablet):
    """The provider sends file names: the name came last and was cut off on the tablet (Dec 26 2026)."""
    hub.tv_catalog.store_series({"info": {"name": "Monk"}, "episodes": {"1": [
        {"id": "501", "episode_num": 1, "title": "EN - Monk (2002) (US) - S01E01 - Mis-Fortune & Mayhem"},
        {"id": "502", "episode_num": 2, "title": "EN - Monk (2002) (US) - S01E02"},
        {"id": "503", "episode_num": 3, "title": "Mr. Monk and the Blackout"}]}}, SHOW)
    page = _get(tablet, "/title", ref=SHOW).json()
    assert [(e["number"], e["title"]) for e in page["seasons"][0]["episodes"]] == [
        (1, "Mis-Fortune & Mayhem"), (2, "Episode 2"), (3, "Mr. Monk and the Blackout")]


def test_live_tv_has_no_timeline(hub, tablet):
    now = _reports(hub, tablet, title="News", kind="live", channel_key="xc:thomas-creek:15")
    assert "seek" not in now and "next" not in now
    assert _press(tablet, "skip_back").status_code == 409


def test_phones_do_not_get_the_tracks_in_every_event(hub, tablet):
    _reports(hub, tablet, title="Dune", kind="movie", movie_id=FILM, position_s=600, duration_s=7200, tracks=TRACKS)
    assert "tracks" not in hub.tv_app.watch_event(ATV)["playing"]


def _post(ph, path, **body):
    return ph.client.post(f"/v1/wall/media{path}", headers=ph.h, json=body)


def test_a_show_is_shuffled_and_stays_shuffled(hub, tablet, monkeypatch):
    monkeypatch.setattr("hub.wallmedia.random.shuffle", lambda order: order.reverse())
    page = _get(tablet, "/title", ref=SHOW).json()
    assert page["shuffle"] == {"id": SHOW, "label": "Shuffle"}
    ids = [e["id"] for e in page["seasons"][0]["episodes"]]
    r = _post(tablet, "/play", ref=SHOW, shuffle=True)
    assert r.status_code == 200, r.text
    order = {"order": ids[::-1], "seasons": [1]}
    for _ in range(200):
        if sent := hub.tv_app.pending_commands(ATV):
            break
        time.sleep(0.01)
    assert sent[0]["episode_id"] == ids[1] and sent[0]["shuffle"] == order
    assert "shuffle" not in hub.tv_app.tvs()[ATV]["last_play"]
    hub.tv_app.ack_commands(ATV, [sent[0]["id"]])
    _plays(hub, title="Monk", kind="episode", series_id=SHOW, episode_id=ids[1], shuffle=order)
    _until(tablet, "playing")
    for _ in range(100):
        now = _get(tablet, "/now").json()
        if now.get("next"):
            break
        time.sleep(0.01)
    assert now["next"] == {"id": ids[0], "title": "Shuffle · S1 E1"}
    _press(tablet, "next")
    for _ in range(200):
        if sent := hub.tv_app.pending_commands(ATV):
            break
        time.sleep(0.01)
    assert sent[0]["episode_id"] == ids[0] and sent[0]["shuffle"] == order, "Next doesn't end the shuffle"


def test_only_a_show_can_be_shuffled(hub, tablet):
    assert _post(tablet, "/play", ref=FILM, shuffle=True).json()["error"] == "bad_request"
    assert "shuffle" not in _get(tablet, "/title", ref=FILM).json()


def _feed(hub, monkeypatch, *cards):
    monkeypatch.setattr("hub.wallmedia.tvpicks.personal_feed",
                        lambda _h, _p, _w: {"rows": [{"id": "picks", "title": "Picked for you", "items": list(cards)}]})


DUNE = {"kind": "movie", "title": "Dune", "movie_id": FILM, "reason": "A big one for tonight"}
MONK = {"kind": "series", "title": "Monk", "series_id": SHOW, "reason": "You like a mystery"}
GONE = {"kind": "movie", "title": "Gone", "movie_id": "vod:thomas-creek:404", "reason": "Not there any more"}


def test_put_something_on_starts_one_and_something_else_the_next(hub, tablet, monkeypatch):
    _box(hub)
    _feed(hub, monkeypatch, GONE, DUNE, MONK)
    r = _post(tablet, "/something")
    assert r.status_code == 200, r.text
    now = r.json()["now"]
    assert now["state"] == "working" and now["title"] == "Dune" and now["why"] == "A big one for tonight"
    now = _until(tablet, "playing")
    assert now["why"] == "A big one for tonight"
    assert {"key": "another", "title": "Something else"} in now["buttons"]
    out = _press(tablet, "another").json()
    assert out["now"]["title"].startswith("Monk") and out["now"]["why"] == "You like a mystery"
    for c in hub.tv_app.pending_commands(ATV):
        hub.tv_app.ack_commands(ATV, [c["id"]])
    # Both had their turn: the one put on longest ago is next, not the one that is on.
    assert _press(tablet, "another").json()["now"]["title"] in ("Dune", "Monk · S1 E1 · Pilot")


def test_what_someone_picked_has_no_something_else(hub, tablet):
    _box(hub)
    _play(tablet, FILM)
    now = _until(tablet, "playing")
    assert "why" not in now and "another" not in [b["key"] for b in now["buttons"]]


def test_nothing_to_put_on_says_so(hub, tablet, monkeypatch):
    _feed(hub, monkeypatch, GONE)
    r = _post(tablet, "/something")
    assert r.status_code == 503 and "Pick something" in r.json()["message"]


def test_pick_for_me_gives_reasons_at_once_and_the_models_after(hub, tablet, monkeypatch):
    asked = []

    async def find(_h, answers, **more):
        asked.append(more)
        return {"reply": "Two for tonight", "items": [{**DUNE, "key": "dune"}], "more": True, "pending": more["plain"]}

    monkeypatch.setattr("hub.wallmedia.tvfind.find", find)
    out = _post(tablet, "/pick").json()
    assert out["pending"] and out["line"] == "Two for tonight" and out["more"]
    assert out["items"] == [{"id": FILM, "title": "Dune", "why": "A big one for tonight", "key": "dune"}]
    assert not _post(tablet, "/pick", wait=True, skip=["x"]).json()["pending"]
    assert asked[1]["skip"] == ["x"] and not asked[1]["child"]


def test_a_childs_tv_is_only_given_what_a_child_may_have(hub, tablet, monkeypatch):
    rows = hub.tv_app.tvs()
    rows[ATV]["profile"] = "kids"
    hub.tv_app._save_tvs(rows)
    heat = {"kind": "movie", "title": "Heat", "movie_id": "vod:plex:71", "rating": "R", "reason": "Loud"}
    _feed(hub, monkeypatch, heat, DUNE)
    assert _post(tablet, "/something").status_code == 503
    asked = []

    async def find(_h, _answers, **more):
        asked.append(more)
        return {"reply": "x", "items": [heat], "more": False, "pending": False}

    monkeypatch.setattr("hub.wallmedia.tvfind.find", find)
    assert _post(tablet, "/pick").json()["items"] == []
    assert asked[0]["child"] and not asked[0]["allow"](heat)


def test_pick_for_me_from_the_library_itself(hub, tablet, request):
    request.addfinalizer(tvfind.forget_answers)     # its library is kept for minutes: not for the next test
    tvfind.forget_answers()
    out = _post(tablet, "/pick", wait=True).json()
    assert not out["pending"] and {i["title"] for i in out["items"]} <= {"Dune", "Dune Buggies", "Monk"}
    assert all(i["key"] and i["id"] for i in out["items"])


def test_continue_watching_has_a_show_once(hub, tablet, monkeypatch):
    def item(ep, title, show="Monk", series=SHOW):
        return {"kind": "episode", "title": title, "subtitle": show, "series_id": series, "episode_id": ep}

    monkeypatch.setattr("hub.wallmedia.upnext.shelf", lambda *_a, **_k: {"rows": [
        {"id": "continue", "items": [item("ep:thomas-creek:501", "Pilot")]},
        {"id": "next", "items": [item("ep:thomas-creek:502", "Two"),
                                 item("ep:thomas-creek:9", "One", "Other", "series:thomas-creek:3")]}]})
    row = next(r for r in _get(tablet, "").json()["rows"] if r["id"] == "continue")
    assert [i["play"] for i in row["items"]] == ["ep:thomas-creek:501", "ep:thomas-creek:9"]


def test_restart_same_film_waits_for_the_new_selection(hub, tablet):
    _plays(hub, title="Sample", movie_id=FILM)
    hub.home.states[EID]["state"] = "playing"
    hub.wall_media.pause = lambda _s: asyncio.sleep(0.03)

    def start():
        assert _play(tablet, FILM).status_code == 200
        for _ in range(50):
            queue = hub.tv_app.pending_commands(ATV)
            if queue:
                cid = queue[0]["id"]
                hub.tv_app.ack_commands(ATV, [cid])
                return cid
            time.sleep(0.01)
        raise AssertionError("Missing restart request")

    first, second = start(), start()
    report = {"playing": {"movie_id": FILM, "title": "Sample"}, "command_ok": True}
    hub.tv_app.record_state(ATV, dict(report, command_id=first, command_observed=True))
    hub.tv_app.record_state(ATV, dict(report, command_id=second))
    _plays(hub, title="Sample", movie_id=FILM)
    time.sleep(0.08)
    assert _get(tablet, "/now").json()["state"] == "working"
    hub.tv_app.record_state(ATV, dict(report, command_id=second, command_observed=True))
    assert _until(tablet, "playing")["playback_command"]["id"] == second
