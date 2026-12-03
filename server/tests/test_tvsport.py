"""Hub sport: ESPN games matched to the house's channels (broadcaster on the basic lineup, guide, channel name)."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import httpx
import respx

from hub import tvsport


def _xt(when: datetime) -> str:
    return when.strftime("%Y%m%d%H%M%S +0000")


def _espn_time(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%MZ")


def _nfl(start: datetime, state: str = "in", broadcast: str = "NBC") -> dict:
    def team(ident, name, short, abbr, side, score):
        return {"homeAway": side, "score": score, "team": {"id": ident, "displayName": name, "shortDisplayName": short,
                                                             "abbreviation": abbr, "logo": f"https://a.espncdn.com/{abbr}.png"}}
    return {"events": [{
        "id": "401", "date": _espn_time(start), "name": "Cincinnati Bengals at Pittsburgh Steelers",
        "status": {"type": {"state": state, "name": "STATUS_IN_PROGRESS", "shortDetail": "Q2 4:12"}, "displayClock": "4:12", "period": 2},
        "competitions": [{
            "id": "401", "date": _espn_time(start),
            "status": {"type": {"state": state, "name": "STATUS_IN_PROGRESS", "shortDetail": "Q2 4:12"}, "displayClock": "4:12", "period": 2},
            "venue": {"fullName": "Acrisure Stadium"},
            "broadcasts": [{"market": "national", "names": [broadcast]}],
            "competitors": [team("23", "Pittsburgh Steelers", "Steelers", "PIT", "home", "14"),
                            team("4", "Cincinnati Bengals", "Bengals", "CIN", "away", "10")],
        }],
    }]}


def _catalog(hub, now: datetime) -> None:
    hub.tv_app.set_kids_categories(["Kids"])
    xml = f"""<?xml version="1.0"?>
    <tv>
      <programme start="{_xt(now - timedelta(minutes=40))}" stop="{_xt(now + timedelta(hours=2))}" channel="fs1.us">
        <title>NFL Football: Bengals at Steelers (Alt cast)</title>
      </programme>
      <programme start="{_xt(now - timedelta(minutes=40))}" stop="{_xt(now + timedelta(hours=2))}" channel="news.us">
        <title>Evening News</title>
      </programme>
    </tv>""".encode()
    hub.tv_catalog.ingest(
        live=[
            {"stream_id": 1, "name": "US: NBC 11 WXIA Atlanta", "num": 1, "category_id": "1", "epg_channel_id": "nbc.us"},
            {"stream_id": 2, "name": "US: FS1", "num": 2, "category_id": "2", "epg_channel_id": "fs1.us"},
            {"stream_id": 3, "name": "US: News", "num": 3, "category_id": "1", "epg_channel_id": "news.us"},
            {"stream_id": 4, "name": "NFL 05: Bengals vs Steelers", "num": 4, "category_id": "2"},
            {"stream_id": 5, "name": "Cartoons", "num": 5, "category_id": "3"},
        ],
        live_categories=[{"category_id": "1", "category_name": "US Locals"}, {"category_id": "2", "category_name": "US Sports"},
                         {"category_id": "3", "category_name": "Kids"}],
        vod=[], vod_categories=[], series=[], series_categories=[], xmltv=xml,
    )


def _keys(hub) -> dict[str, str]:
    return {row["name"]: row["key"] for row in hub.tv_catalog.load()["channels"]}


def test_a_network_game_finds_the_local_station_then_the_guide_then_the_event_channel(hub):
    now = datetime.now(timezone.utc)
    _catalog(hub, now)
    keys = _keys(hub)
    basic = {"channels": [
        {"key": keys["US: NBC 11 WXIA Atlanta"], "name": "NBC 11 WXIA", "number": 11, "local": True},
        {"key": keys["US: FS1"], "name": "FS1", "number": 34, "local": False},
    ]}
    games = tvsport.parse(_nfl(now - timedelta(minutes=40)), tvsport.LEAGUES[0])
    [game] = tvsport.match(games, hub.tv_catalog, basic, kids_only=False, now=now.timestamp())
    assert game["home"]["name"] == "Pittsburgh Steelers" and game["state"] == "live" and game["broadcasts"] == ["NBC"]
    assert [(c["name"], c["why"]) for c in game["channels"]] == [
        ("NBC 11 WXIA", "broadcast"), ("FS1", "guide"), ("NFL 05: Bengals vs Steelers", "name")]
    assert game["watch"] == keys["US: NBC 11 WXIA Atlanta"] and game["channels"][0]["number"] == 11


def test_a_kids_caller_gets_the_games_but_no_adult_channels(hub):
    now = datetime.now(timezone.utc)
    _catalog(hub, now)
    keys = _keys(hub)
    basic = {"channels": [{"key": keys["US: NBC 11 WXIA Atlanta"], "name": "NBC 11 WXIA", "number": 11, "local": True}]}
    games = tvsport.parse(_nfl(now), tvsport.LEAGUES[0])
    [game] = tvsport.match(games, hub.tv_catalog, basic, kids_only=True, now=now.timestamp())
    assert game["channels"] == [] and game["watch"] is None


def test_streaming_only_and_unknown_broadcasters_match_nothing(hub):
    now = datetime.now(timezone.utc)
    _catalog(hub, now)
    keys = _keys(hub)
    basic = {"channels": [{"key": keys["US: NBC 11 WXIA Atlanta"], "name": "NBC 11 WXIA", "number": 11, "local": True}]}
    games = tvsport.parse(_nfl(now + timedelta(hours=8), state="pre", broadcast="Prime Video"), tvsport.LEAGUES[0])
    [game] = tvsport.match(games, hub.tv_catalog, basic, kids_only=False, now=now.timestamp())
    assert all(c["why"] != "broadcast" for c in game["channels"])


def test_races_parse_each_session_and_match_their_own_series_only():
    body = {"events": [{"id": "9", "name": "Las Vegas Grand Prix", "date": "2026-11-21T06:00Z",
                        "circuit": {"fullName": "Las Vegas Strip Circuit"},
                        "competitions": [
                            {"id": "91", "date": "2026-11-20T04:00Z", "type": {"abbreviation": "Qual"},
                             "status": {"type": {"state": "pre", "name": "STATUS_SCHEDULED"}}},
                            {"id": "92", "date": "2026-11-21T06:00Z", "type": {"abbreviation": "Race"},
                             "status": {"type": {"state": "pre", "name": "STATUS_SCHEDULED"}},
                             "broadcasts": [{"names": ["ABC"]}]},
                        ]}]}
    f1 = next(l for l in tvsport.LEAGUES if l[0] == "Formula 1")
    sessions = tvsport.parse(body, f1)
    assert [(s["note"], s["kind"], s["broadcasts"]) for s in sessions] == [("Qualifying", "race", []), ("Race", "race", ["ABC"])]
    assert tvsport._RACE["NASCAR"].search("Formula 1 Grand Prix") is None


@respx.mock
def test_route_answers_from_espn_once_and_ranks_the_live_nfl_game_first(hub, people):
    now = datetime.now(timezone.utc)
    _catalog(hub, now)
    nfl = respx.get(url__startswith=f"{tvsport.ESPN}/football/nfl/").mock(
        return_value=httpx.Response(200, json=_nfl(now - timedelta(minutes=40))))
    respx.get(url__startswith=tvsport.ESPN).mock(return_value=httpx.Response(200, json={"events": []}))
    dylan = people["phones"]["Dylan"]
    first = dylan.client.get("/v1/tv/sport", headers=dylan.h)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["leagues"][:3] == ["NFL", "NBA", "MLB"]
    assert body["games"][0]["league"] == "NFL" and body["games"][0]["state"] == "live"
    assert any(c["why"] == "guide" for c in body["games"][0]["channels"])
    dylan.client.get("/v1/tv/sport", headers=dylan.h)
    assert nfl.call_count == 1  # kept for a minute while live, not fetched again per screen


def test_scores_are_empty_before_the_start_and_day_boards_ask_for_one_day(hub):
    now = datetime.now(timezone.utc)
    [game] = tvsport.parse(_nfl(now + timedelta(hours=2), state="pre"), tvsport.LEAGUES[0])
    assert game["state"] == "upcoming" and game["home"]["score"] is None and game["away"]["score"] is None
    nba = next(l for l in tvsport.LEAGUES if l[0] == "NBA")
    url = tvsport.Sport(hub)._url(nba, now.timestamp())
    assert url.startswith(f"{tvsport.ESPN}/basketball/nba/scoreboard?dates=") and "-" not in url.split("dates=")[1]


@respx.mock
def test_every_league_is_asked_and_next_weeks_race_weekend_is_kept(hub):
    now = datetime.now(timezone.utc)
    race = {"events": [{"id": "9", "name": "Las Vegas Grand Prix", "date": _espn_time(now + timedelta(days=5)),
                        "competitions": [{"id": "92", "date": _espn_time(now + timedelta(days=5)), "type": {"abbreviation": "Race"},
                                          "status": {"type": {"state": "pre", "name": "STATUS_SCHEDULED"}}}]}]}
    f1 = respx.get(url__startswith=f"{tvsport.ESPN}/racing/f1/").mock(return_value=httpx.Response(200, json=race))
    nba = respx.get(url__startswith=f"{tvsport.ESPN}/basketball/nba/").mock(return_value=httpx.Response(503))
    respx.get(url__startswith=tvsport.ESPN).mock(return_value=httpx.Response(200, json={"events": []}))
    feed = tvsport.Sport(hub)
    import asyncio

    async def run():
        games = await feed.games(now.timestamp())
        assert f1.called and nba.called and [g["league"] for g in games] == ["Formula 1"]
        again = await feed.games(now.timestamp() + 61)
        assert [g["league"] for g in again] == ["Formula 1"]  # answered from the last boards at once
        await feed._refreshing

    asyncio.run(run())
    assert nba.call_count == 2  # a failed board is tried again after a minute, not a quarter hour


@respx.mock
def test_old_scores_answer_at_once_and_refresh_once_behind(hub):
    import asyncio
    import time as _time

    now = datetime.now(timezone.utc).timestamp()
    slow = {"on": False}

    async def answer(request):
        if slow["on"]:
            await asyncio.sleep(0.3)
        return httpx.Response(200, json={"events": []})

    route = respx.get(url__startswith=tvsport.ESPN).mock(side_effect=answer)
    feed = tvsport.Sport(hub)

    async def run():
        await feed.games(now)
        first = route.call_count
        slow["on"] = True
        began = _time.monotonic()
        await asyncio.gather(*(feed.games(now + tvsport.IDLE_TTL_S + 1) for _ in range(4)))
        took = _time.monotonic() - began
        await feed._refreshing
        return first, took

    first, took = asyncio.run(run())
    assert took < 0.2  # nobody waited for ESPN
    assert route.call_count == 2 * first  # one refresh for four callers


def test_boards_come_back_after_a_restart(hub):
    """The last boards are kept on the hub: a new feed (a restart) answers from them at once and refreshes behind,
    instead of waiting on ESPN (Nov 21 2026, 9 s for the first call after a restart)."""
    import asyncio
    import time as _time

    from hub import tvsport

    now = _time.time()
    game = {"id": "g1", "league": tvsport.LEAGUES[0][0], "state": "live", "start": now - 600, "kind": tvsport.TEAM,
            "home": None, "away": None, "broadcasts": []}
    first = tvsport.Sport(hub)
    for league in tvsport.LEAGUES:
        first._boards[league[0]] = (now, [game] if league[0] == game["league"] else [])
    first._save()
    again = tvsport.Sport(hub)
    assert again._boards[game["league"]][1] == [game]
    assert all(again._boards.get(league[0]) is not None for league in tvsport.LEAGUES)
    assert asyncio.run(again.games(now)) == [game]


_G = {"id": "g1", "state": "live", "league": "nfl", "start": 1}


def _answer(n):
    return [{**_G, "channels": [{"key": f"c{n}"}], "watch": f"c{n}"}]


def test_sport_channels_answer_the_last_match_while_the_next_is_worked_out(hub, monkeypatch):
    """The minute's first /v1/tv/sport gets the last match at once; the new one is worked out behind it."""
    import threading
    import time as _time

    from hub import tvsport
    from hub.routes import tvguide

    gate = threading.Event()
    calls = []

    def match(games, catalog, basic, *, kids_only, now):
        calls.append(now)
        if len(calls) > 1:
            gate.wait(5)
        return _answer(len(calls))

    monkeypatch.setattr(tvsport, "match", match)
    monkeypatch.setattr(hub.tv_catalog, "basic", lambda home: None)
    doc: dict = {"channels": []}
    monkeypatch.setattr(hub.tv_catalog, "load", lambda: doc)
    now = 1_800_000_000.0
    assert tvguide._sport_channels(hub, [_G], None, False, now) == _answer(1)
    began = _time.perf_counter()
    assert tvguide._sport_channels(hub, [_G], None, False, now + 61) == _answer(1)  # last answer, not waiting
    assert _time.perf_counter() - began < 1
    gate.set()
    for _ in range(50):
        if hub.__dict__.get("_sport_last", {}).get(False, (0, None))[1] == _answer(2):
            break
        _time.sleep(0.02)
    assert tvguide._sport_channels(hub, [_G], None, False, now + 61) == _answer(2)


