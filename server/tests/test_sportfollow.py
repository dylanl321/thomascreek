"""Follow my teams: the picker's lists, a person's games first, hidden scores, the start push and Watch on TV."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx

from hub import sportfollow, tvsport

from .test_tvsport import _catalog, _nfl

TEAMS_BODY = {"sports": [{"leagues": [{"teams": [
    {"team": {"id": "23", "displayName": "Pittsburgh Steelers", "shortDisplayName": "Steelers", "abbreviation": "PIT",
              "color": "000000", "logos": [{"href": "https://a.espncdn.com/pit.png"}]}},
    {"team": {"id": "4", "displayName": "Cincinnati Bengals", "shortDisplayName": "Bengals", "abbreviation": "CIN",
              "logos": [{"href": "http://not-https.example/cin.png"}]}},
    {"team": {"id": "x", "displayName": "Bad row"}},
]}]}]}


def _boards(now: datetime, state: str = "in") -> None:
    respx.get(url__startswith=f"{tvsport.ESPN}/football/nfl/scoreboard").mock(
        return_value=httpx.Response(200, json=_nfl(now, state=state)))
    respx.get(url__startswith=f"{tvsport.ESPN}/football/nfl/teams").mock(
        return_value=httpx.Response(200, json=TEAMS_BODY))
    respx.get(url__startswith=tvsport.ESPN).mock(return_value=httpx.Response(200, json={"events": []}))


def _leaves(body):
    """Every scalar in a JSON body, as text."""
    if isinstance(body, dict):
        for value in body.values():
            yield from _leaves(value)
    elif isinstance(body, list):
        for value in body:
            yield from _leaves(value)
    elif body is not None:
        yield str(body)


def _values_of(body, key):
    """Every value stored under [key], at any depth."""
    if isinstance(body, dict):
        for k, value in body.items():
            if k == key:
                yield value
            yield from _values_of(value, key)
    elif isinstance(body, list):
        for value in body:
            yield from _values_of(value, key)


def _follow(phone, *ids: str, **more):
    return phone.client.patch("/v1/me/settings", json={"changes": {"sport.teams": list(ids), **more}}, headers=phone.h)


def test_the_setting_takes_known_teams_and_whole_series_only(hub, people):
    dylan = people["phones"]["Dylan"]
    assert _follow(dylan, "NFL|23", "Formula 1|*").status_code == 200
    got = dylan.client.get("/v1/me/settings", headers=dylan.h).json()["settings"]
    assert got["sport.teams"] == ["NFL|23", "Formula 1|*"] and got["sport.game_push"] is True
    assert got["sport.hide_scores"] is False
    for bad in ("Cricket|1", "NFL|*", "Formula 1|7", "NFL|23; drop"):
        assert _follow(dylan, bad).status_code == 400, bad
    assert dylan.client.patch("/v1/me/settings", json={"changes": {"sport.teams": "NFL|23"}},
                              headers=dylan.h).status_code == 400


def test_nobody_follows_anything_until_they_pick(hub, people):
    dylan = people["phones"]["Dylan"]
    body = dylan.client.get("/v1/sport/teams", headers=dylan.h).json()
    assert body["following"] == [] and body["game_push"] is True and body["hide_scores"] is False
    names = [lg["name"] for lg in body["leagues"]]
    assert names[:3] == ["NFL", "NBA", "MLB"]
    assert next(lg for lg in body["leagues"] if lg["name"] == "Formula 1")["whole"] is True
    assert dylan.client.get("/v1/sport/mine", headers=dylan.h).json()["games"] == []


@respx.mock
def test_a_league_lists_its_teams_once_a_week_with_the_id_to_follow(hub, people):
    _boards(datetime.now(timezone.utc))
    dylan = people["phones"]["Dylan"]
    _follow(dylan, "NFL|23")
    first = dylan.client.get("/v1/sport/teams", params={"league": "NFL"}, headers=dylan.h)
    assert first.status_code == 200, first.text
    rows = first.json()["teams"]
    assert [(t["id"], t["following"]) for t in rows] == [("NFL|4", False), ("NFL|23", True)]
    assert rows[0]["logo"] is None and rows[1]["logo"].startswith("https://")
    dylan.client.get("/v1/sport/teams", params={"league": "NFL"}, headers=dylan.h)
    assert len([c for c in respx.calls if "/teams" in str(c.request.url)]) == 1
    f1 = dylan.client.get("/v1/sport/teams", params={"league": "Formula 1"}, headers=dylan.h).json()
    assert f1["whole"] is True and [t["id"] for t in f1["teams"]] == ["Formula 1|*"]
    assert dylan.client.get("/v1/sport/teams", params={"league": "Cricket"}, headers=dylan.h).status_code == 404
    # The followed list carries the saved names now.
    assert dylan.client.get("/v1/sport/teams", headers=dylan.h).json()["following"][0]["name"] == "Pittsburgh Steelers"


@respx.mock
def test_my_games_come_first_and_hidden_scores_never_leave_the_hub(hub, people):
    now = datetime.now(timezone.utc)
    _catalog(hub, now)
    _boards(now - timedelta(minutes=40))
    dylan, avery = people["phones"]["Dylan"], people["phones"]["Avery"]
    _follow(dylan, "NFL|4", **{"sport.hide_scores": True})
    mine = dylan.client.get("/v1/sport/mine", headers=dylan.h).json()
    [game] = mine["games"]
    assert game["mine"] is True and game["scores_hidden"] is True
    assert game["home"]["score"] is None and game["away"]["score"] is None and game["detail"] == "On now"
    # No score anywhere in the TV body: no value is a score ("14", "10") and every score field is empty. Not a
    # substring check: the body carries clock times, and "14" in a start time is not a score (Dec 23 2026: failed
    # whenever the test ran at a minute or hour with 14 in it).
    tv_games = dylan.client.get("/v1/tv/sport", headers=dylan.h).json()["games"]
    assert not {"14", "10"} & set(_leaves(tv_games))
    assert all(v is None for v in _values_of(tv_games, "score"))
    # Someone else on the same hub still sees the score, and nothing is marked theirs.
    other = avery.client.get("/v1/tv/sport", headers=avery.h).json()["games"][0]
    assert other["home"]["score"] == "14" and "mine" not in other


def test_personalize_keeps_live_first_and_moves_mine_ahead_within_a_state():
    games = [
        {"id": "a", "league": "NBA", "state": "live", "home": {"id": "1"}, "away": {"id": "2"}},
        {"id": "b", "league": "NFL", "state": "upcoming", "home": {"id": "9"}, "away": {"id": "8"}},
        {"id": "c", "league": "NFL", "state": "live", "home": {"id": "23"}, "away": {"id": "4"}},
        {"id": "d", "league": "Formula 1", "state": "upcoming", "home": None, "away": None},
    ]
    out = sportfollow.personalize(games, ["NFL|23", "Formula 1|*"], False)
    assert [g["id"] for g in out] == ["c", "a", "d", "b"]
    assert "mine" not in games[2]  # the shared list is not changed


@respx.mock
@pytest.mark.asyncio
async def test_one_push_as_a_followed_game_starts_with_watch_on_tv(hub, people, monkeypatch):
    now = datetime.now(timezone.utc)
    _catalog(hub, now)
    _boards(now + timedelta(minutes=5), state="pre")
    sent: list[dict] = []

    async def fake_send(**kw):
        sent.append(kw)
        return ["inb_1"]

    monkeypatch.setattr(hub.notify, "send", fake_send)
    hub.settings.patch(_subject(hub, people["dylan"]), {"sport.teams": ["NFL|23"]}, None)
    hub.settings.patch(_subject(hub, people["avery"]), {"sport.teams": ["NFL|23"], "sport.game_push": False}, None)
    assert await sportfollow.check(hub, now.timestamp()) == 1
    [push] = sent
    assert push["person_ids"] == [people["dylan"]["id"]] and push["cat"] == "sport"
    assert push["title"] == "Bengals at Steelers" and push["body"].startswith("Starts at ")
    assert push["ref"].startswith(sportfollow.REF) and push["push_category"] == "SPORT_GAME"
    assert push["actions"] == [{"id": "watch", "title": "Watch on TV"}]
    assert await sportfollow.check(hub, now.timestamp() + 60) == 0  # once per game


@respx.mock
@pytest.mark.asyncio
async def test_no_push_long_before_the_start_or_without_followers(hub, people, monkeypatch):
    now = datetime.now(timezone.utc)
    _catalog(hub, now)
    _boards(now + timedelta(hours=3), state="pre")
    sent: list[dict] = []

    async def fake_send(**kw):
        sent.append(kw)
        return []

    monkeypatch.setattr(hub.notify, "send", fake_send)
    assert await sportfollow.check(hub, now.timestamp()) == 0  # nobody follows anyone: ESPN isn't even asked
    assert not respx.calls
    hub.settings.patch(_subject(hub, people["dylan"]), {"sport.teams": ["NFL|23"]}, None)
    assert await sportfollow.check(hub, now.timestamp()) == 0 and not sent


@respx.mock
def test_watch_on_tv_from_the_push_plays_the_channel_on_the_named_tv(hub, people, monkeypatch):
    now = datetime.now(timezone.utc)
    _catalog(hub, now)
    _boards(now - timedelta(minutes=5))
    dylan = people["phones"]["Dylan"]
    played: list[tuple] = []

    class FakePlan:
        def __init__(self, tv):
            self.decision = type("D", (), {"allowed": True})()
            self.custom = {"install_id": tv}
            self.label = "Office TV"

    monkeypatch.setattr(hub.actions, "plan", lambda s, action, tv, params: played.append((action, tv, params))
                        or FakePlan(tv))

    async def run(s, plan, source="app"):
        return {"ok": True}

    monkeypatch.setattr(hub.actions, "run", run)
    games = dylan.client.get("/v1/tv/sport", headers=dylan.h).json()["games"]
    game = games[0]
    got = dylan.client.post("/v1/sport/watch", json={"game_id": game["id"], "tv_id": "tv_office"}, headers=dylan.h)
    assert got.status_code == 200, got.text
    assert got.json()["message"] == "Playing on Office TV"
    assert played == [("tv.play", "tv_office", {"kind": "live", "channel_key": game["watch"],
                                                "title": "Bengals at Steelers"})]
    missing = dylan.client.post("/v1/sport/watch", json={"game_id": "NFL|nope", "tv_id": "tv_office"}, headers=dylan.h)
    assert missing.status_code == 404
    # No TV named and none in the house: a plain reason, not a crash.
    none = dylan.client.post("/v1/sport/watch", json={"game_id": game["id"]}, headers=dylan.h)
    assert none.status_code == 409 and none.json()["error"] == "no_tv"


def _subject(hub, person):
    from hub.policy import Subject

    return Subject(person_id=person["id"], role=person["role"])


def test_scrubbed_espn_bodies_keep_the_game_but_not_the_result():
    board = _nfl(datetime(2026, 12, 24, 1, 20, tzinfo=timezone.utc))  # not now: at 04:12 the start is "4:12"
    board["events"][0]["competitions"][0]["competitors"][0]["linescores"] = [{"value": 7}, {"value": 7}]
    board["events"][0]["competitions"][0]["headlines"] = [{"shortLinkText": "Steelers win"}]
    out = sportfollow.scrub_espn(board)
    comp = out["events"][0]["competitions"][0]
    assert [c["team"]["abbreviation"] for c in comp["competitors"]] == ["PIT", "CIN"]
    assert all(c["score"] is None and not c.get("winner") and "linescores" not in c for c in comp["competitors"])
    assert comp["status"]["type"]["shortDetail"] == "On now" and comp["status"]["displayClock"] == ""
    assert comp["status"]["type"]["state"] == "in" and "headlines" not in comp
    assert "Steelers win" not in str(out) and "4:12" not in str(out)
    assert sportfollow.spoils("https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?dates=1")
    assert not sportfollow.spoils("https://site.api.espn.com/apis/v2/sports/football/nfl/standings")


@respx.mock
def test_the_relay_hides_scores_only_for_someone_who_asked(hub, people):
    now = datetime.now(timezone.utc)
    _catalog(hub, now)
    _boards(now - timedelta(minutes=30))
    dylan, avery = people["phones"]["Dylan"], people["phones"]["Avery"]
    _follow(dylan, "NFL|23", **{"sport.hide_scores": True})
    url = f"{tvsport.ESPN}/football/nfl/scoreboard"
    mine = dylan.client.get("/v1/tv/sport/espn", params={"url": url}, headers=dylan.h)
    theirs = avery.client.get("/v1/tv/sport/espn", params={"url": url}, headers=avery.h)
    assert mine.status_code == 200 and theirs.status_code == 200
    assert '"14"' not in mine.text and '"14"' in theirs.text
    got = dylan.client.get("/v1/tv/sport", headers=dylan.h)
    body = got.json()
    assert body.get("scores_hidden") is True, (got.status_code, list(body))
    assert body["following"] == [{"id": "NFL|23", "league": "NFL", "path": "football/nfl", "team": "23"}]
