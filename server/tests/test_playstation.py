"""The PlayStation from the wall (hub/playstation.py). The helper and the console are made up: nothing is switched."""

from __future__ import annotations

import asyncio
import json
from urllib.parse import unquote

import pytest

from hub import playstation, wallactivity
from hub.playstation import ConsoleError
from hub.wallactivity import answer

from .test_tv_downloads import _sign_in
from .test_wall_activity import ON, RESTING, _screen, tablet  # noqa: F401
from .test_wall_playing import AVR, _shows

KEYS = {"id": "AA00", "type": "PS5", "data": {"RegistKey": "3161326233633464", "RP-Key": "00" * 16}}


class Helper:
    """What the service beside the hub would say."""

    def __init__(self):
        self.calls, self.refuse, self.slow = [], {}, None

    async def __call__(self, method, path, body=None, wait=0.0):
        self.calls.append((path, body))
        if path == "/press" and self.slow:
            await self.slow.wait()
        if path in self.refuse:
            raise self.refuse[path]
        return {"/health": {"ok": True}, "/pair": {"keys": KEYS},
                "/account": {"account": "AAAAAAAAAAA=", "name": "den"},
                "/sign-in": {"url": "https://auth.api.sonyentertainmentnetwork.com/2.0/oauth/authorize?x=1"},
                }.get(path, {"ok": True})

    def of(self, path):
        return [b for p, b in self.calls if p == path]


class Console:
    def __init__(self):
        self.says = RESTING

    async def __call__(self):
        return [{**answer(self.says), "host": "10.0.0.9"}] if self.says else []


@pytest.fixture
def helper(hub, monkeypatch):
    got = Helper()
    monkeypatch.setattr(hub.playstation, "_call", got)
    monkeypatch.setattr(hub.playstation, "pause", lambda _s: asyncio.sleep(0))
    monkeypatch.setattr(hub.wall_picture, "pause", lambda _s: asyncio.sleep(0))
    monkeypatch.setattr(hub.actions, "is_live", lambda _a: True)
    return got


@pytest.fixture
async def linked(hub, helper, monkeypatch):
    console = Console()
    monkeypatch.setattr(hub.wall_activity, "search", console)
    hub.vault.set(playstation.KEYS, json.dumps(KEYS))
    await hub.playstation.answers()
    await hub.wall_activity.refresh()
    return console


def _tiles(ph, style):
    data = ph.client.get("/v1/wall/data", headers=ph.h).json()["tiles"]
    screen = _screen(ph)["screen"]
    for layout in (screen["layout"], *(p["layout"] for p in screen.get("pages") or [])):
        for t in layout:
            if t["tile"] == "console" and (t.get("params") or {}).get("style") == style:
                return data[t.get("data") or f"console@{t['x']},{t['y']}"]
    return None


def _does(ph, action, params):
    return ph.client.post("/v1/actions", headers=ph.h, json={"action": action, "target": None, "params": params})


def _switches(tile):
    return [b["title"] for b in tile["card"]["buttons"]]


async def _job(hub):
    if hub.playstation._job:
        await hub.playstation._job


async def test_nothing_to_press_until_it_is_linked(hub, tablet, helper):  # noqa: F811
    assert _tiles(tablet, "power") is None
    assert _does(tablet, "console.power", {"on": True}).status_code == 409


async def test_the_main_page_turns_it_on(hub, tablet, linked):  # noqa: F811
    tile = _tiles(tablet, "power")
    assert tile["card"]["big"] == "Resting" and _switches(tile) == ["Turn on", "Play"]
    linked.says = None
    hub.wall_activity.consoles.clear()
    tile = _tiles(tablet, "power")
    assert tile["card"]["big"] == "Not answering" and not _switches(tile), "no button that can't work"


async def test_on_brings_the_projector_and_the_picture(hub, linked, helper, monkeypatch):
    turned = []

    async def look():
        return "off"

    async def turn(on):
        turned.append(on)

    monkeypatch.setattr(type(hub.projector), "enabled", property(lambda _p: True))
    monkeypatch.setattr(hub.projector, "look", look)
    monkeypatch.setattr(hub.projector, "turn", turn)
    _shows(hub, None, state="off")
    calls = []

    async def service(domain, name, data):
        calls.append((name, data.get("source")))
        if name == "turn_on":
            _shows(hub, "APPLE")
        else:
            _shows(hub, data["source"])

    monkeypatch.setattr(hub.ha, "call_service", service)
    said = await hub.playstation.run("console.power", {"on": True})
    assert said == "Turning on the PlayStation" and hub.playstation.shown()["state"] == "starting"
    linked.says = ON
    await _job(hub)
    assert helper.of("/wake") == [{"host": "10.0.0.9", "keys": KEYS}]
    assert turned == [True] and calls == [("turn_on", None), ("select_source", "PS5")]
    assert hub.playstation.shown() == {"state": "on"}


