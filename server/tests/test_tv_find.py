"""Find something to watch (Dec 11 2026): the hub's questions, the answers in, playable titles out, grounded in the
Explore feed's TMDB lists and the week's web news, and never wider than what the watcher may see."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from tests.test_tv_api import _library



def _titles(body):
    return {card["title"] for card in body["items"]}


def test_questions_are_the_hubs_and_a_child_gets_kids_ones(hub, people):
    _library(hub)
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    r = dylan.client.get("/v1/tv/find", headers=dylan.h)
    assert r.status_code == 200, r.text
    body = r.json()
    ids = [q["id"] for q in body["questions"]]
    assert ids == ["who", "mood", "time", "kind", "fresh"]
    assert body["steps"] and body["title"]
    assert all(q["options"] and all(o["id"] and o["label"] for o in q["options"]) for q in body["questions"])
    kid = theo.client.get("/v1/tv/find", headers=theo.h).json()
    assert "who" not in [q["id"] for q in kid["questions"]]
    moods = {o["id"] for q in kid["questions"] if q["id"] == "mood" for o in q["options"]}
    assert "scary" not in moods and "romance" not in moods
    assert kid["ai"] is False


def test_answers_find_playable_titles_without_the_brain(hub, people):
    _library(hub)
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    r = dylan.client.post("/v1/tv/find", headers=dylan.h, json={"answers": {"kind": "movie"}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["by"] == "rules" and body["reply"]
    assert _titles(body) == {"Drama Movie", "Kids Movie"}
    assert all(card["reason"] and card["key"] for card in body["items"])
    assert "Your library" in body["sources"]

    shows = dylan.client.post("/v1/tv/find", headers=dylan.h, json={"answers": {"kind": "series"}}).json()
    assert _titles(shows) == {"Cartoon Show", "Drama Show"}

    # "Show me others" steps past what was shown.
    first = shows["items"][0]["key"]
    others = dylan.client.post("/v1/tv/find", headers=dylan.h,
                               json={"answers": {"kind": "series"}, "skip": [first]}).json()
    assert first not in {c["key"] for c in others["items"]}

    # A grown-up who answers "the kids" gets the kids' library only.
    family = dylan.client.post("/v1/tv/find", headers=dylan.h, json={"answers": {"who": "kids"}}).json()
    assert "Drama Movie" not in _titles(family) and "Drama Show" not in _titles(family)

    # A child never reaches past it, whatever they answer; unknown answers are dropped.
    kid = theo.client.post("/v1/tv/find", headers=theo.h,
                           json={"answers": {"who": "grownups", "kind": "nonsense", "mood": "x"}}).json()
    assert "Drama Movie" not in _titles(kid) and "Drama Show" not in _titles(kid)
    assert dylan.client.post("/v1/tv/find", headers=dylan.h, json={"answers": "no"}).status_code == 422


def test_fresh_signals_rank_first_and_reach_the_model(hub, people, monkeypatch):
    from hub import tvexplore, tvfind

    _library(hub)
    tvfind.forget_answers()
    dylan, theo = people["phones"]["Dylan"], people["phones"]["Theo"]
    # The Explore feed says Drama Show is #1 this week; the web says people talk about Drama Movie.
    raw = tvexplore._cache(hub)
    raw["adult"] = {"hero": None, "rows": [{"id": "top10", "title": "Top 10", "items": [
        {"title": "Drama Show", "kind": "series", "availability": "play", "series_id": "x"}]}]}
    hub.db.kv_set(tvexplore.KV, raw)
    hub.db.kv_set(tvfind.NEWS_KV, {"at": time.time(), "tried": time.time(), "items": [
        {"title": "Drama Movie", "year": None, "kind": "movie", "news": "Everyone is talking about the ending"}]})

    plain = dylan.client.post("/v1/tv/find", headers=dylan.h, json={"answers": {"fresh": "trending"}}).json()
    top = [c["title"] for c in plain["items"]][:2]
    assert set(top) == {"Drama Show", "Drama Movie"}
    reasons = {c["title"]: c["reason"] for c in plain["items"]}
    assert reasons["Drama Movie"] == "Everyone is talking about the ending"
    assert "TMDB trending this week" in plain["sources"] and any(s.startswith("Web news") for s in plain["sources"])
    assert plain["news_at"]

    class Thought:
        data = {"picks": [{"n": 1, "why": "Big finale this week"}, {"n": 99, "why": "made up"},
                          {"n": 1, "why": "again"}], "reply": "Two everyone's watching"}
        model, tier, tokens_in, tokens_out, cached, cost_usd, latency_ms, error = "m", "cheap", 1, 1, 0, 0.0, 1, None

    seen = {}

    class Router:
        async def think(self, **kw):
            seen.update(kw)
            return Thought()

        async def research(self, **kw):
            seen["researched"] = True
            return Thought()

    class Brain:
        on, router = True, Router()

        def has_key(self):
            return True

        def capped(self):
            return False

        def log_run(self, **kw):
            seen.setdefault("logged", []).append(kw["job"])

    monkeypatch.setattr(hub, "brain", Brain(), raising=False)
    tvfind.forget_answers()
    got = dylan.client.post("/v1/tv/find", headers=dylan.h, json={"answers": {"fresh": "trending"}})
    body = got.json()
    assert body["by"] == "ai" and body["reply"] == "Two everyone's watching"
    # The model's one pick leads; the best plain picks fill the row so it is never one lonely card.
    assert body["items"][0]["reason"] == "Big finale this week"
    assert 1 < len(body["items"]) <= tvfind.FILL_TO
    assert len({i["key"] for i in body["items"]}) == len(body["items"])
    assert "find.pool;dur=" in got.headers["server-timing"] and "find.model;dur=" in got.headers["server-timing"]
    cands = seen["payload"]["candidates"]
    assert any(c.get("trending") == 1 for c in cands) and any(c.get("news") for c in cands)
    assert all("movie_id" not in c and "series_id" not in c for c in cands)
    assert seen["payload"]["answers"] == {"fresh": "What everyone's watching"}
    assert tvfind.JOB in seen["logged"]

    # A child's answers never go to the model.
    seen.clear()
    kid = theo.client.post("/v1/tv/find", headers=theo.h, json={"answers": {}}).json()
    assert kid["by"] == "rules" and "payload" not in seen


async def test_news_refresh_keeps_a_clean_list_and_a_miss_keeps_the_old(hub, monkeypatch):
    from hub import tvfind

    class Thought:
        def __init__(self, data):
            self.data = data
        model, tier, tokens_in, tokens_out, cached, cost_usd, latency_ms, error = "m", "cheap", 1, 1, 0, 0.0, 1, None

    answers = [{"items": [{"title": " Big  Film ", "year": 2026, "kind": "movie", "news": "Out Friday"},
                          {"title": "", "kind": "series"}, "junk",
                          {"title": "A Show", "year": True, "kind": "series"}]},
               None]

    class Router:
        async def research(self, **kw):
            return Thought(answers.pop(0))

    class Brain:
        on, router = True, Router()

        def has_key(self):
            return True

        def capped(self):
            return False

        def log_run(self, **kw):
            pass

    monkeypatch.setattr(hub, "brain", Brain(), raising=False)
    assert await tvfind.refresh_news(hub) is True
    kept = hub.db.kv_get(tvfind.NEWS_KV)
    assert [i["title"] for i in kept["items"]] == ["Big Film", "A Show"]
    assert kept["items"][1]["year"] is None and kept["items"][1]["kind"] == "series"
    assert not tvfind.news_stale(hub)
    assert await tvfind.refresh_news(hub) is False
    assert [i["title"] for i in hub.db.kv_get(tvfind.NEWS_KV)["items"]] == ["Big Film", "A Show"]


def test_router_research_without_web_search_says_so(hub):
    import asyncio

    from hub.brain.models import Router

    class Plain:
        async def complete(self, **kw):
            raise AssertionError("not asked")

    t = asyncio.run(Router(hub, Plain()).research(system="s", prompt="p"))
    assert t.data is None and t.error == "no web search"


async def test_the_level_filter_runs_before_ranking_and_names_never_leak(hub):
    """A child's level is applied to the pool, so the picks (and the fill) are chosen among allowed titles only;
    the pool's cleaned names stay on the hub."""
    from hub import tvfind

    _library(hub)
    tvfind.forget_answers()
    timing: dict[str, int] = {}
    everything = await tvfind.find(hub, {}, kids=False, child=False, who=None, timing=timing)
    assert {"pool", "rank"} <= set(timing)
    assert not any(k.startswith("_") for item in everything["items"] for k in item)
    only = await tvfind.find(hub, {}, kids=False, child=False, who=None, allow=lambda c: c.get("title") == "Kids Movie",
                             allow_key="test")
    assert [i["title"] for i in only["items"]] == ["Kids Movie"]
    # Opening Find builds the pools in the background.
    tvfind.forget_answers()
    tvfind.page(hub, kids=False, child=False)
    assert tvfind._pool_task is not None
    await tvfind._pool_task
    assert set(tvfind._pools) == {False, True}


