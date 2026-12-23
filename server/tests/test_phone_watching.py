"""The Android phone app 0.4: who's watching (a grown-up's phone picks a child), Ask in plain words, Pick for me,
and a shuffled show kept across screens."""

from __future__ import annotations

from tests.test_tv_api import _library
from tests.test_tv_phone import _login

ADULT_MOVIE = "vod:thomas-creek:100"
KIDS_MOVIE = "vod:thomas-creek:101"


def _titles(body):
    return {card["title"] for card in body["items"]}


def test_a_grown_ups_phone_can_watch_as_a_child_and_only_narrows(hub, people):
    _library(hub)
    _login(hub)
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    child, adult = people["theo"]["id"], people["avery"]["id"]

    feed = dylan.client.get("/v1/tv/explore", headers=dylan.h, params={"person": child})
    assert feed.status_code == 200, feed.text
    shown = {c.get("title") for row in feed.json()["rows"] for c in row.get("items") or []}
    assert "Drama Movie" not in shown and "Drama Show" not in shown

    no = dylan.client.post("/v1/tv/phone/play", headers=dylan.h, json={"movie_id": ADULT_MOVIE, "person": child})
    assert no.status_code == 404
    ok = dylan.client.post("/v1/tv/phone/play", headers=dylan.h, json={"movie_id": KIDS_MOVIE, "person": child})
    assert ok.status_code == 200, ok.text

    # The place is kept for the child, not for the phone's owner.
    saved = dylan.client.post("/v1/tv/phone/progress", headers=dylan.h, json={
        "movie_id": KIDS_MOVIE, "position_s": 600, "duration_s": 5000, "person": child})
    assert saved.status_code == 200, saved.text
    as_child = dylan.client.get("/v1/tv/phone/resume", headers=dylan.h,
                                params={"movie_id": KIDS_MOVIE, "person": child})
    assert as_child.json()["position_s"] == 600
    as_self = dylan.client.get("/v1/tv/phone/resume", headers=dylan.h, params={"movie_id": KIDS_MOVIE})
    assert as_self.json()["position_s"] in (0, None)
    theirs = theo.client.get("/v1/tv/phone/resume", headers=theo.h, params={"movie_id": KIDS_MOVIE})
    assert theirs.json()["position_s"] == 600

    # Never wider: nobody watches as a grown-up, and a child's phone can't pick anyone.
    assert dylan.client.get("/v1/tv/explore", headers=dylan.h, params={"person": adult}).status_code == 403
    up = theo.client.get("/v1/tv/explore", headers=theo.h, params={"person": people["dylan"]["id"]})
    assert up.status_code == 403
    assert dylan.client.get("/v1/tv/upnext", headers=dylan.h, params={"person": "nobody"}).status_code == 404
    assert dylan.client.get("/v1/tv/upnext", headers=dylan.h, params={"person": child}).status_code == 200