async def test_one_press_turns_it_on_and_opens_its_game(hub, tablet, linked, helper):  # noqa: F811
    assert _does(tablet, "console.play", {}).status_code == 200
    linked.says = ON
    helper.calls.clear()
    assert await hub.playstation.run("console.play", {}) and helper.of("/wake")
    await _job(hub)
    assert len(helper.of("/play")) == 1 and hub.playstation.shown() == {"state": "on"}
    helper.refuse["/play"] = ConsoleError(503, "refused", "It didn't let the hub in")
    helper.calls.clear()
    assert await hub.playstation.run("console.play", {}) == "Opening the game"
    await _job(hub)
    assert len(helper.of("/play")) == 1 and hub.playstation.shown()["line"] == "It didn't let the hub in"


async def test_one_that_never_wakes_says_what_to_set(hub, linked, helper):
    await hub.playstation.run("console.power", {"on": True})
    await _job(hub)
    assert len(helper.of("/wake")) > 1, "called again"
    now = hub.playstation.shown()
    assert now["state"] == "off" and "network options" in now["line"]


async def test_the_game_view_rests_it_and_switches_to_it(hub, tablet, linked, helper):  # noqa: F811
    linked.says = ON
    await hub.wall_activity.refresh()
    _shows(hub, "APPLE")
    screen = _screen(tablet)["screen"]
    assert screen["id"] == "basement_game" and [p["name"] for p in screen["pages"]][:2] == ["Home", "Watch"]
    card = tablet.client.get("/v1/wall/data", headers=tablet.h).json()["tiles"]["console@0,0"]["card"]
    rest = card["buttons"][-1]
    assert [b["title"] for b in card["buttons"]][-2:] == ["Rest mode", "Show it"] and rest["confirm"]


    assert screen["id"] == "basement_game" and [p["name"] for p in screen["pages"]] == ["Controller"]
    card = tablet.client.get("/v1/wall/data", headers=tablet.h).json()["tiles"]["console@0,1"]["card"]
    rest = card["buttons"][-2]
    assert [b["title"] for b in card["buttons"]][-2:] == ["Rest mode", "Show it"] and rest["confirm"]
    _shows(hub, "PS5")
    card = tablet.client.get("/v1/wall/data", headers=tablet.h).json()["tiles"]["console@0,0"]["card"]
    assert "Show it" not in [b["title"] for b in card["buttons"]]

    helper.refuse["/rest"] = ConsoleError(503, "refused", "Something else is using Remote Play on it.")
    await hub.playstation.run("console.power", {"on": False})
    await _job(hub)
    assert hub.playstation.shown() == {"state": "on", "line": "Something else is using Remote Play on it."}
    del helper.refuse["/rest"]
    linked.says = RESTING
    await hub.playstation.run("console.power", {"on": False})
    await _job(hub)
    assert hub.playstation.shown() == {"state": "off"}


async def test_its_page_has_everything_in_reach(hub, tablet, linked, helper):  # noqa: F811
    """Dylan, Dec 26 2026: "How do i turn it off ... Same things with ps5"."""
    linked.says = ON
    await hub.wall_activity.refresh()
    _shows(hub, "PS5")
    hub.home.states["media_player.receiver"]["attributes"].update(volume_level=0.4, is_volume_muted=False)

    def stage():
        return tablet.client.get("/v1/wall/data", headers=tablet.h).json()["tiles"]["console@0,0"]["stage"]

    got = stage()
    assert got["title"] == "Astro Bot" and got["line"] == "PlayStation 5, on for 0 min" and "main" not in got
    assert got["volume"]["words"] == "Volume 40" and got["volume"]["up"]["params"] == {"by": 1}
    assert [b["key"] for b in got["pad"]] == list(playstation.BUTTONS)
    assert [b["action"] for b in got["keys"]] == ["console.play"]
    assert [(b["title"], b["params"]) for b in got["off"]] == [
        ("Rest mode", {"on": False}), ("Everything off", {"on": False, "all": True})]
    _shows(hub, "APPLE")
    assert stage()["main"]["action"] == "console.show"
    # The screensaver works the same way, and has no buttons in an app that can't draw them there.
    from hub.policy import Subject

    look = await hub.wall_tiles.cards.make("console", Subject(person_id=None, role="admin", at_home=True),
                                     {"params": {"style": "look"}})
    assert look["stage"]["off"] and not look["card"]["buttons"]