async def test_a_ranking_is_kept_and_show_me_others_reuses_it(hub, monkeypatch):
    """The second ask with the same answers (Show me others) skips the shown titles without ranking again, and
    the hub art of the best candidates is fetched while the model chooses."""
    from hub import tvfind

    _library(hub)
    tvfind.forget_answers()
    first = await tvfind.find(hub, {}, kids=False, child=False, who=None)
    calls = []
    real = tvfind.rank
    monkeypatch.setattr(tvfind, "rank", lambda *a, **k: calls.append(1) or real(*a, **k))
    timing: dict[str, int] = {}
    keys = [i["key"] for i in first["items"]][:1]
    again = await tvfind.find(hub, {}, kids=False, child=False, who=None, skip=keys, timing=timing)
    assert calls == [] and keys[0] not in {i["key"] for i in again["items"]}
    assert tvfind._art_parts("/v1/art/poster/tmdb%3Amovie%3A1?size=w342") == ("poster", "tmdb:movie:1", "w342")
    assert tvfind._art_parts("/v1/art/backdrop/k") == ("backdrop", "k", "m")
    assert tvfind._art_parts("https://image.tmdb.org/x.jpg") is None


def _counting_brain(calls: list):
    class Thought:
        data = {"picks": [{"n": 0, "why": "First"}, {"n": 1, "why": "Second"}], "reply": "Two for you"}
        model, tier, tokens_in, tokens_out, cached, cost_usd, latency_ms, error = "m", "cheap", 1, 1, 0, 0.0, 1, None

    class Router:
        async def think(self, **kw):
            calls.append(kw["payload"]["answers"])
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


async def test_the_last_question_is_answered_ahead_and_show_me_others_is_fetched_ahead(hub, monkeypatch):
    """With one question left, prefetch starts an answer for each of its options; the last press then waits for
    (or finds) that answer instead of asking the model again. Each answer starts the next Show me others page."""
    from hub import tvfind

    _library(hub)
    tvfind.forget_answers()
    calls: list = []
    monkeypatch.setattr(hub, "brain", _counting_brain(calls), raising=False)
    four = {"who": "me", "mood": "any", "time": "any", "kind": "any"}
    assert tvfind.prefetch(hub, {"who": "me"}, kids=False, child=False, who=None) == 0  # more than one left
    started = tvfind.prefetch(hub, four, kids=False, child=False, who=None)
    assert started == 4  # new, trending, classic, any
    assert tvfind.prefetch(hub, four, kids=False, child=False, who=None) == 0  # already on their way
    timing: dict[str, int] = {}
    got = await tvfind.find(hub, {**four, "fresh": "trending"}, kids=False, child=False, who=None, timing=timing)
    assert got["by"] == "ai" and ("ahead" in timing or "memo" in timing)
    await asyncio.gather(*list(tvfind._inflight.values()))
    asked = len(calls)
    assert asked == 4 + (1 if got["more"] else 0)  # the four guesses and the one page ahead, nothing twice
    if got["more"]:
        timing = {}
        keys = [i["key"] for i in got["items"]]
        nxt = await tvfind.find(hub, {**four, "fresh": "trending"}, kids=False, child=False, who=None, skip=keys,
                                timing=timing, ahead=False)
        assert "memo" in timing and len(calls) == asked
        assert not set(keys) & {i["key"] for i in nxt["items"]}
    # A child's screen asks no model, so there is nothing to start ahead.
    assert tvfind.prefetch(hub, {"mood": "any", "time": "any", "kind": "any"}, kids=True, child=True, who=None) == 0
    tvfind.forget_answers()


