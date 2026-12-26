"""Music on the wall (hub/wallmusic.py): the speakers, what they play together, and the library."""

from __future__ import annotations

import io
import time
from datetime import datetime, timezone

import pytest
from PIL import Image

from hub import wallmusic
from hub.adapters.base import NoAnswer, ServiceError

from .test_wall_screens import _tablet

LIVING, OFFICE, DEN, AVR = ("media_player.living_room", "media_player.office", "media_player.garage_2",
                            "media_player.denon_avr")
GARAGE = "media_player.garage"
TWIN = {LIVING: "media_player.living_room_2", OFFICE: "media_player.office_2", AVR: "media_player.denon_avr_2"}
FEATURES = 1 | 2 | 4 | 8 | 16 | 32 | 2048 | 4096 | 16384 | 32768 | 262144 | 524288
MIX = "library://playlist/103"


def _iso(ago: float = 0.0) -> str:
    return datetime.fromtimestamp(time.time() - ago, timezone.utc).isoformat()


class Socket:
    """Home Assistant's websocket, as far as the library needs it."""

    ready = True

    def __init__(self):
        self.asked, self.fail = [], {}

    async def request(self, msg, timeout=None):  # noqa: ASYNC109  as the real one
        self.asked.append(msg)
        service = msg.get("service") or msg["type"]
        if service in self.fail and self.fail[service]:
            raise self.fail[service].pop(0)
        if service == "get_library":
            d = msg["service_data"]
            if d.get("favorite") and d["media_type"] != "playlist":
                return {"response": {"items": []}}
            return {"response": {"items": {"playlist": [
                {"media_type": "playlist", "uri": MIX, "name": "Classic Christmas Music", "version": "",
                 "image": "http://10.9.8.7:8095/imageproxy?path=x"},
                {"media_type": "playlist", "uri": "library://playlist/7", "name": "Calm ", "version": ""},
                {"media_type": "playlist", "uri": "library://playlist/8", "name": "Calm", "version": ""}],
                "radio": [{"media_type": "radio", "uri": "library://radio/4", "name": "Jazz FM", "version": ""}]}
                .get(d["media_type"], [])}}
        if service == "search":
            return {"response": {"tracks": [{"media_type": "track", "uri": "spotify--Ab1://track/abc", "name": "Ice",
                                             "artists": [{"name": "Snow"}], "explicit": True}],
                                 "artists": [], "albums": [], "playlists": [], "radio": [], "podcasts": [
                                     {"media_type": "podcast", "uri": "x://podcast/1", "name": "Talk"}]}}
        if service == "media_player/browse_media":
            return {"children": [{"title": "Wham! - Last Christmas", "media_content_id": "library://track/5",
                                  "can_play": True, "thumbnail": None},
                                 {"title": "A folder", "media_content_id": "library://folder/5", "can_play": False}]}
        return {"response": {}}


def _speaker(hub, eid, name, uid, platform="sonos", area=None, state="idle", twin=None, **attrs):
    base = {"friendly_name": name, "supported_features": FEATURES, "volume_level": 0.3, "is_volume_muted": False,
            "group_members": [eid]}
    hub.home.states[eid] = {"entity_id": eid, "state": state, "attributes": {**base, **attrs},
                            "last_updated": _iso(60), "last_changed": _iso(60)}
    hub.home.entity_meta[eid] = {"platform": platform, "unique_id": uid}
    if area:
        hub.home.entity_area[eid] = area
    if twin:
        hub.home.states[twin] = {"entity_id": twin, "state": "idle", "attributes": dict(base, group_members=[twin]),
                                 "last_updated": _iso(60), "last_changed": _iso(60)}
        hub.home.entity_meta[twin] = {"platform": "music_assistant", "unique_id": uid, "config_entry_id": "entry1"}


