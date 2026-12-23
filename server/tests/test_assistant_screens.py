"""Ask on every screen: the hub names what is on screen, offers chips for it, and carries a plan past a confirm."""

from __future__ import annotations

import pytest

from .test_assistant import FakeModel, ask


@pytest.fixture
def ai(hub):
    hub.vault.set("anthropic.api_key", "sk-ant-test")
    hub.config.hub.dry_run = False

    def use(script):
        fake = FakeModel(script)
        hub.assistant.create = fake
        return fake
    return use


def suggest(client, phone, place):
    r = client.get("/v1/assistant/suggest", params={"place": place}, headers=phone.h)
    assert r.status_code == 200, r.text
    return r.json()


def test_room_chips_work_without_ai(hub, home_client, people):
    hub.config.hub.dry_run = False
    body = suggest(home_client, people["phones"]["Avery"], "house/room:kitchen")
    assert body["ready"] is False and body["about"].startswith("Room Kitchen")
    # The AI is off, so only things the app can do itself are offered
    assert body["chips"] and all(c["kind"] in ("do", "open") for c in body["chips"])
    (off,) = [c for c in body["chips"] if c["kind"] == "do"]
    assert off["text"] == "Turn off Kitchen"
    req = off["request"]
    assert req["method"] == "POST" and req["path"] == "/v1/actions"
    # The app sends it like a button, through the same rules
    r = home_client.post(req["path"], json=req["body"], headers=people["phones"]["Avery"].h)
    assert r.status_code == 200, r.text
    assert ("light", "turn_off", {"entity_id": "light.kitchen"}) in hub.calls


def test_chips_with_ai_follow_the_screen_and_role(hub, home_client, people, ai):
    ai([])
    adult = suggest(home_client, people["phones"]["Avery"], "house/device:light.kitchen")
    texts = [c["text"] for c in adult["chips"]]
    assert adult["ready"] is True and "Turn Kitchen off" in texts and any(c["kind"] == "ask" for c in adult["chips"])
    assert "light.kitchen" in adult["about"]

    cams = suggest(home_client, people["phones"]["Avery"], "house/cameras")
    assert any("front door" in c["text"] for c in cams["chips"])
    # A child gets no camera chips, and no chips for a room they can't see
    kid_cams = suggest(home_client, people["phones"]["Theo"], "house/cameras")
    assert not any("camera" in c["text"].lower() or "door" in c["text"].lower() for c in kid_cams["chips"])
    kid_room = suggest(home_client, people["phones"]["Theo"], "house/room:garage")
    assert not any("Garage" in c["text"] for c in kid_room["chips"]) and kid_room["about"] == "a room (id garage)"
    # Every screen offers something, even an unknown one
    assert suggest(home_client, people["phones"]["Avery"], "nonsense!!")["chips"]


def test_place_tells_the_model_what_is_on_screen(hub, home_client, people, ai):
    fake = ai(["Done."])
    ask(home_client, people["phones"]["Avery"], "turn this off", screen="House › device",
        place="house/device:light.kitchen")
    sysmsg = fake.requests[0]["messages"][1]["content"]
    assert "Device Kitchen" in sysmsg and "light.kitchen" in sysmsg


def test_plan_continues_after_confirm(hub, home_client, people, ai):
    phone = people["phones"]["Dylan"]
    fake = ai([
        [("act", {"action": "garage.set", "target": "cover.large_garage", "params": {"open": True},
                  "summary": "Open the large garage door"}),
         ("after_confirm", {"steps": ["Turn on the kitchen light"]})],
        "Confirm the garage and I'll turn the light on after.",
    ])
    body = ask(home_client, phone, "open the garage then turn on the kitchen light").json()
    assert body["then"] == ["Turn on the kitchen light"]
    (card,) = body["confirms"]
    assert fake.results(1)[1]["ok"] is True
    assert phone.secure_post(card["path"], card["body"]).status_code == 200
    fake2 = ai([
        [("act", {"action": "light.set", "target": "light.kitchen", "params": {"on": True}, "summary": "Kitchen on"})],
        "Garage open and kitchen light on.",
    ])
    r = ask(home_client, phone, "Go on.", conversation_id=body["conversation_id"],
            confirmed=[{"id": card["id"], "ok": True}]).json()
    note = fake2.requests[0]["messages"][-2]["content"]
    assert "Open the large garage door: done" in note and "Turn on the kitchen light" in note
    assert r["then"] == [] and r["steps"] == [{"label": "Kitchen on", "status": "done"}]


def test_after_confirm_without_a_card_runs_now(hub, home_client, people, ai):
    fake = ai([[("after_confirm", {"steps": ["Turn on the kitchen light"]})], "Okay."])
    body = ask(home_client, people["phones"]["Avery"], "kitchen light on").json()
    assert "do these steps now" in fake.results(1)[0]["note"] and body["then"] == []