def test_a_new_snapshot_still_gets_the_last_sport_answer_at_once(hub, monkeypatch):
    """A refresh's new snapshot made the next TV wait for a whole match (6.9 s on the live hub, Nov 21 2026)."""
    import threading
    import time as _time

    from hub import tvsport
    from hub.routes import tvguide

    gate = threading.Event()
    calls = []

    def match(games, catalog, basic, *, kids_only, now):
        calls.append(now)
        if len(calls) > 1:
            gate.wait(5)
        return _answer(len(calls))

    monkeypatch.setattr(tvsport, "match", match)
    monkeypatch.setattr(hub.tv_catalog, "basic", lambda home: None)
    docs = [{"channels": []}]
    monkeypatch.setattr(hub.tv_catalog, "load", lambda: docs[-1])
    now = 1_800_000_000.0
    assert tvguide._sport_channels(hub, [_G], None, False, now) == _answer(1)
    docs.append({"channels": [], "fresh": True})  # the refresh's new snapshot
    began = _time.perf_counter()
    assert tvguide._sport_channels(hub, [_G], None, False, now + 5) == _answer(1)
    assert _time.perf_counter() - began < 1
    gate.set()


def test_the_helper_process_matches_the_same_channels_as_the_hub(hub, tmp_path, monkeypatch):
    """The sport match runs in a helper process with its own copy of the catalog (sidecar.py), read from the same
    snapshot and database: it gives the same answer as matching in the hub."""
    from hub import sidecar

    now = datetime.now(timezone.utc)
    _catalog(hub, now)
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HUB_CONFIG_FILE", str(tmp_path / "none.yaml"))
    games = tvsport.parse(_nfl(now - timedelta(minutes=40)), tvsport.LEAGUES[0])
    here = tvsport.match(games, hub.tv_catalog, hub.tv_catalog.basic(None), kids_only=False, now=now.timestamp())
    try:
        there = sidecar.sport_match(games, None, False, now.timestamp())
        kids = sidecar.sport_match(games, None, True, now.timestamp())
    finally:
        sidecar.shutdown()
    assert there == here and there[0]["channels"]
    assert [c["name"] for c in kids[0]["channels"]] == [
        c["name"] for c in tvsport.match(games, hub.tv_catalog, hub.tv_catalog.basic(None), kids_only=True,
                                         now=now.timestamp())[0]["channels"]]
    assert sidecar.tally()["ok"] >= 2