def test_the_route_starts_the_guesses_and_answers_at_once(hub, people, monkeypatch):
    from hub import tvfind

    _library(hub)
    tvfind.forget_answers()
    calls: list = []
    monkeypatch.setattr(hub, "brain", _counting_brain(calls), raising=False)
    dylan = people["phones"]["Dylan"]
    four = {"who": "me", "mood": "any", "time": "any", "kind": "any"}
    got = dylan.client.post("/v1/tv/find", headers=dylan.h, json={"answers": four, "prefetch": True})
    assert got.status_code == 200 and got.json()["prefetched"] in (0, 4)
    tvfind.forget_answers()


def test_two_copies_show_once_and_the_mood_is_kept_to():
    from hub import tvfind

    def card(title, kind, genres, **ids):
        c = {"title": title, "kind": kind, "genres": genres, **ids}
        c["_norm"], c["_g"] = tvfind.norm(title), tvfind._genre_text(c)
        return c

    cards = [card("Tulsa King", "series", ["Crime", "Drama"], series_id="a:1"),
             card("Tulsa King", "series", ["Crime", "Drama"], series_id="b:9"),
             card("Tulsa King", "movie", ["Crime"], movie_id="m:1")]
    got = tvfind.rank(cards, {}, {"tulsa king": {"trending": 1}}, {}, set())
    # One card per kind; equal copies tie, and ties are in a day-stable shuffled order.
    assert sorted(c["kind"] for c, _w, _s in got) == ["movie", "series"]
    laugh = {"mood": "laugh"}
    assert tvfind._fits_mood(card("Funny", "movie", ["Comedy"]), laugh)
    assert not tvfind._fits_mood(card("Brothers", "series", ["Crime", "Drama"]), laugh)
    assert tvfind._fits_mood(card("Brothers", "series", ["Crime"]), {"mood": "any"})


async def test_a_slow_answer_gives_plain_picks_in_time_and_one_pool_build(hub, monkeypatch):
    """After a restart: guesses and the press share one library build, and a press never waits past the deadline
    (the screens give up after 8 s); the full answer is kept for the next press."""
    from hub import tvfind

    _library(hub)
    tvfind.forget_answers()
    builds = []
    real_pool = tvfind._pool
    monkeypatch.setattr(tvfind, "_pool", lambda h, kids: builds.append(kids) or real_pool(h, kids))
    await asyncio.gather(*(tvfind._pool_cached(hub, False) for _ in range(4)))
    assert builds == [False]

    calls: list = []
    brain = _counting_brain(calls)
    real_think = brain.router.think

    async def slow(**kw):
        await asyncio.sleep(0.6)
        return await real_think(**kw)

    monkeypatch.setattr(brain.router, "think", slow)
    monkeypatch.setattr(hub, "brain", brain, raising=False)
    monkeypatch.setattr(tvfind, "PRESS_DEADLINE_S", 0.1)
    monkeypatch.setattr(tvfind, "MODEL_TIMEOUT_S", 5.0)
    timing: dict[str, int] = {}
    # Within the deadline the model isn't even asked; the plain picks stand in.
    got = await tvfind.find(hub, {}, kids=False, child=False, who=None, timing=timing, ahead=False)
    assert got["by"] == "rules" and got["items"]
    tvfind.forget_answers()


async def test_nothing_that_short_gives_the_closest_titles(hub):
    from hub import tvfind

    _library(hub)
    tvfind.forget_answers()
    answers = {"time": "short", "kind": "movie"}
    cards, fresh = await tvfind._pool_cached(hub, False)
    strict = tvfind.rank(cards, answers, fresh, {}, set())
    got = await tvfind.find(hub, answers, kids=False, child=False, who=None, ahead=False)
    if strict:
        assert got["reply"] != "Nothing in the library is that short, so here are the closest fits."
    else:
        assert got["items"] and got["reply"] == "Nothing in the library is that short, so here are the closest fits."
    tvfind.forget_answers()


async def test_late_answer_still_gives_the_closest_titles(hub, monkeypatch):
    """QA, Dec 12: a film under 30 minutes, answered past the deadline, came back empty after 7 s."""
    from hub import tvfind

    _library(hub)
    tvfind.forget_answers()
    answers = {"time": "short", "kind": "movie"}
    cards, fresh = await tvfind._pool_cached(hub, False)
    strict = [row for row in tvfind.rank(cards, answers, fresh, {}, set())]

    async def stuck(*_a, **_kw):
        await asyncio.sleep(5)

    monkeypatch.setattr(tvfind, "_work", stuck)
    monkeypatch.setattr(tvfind, "PRESS_DEADLINE_S", 0.05)
    timing: dict[str, int] = {}
    got = await tvfind.find(hub, answers, kids=False, child=False, who=None, timing=timing, ahead=False)
    assert timing.get("late") == 1
    assert got["items"]
    if not strict:
        assert got["reply"] == tvfind.RELAXED_REPLY
    for task in list(tvfind._inflight.values()):
        task.cancel()
    tvfind.forget_answers()


