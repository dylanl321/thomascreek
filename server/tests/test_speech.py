"""The wall tablets' microphone: sound in, words out, and what may be asked that way (hub/speech.py)."""

from __future__ import annotations

import asyncio
import json
import threading

import pytest

from hub import speech
from tests.test_assistant import FakeModel
from tests.test_wall_screens import _tablet

SOUND = b"\x01\x02" * speech.RATE  # one second


class Service:
    """A Wyoming speech service that answers what it is told to and keeps what it was sent."""

    def __init__(self, reply: str | None, split: bool = False):
        self.reply, self.split = reply, split
        self.kinds: list[str] = []
        self.pcm = b""
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        start = asyncio.start_server(self.on, "127.0.0.1", 0)
        self.server = asyncio.run_coroutine_threadsafe(start, self.loop).result(5)
        self.port = self.server.sockets[0].getsockname()[1]

    async def on(self, r, w):
        while line := await r.readline():
            head = json.loads(line)
            self.kinds.append(head["type"])
            self.pcm += await r.readexactly(head.get("payload_length", 0))
            if head["type"] == "audio-stop":
                if self.reply is not None:
                    data = json.dumps({"text": self.reply}).encode()
                    w.write(json.dumps({"type": "transcript", "data_length": len(data)}).encode() + b"\n" + data
                            if self.split else
                            json.dumps({"type": "transcript", "data": {"text": self.reply}}).encode() + b"\n")
                    await w.drain()
                break
        w.close()

    def close(self):
        self.loop.call_soon_threadsafe(self.server.close)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)


@pytest.fixture
def service(hub):
    made = []

    def make(reply, **kw):
        s = Service(reply, **kw)
        made.append(s)
        hub.config.speech.port = s.port
        return s
    yield make
    for s in made:
        s.close()


@pytest.fixture
def tablet(hub, home_client, people):
    hub.vault.set("anthropic.api_key", "sk-ant-test")
    hub.config.hub.dry_run = False
    return _tablet(hub, home_client, "Kitchen Wall Tablet", "android-wall")


def listen(ph, sound=SOUND):
    return ph.client.post("/v1/assistant/listen", content=sound, headers=ph.h)


@pytest.mark.parametrize("split", [False, True])
def test_sound_becomes_words(tablet, service, split, caplog):
    s = service("  Turn off the\nkitchen light. ", split=split)
    r = listen(tablet)
    assert r.status_code == 200 and r.json() == {"text": "Turn off the kitchen light."}
    assert s.pcm == SOUND
    assert s.kinds[:2] == ["transcribe", "audio-start"] and s.kinds[-1] == "audio-stop"
    assert "kitchen light" not in caplog.text


def test_nothing_said_and_sound_that_cannot_be_used(tablet, service):
    service("")
    assert listen(tablet).json() == {"text": ""}
    assert listen(tablet, b"\0\0" * 100).status_code == 400
    assert listen(tablet, b"\0" * (speech.MAX_BYTES + 2)).status_code == 413


def test_a_service_that_is_down_or_silent_says_what_to_do(tablet, hub, service):
    s = service(None)
    r = listen(tablet)
    assert r.status_code == 503 and "Type it" in r.json()["message"]
    s.close()
    assert listen(tablet).status_code == 503
    hub.config.speech.enabled = False
    assert listen(tablet).json()["error"] == "speech_off"


def test_a_device_nobody_approved_cannot_use_it(hub, home_client, tablet, service):
    service("hello")
    hub.db.update("devices", "id", tablet.device_id, {"person_id": None})
    assert listen(tablet).status_code == 403


def _ask_tile(hub, ph):
    hub.speech._up = None
    hub.wall.save_screen("test", {"layout": [{"tile": "ask", "x": 0, "y": 0, "w": 4, "h": 2}]})
    hub.wall.assign(ph.device_id, "test")
    return ph.client.get("/v1/wall/data", headers=ph.h).json()["tiles"]["ask@0,0"]


def test_the_microphone_shows_only_while_it_works(tablet, hub, service):
    s = service("hello")
    assert _ask_tile(hub, tablet)["voice"] is True
    s.close()
    hub.config.speech.port = 1
    got = _ask_tile(hub, tablet)
    assert got["voice"] is False and got["ready"] is True


def _ask(hub, ph, script, text, **kw):
    fake = FakeModel(script)
    hub.assistant.create = fake
    r = ph.client.post("/v1/assistant", json={"text": text, **kw}, headers=ph.h)
    assert r.status_code == 200, r.text
    return r.json(), fake


def test_the_model_knows_the_room_and_no_person(tablet, hub):
    _, fake = _ask(hub, tablet, ["Done."], "turn off the light", spoken=True)
    who = fake.requests[0]["messages"][-1]["content"]
    assert "room id kitchen" in who and "misheard" in who and "Person asking" not in who
    _, fake = _ask(hub, tablet, ["Done."], "turn off the light")
    assert "misheard" not in fake.requests[0]["messages"][-1]["content"]


def test_a_door_asked_for_in_words_waits_for_a_tap(tablet, hub):
    unlock = {"action": "lock.set", "target": "lock.front_door", "params": {"locked": False},
              "summary": "Unlock Front Door"}
    got, _ = _ask(hub, tablet, [[("act", unlock)], "Tap to unlock it."], "unlock the front door", spoken=True)
    (card,) = got["confirms"]
    assert got["changed"] is False and card["summary"] == "Unlock Front Door"
    # The tap on the tablet sends the same request itself, and that one runs.
    r = tablet.client.request(card["method"], card["path"], json=card["body"], headers=tablet.h)
    assert r.status_code == 200, r.text