@pytest.fixture
def house(hub, home_client, people):
    hub.config.hub.dry_run = False
    hub.home.states = {k: v for k, v in hub.home.states.items() if not k.startswith("media_player.")}
    hub.home.areas.update(kitchen={"id": "kitchen", "name": "Kitchen"}, theater={"id": "theater", "name": "Basement"},
                          den={"id": "den", "name": "Den"}, garage={"id": "garage", "name": "Garage"})
    _speaker(hub, LIVING, "Living Room", "R1", twin=TWIN[LIVING], area="kitchen")
    _speaker(hub, OFFICE, "Office", "R2", twin=TWIN[OFFICE])
    _speaker(hub, GARAGE, "Garage", "R3", area="garage")
    _speaker(hub, DEN, "Garage", "R4", area="den", source_list=["Line-in"])
    _speaker(hub, AVR, "Denon AVR-S730H", "77", platform="heos", area="theater", twin=TWIN[AVR])
    _speaker(hub, "media_player.old", "Shed", "R9", state="unavailable")
    _speaker(hub, "media_player.tv", "Some TV", "C1", platform="cast")
    hub.ha.ws = Socket()
    return _tablet(hub, home_client, "Kitchen Wall", "android-wall")


def _get(ph, path="", **params):
    return ph.client.get(f"/v1/wall/music{path}", headers=ph.h, params=params)


def _post(ph, path, **body):
    return ph.client.post(f"/v1/wall/music/{path}", headers=ph.h, json=body)


def _plays(hub, eid, title="Ice", state="playing", ago=10.0, **attrs):
    st = hub.home.states[eid]
    st.update(state=state, last_changed=_iso(ago))
    st["attributes"].update(media_title=title, **attrs)


def test_real_speakers_only_each_once_and_named_by_place(house):
    b = _get(house).json()
    assert [s["name"] for s in b["speakers"]] == ["Basement", "Den", "Garage", "Living Room", "Office"]
    assert b["mine"] == LIVING, "the one in the tablet's room"
    assert b["line"] == "Nothing is playing"
    by = {s["id"]: s for s in b["speakers"]}
    assert by[LIVING]["kind"] == by[OFFICE]["kind"] != by[AVR]["kind"]
    assert by[LIVING]["room_id"] == "kitchen" and "room_id" not in by[OFFICE], "as in the drawing of the house"
    assert by[DEN]["line_in"] and not by[DEN]["library"] and by[LIVING]["library"]


def test_what_plays_comes_first_with_its_place_and_buttons(hub, house):
    _plays(hub, OFFICE, "Zoo", artist=None, media_artist="Snow", media_duration=200, media_position=50,
           media_position_updated_at=_iso(20), entity_picture="/api/media_player_proxy/x?cache=1", shuffle=False)
    g = _get(house).json()["groups"][0]
    assert (g["name"], g["state"], g["line"]) == ("Office", "playing", "Zoo · Snow")
    assert g["position_s"] == 50 and 19 <= g["position_age_s"] <= 22 and g["seek"] and g["shuffle"] is False
    assert [k["key"] for k in g["buttons"]] == ["prev", "pause", "next"]
    assert g["everywhere"] == "Play in 3 more rooms?", "asked before the whole house plays; the other make can't join"
    first = g["art_url"]
    assert first.startswith(f"/v1/media/player-art/{OFFICE}?v=")
    hub.home.states[OFFICE]["attributes"]["entity_picture"] = "/api/media_player_proxy/x?cache=2"
    assert _get(house).json()["groups"][0]["art_url"] != first, "another song, another address"


def test_paused_days_ago_is_not_on_but_can_go_on(hub, house):
    _plays(hub, OFFICE, "PILLOWTALK", state="paused", ago=3 * 86400)
    g = next(g for g in _get(house).json()["groups"] if g["id"] == OFFICE)
    assert g["state"] == "idle" and g["line"] == "Last: PILLOWTALK" and [k["key"] for k in g["buttons"]] == ["play"]


def test_a_tv_s_sound_is_said_as_that_and_takes_no_skips(hub, house):
    _plays(hub, LIVING, "TV", source="TV", media_duration=10, media_position=1)
    g = _get(house).json()["groups"][0]
    assert g["title"] == "TV sound" and g["buttons"] == [] and "position_s" not in g and "seek" not in g