async def test_one_scoring_per_answer_set_and_the_time_filter(hub, monkeypatch):
    from hub import tvfind

    _library(hub)
    tvfind.forget_answers()
    cards, fresh = await tvfind._pool_cached(hub, False)
    runs: list[int] = []
    real_rank = tvfind._ranking
    monkeypatch.setattr(tvfind, "_ranking", lambda *a, **kw: runs.append(1) or real_rank(*a, **kw))
    answers = {"time": "hour", "kind": "movie"}
    got = await asyncio.gather(*(tvfind._ranked(hub, cards, fresh, {}, answers, kids=False, allow=None, allow_key="")
                                 for _ in range(3)))
    assert len(runs) == 1
    best, _total, relaxed = got[0]
    if not relaxed:
        assert all(tvfind.fits_time(row[0], "hour") for row in best)
    assert tvfind.fits_time({"kind": "movie", "duration_s": 20 * 60}, "short")
    assert not tvfind.fits_time({"kind": "movie", "duration_s": 100 * 60}, "short")
    assert not tvfind.fits_time({"kind": "movie"}, "short")
    assert tvfind.fits_time({"kind": "movie"}, "hour")
    assert tvfind.fits_time({"kind": "series", "duration_s": 3 * 3600}, "short")
    tvfind.forget_answers()


def test_equal_fits_rank_known_titles_with_pictures_first():
    """QA, Dec 12: ties fell back to the name, so a late answer read A..., A..., Alice..."""
    from hub import tvfind

    cards = [
        {"kind": "series", "title": "A Plain One", "year": 2026, "genres": ["Comedy"]},
        {"kind": "series", "title": "Zed Known", "year": 2026, "genres": ["Comedy"], "tmdb_id": 7,
         "backdrop_url": "/v1/tv/art/x", "rating": 7.5},
    ]
    got = tvfind.rank(cards, {"mood": "laugh"}, {}, {}, set())
    assert [c["title"] for c, _w, _s in got] == ["Zed Known", "A Plain One"]


def test_mood_kept_and_lead_genre_first():
    """QA, Dec 12: a widened answer dropped the mood; a comedy tag last counted as a good laugh."""
    from hub import tvfind

    cards = [
        {"kind": "movie", "title": "Long Drama", "year": 2026, "genres": ["Drama"], "duration_s": 7200},
        {"kind": "movie", "title": "Long Comedy", "year": 2026, "genres": ["Comedy"], "duration_s": 6000},
        {"kind": "series", "title": "Coven", "year": 2026, "genres": ["Mystery", "Action", "Drama", "Comedy"]},
        {"kind": "series", "title": "Real Sitcom", "year": 2026, "genres": ["Comedy", "Family"]},
    ]
    got = tvfind.rank(cards, {"mood": "laugh"}, {}, {}, set())
    titles = [c["title"] for c, _w, _s in got]
    assert titles.index("Real Sitcom") < titles.index("Coven")
    whys = {c["title"]: w for c, w, _s in got}
    assert whys["Real Sitcom"] == "A good laugh" and whys["Coven"] != "A good laugh"
    kept = tvfind._keep_mood(got, {"mood": "laugh"})
    assert "Long Drama" not in [c["title"] for c, _w, _s in kept]
    assert tvfind._keep_mood([], {"mood": "laugh"}) == []


def test_provider_category_counts_for_the_mood():
    """QA, Dec 12: provider films carry no genres, so no film fitted A good laugh; the category says Comedy."""
    from hub import tvfind

    cards = [
        {"kind": "movie", "title": "Big Trending", "year": 2026, "genres": [], "_category": "EN | Action"},
        {"kind": "movie", "title": "Funny Film", "year": 2026, "genres": [], "_category": "EN | Comedy"},
    ]
    for card in cards:
        card["_g"] = tvfind._genre_text(card)
    got = tvfind.rank(cards, {"mood": "laugh", "kind": "movie"}, {"big trending": {"trending": 1}}, {}, set())
    kept = tvfind._keep_mood(got, {"mood": "laugh"})
    assert [c["title"] for c, _w, _s in kept] == ["Funny Film"]
    assert all("_category" not in tvfind._shown(c, w) for c, w, _s in got)


def test_ties_are_not_alphabetical_but_stable():
    from hub import tvfind

    cards = [{"kind": "movie", "title": f"{ch} Film", "year": 2026, "genres": ["Comedy"]} for ch in "ABCDEFGHIJ"]
    first = [c["title"] for c, _w, _s in tvfind.rank(cards, {"mood": "laugh"}, {}, {}, set())]
    again = [c["title"] for c, _w, _s in tvfind.rank(cards, {"mood": "laugh"}, {}, {}, set())]
    assert first == again and first != sorted(first)


async def test_plain_picks_come_at_once_and_the_full_answer_follows(hub, monkeypatch):
    """Dec 23 2026 walk: the result took 6 s while the model read the news. A screen asks `plain` first: the plain
    picks at once with `pending`, the model's answer started behind them; the same press without `plain` then waits
    for that one answer (no second model call). A child has nothing pending: plain picks are the whole answer."""
    from hub import tvfind

    _library(hub)
    tvfind.forget_answers()
    calls: list = []
    gate = asyncio.Event()
    brain = _counting_brain(calls)
    real_think = brain.router.think

    async def slow_think(**kw):
        await gate.wait()
        return await real_think(**kw)

    brain.router.think = slow_think
    monkeypatch.setattr(hub, "brain", brain, raising=False)
    answers = {"who": "me", "mood": "any", "time": "any", "kind": "any", "fresh": "any"}
    t0 = time.monotonic()
    quick = await tvfind.find(hub, answers, kids=False, child=False, who=None, plain=True)
    assert time.monotonic() - t0 < 1.0
    assert quick["by"] == "rules" and quick["pending"] is True and quick["items"]
    gate.set()
    full = await tvfind.find(hub, answers, kids=False, child=False, who=None, ahead=False)
    assert full["by"] == "ai" and full["pending"] is False and len(calls) == 1
    # Once the full answer is kept, `plain` returns it too.
    again = await tvfind.find(hub, answers, kids=False, child=False, who=None, plain=True, ahead=False)
    assert again["by"] == "ai" and again["pending"] is False and len(calls) == 1
    kid = await tvfind.find(hub, {"mood": "any", "time": "any", "kind": "any"}, kids=True, child=True, who=None,
                            plain=True)
    assert kid["pending"] is False
    tvfind.forget_answers()