def test_a_helper_that_fails_leaves_the_match_to_the_hub(hub, monkeypatch):
    from hub import sidecar
    from hub.routes import tvguide

    now = datetime.now(timezone.utc)
    _catalog(hub, now)
    games = tvsport.parse(_nfl(now - timedelta(minutes=40)), tvsport.LEAGUES[0])
    monkeypatch.setattr(sidecar, "enabled", lambda: True)

    def broken(*args):
        raise RuntimeError("helper gone")

    monkeypatch.setattr(sidecar, "sport_match", broken)
    body = tvguide._sport_channels(hub, games, None, False, now.timestamp())
    assert body and body[0]["home"]["name"] == "Pittsburgh Steelers"


def test_after_a_quiet_hour_the_first_tv_gets_fresh_scores_with_the_last_channels(hub, monkeypatch):
    """Nov 22 2026: with nobody asking for 5 min, the next TV waited for a whole match (2 to 4 s live). The last
    match's channels stand in for hours; the games, their scores and their order are always today's."""
    import threading

    from hub.routes import tvguide

    gate = threading.Event()
    calls = []

    def match(games, catalog, basic, *, kids_only, now):
        calls.append(now)
        if len(calls) > 1:
            gate.wait(5)
        return [{**g, "channels": [{"key": "espn"}], "watch": "espn"} for g in games]

    monkeypatch.setattr(tvsport, "match", match)
    monkeypatch.setattr(hub.tv_catalog, "basic", lambda home: None)
    monkeypatch.setattr(hub.tv_catalog, "load", lambda: {"channels": []})
    now = 1_800_000_000.0
    tvguide._sport_channels(hub, [_G], None, False, now)
    later = [{**_G, "state": "final"}, {"id": "g2", "state": "upcoming", "league": "nba", "start": 5}]
    got = tvguide._sport_channels(hub, later, None, False, now + 3600)
    gate.set()
    assert [(g["id"], g["state"], g["watch"]) for g in got] == [("g2", "upcoming", None), ("g1", "final", "espn")]