def test_music_assistant_s_own_player_is_steered_when_it_plays(hub, house):
    _plays(hub, LIVING, "Music Assistant")
    _plays(hub, TWIN[LIVING], "Last Christmas", app_id="music_assistant")
    assert _get(house).json()["groups"][0]["title"] == "Last Christmas"
    r = _post(house, "press", speaker=LIVING, key="next")
    assert r.status_code == 200 and hub.calls[-1] == ("media_player", "media_next_track", {"entity_id": TWIN[LIVING]})
    r = _post(house, "press", speaker=LIVING, key="pause").json()
    assert r["now"]["groups"][0]["state"] == "paused", "shown before the speaker says so itself"


def test_a_press_is_checked(hub, house):
    assert _post(house, "press", speaker=LIVING, key="explode").status_code == 400
    assert _post(house, "press", speaker="media_player.tv", key="play").status_code == 404
    assert _post(house, "press", speaker=LIVING, key="seek", position_s=5).status_code == 409
    assert _post(house, "press", speaker=LIVING, key="line_in").status_code == 409
    assert _post(house, "press", speaker=DEN, key="line_in").status_code == 200
    assert hub.calls == [("media_player", "select_source", {"entity_id": DEN, "source": "Line-in"})]


def _join(hub, *eids):
    for e in eids:
        hub.home.states[e]["attributes"]["group_members"] = list(eids)


def test_a_group_is_one_and_its_volume_keeps_the_mix(hub, house):
    _join(hub, LIVING, OFFICE)
    hub.home.states[OFFICE]["attributes"]["volume_level"] = 0.1
    g = next(g for g in _get(house).json()["groups"] if g["id"] == LIVING)
    assert g["name"] == "Living Room + 1" and g["volume"] == 20
    r = _post(house, "volume", speaker=OFFICE, volume=30, group=True).json()
    sent = {c[2]["entity_id"]: c[2]["volume_level"] for c in hub.calls}
    assert sent == {LIVING: 0.4, OFFICE: 0.2}
    assert {s["id"]: s["volume"] for s in r["now"]["speakers"]}[LIVING] == 40
    hub.calls.clear()
    _post(house, "volume", speaker=OFFICE, volume=5)
    assert [c[2] for c in hub.calls] == [{"entity_id": OFFICE, "volume_level": 0.05}]


def test_playing_together_joins_and_leaves(hub, house):
    _join(hub, LIVING, OFFICE)
    assert _post(house, "together", speaker=LIVING, speakers=[LIVING, GARAGE]).status_code == 200
    assert hub.calls == [("media_player", "join", {"entity_id": LIVING, "group_members": [GARAGE]}),
                         ("media_player", "unjoin", {"entity_id": OFFICE})]
    r = _post(house, "together", speaker=LIVING, speakers=[LIVING, AVR])
    assert r.status_code == 409 and "Basement can't play together" in r.json()["message"]


def test_everywhere_leaves_a_busy_room_alone(hub, house):
    _plays(hub, LIVING)
    _plays(hub, OFFICE, "TV", source="TV")
    r = _post(house, "press", speaker=LIVING, key="everywhere").json()
    assert set(hub.calls[0][2]["group_members"]) == {GARAGE, DEN} and len(hub.calls) == 1
    assert r["message"] == "Playing everywhere but 1 room that has its own sound on"


def test_moving_takes_the_queue_along(hub, house):
    _plays(hub, TWIN[LIVING], app_id="music_assistant")
    assert _post(house, "move", speaker=LIVING, to=AVR).status_code == 200
    assert hub.calls == [("music_assistant", "transfer_queue",
                          {"entity_id": TWIN[AVR], "source_player": TWIN[LIVING], "auto_play": True})]
    hub.calls.clear()
    _plays(hub, OFFICE)
    assert _post(house, "move", speaker=OFFICE, to=AVR).status_code == 409
    assert _post(house, "move", speaker=OFFICE, to=GARAGE).status_code == 200
    assert [c[1] for c in hub.calls] == ["join", "unjoin"]