def _anime_heavy(n=60):
    """A library like the provider's on Dec 24 2026: plenty of little-known anime its few fans score 9, and well-known
    films and shows with ordinary scores."""
    anime = [{"kind": "series", "title": f"Isekai Tale {i}", "year": 2026, "genres": ["Animation", "Action"],
              "rating": "9.1", "backdrop_url": "/b", "tmdb_id": 1000 + i, "_pop": 0.91, "series_id": f"p:{i}"}
             for i in range(n)]
    known = [{"kind": "series", "title": f"Big Show {i}", "year": 2022, "genres": ["Action", "Drama"],
              "rating": "7.4", "backdrop_url": "/b", "tmdb_id": 5000 + i, "_pop": 40.0 + i, "series_id": f"k:{i}"}
             for i in range(20)]
    return anime + known


async def _find_in(hub, monkeypatch, cards, answers, **kw):
    from hub import tvfind

    tvfind.forget_answers()
    for card in cards:
        card["_norm"], card["_g"] = tvfind.norm(card["title"]), tvfind._genre_text(card)
    monkeypatch.setattr(tvfind, "_pool", lambda h, kids: (cards, {}))
    return await tvfind.find(hub, answers, **{"kids": False, "child": False, "who": None, "ahead": False, **kw})


async def test_a_grown_up_is_not_given_a_wall_of_little_known_anime(hub, monkeypatch):
    """Dylan, Dec 24 2026: "these arent good. and are mostly animes"."""
    for answers in ({}, {"mood": "action"}, {"mood": "thrill", "kind": "series"}, {"fresh": "new"}):
        got = await _find_in(hub, monkeypatch, _anime_heavy(), answers)
        titles = [i["title"] for i in got["items"]]
        assert len(titles) == 8
        assert sum(t.startswith("Isekai") for t in titles) <= 2, (answers, titles)
        assert not any(k.startswith("_") for i in got["items"] for k in i)


async def test_the_model_gets_a_mixed_list_and_its_own_anime_streak_is_held_back(hub, monkeypatch):
    seen: list = []
    brain = _counting_brain([])
    real = brain.router.think

    async def think(**kw):
        seen.append(kw["payload"])
        thought = await real(**kw)
        cartoons = [c["n"] for c in kw["payload"]["candidates"] if "Animation" in c.get("genres", [])]
        thought.data = {"picks": [{"n": n, "why": "Fits"} for n in cartoons[:8]], "reply": "Here you go"}
        return thought

    brain.router.think = think
    monkeypatch.setattr(hub, "brain", brain, raising=False)
    got = await _find_in(hub, monkeypatch, _anime_heavy(), {"mood": "action"})
    offered = seen[0]["candidates"]
    assert sum("Animation" in c["genres"] for c in offered) < len(offered)
    assert offered[0]["title"].startswith("Big Show") and offered[0]["known"] >= 40
    assert got["by"] == "ai" and len(got["items"]) >= 6
    assert sum(i["title"].startswith("Isekai") for i in got["items"]) <= 2


def test_anime_is_told_from_other_cartoons_and_a_child_keeps_cartoons():
    from hub import tvfind

    assert tvfind._anime({"genres": [], "_category": "EN | Anime Series"})
    assert tvfind._anime({"genres": ["Animation"], "_lang": "ja"})
    assert not tvfind._anime({"genres": ["Animation"], "_lang": "en"})
    assert not tvfind._anime({"genres": ["Drama"], "_lang": "ja"})
    rows = [({"title": f"C{i}", "genres": ["Animation"]}, "", {}) for i in range(8)]
    caps = tvfind._caps({}, kids=True, person=tvfind.NOBODY)
    assert tvfind._mixed(rows + [({"title": "D", "genres": ["Drama"]}, "", {})], caps, 8) == rows


def test_another_languages_shelf_comes_last_but_the_italian_job_does_not():
    from hub import tvfind

    assert tvfind._other_shelf({"title": "Le Film", "_category": "FR | Films"})
    assert not tvfind._other_shelf({"title": "The Italian Job", "_category": "EN | Action"})


async def test_taste_counts_and_seen_or_hidden_titles_stay_out(hub, people, monkeypatch):
    """What this person watches moves up; what they have seen or said "Not for me" to is not offered; a grown-up
    answering for the kids is not judged by their own history."""
    from hub import taste

    pid = "p-test"
    cards = [{"kind": "movie", "title": f"{g} {i}", "year": 2020, "genres": [g], "rating": "7", "_pop": 30.0,
              "movie_id": f"m:{g}:{i}"} for g in ("Western", "Romance", "Crime") for i in range(12)]
    now = time.time()
    bucket = {"movies": {f"m:Western:{i}": {"n": 3, "last": now} for i in range(3)}}
    monkeypatch.setattr(hub.db, "watch_bucket", lambda who: bucket if who == f"person:{pid}" else {})
    taste.hide(hub.db, pid, "m:Western:4", "Western 4")
    got = await _find_in(hub, monkeypatch, cards, {"who": "me"}, who=f"person:{pid}")
    titles = [i["title"] for i in got["items"]]
    assert sum(t.startswith("Western") for t in titles) >= 6
    assert not {"Western 0", "Western 1", "Western 2", "Western 4"} & set(titles)
    kids = await _find_in(hub, monkeypatch, cards, {"who": "kids"}, who=f"person:{pid}", kids=True)
    assert sum(i["title"].startswith("Western") for i in kids["items"]) < 8


