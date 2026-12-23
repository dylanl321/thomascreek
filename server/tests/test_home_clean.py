"""A clean Home screen (Dec 23 2026): each thing says once, in the right place, with words that are still true."""

from __future__ import annotations

from datetime import datetime

from hub.household import Household
from hub.routes import admin_health


def at(hub, h=12, mi=0):
    return datetime(2026, 12, 23, h, mi, tzinfo=hub.policy.tz)


def subj(hub, phone):
    return hub.subject_for(hub.db.device(phone.device_id), True)


def _wx(hub, **kw):
    hub.smart.weather.data = {"temp": 53, "condition": "Light rain", "symbol": "cloud.rain.fill", "high": 65, "low": 48,
                              **kw}


def _morning(hub, people, h, mi):
    dylan = subj(hub, people["phones"]["Dylan"])
    return [c for c in hub.smart.cards(dylan, at(hub, h, mi)) if c["rule"] == "weather_am"]


def test_morning_card_only_says_what_the_weather_row_does_not(hub, people):
    _wx(hub, rain_at="2026-12-23T08:00")
    assert _morning(hub, people, 8, 48) == []  # raining this hour: the row already says "Light rain"
    card = _morning(hub, people, 7, 10)
    assert card and card[0]["title"] == "Rain around 8 am"  # still to come: worth a card
    _wx(hub, condition="Cloudy")
    assert _morning(hub, people, 7, 10) == []  # "Cloudy, 53°" is the weather row again
    _wx(hub, condition="Clear", tonight_low=28)
    assert _morning(hub, people, 7, 10)[0]["title"].startswith("Cold morning")


def test_today_line_drops_rain_that_already_started(hub):
    w = {"temp": 53, "condition": "Light rain", "high": 65, "low": 48, "rain_at": "2026-12-23T08:00"}
    assert "rain likely" not in Household._weather_line(w, at(hub, 8, 48))
    assert "rain likely around 8 am" in Household._weather_line(w, at(hub, 6, 30))


def test_needs_you_lines_name_the_thing_and_carry_their_level(hub, people, monkeypatch):
    monkeypatch.setattr(admin_health, "service_rows",
                        lambda h: [{"id": "frigate", "title": "Camera feeds", "error": "cannot reach Camera feeds"}])
    hub.needs_you.latest, hub.needs_you.checked_at = [], None
    found = hub.needs_you.current()
    cam = next(i for i in found if i["kind"] == "service")
    assert (cam["name"], cam["short"], cam["level"]) == ("Camera feeds", "Not answering", "bad")
    assert "is down" not in cam["title"]
    dylan = subj(hub, people["phones"]["Dylan"])
    card = next(c for c in hub.smart.cards(dylan) if c["rule"] == "needs_you")
    for it in card["items"]:
        assert it["level"] in ("bad", "warn", "more")


def test_favorites_fill_from_what_a_person_uses_until_they_star(hub, people, home_client):
    hub.config.favorites = []
    pid = people["dylan"]["id"]
    for _ in range(5):
        hub.db.log("light.set", "ok", person_id=pid, target="light.kitchen", params={"on": True})
    for _ in range(2):  # too few to count
        hub.db.log("lock.set", "ok", person_id=pid, target="lock.front_door", params={"locked": True})
    h = people["phones"]["Dylan"].h
    body = home_client.get("/v1/me/settings", headers=h).json()
    assert body["favorites_auto"] == {"device": [{"id": "light.kitchen", "uses": 5}]}
    # Their own star wins: once they star something, the hub stops filling.
    r = home_client.put("/v1/me/favorites/device/lock.front_door", headers=h, json={})
    assert r.status_code == 200, r.text
    assert "favorites_auto" not in home_client.get("/v1/me/settings", headers=h).json()
    # Someone else's taps never fill Dylan's list, and theirs come from their own.
    assert "favorites_auto" not in home_client.get("/v1/me/settings", headers=people["phones"]["Avery"].h).json()