def test_the_library_is_rows_without_doubles_or_addresses(hub, house):
    b = _get(house, "/library").json()
    assert [r["id"] for r in b["rows"]] == ["favorites", "playlists", "radio"] and not b["pending"]
    lists = b["rows"][1]["items"]
    assert [i["title"] for i in lists] == ["Classic Christmas Music", "Calm"]
    assert lists[0]["art_url"].startswith("/v1/wall/music/art/") and "10.9.8.7" not in str(b)
    asked = len(hub.ha.ws.asked)
    _get(house, "/library")
    assert len(hub.ha.ws.asked) == asked, "kept, not read again for every look"


def test_no_music_assistant_still_leaves_the_speakers(hub, house):
    for t in TWIN.values():
        hub.home.states[t]["state"] = "unavailable"
    b = _get(house, "/library").json()
    assert b["rows"] == [] and "isn't answering" in b["line"]
    assert _get(house, "/search", q="ice").status_code == 503
    assert len(_get(house).json()["groups"]) == 5


def test_play_from_the_library(hub, house):
    _get(house, "/library")
    r = _post(house, "play", speaker=LIVING, ref=MIX, how="shuffle")
    assert r.status_code == 200 and r.json()["message"] == "Starting Classic Christmas Music in Living Room"
    assert hub.calls == [
        ("media_player", "shuffle_set", {"entity_id": TWIN[LIVING], "shuffle": True}),
        ("music_assistant", "play_media", {"entity_id": TWIN[LIVING], "media_id": MIX, "media_type": "playlist",
                                           "enqueue": "replace"})]
    assert _get(house, "/library").json()["rows"][0]["id"] == "lately"
    assert _post(house, "play", speaker=GARAGE, ref=MIX).status_code == 409
    assert _post(house, "play", speaker=LIVING, ref="http://evil/x").status_code == 404


def test_a_song_in_a_list_goes_on_in_that_list(hub, house):
    _get(house, "/library")
    page = _get(house, "/item", ref=MIX).json()
    assert [i["title"] for i in page["items"]] == ["Wham! - Last Christmas"]
    assert [p["how"] for p in page["plays"]] == ["now", "shuffle", "next", "add"]
    _post(house, "play", speaker=LIVING, ref="library://track/5", inside=MIX)
    assert hub.calls[-1][2]["start_item"] == "library://track/5" and hub.calls[-1][2]["media_id"] == MIX

    async def older(domain, service, data):     # a Home Assistant that doesn't know start_item
        hub.calls.append((domain, service, data))
        if "start_item" in data:
            raise ServiceError("invalid_format", 400)

    hub.ha.call_service = older
    assert _post(house, "play", speaker=LIVING, ref="library://track/5", inside=MIX).status_code == 200
    assert hub.calls[-1][2]["media_id"] == "library://track/5"


def test_a_silent_speaker_is_said_and_not_pressed_twice(hub, house):
    _get(house, "/library")
    tries = []

    async def silent(domain, service, data):
        tries.append(service)
        raise NoAnswer("no answer")

    hub.ha.call_service = silent
    r = _post(house, "play", speaker=LIVING, ref="library://playlist/7", inside=None)
    assert r.status_code == 503 and tries.count("play_media") == 1


def test_search_and_its_fallback(hub, house):
    b = _get(house, "/search", q="ice").json()
    assert [r["id"] for r in b["rows"]] == ["tracks"]
    assert b["rows"][0]["items"][0] == {"ref": "spotify--Ab1://track/abc", "kind": "track", "title": "Ice",
                                        "line": "Snow · Explicit"}
    assert _get(house, "/search", q=" i ").status_code == 400
    hub.ha.ws.fail["search"] = [NoAnswer("slow")]
    assert "only what is in the library" in _get(house, "/search", q="ice").json()["line"]
    assert hub.ha.ws.asked[-1]["service_data"]["library_only"] is True


def test_kept_for_every_tablet(hub, house):
    _get(house, "/library")
    assert _post(house, "keep", ref=MIX).json()["kept"]
    assert _get(house, "/library").json()["rows"][0]["id"] == "kept"
    assert _get(house, "/item", ref=MIX).json()["kept"] is True
    _post(house, "keep", ref=MIX, on=False)
    assert _get(house, "/library").json()["rows"][0]["id"] == "favorites"