async def test_unknown_candidates_are_looked_up_for_next_time(hub, monkeypatch):
    from hub import tvfind

    asked = []

    async def facts(key):
        asked.append(key)
        return {"tmdb_genres": [16], "tmdb_pop": 80.0, "tmdb_vote": 8.0, "tmdb_lang": "ja"}

    monkeypatch.setattr(hub.artwork, "facts", facts)
    card = {"kind": "series", "title": "Quiet One", "year": 2026, "genres": [], "series_id": "series:x:1"}
    await _find_in(hub, monkeypatch, [card], {})
    await asyncio.gather(*tvfind._learning)
    assert asked == ["series:x:1"] and tvfind._anime(card) and card["_pop"] > 80
    hub.artwork.remember("series:x:2", tmdb_genres=[16], tmdb_at=int(time.time()))
    assert hub.artwork.needs_facts("series:x:2")  # a cartoon noted before its language was kept
    hub.artwork.remember("series:x:2", tmdb_lang="en")
    assert not hub.artwork.needs_facts("series:x:2")


async def test_another_ask_brings_other_titles_but_the_same_press_does_not_move(hub, monkeypatch):
    """Dec 24 2026 live check: Dexter, Frisco King and Twisted-Wonderland were in three of four answers."""
    from hub import tvfind

    cards = _anime_heavy(0)
    first = await _find_in(hub, monkeypatch, cards, {"mood": "any"}, who="person:x")
    again = await tvfind.find(hub, {"mood": "any"}, kids=False, child=False, who="person:x", ahead=False)
    assert again["items"] == first["items"]
    tvfind._answers.clear()
    tvfind._ranks.clear()
    late = await tvfind.find(hub, {"mood": "any"}, kids=False, child=False, who="person:x", ahead=False)
    assert _titles(late) == _titles(first)  # the plain picks, then the full answer: one ask
    other = await tvfind.find(hub, {"mood": "action"}, kids=False, child=False, who="person:x", ahead=False)
    assert not _titles(other) & _titles(first)
    neighbour = await tvfind.find(hub, {"mood": "action"}, kids=False, child=False, who="person:y", ahead=False)
    assert _titles(neighbour) & _titles(first)


async def test_edge_of_my_seat_gets_no_cartoon_unless_nothing_else_is_there(hub, monkeypatch):
    got = await _find_in(hub, monkeypatch, _anime_heavy(), {"mood": "thrill", "kind": "series"})
    assert len(got["items"]) == 8 and not any(t.startswith("Isekai") for t in _titles(got))
    only = [c for c in _anime_heavy() if c["title"].startswith("Isekai")]
    got = await _find_in(hub, monkeypatch, only, {"mood": "thrill"})
    assert len(got["items"]) == 8


def test_a_light_mystery_is_no_edge_of_my_seat_and_the_houses_language_comes_first():
    """Dec 24 2026 live check: Monk and Psych for a tense show, Recep Ivedik 8 in Surprise me."""
    from hub import tvfind

    def card(title, genres, pop, lang="en"):
        return {"kind": "series", "title": title, "year": 2020, "genres": genres, "rating": "7.5", "_pop": pop,
                "_lang": lang, "backdrop_url": "/b"}

    cards = [card("Light Detective", ["Crime", "Mystery", "Comedy"], 90), card("Tense One", ["Crime", "Thriller"], 20)]
    assert [c["title"] for c, _w, _s in tvfind.rank(cards, {"mood": "thrill"}, {}, {}, set())][0] == "Tense One"
    assert [c["title"] for c, _w, _s in tvfind.rank(cards, {}, {}, {}, set())][0] == "Light Detective"
    cards = [card("Yabanci", ["Drama"], 60, "tr"), card("Homegrown", ["Drama"], 20),
             card("Unasked", ["Drama"], 0, None)]
    assert [c["title"] for c, _w, _s in tvfind.rank(cards, {}, {}, {}, set())][0] == "Homegrown"


def test_a_title_with_nothing_left_is_cleaned_once(monkeypatch):
    """A title in another alphabet normalizes to nothing; ranking cleaned it again on every pass (Dec 24 2026)."""
    from hub import tvfind

    monkeypatch.setattr(tvfind, "norm", lambda title: pytest.fail("cleaned again"))
    assert tvfind.key_of({"title": "東京", "_norm": ""}) == "title:"
    assert tvfind.key_of({"title": "Up", "_norm": "up"}) == "title:up"


async def test_asked_again_later_the_model_is_not_shown_the_same_titles(hub, monkeypatch):
    """Dec 24 2026 live check: Big action gave the same eight 17 minutes later. They were only marked down, so the
    model still saw them and picked them again."""
    from hub import tvfind

    seen: list = []
    brain = _counting_brain([])
    real = brain.router.think

    async def think(**kw):
        seen.append({c["title"] for c in kw["payload"]["candidates"]})
        thought = await real(**kw)
        thought.data = {"picks": [{"n": n, "why": "Fits"} for n in range(8)], "reply": "Here you go"}
        return thought

    brain.router.think = think
    monkeypatch.setattr(hub, "brain", brain, raising=False)
    cards = _anime_heavy(0) + [{**c, "title": f"Other {c['title']}", "series_id": f"o{c['series_id']}", "_pop": 9.0}
                               for c in _anime_heavy(0)]
    first = await _find_in(hub, monkeypatch, cards, {"mood": "action"}, who="person:x")
    later = time.time() + 17 * 60
    monkeypatch.setattr(tvfind.time, "time", lambda: later)
    again = await tvfind.find(hub, {"mood": "action"}, kids=False, child=False, who="person:x", ahead=False)
    assert again["by"] == "ai" and len(again["items"]) == 8
    assert not _titles(again) & _titles(first) and not seen[-1] & _titles(first)