def test_ask_in_plain_words_without_the_brain(hub, people):
    _library(hub)
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    r = dylan.client.post("/v1/tv/ask", headers=dylan.h, json={"text": "a drama film"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["by"] == "rules" and _titles(body) == {"Drama Movie"}
    assert "fit" in body["reply"]
    shows = dylan.client.post("/v1/tv/ask", headers=dylan.h, json={"text": "drama shows"}).json()
    assert _titles(shows) == {"Drama Show"}
    # A child's words never reach past the kids' library.
    kid = theo.client.post("/v1/tv/ask", headers=theo.h, json={"text": "drama"}).json()
    assert kid["items"] == [] and "Nothing" in kid["reply"]
    as_child = dylan.client.post("/v1/tv/ask", headers=dylan.h,
                                 json={"text": "cartoon", "person": people["theo"]["id"]}).json()
    assert "Drama Movie" not in _titles(as_child) and "Cartoon Show" in _titles(as_child)
    assert dylan.client.post("/v1/tv/ask", headers=dylan.h, json={"text": ""}).status_code == 422


def test_ask_uses_the_brain_and_only_its_candidates(hub, people, monkeypatch):
    from hub import tvask

    _library(hub)
    dylan = people["phones"]["Dylan"]

    class Thought:
        data = {"picks": [0, 99, 0], "reply": "Two quiet ones for tonight"}
        model, tier, tokens_in, tokens_out, cached, cost_usd, latency_ms, error = "m", "cheap", 1, 1, 0, 0.0, 1, None

    seen = {}

    class Router:
        async def think(self, **kw):
            seen.update(kw)
            return Thought()

    class Brain:
        on, router = True, Router()

        def has_key(self):
            return True

        def capped(self):
            return False

        def log_run(self, **kw):
            seen["logged"] = kw["job"]

    monkeypatch.setattr(hub, "brain", Brain(), raising=False)
    body = dylan.client.post("/v1/tv/ask", headers=dylan.h, json={"text": "something calm"}).json()
    assert body["by"] == "ai" and body["reply"] == "Two quiet ones for tonight"
    assert len(body["items"]) == 1  # the made-up number 99 and the repeat are dropped
    assert seen["logged"] == tvask.JOB and seen["payload"]["asked"] == "something calm"
    assert all("movie_id" not in c and "url" not in str(c) for c in seen["payload"]["candidates"])

    # A child is never sent to the model.
    seen.clear()
    theo = people["phones"]["Theo"]
    kid = theo.client.post("/v1/tv/ask", headers=theo.h, json={"text": "cartoon"}).json()
    assert kid["by"] == "rules" and "payload" not in seen


def test_pick_for_me_steps_on(hub, people):
    _library(hub)
    dylan = people["phones"]["Dylan"]
    first = dylan.client.get("/v1/tv/pick", headers=dylan.h)
    assert first.status_code == 200, first.text
    one = first.json()
    if one["item"] is None:  # a library too small for any row still answers with a reason
        assert one["reason"]
        return
    assert one["reason"] and one["key"]
    second = dylan.client.get("/v1/tv/pick", headers=dylan.h, params={"skip": one["key"]}).json()
    if one["more"]:
        assert second["key"] != one["key"]
    kid = people["phones"]["Theo"].client.get("/v1/tv/pick", headers=people["phones"]["Theo"].h).json()
    assert kid["item"] is None or kid["item"].get("title") not in ("Drama Movie", "Drama Show")


def test_a_shuffled_show_on_the_phone_keeps_its_order(hub, people):
    _library(hub)
    dylan = people["phones"]["Dylan"]
    r = dylan.client.post("/v1/tv/phone/progress", headers=dylan.h, json={
        "episode_id": "ep:thomas-creek:900", "position_s": 300, "duration_s": 1200,
        "shuffle": {"order": ["ep:thomas-creek:900", "ep:thomas-creek:901"], "seasons": [1]}})
    assert r.status_code == 200, r.text
    from hub.upnext import _history, who_key

    bucket = _history(hub, who_key(person=people["dylan"]["id"]))
    kept = [row for row in (bucket.get("series") or {}).values() if isinstance(row, dict) and row.get("shuffle")]
    assert kept and kept[0]["shuffle"]["order"][0] == "ep:thomas-creek:900"


def test_who_a_phone_may_watch_as(hub, people):
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    grown = dylan.client.get("/v1/tv/watchers", headers=dylan.h).json()["watchers"]
    assert grown[0] == {"id": people["dylan"]["id"], "name": "Dylan", "role": "admin", "self": True}
    assert [w["name"] for w in grown[1:]] == ["Theo"]
    kid = theo.client.get("/v1/tv/watchers", headers=theo.h).json()["watchers"]
    assert [w["name"] for w in kid] == ["Theo"]


def test_ask_reads_a_mood_as_a_genre_not_a_title_word():
    from hub import tvask

    cards = [
        {"kind": "movie", "title": "Funny Bones", "genres": ["Drama"], "year": 1995},
        {"kind": "movie", "title": "Game Night", "genres": ["Comedy"], "year": 2018, "backdrop_url": "/a"},
        {"kind": "movie", "title": "Funny Untagged", "year": 2001},
        {"kind": "movie", "title": "Date Night", "genres": ["Action, Comedy"], "year": 2010},
    ]
    found = [c["title"] for c in tvask.plain_match(cards, "a funny film for tonight")]
    assert found[0] == "Game Night"
    assert "Date Night" in found  # a provider's free-text genre counts
    assert "Funny Bones" not in found  # a drama with "funny" in its name isn't a comedy
    assert "Funny Untagged" not in found  # nor is a title with no genre at all (Dec 12 2026 QA on the live hub)


def test_ask_answers_plainly_when_the_model_is_slow(hub, people, monkeypatch):
    import asyncio

    from hub import tvask

    _library(hub)
    dylan = people["phones"]["Dylan"]

    class Router:
        async def think(self, **kw):
            await asyncio.sleep(5)

    class Brain:
        on, router = True, Router()

        def has_key(self):
            return True

        def capped(self):
            return False

        def log_run(self, **kw):
            pass

    monkeypatch.setattr(hub, "brain", Brain(), raising=False)
    monkeypatch.setattr(tvask, "MODEL_TIMEOUT_S", 0.2)
    r = dylan.client.post("/v1/tv/ask", headers=dylan.h, json={"text": "a drama film"})
    body = r.json()
    assert body["by"] == "rules" and "Drama Movie" in _titles(body)
    timing = r.headers["Server-Timing"]
    assert "ask.cards" in timing and "ask.model" in timing


def test_ask_keeps_the_library_cards_between_asks(hub, people, monkeypatch):
    from hub import tvask

    _library(hub)
    dylan = people["phones"]["Dylan"]
    built = []
    real = tvask._cards
    monkeypatch.setattr(tvask, "_cards", lambda h, kids: built.append(kids) or real(h, kids))
    for _ in range(3):
        assert dylan.client.post("/v1/tv/ask", headers=dylan.h, json={"text": "drama"}).status_code == 200
    assert built == [False]


def test_ask_answers_from_kept_cards_while_new_ones_build(hub, people, monkeypatch):
    import threading

    from hub import tvask

    _library(hub)
    tvask.warm(hub)  # what the hub does after a start and after a refresh
    dylan = people["phones"]["Dylan"]
    gate, built = threading.Event(), threading.Event()
    real = tvask._cards

    def slow(h, kids):
        gate.wait(5)
        cards = real(h, kids)
        built.set()
        return cards

    monkeypatch.setattr(tvask, "_cards", slow)
    monkeypatch.setattr(tvask, "CARDS_TTL_S", 0.0)  # the kept cards are old: this ask must not wait for new ones
    r = dylan.client.post("/v1/tv/ask", headers=dylan.h, json={"text": "a drama film"})
    assert "Drama Movie" in _titles(r.json())
    assert all(not k.startswith("_") for item in r.json()["items"] for k in item)
    gate.set()
    assert built.wait(5)


def test_play_gives_the_length_a_player_measured_when_the_catalog_has_none(hub, people):
    # A phone that opens a film part way in can't read the whole length from its player, so the hub hands back the
    # length measured on an earlier play.
    _library(hub)
    _login(hub)
    dylan = people["phones"]["Dylan"]
    first = dylan.client.post("/v1/tv/phone/play", headers=dylan.h, json={"movie_id": ADULT_MOVIE})
    assert first.status_code == 200, first.text
    catalog = first.json().get("duration_s")
    saved = dylan.client.post("/v1/tv/phone/progress", headers=dylan.h, json={
        "movie_id": ADULT_MOVIE, "position_s": 6584, "duration_s": 7589})
    assert saved.status_code == 200, saved.text
    again = dylan.client.post("/v1/tv/phone/play", headers=dylan.h, json={"movie_id": ADULT_MOVIE})
    assert again.status_code == 200, again.text
    assert again.json()["resume_s"] == 6584
    assert again.json()["duration_s"] == (catalog or 7589)