@pytest.mark.anyio
async def test_the_music_stops_by_itself(hub, house):
    _plays(hub, LIVING)
    b = _post(house, "sleep", speaker=LIVING, minutes=30).json()
    assert 1790 <= b["now"]["groups"][0]["sleep_s"] <= 1800
    assert _post(house, "sleep", speaker=LIVING, minutes=31).status_code == 400
    await hub.timers.tick(time.time() + 1801)
    assert hub.calls == [("media_player", "media_pause", {"entity_id": LIVING})]
    _post(house, "sleep", speaker=LIVING, minutes=30)
    _post(house, "sleep", speaker=LIVING, minutes=0)
    assert not hub.timers.pending(wallmusic.SLEEP)


def test_practice_mode_changes_nothing(hub, house):
    hub.config.hub.dry_run = True
    _get(house, "/library")
    for path, body in (("press", {"key": "play"}), ("volume", {"volume": 5}), ("play", {"ref": MIX, "how": "shuffle"}),
                       ("together", {"speakers": [LIVING, OFFICE]})):
        r = _post(house, path, speaker=LIVING, **body)
        assert r.status_code == 200 and r.json()["dry_run"], path
    assert hub.calls == []


def test_never_for_a_child(hub, house):
    pid = hub.db.device(house.device_id)["person_id"]
    hub.db.update("people", "id", pid, {"role": "child"})
    assert _get(house).status_code == 403


@pytest.mark.anyio
async def test_covers_are_small_and_never_reach_into_the_house(hub, house, monkeypatch):
    m = hub.wall_music
    buf = io.BytesIO()
    Image.new("RGBA", (1200, 1200), (255, 0, 0, 128)).save(buf, "PNG")

    async def fetch(_url):
        return buf.getvalue()

    monkeypatch.setattr(m, "_fetch", fetch)
    url = _get(house, "/library").json()["rows"][1]["items"][0]["art_url"]
    r = house.client.get(url, headers=house.h)
    assert r.status_code == 200 and Image.open(io.BytesIO(r.content)).size == (480, 480)
    assert house.client.get("/v1/wall/music/art/nope", headers=house.h).status_code == 404
    assert await m._outside("http://10.0.0.5/imageproxy?path=x")
    for bad in ("http://10.0.0.5/admin.png", "http://127.0.0.1/x", "http://169.254.169.254/x", "file:///etc/passwd"):
        assert not await m._outside(bad), bad


def test_the_small_tile_opens_the_page(hub, house):
    _plays(hub, OFFICE, "Zoo", media_artist="Snow")
    hub.wall.save_screen("tunes", {"layout": [{"tile": "music", "x": 0, "y": 0, "w": 4, "h": 3}]})
    hub.wall.assign(house.device_id, "tunes")
    t = house.client.get("/v1/wall/data", headers=house.h).json()["tiles"]["music@0,0"]
    assert "images" not in t["card"] and "rows" not in t["card"], "the app would drop the words"
    assert t["card"]["big"] == "Zoo" and t["card"]["sub"] == "Snow · Office" and t["open"] == f"music:{OFFICE}"
    assert {b["params"]["command"] for b in t["card"]["buttons"]} == {"prev", "pause", "next"}


def test_a_tile_that_names_its_speaker_stays_with_it(hub, house):
    _plays(hub, LIVING, "TV", source="TV")
    names = {"office": {"player": "Office"}, "any": {}}
    got = {}
    for k, params in names.items():
        hub.wall.save_screen(k, {"layout": [{"tile": "music", "x": 0, "y": 0, "w": 7, "h": 8, "params": params}]})
        hub.wall.assign(house.device_id, k)
        got[k] = house.client.get("/v1/wall/data", headers=house.h).json()["tiles"]["music@0,0"]
    assert got["office"]["card"]["big"] == "Pick some music" and got["office"]["open"] == f"music:{OFFICE}"
    assert got["office"]["line"] == "Also in Living Room"
    assert got["any"]["card"]["big"] == "TV sound"