async def test_an_old_pool_answers_while_the_next_is_built(hub, monkeypatch):
    from hub import tvfind

    tvfind.forget_answers()
    gate, built = asyncio.Event(), []
    monkeypatch.setattr(tvfind, "_pool", lambda h, kids: built.append(1) or ([], {"n": len(built)}))
    assert (await tvfind._pool_cached(hub, False))[1] == {"n": 1}
    at, pool = tvfind._pools[False]
    tvfind._pools[False] = (at - tvfind.POOL_TTL_S - 1, pool)

    async def slow(fn, *a):
        await gate.wait()
        return fn(*a)

    monkeypatch.setattr(tvfind.asyncio, "to_thread", slow)
    assert (await asyncio.wait_for(tvfind._pool_cached(hub, False), 0.5))[1] == {"n": 1}
    gate.set()
    await tvfind._pool_builds[False]
    assert (await tvfind._pool_cached(hub, False))[1] == {"n": 2}
    tvfind._pools[False] = (at - tvfind.POOL_KEEP_S - 1, pool)  # too old to stand in: the build is waited for
    assert (await tvfind._pool_cached(hub, False))[1] == {"n": 3}


async def test_an_old_kids_pool_is_never_served(hub, monkeypatch):
    """A parent may have switched a category off since it was built."""
    from hub import tvfind

    tvfind.forget_answers()
    built: list[int] = []
    monkeypatch.setattr(tvfind, "_pool", lambda h, kids: built.append(1) or ([], {"n": len(built)}))
    assert (await tvfind._pool_cached(hub, True))[1] == {"n": 1}
    at, pool = tvfind._pools[True]
    tvfind._pools[True] = (at - tvfind.POOL_TTL_S - 1, pool)
    plain = await tvfind._plain_now(hub, {}, kids=True, viewer=None, who=None, skip_set=set(), allow=None, allow_key="")
    assert "Still getting the library ready" in plain["reply"]
    assert (await tvfind._pool_cached(hub, True))[1] == {"n": 2}


async def test_the_ranking_somebody_waits_for_goes_before_the_guesses(hub, monkeypatch):
    """Dec 24 2026 stall log: a press shared the interpreter with the guesses for the other answers."""
    from hub import tvfind

    tvfind.forget_answers()
    order: list[str] = []

    def ranking(cards, answers, *a, **kw):
        order.append(answers["fresh"])
        time.sleep(0.05)
        return [({"title": "T", "kind": "movie"}, "", {})], 1

    monkeypatch.setattr(tvfind, "_ranking", ranking)

    async def ranked(fresh):
        return await tvfind._ranked(hub, [], {}, {}, {"fresh": fresh}, kids=False, allow=None, allow_key="")

    guesses = [asyncio.create_task(ranked(f)) for f in ("new", "trending", "classic", "any")]
    await asyncio.sleep(0.02)  # the first guess is being ranked
    with tvfind._pressing(tvfind._rank_key({"fresh": "any"}, {}, kids=False, allow_key="", viewer=None)):
        await ranked("any")
    assert order == ["new", "any"]
    await asyncio.gather(*guesses)
    assert sorted(order) == ["any", "classic", "new", "trending"]


def test_only_the_best_are_kept_and_they_are_the_same_ones():
    """`keep` skips sorting the whole library; what it keeps is what the full ranking starts with."""
    from hub import tvfind

    cards = _anime_heavy(400) + [{"kind": "movie", "title": f"Film {i}", "year": 1990 + i % 30, "genres": ["Drama"],
                                  "rating": str(i % 10), "_pop": float(i % 50), "movie_id": f"m:{i}"}
                                 for i in range(500)]
    full = [c["title"] for c, _w, _s in tvfind.rank(cards, {"mood": "action"}, {}, {}, set()) if not tvfind._cartoon(c)]
    rows, total = tvfind._ranking(cards, {"mood": "action"}, {}, {}, set(), keep=20)
    assert total == len(cards)
    assert [c["title"] for c, _w, _s in rows if not tvfind._cartoon(c)][:20] == full[:20]


def test_a_kids_library_is_read_again_a_grown_ups_is_kept(hub, monkeypatch):
    """A parent can switch a category off without the provider lists changing: kept cards would still offer it."""
    from hub import tvask, tvfind

    tvfind.forget_answers()
    doc: dict = {}
    monkeypatch.setattr(hub, "tv_catalog", SimpleNamespace(load=lambda: doc), raising=False)
    shelf = ["Gone Soon", "Stays"]
    monkeypatch.setattr(tvask, "_cards", lambda h, kids: [{"kind": "movie", "title": t} for t in shelf])

    def titles(kids):
        return [c["title"] for c in tvfind._library_cards(hub, kids)]

    assert titles(True) == titles(False) == ["Gone Soon", "Stays"]
    shelf.pop(0)
    assert titles(True) == ["Stays"]
    assert titles(False) == ["Gone Soon", "Stays"]


def test_a_providers_one_text_of_genres_is_read_genre_by_genre():
    """Dec 24 2026 live check: a thriller and a drama for "A good laugh". Read whole, "Thriller, Drama, Comedy" led
    with comedy."""
    from hub import tvfind

    def film(title, genres):
        return {"kind": "movie", "title": title, "year": 2024, "genres": [genres], "movie_id": title, "_pop": 20.0}

    cards = [film("Tense", "Thriller, Drama, Comedy"), film("Sad", "Drama, Comedy"), film("Funny", "Comedy, Drama")]
    rows = tvfind.rank(cards, {"mood": "laugh"}, {}, {}, set())
    assert [c["title"] for c, _w, _s in rows] == ["Funny", "Sad", "Tense"]
    assert rows[0][1] == "A good laugh" != rows[2][1]


def _shelf(kind, n, pop):
    return [{"kind": kind, "title": f"{kind} {'abcdefghijklmnopqrstuvwxyz'[i % 26]}{i}", "year": 2024,
             "genres": ["Action"], "_pop": pop, f"{kind}_id": f"{kind}:{i}"} for i in range(n)]