@respx.mock
def test_other_espn_pages_come_through_the_hub_and_are_kept(hub, people):
    """Standings, leaders, news and leagues the hub doesn't follow: the TV asks the hub, never ESPN itself."""
    hub._espn = tvsport.EspnRelay()
    standings = "https://site.api.espn.com/apis/v2/sports/football/nfl/standings"
    route = respx.get(standings).mock(return_value=httpx.Response(200, json={"children": [{"name": "AFC"}]}))
    dylan = people["phones"]["Dylan"]
    first = dylan.client.get("/v1/tv/sport/espn", params={"url": standings}, headers=dylan.h)
    assert first.status_code == 200 and first.json() == {"children": [{"name": "AFC"}]}
    dylan.client.get("/v1/tv/sport/espn", params={"url": standings}, headers=dylan.h)
    assert route.call_count == 1  # kept for the house
    # Only ESPN's API: no other host, no credentials, no way out of /apis/.
    for bad in ("https://evil.example/apis/x", "http://site.api.espn.com/apis/x", "https://site.api.espn.com/other",
                "https://u:p@site.api.espn.com/apis/x", "https://site.api.espn.com/apis/../x"):
        got = dylan.client.get("/v1/tv/sport/espn", params={"url": bad}, headers=dylan.h)
        assert got.status_code == 400, bad
    assert dylan.client.get("/v1/tv/sport/espn", params={"url": standings}).status_code == 401


@respx.mock
def test_an_espn_failure_says_so_and_keeps_an_older_answer():
    import asyncio

    relay = tvsport.EspnRelay()
    news = "https://site.api.espn.com/apis/site/v2/sports/racing/f1/news"
    respx.get(news).mock(side_effect=[httpx.Response(200, json={"articles": []}), httpx.Response(500)])
    assert asyncio.run(relay.get(news, now=0)) == b'{"articles":[]}'
    assert asyncio.run(relay.get(news, now=tvsport.ESPN_SLOW_S + 1)) == b'{"articles":[]}'
    respx.get(news.replace("f1", "irl")).mock(return_value=httpx.Response(503))
    try:
        asyncio.run(relay.get(news.replace("f1", "irl")))
    except tvsport.EspnError as exc:
        assert exc.status == 503 and "ESPN" in exc.message
    else:
        raise AssertionError("a failed first fetch must say so")