async def test_the_controller_page(hub, tablet, linked, helper):  # noqa: F811
    linked.says = ON
    await hub.wall_activity.refresh()
    assert _tiles(tablet, "remote") is None, "it is on the console's own page"
    hub.db.update("devices", "id", tablet.device_id, {"app_version": "0.9.3"})
    tile = _tiles(tablet, "remote")
    assert tile["card"]["choices"] and _switches(tile)[:2] == ["PS", "▲"] and len(_switches(tile)) == 10
    assert await hub.playstation.run("console.press", {"button": "ps"}) is None
    assert helper.of("/press")[0]["button"] == "ps"
    assert _does(tablet, "console.press", {"button": "share"}).status_code == 400

    helper.slow, hub_soon = asyncio.Event(), playstation.SOON_S
    playstation.SOON_S = 0.01
    try:
        said = [await hub.playstation.run("console.press", {"button": b}) for b in ("up", "down", "left", "right")]
        assert set(said) == {"Connecting to the PlayStation"}
        with pytest.raises(ConsoleError) as no:
            await hub.playstation.run("console.press", {"button": "cross"})
        assert no.value.status == 429
        waiting = set(hub.playstation._presses)
        helper.slow.set()
        await asyncio.gather(*waiting)
    finally:
        playstation.SOON_S = hub_soon
    assert [b["button"] for b in helper.of("/press")] == ["ps", "up", "down", "left", "right"], "in their order"


async def test_a_child_and_practice_mode_switch_nothing(hub, people, linked, helper, monkeypatch):
    from hub.policy import Subject

    child = Subject(person_id="kid", role="child")
    assert not hub.actions.plan(child, "console.power", None, {"on": True}).decision.allowed
    monkeypatch.setattr(hub.actions, "is_live", lambda _a: False)
    admin = Subject(person_id=None, role="admin")
    out = await hub.actions.run(admin, hub.actions.plan(admin, "console.power", None, {"on": True}))
    assert out["dry_run"] and not helper.of("/wake")


async def test_the_helper_away_takes_the_buttons_away(hub, tablet, linked, helper):  # noqa: F811
    helper.refuse["/health"] = ConsoleError(503, "unavailable", "gone")
    assert await hub.playstation.answers() is False
    assert _tiles(tablet, "power") is None


async def test_two_inputs_that_could_be_it_are_left_alone(hub):
    _shows(hub, "APPLE", inputs=("APPLE", "Game", "Game 2"))
    assert not hub.wall_picture.elsewhere() and not await hub.wall_picture.to_console()
    _shows(hub, "APPLE", inputs=("APPLE", "Game", "PS5"))
    assert hub.wall_picture.elsewhere(), "one named after it wins"
    assert hub.home.states[AVR]["attributes"]["source"] == "APPLE"


def test_linking_on_the_connections_page(hub, people, home_client, helper, monkeypatch):
    csrf = _sign_in(home_client, people)
    page = home_client.get("/admin/connections").text
    assert "Sign in at Sony" in page and "id='c-playstation'" in page
    r = home_client.get("/admin/connections/playstation", follow_redirects=False)
    assert r.headers["location"].startswith("https://auth.api.sonyentertainmentnetwork.com/")

    def post(what, **form):
        r = home_client.post(f"/admin/playstation/{what}", data={"csrf": csrf, **form}, follow_redirects=False)
        return unquote(r.headers["location"])

    ended = "https://remoteplay.dl.playstation.net/remoteplay/redirect?code=1"
    assert "Signed in as den" in post("account", address=ended)
    assert "Pair Device" in home_client.get("/admin/connections").text
    assert "8 digits" in post("link", pin="123")
    console = Console()
    monkeypatch.setattr(hub.wall_activity, "search", console)
    assert "No PlayStation that is on" in post("link", pin="1234 5678")
    console.says = ON
    assert "is linked" in post("link", pin="1234 5678")
    assert helper.of("/pair") == [{"host": "10.0.0.9", "account": "AAAAAAAAAAA=", "pin": "12345678"}]
    page = home_client.get("/admin/connections").text
    assert "Unlink" in page and KEYS["data"]["RegistKey"] not in page and "AAAAAAAAAAA=" not in page
    post("unlink")
    assert not hub.vault.has(playstation.KEYS) and not hub.vault.has(playstation.ACCOUNT)
    assert home_client.post("/admin/playstation/unlink", data={"csrf": "x"}).status_code == 403


async def test_a_dead_helper_is_words(hub):
    hub.config.playstation.port = 1
    with pytest.raises(ConsoleError) as no:
        await hub.playstation._call("GET", "/health", wait=1.0)
    assert no.value.status == 503
    assert 9303 not in wallactivity.LOCAL_PORTS, "the helper asks from there"