async def test_films_and_series_both_come_when_the_question_was_left_open(hub, monkeypatch):
    """Dec 24 2026 live check: "Big action" was eight series."""
    from hub import tvfind

    seen: list = []
    brain = _counting_brain([])

    async def think(**kw):
        seen.append([c["kind"] for c in kw["payload"]["candidates"]])
        series = [c["n"] for c in kw["payload"]["candidates"] if c["kind"] == "series"][:8]
        return SimpleNamespace(data={"picks": [{"n": n, "why": "Model's why"} for n in series], "reply": "Loud ones"},
                               model="m", tier="cheap", tokens_in=1, tokens_out=1, cached=0, cost_usd=0.0,
                               latency_ms=1, error=None)

    cards = _shelf("series", 100, 60.0) + _shelf("movie", 20, 5.0)
    plain = await _find_in(hub, monkeypatch, cards, {"mood": "action"})
    assert [i["kind"] for i in plain["items"]].count("movie") == tvfind.EACH_KIND and len(plain["items"]) == 8

    brain.router.think = think
    monkeypatch.setattr(hub, "brain", brain, raising=False)
    body = await _find_in(hub, monkeypatch, cards, {"mood": "action"})
    kinds = [i["kind"] for i in body["items"]]
    assert body["by"] == "ai" and kinds.count("movie") == tvfind.EACH_KIND and len(kinds) == 8
    assert body["items"][0]["reason"] == "Model's why"
    assert seen[0].count("movie") == tvfind.EACH_KIND_CANDIDATES and len(seen[0]) == tvfind.CANDIDATES

    only = await _find_in(hub, monkeypatch, cards, {"mood": "action", "kind": "series"})
    assert {i["kind"] for i in only["items"]} == {"series"}


async def test_the_models_answer_is_waited_for_behind_the_plain_picks(hub, monkeypatch):
    """Dec 24 2026 live check: two of three asks kept the plain picks for good. The model ran past the press's own
    deadline and the plain answer was kept as the full one."""
    from hub import tvfind

    brain = _counting_brain([])
    real = brain.router.think

    async def slow(**kw):
        await asyncio.sleep(0.3)
        return await real(**kw)

    brain.router.think = slow
    monkeypatch.setattr(hub, "brain", brain, raising=False)
    monkeypatch.setattr(tvfind, "PRESS_DEADLINE_S", -0.4)  # a press gives up after 0.1 s
    monkeypatch.setattr(tvfind, "BEHIND_PLAIN_S", 5.0)
    cards = _shelf("movie", 40, 9.0)
    late = await _find_in(hub, monkeypatch, cards, {"mood": "action"})
    assert late["pending"] and late["by"] == "rules"  # nothing on screen: plain picks in time
    answers = {"mood": "action", "fresh": "any"}
    quick = await _find_in(hub, monkeypatch, cards, answers, plain=True, who="person:x")
    full = await tvfind.find(hub, answers, kids=False, child=False, who="person:x", ahead=False)
    assert quick["pending"] and full["by"] == "ai" and not full["pending"]


async def test_a_model_miss_is_tried_again_and_never_kept(hub, monkeypatch):
    """Dec 24 2026 live check: three quick misses of ten, and the press found the guess's kept plain picks."""
    from hub import tvfind

    brain = _counting_brain([])
    real, tries = brain.router.think, []

    async def broken(**kw):
        tries.append(1)
        raise ConnectionError("busy")

    brain.router.think = broken
    monkeypatch.setattr(hub, "brain", brain, raising=False)
    before = tvfind.tally()
    missed = await _find_in(hub, monkeypatch, _shelf("movie", 40, 9.0), {"mood": "action"}, who="person:x")
    after = tvfind.tally()
    assert missed["by"] == "rules" and len(tries) == 2
    assert after["missed"] == before["missed"] + 2 and after["why"]["ConnectionError"] >= 2
    brain.router.think = real
    again = await tvfind.find(hub, {"mood": "action"}, kids=False, child=False, who="person:x", ahead=False)
    assert again["by"] == "ai"


async def test_picks_without_a_line_are_still_the_models(hub, monkeypatch):
    brain = _counting_brain([])
    real = brain.router.think

    async def silent(**kw):
        thought = await real(**kw)
        thought.data = {**thought.data, "reply": ""}
        return thought

    brain.router.think = silent
    monkeypatch.setattr(hub, "brain", brain, raising=False)
    body = await _find_in(hub, monkeypatch, _shelf("movie", 40, 9.0), {"mood": "action"})
    assert body["by"] == "ai" and body["reply"]


async def test_a_trending_drama_is_no_good_laugh_and_a_family_cartoon_no_big_action(hub, monkeypatch):
    """Dec 24 2026 live check: Club Kid and The Cat In The Hat came through on the trending list's points."""
    from hub import tvfind

    def fill(genre):
        return [{"kind": k, "title": f"{genre} {k} {chr(97 + i)}", "year": 2024, "genres": [genre], "_pop": 5.0,
                 f"{k}_id": f"{genre}{k}{i}"} for k in ("movie", "series") for i in range(20)]

    hits = [{"kind": "movie", "title": "Big Drama", "year": 2026, "genres": ["Drama, Comedy"], "_pop": 90.0,
             "movie_id": "d"},
            {"kind": "movie", "title": "Hat Cartoon", "year": 2026, "genres": ["Animation, Family, Adventure"],
             "_pop": 90.0, "movie_id": "h"}]
    cards = hits + fill("Comedy") + fill("Action")
    for mood, out in (("laugh", "Big Drama"), ("action", "Hat Cartoon")):
        body = await _find_in(hub, monkeypatch, cards, {"mood": mood})
        assert len(body["items"]) == 8 and out not in _titles(body)
    # A child's big action may well be a family cartoon.
    rows = [(c, "", {}) for c in cards]
    assert "Hat Cartoon" in {c["title"] for c, _w, _s in tvfind._keep_mood(rows, {"mood": "action"}, kids=True)}
