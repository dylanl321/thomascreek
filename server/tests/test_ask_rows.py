"""Search in plain words and rows made by asking (Dec 22 2026): the model may name titles it knows fit a description,
a screen gets the plain answer at once, and a row asked for once stays on that viewer's Home and refreshes itself.
Kids' limits and the adult filter hold in every answer."""

from __future__ import annotations

import asyncio
import time

from tests.test_tv_api import _library


def _titles(items):
    return [card["title"] for card in items]


def _brain(data, calls=None):
    class Thought:
        model, tier, tokens_in, tokens_out, cached, cost_usd, latency_ms, error = "m", "cheap", 1, 1, 0, 0.0, 1, None

    Thought.data = data

    class Router:
        async def think(self, **kw):
            if calls is not None:
                calls.append(kw)
            return Thought()

    class Brain:
        on, router = True, Router()

        def has_key(self):
            return True

        def capped(self):
            return False

        def log_run(self, **kw):
            pass

    return Brain()


def test_a_title_the_model_names_is_found_in_the_library(hub, people, monkeypatch):
    _library(hub)
    dylan = people["phones"]["Dylan"]
    # "Drama Show" is described, not named; the model knows it and names it with an article and a year.
    monkeypatch.setattr(hub, "brain", _brain({"picks": [], "named": ["The Drama Show (2019)", "Not In The House"],
                                              "reply": "That sounds like Drama Show", "title": "That one show"}),
                        raising=False)
    body = dylan.client.post("/v1/tv/ask", headers=dylan.h, json={"text": "the show about the sad family"}).json()
    assert body["by"] == "ai" and _titles(body["items"])[0] == "Drama Show"
    assert body["title"] == "That one show" and body["pending"] is False


def test_plain_answers_at_once_and_says_more_is_coming(hub, people, monkeypatch):
    _library(hub)
    dylan = people["phones"]["Dylan"]
    calls: list = []
    monkeypatch.setattr(hub, "brain", _brain({"picks": [0], "reply": "One drama"}, calls), raising=False)
    quick = dylan.client.post("/v1/tv/ask", headers=dylan.h, json={"text": "a drama film", "plain": True}).json()
    assert quick["by"] == "rules" and quick["pending"] is True and calls == []
    assert "Drama Movie" in _titles(quick["items"]) and quick["title"]
    full = dylan.client.post("/v1/tv/ask", headers=dylan.h, json={"text": "a drama film"}).json()
    assert full["by"] == "ai" and len(calls) == 1
    # The same words again come from memory: no second model call, and the plain ask now has nothing pending.
    again = dylan.client.post("/v1/tv/ask", headers=dylan.h, json={"text": "A drama  film"}).json()
    assert again["by"] == "ai" and len(calls) == 1
    quick2 = dylan.client.post("/v1/tv/ask", headers=dylan.h, json={"text": "a drama film", "plain": True}).json()
    assert quick2["by"] == "ai" and quick2["pending"] is False


def test_a_child_never_has_anything_pending(hub, people, monkeypatch):
    _library(hub)
    theo = people["phones"]["Theo"]
    calls: list = []
    monkeypatch.setattr(hub, "brain", _brain({"picks": [0], "named": ["Drama Movie"], "reply": "x"}, calls),
                        raising=False)
    kid = theo.client.post("/v1/tv/ask", headers=theo.h, json={"text": "drama", "plain": True}).json()
    assert kid["pending"] is False and calls == []
    kid = theo.client.post("/v1/tv/ask", headers=theo.h, json={"text": "drama"}).json()
    assert "Drama Movie" not in _titles(kid["items"]) and calls == []


def test_a_description_matches_a_summary_without_the_model():
    from hub import tvask

    cards = [
        {"kind": "movie", "title": "Benjamin Button", "overview": "A man who ages backward through his life."},
        {"kind": "movie", "title": "Page Turner", "overview": "A pianist and a page."},
    ]
    found = tvask.plain_match(cards, "the guy who ages backwards")
    assert _titles(found) == ["Benjamin Button"]


def test_names_are_matched_loosely_but_not_wildly():
    from hub import tvask

    cards = [{"kind": "movie", "title": "Home Alone 2: Lost in New York"}, {"kind": "movie", "title": "Alone"},
             {"kind": "movie", "title": "Fast & Furious"}]
    assert _titles(tvask.named_matches(cards, ["Home Alone"])) == ["Home Alone 2: Lost in New York"]
    assert _titles(tvask.named_matches(cards, ["Fast and Furious"])) == ["Fast & Furious"]
    assert tvask.named_matches(cards, ["Home"]) == []


