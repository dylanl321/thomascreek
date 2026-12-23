"""Dinner's ready: one grown-up tap pauses the TVs, announces, flashes the shared lights and pushes the family;
"Dinner's over" starts again only what the call paused. Every house call here goes to the test stand-in."""

from __future__ import annotations

import time

from hub import dinnercall

from tests.test_tv_api import TV_ID
from tests.test_tvs import _drain, _screen, _tv

SONOS = {"entity_id": "media_player.kitchen_sonos", "state": "playing",
         "attributes": {"friendly_name": "Kitchen Sonos", "group_members": ["media_player.kitchen_sonos"]}}
APPLE_TV = {"entity_id": "media_player.den_apple_tv", "state": "playing",
            "attributes": {"friendly_name": "Den Apple TV"}}


def _house(hub, home_client, *, live: bool = True):
    hub.config.hub.dry_run = not live
    hub.home.states[SONOS["entity_id"]] = dict(SONOS)
    hub.home.states[APPLE_TV["entity_id"]] = dict(APPLE_TV)
    hub.home.entity_area.update({SONOS["entity_id"]: "kitchen", APPLE_TV["entity_id"]: "living_room"})
    _tv(hub, home_client)
    tvs = hub.tv_app.tvs()
    now = time.time()
    tvs[TV_ID].update(playing={"title": "Bluey", "kind": "episode"}, foreground=True, state_at=now, last_seen_at=now)
    hub.tv_app._save_tvs(tvs)
    hub.calls.clear()


