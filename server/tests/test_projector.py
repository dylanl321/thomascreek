"""The projector over PJLink: read for the wall, and switched only when HDMI-CEC didn't."""

from __future__ import annotations

import asyncio
import hashlib

import pytest

from hub.projector import HOST, INPUT_KV, PASSWORD, Projector, ProjectorError

from tests.test_wall_media import ATV, EID, FILM, _box, _get, _play, _plays, _until, tablet  # noqa: F401


class Lamp:
    """A pretend projector, with the protocol's own greeting and digest."""

    def __init__(self, power="0", shows="32", password="pw"):
        self.power, self.shows, self.password, self.sent = power, shows, password, []

    async def serve(self, reader, writer):
        writer.write(b"PJLINK 1 498e4a67\r")
        try:
            said = (await reader.readuntil(b"\r")).decode().strip()
            digest = hashlib.md5(f"498e4a67{self.password}".encode()).hexdigest()
            if not said.startswith(digest):
                writer.write(b"PJLINK ERRA\r")
                return
            name, _, value = said[len(digest) + 2:].partition(" ")
            if value == "?":
                answer = {"POWR": self.power, "INPT": self.shows}[name]
            else:
                self.sent.append(value)
                self.power, answer = value, "OK"
            writer.write(f"%1{name}={answer}\r".encode())
            await writer.drain()
        finally:
            writer.close()


def _with(hub, lamp, job, *, password="pw"):
    async def run():
        server = await asyncio.start_server(lamp.serve, "127.0.0.1", 0)
        hub.vault.set(HOST, "127.0.0.1")
        hub.vault.set(PASSWORD, password)
        p = Projector(hub)
        p.port = server.sockets[0].getsockname()[1]
        p.pause = lambda _s: asyncio.sleep(0)
        async with server:
            return await job(p)
    return asyncio.run(run())


def test_it_says_whether_it_is_on(hub):
    async def job(p):
        assert await p.look() == "on"
        assert (p.shown(), p.input) == ("on", "32")
    _with(hub, Lamp("1"), job)


def test_a_wrong_password_is_said_and_never_shown(hub, caplog):
    async def job(p):
        with pytest.raises(ProjectorError, match="didn't take the password") as said:
            await p.look()
        assert "secret-word" not in str(said.value) + caplog.text and "127.0.0.1" not in caplog.text
    _with(hub, Lamp("1"), job, password="secret-word")


@pytest.mark.parametrize(("power", "on", "sent"), [
    ("1", True, []),        # CEC did it
    ("0", True, ["1"]),     # CEC didn't
    ("0", False, []),
    ("1", False, ["0"]),
])
def test_it_steps_in_only_when_cec_did_not(hub, power, on, sent):
    lamp = Lamp(power)
    hub.db.kv_set(INPUT_KV, "32")

    async def job(p):
        p.want(on)
        await p._wish
    _with(hub, lamp, job)
    assert lamp.sent == sent


def test_it_is_left_on_for_the_console_or_when_something_else_happened(hub):
    lamp = Lamp("1", shows="33")

    async def job(p):
        p.want(False)               # nobody knows yet which input is the Apple TV's
        await p._wish
        hub.db.kv_set(INPUT_KV, "32")
        p.want(False)               # and this one is another
        await p._wish
        lamp.shows = "32"
        p.want(False, lambda: False)    # the TV is on again
        await p._wish
    _with(hub, lamp, job)
    assert lamp.sent == []


def test_the_newest_wish_wins(hub):
    lamp = Lamp("1")
    hub.db.kv_set(INPUT_KV, "32")

    async def job(p):
        p.want(False)
        p.want(True)
        await p._wish
        await asyncio.sleep(0.02)
    _with(hub, lamp, job)
    assert lamp.sent == []


class Told:
    def __init__(self, state):
        self.state, self.wishes, self.turned, self.learned = state, [], [], 0

    def shown(self):
        return self.state

    def learn(self):
        self.learned += 1

    def want(self, on, still=None, **_):
        self.wishes.append(on)

    def forget_wish(self):
        pass

    async def turn(self, on):
        self.turned.append(on)
        self.state = "warming" if on else "cooling"


def _press(ph, key):
    return ph.client.post("/v1/wall/media/press", headers=ph.h, json={"key": key})


def test_the_wall_says_when_it_and_the_tv_disagree(hub, tablet):  # noqa: F811
    hub.projector = lamp = Told("on")
    now = _get(tablet, "/now").json()
    assert now["line"] == "The projector is still on" and [b["key"] for b in now["buttons"]] == ["power_off"]
    assert _press(tablet, "power_off").json()["message"] == "Turning off the projector"
    assert lamp.turned == [False]
    assert _get(tablet, "/now").json()["buttons"] == []
    _plays(hub, title="Dune", movie_id=FILM)
    hub.home.states[EID]["state"] = "playing"
    lamp.state = "off"
    now = _get(tablet, "/now").json()
    assert now["line"] == "Playing Dune, but the projector is off" and "power_on" in [b["key"] for b in now["buttons"]]
    assert _press(tablet, "power_on").status_code == 200 and lamp.turned == [False, True]
    lamp.state = "on"
    assert "power_on" not in [b["key"] for b in _get(tablet, "/now").json()["buttons"]]


def test_a_film_asks_for_it_on_and_turning_off_asks_for_it_off(hub, tablet):  # noqa: F811
    hub.projector = lamp = Told("off")
    _box(hub)
    _play(tablet, FILM)
    _until(tablet, "playing")
    assert lamp.wishes == [True]
    assert hub.home.states[EID]["state"] not in ("off",)
    r = _press(tablet, "power_off")
    assert r.status_code == 200, r.text
    assert lamp.wishes == [True, False] and lamp.turned == []