def test_a_row_made_by_asking_shows_on_the_home(hub, people):
    _library(hub)
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    made = dylan.client.post("/v1/tv/rows", headers=dylan.h, json={"text": "drama films"})
    assert made.status_code == 200, made.text
    row = made.json()["row"]
    assert row["id"].startswith("ask:") and row["asked"] == "drama films" and row["mine"] is True
    assert "Drama Movie" in _titles(row["items"]) and row["title"] == "Drama films"

    feed = dylan.client.get("/v1/tv/explore", headers=dylan.h).json()
    ids = [r["id"] for r in feed["rows"]]
    assert row["id"] in ids and row["id"] in feed["layout"]
    assert feed["layout"].index(row["id"]) < len(feed["layout"]) - 1

    listed = dylan.client.get("/v1/tv/rows", headers=dylan.h).json()
    assert [r["id"] for r in listed["rows"]] == [row["id"]]

    # Someone else's Home doesn't have it, and a child watching on Dylan's phone doesn't either.
    theirs = theo.client.get("/v1/tv/explore", headers=theo.h).json()
    assert row["id"] not in [r["id"] for r in theirs["rows"]]
    as_child = dylan.client.get("/v1/tv/explore", headers=dylan.h, params={"person": people["theo"]["id"]}).json()
    assert row["id"] not in [r["id"] for r in as_child["rows"]]

    renamed = dylan.client.patch(f"/v1/tv/rows/{row['id']}", headers=dylan.h, json={"title": "Weeknight dramas"})
    assert renamed.json()["row"]["title"] == "Weeknight dramas"
    assert dylan.client.delete(f"/v1/tv/rows/{row['id']}", headers=dylan.h).json() == {"ok": True}
    assert dylan.client.delete(f"/v1/tv/rows/{row['id']}", headers=dylan.h).status_code == 404
    assert dylan.client.get("/v1/tv/rows", headers=dylan.h).json()["rows"] == []


def test_a_childs_row_holds_only_kids_titles(hub, people, no_bedtime_near):
    _library(hub)
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    child = people["theo"]["id"]
    made = dylan.client.post("/v1/tv/rows", headers=dylan.h, json={"text": "cartoon shows", "person": child})
    assert made.status_code == 200, made.text
    row = made.json()["row"]
    assert "Cartoon Show" in _titles(row["items"]) and "Drama Show" not in _titles(row["items"])
    # Made as the child, it is the child's: on the child's own phone too.
    kid_feed = theo.client.get("/v1/tv/explore", headers=theo.h).json()
    assert row["id"] in [r["id"] for r in kid_feed["rows"]]
    # Nothing a child asks for reaches past the kids' library.
    no = theo.client.post("/v1/tv/rows", headers=theo.h, json={"text": "drama"})
    assert no.status_code == 422 and no.json()


def test_rows_have_a_limit_and_say_why(hub, people, monkeypatch):
    from hub import askrows

    _library(hub)
    dylan = people["phones"]["Dylan"]
    monkeypatch.setattr(askrows, "MAX_ROWS", 1)
    assert dylan.client.post("/v1/tv/rows", headers=dylan.h, json={"text": "drama films"}).status_code == 200
    full = dylan.client.post("/v1/tv/rows", headers=dylan.h, json={"text": "drama shows"})
    assert full.status_code == 422 and "Remove one" in full.text
    nothing = dylan.client.post("/v1/tv/rows", headers=dylan.h, json={"text": "zzz qqq"})
    assert nothing.status_code == 422


def test_an_old_row_refreshes_itself_behind_the_home(hub, people, monkeypatch):
    from hub import askrows

    _library(hub)
    dylan = people["phones"]["Dylan"]
    row = dylan.client.post("/v1/tv/rows", headers=dylan.h, json={"text": "drama"}).json()["row"]
    who = f"person:{people['dylan']['id']}"
    kept = askrows.load(hub, who)
    kept[0]["refreshed_at"] = time.time() - askrows.REFRESH_S - 10
    kept[0]["items"] = kept[0]["items"][:1]
    hub.db.kv_set(askrows._key(who), kept)
    assert askrows.stale(hub, kept[0])

    fresh = asyncio.run(askrows.refresh(hub, who, row["id"].removeprefix("ask:")))
    assert fresh is not None and not askrows.stale(hub, fresh)
    assert {"Drama Movie", "Drama Show"} <= set(_titles(fresh["items"]))


def test_a_kept_row_never_shows_an_adult_title(hub, people):
    from hub import askrows

    _library(hub)
    dylan = people["phones"]["Dylan"]
    who = f"person:{people['dylan']['id']}"
    hub.db.kv_set(askrows._key(who), [{
        "id": "abcd", "text": "late films", "title": "Late films", "kids": False, "made_at": time.time(),
        "refreshed_at": time.time(), "items": [
            {"kind": "movie", "title": "Drama Movie", "movie_id": "vod:thomas-creek:100"},
            {"kind": "movie", "title": "XXX Night", "movie_id": "vod:thomas-creek:999", "genres": ["Adult"]}]}])
    feed = dylan.client.get("/v1/tv/explore", headers=dylan.h).json()
    row = next(r for r in feed["rows"] if r["id"] == "ask:abcd")
    assert _titles(row["items"]) == ["Drama Movie"]