def test_preview_says_what_a_tap_would_do(hub, home_client, people):
    _house(hub, home_client)
    dylan = people["phones"]["Dylan"]
    r = home_client.get("/v1/dinner", headers=dylan.h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [t["name"] for t in body["tvs"]] == ["Living room"] and body["tvs"][0]["title"] == "Bluey"
    assert [p["name"] for p in body["players"]] == ["Den Apple TV"]  # the Sonos is a speaker, not a TV
    assert body["speakers"] == 1 and body["rooms"] == ["Kitchen"]
    assert body["lights"] == ["Kitchen"]  # on and in a shared room; Theo's lamp (off, bedroom) is left alone
    assert body["summary"].startswith("Pauses 2 TVs, announces on 1 speaker and flashes 1 light")
    assert body["active"] is None and body["live"] is True and body["phrases"][0]["id"] == "dinner"
    assert hub.calls == []  # looking touches nothing


def test_only_grown_ups_call_dinner(hub, home_client, people):
    _house(hub, home_client)
    theo = people["phones"]["Theo"]
    assert home_client.get("/v1/dinner", headers=theo.h).status_code == 403
    r = home_client.post("/v1/dinner", json={}, headers=theo.h)
    assert r.status_code == 403 and hub.calls == []
    assert home_client.post("/v1/dinner/over", headers=theo.h).status_code == 403


def test_the_call_and_putting_it_back(hub, home_client, people):
    _house(hub, home_client)
    screen = _screen(hub).queue
    avery = people["phones"]["Avery"]
    r = home_client.post("/v1/dinner", json={}, headers=avery.h)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["dry_run"] is False and out["message"].startswith("Everyone's called: paused 2 TVs")
    assert out["active"]["by"] == "Avery" and out["active"]["tvs"] == ["Living room"]
    calls = {(d, s): data for d, s, data in hub.calls}
    assert calls[("media_player", "media_pause")]["entity_id"] == "media_player.den_apple_tv"
    tts = calls[("tts", "speak")]
    assert tts["media_player_entity_id"] == ["media_player.kitchen_sonos"]
    assert tts["message"] == dinnercall.DEFAULT_TEXT
    assert calls[("light", "turn_on")] == {"entity_id": ["light.kitchen"], "flash": "long"}
    assert ("media_player", "media_pause", {"entity_id": "media_player.kitchen_sonos"}) not in hub.calls
    presses = [e["data"]["command"] for e in _drain(screen) if e["type"] == "tv_remote"]
    assert presses == ["pause"]
    # Everyone else in the family hears it on their phone; the caller doesn't.
    inbox = {row["person_id"] for row in hub.db.all("SELECT person_id FROM inbox WHERE cat='family_call'")}
    assert inbox == {people["dylan"]["id"], people["theo"]["id"]}
    assert home_client.get("/v1/dinner", headers=avery.h).json()["active"]["by"] == "Avery"

    # At the table: the Apple TV shows paused, the Thomas Creek TV still has its show.
    hub.home.states[APPLE_TV["entity_id"]]["state"] = "paused"
    hub.calls.clear()
    r = home_client.post("/v1/dinner/over", headers=people["phones"]["Dylan"].h)
    assert r.status_code == 200, r.text
    assert sorted(r.json()["resumed"]) == ["Den Apple TV", "Living room"]
    assert hub.calls == [("media_player", "media_play", {"entity_id": "media_player.den_apple_tv"})]
    assert [e["data"]["command"] for e in _drain(screen) if e["type"] == "tv_remote"] == ["play"]
    # Once over, there is nothing left to finish.
    assert home_client.post("/v1/dinner/over", headers=avery.h).status_code == 409


def test_over_leaves_alone_what_was_switched_off(hub, home_client, people):
    _house(hub, home_client)
    avery = people["phones"]["Avery"]
    home_client.post("/v1/dinner", json={"text": "Tacos are ready!"}, headers=avery.h)
    assert ("tts", "speak") in {(d, s) for d, s, _ in hub.calls}
    tvs = hub.tv_app.tvs()
    tvs[TV_ID]["playing"] = None
    hub.tv_app._save_tvs(tvs)
    hub.home.states[APPLE_TV["entity_id"]]["state"] = "off"
    hub.calls.clear()
    r = home_client.post("/v1/dinner/over", headers=avery.h)
    assert r.json()["resumed"] == [] and hub.calls == []
    assert "Nothing was left paused" in r.json()["message"]


def test_practice_mode_touches_nothing(hub, home_client, people):
    _house(hub, home_client, live=False)
    screen = _screen(hub).queue
    avery = people["phones"]["Avery"]
    r = home_client.post("/v1/dinner", json={}, headers=avery.h)
    assert r.status_code == 200
    assert r.json()["dry_run"] is True and r.json()["message"].startswith("Practice mode: nothing changed.")
    assert hub.calls == [] and not [e for e in _drain(screen) if e["type"] == "tv_remote"]
    assert hub.db.all("SELECT * FROM inbox WHERE cat='family_call'") == []
    hub.home.states[APPLE_TV["entity_id"]]["state"] = "paused"
    r = home_client.post("/v1/dinner/over", headers=avery.h)
    assert r.json()["dry_run"] is True and hub.calls == []
    # Going live later doesn't replay a practice call.
    hub.config.hub.live_actions = [dinnercall.ACTION]
    assert home_client.post("/v1/dinner/over", headers=avery.h).status_code == 409


def test_a_call_after_hold_is_forgotten(hub, home_client, people):
    _house(hub, home_client)
    avery = people["phones"]["Avery"]
    home_client.post("/v1/dinner", json={}, headers=avery.h)
    row = hub.db.kv_get(dinnercall.KV)
    row["at"] -= dinnercall.HOLD_S + 1
    hub.db.kv_set(dinnercall.KV, row)
    assert home_client.post("/v1/dinner/over", headers=avery.h).status_code == 409


def test_nothing_to_use_still_pushes(hub, home_client, people):
    hub.config.hub.dry_run = False
    hub.home.states["light.kitchen"]["state"] = "off"
    out = home_client.post("/v1/dinner", json={}, headers=people["phones"]["Dylan"].h).json()
    assert out["message"] == "Everyone's called: told 2 people on their phones."
    assert hub.calls == []
