"""A series page fills the descriptions the provider left out from TVmaze, and episode stills come from the same
read (Dec 12 2026: Seinfeld on the Apple TV had no description, no episode plots and no stills)."""

from __future__ import annotations

import httpx

from hub import tvnames


def _seinfeld(hub, plot: str | None = None):
    hub.tv_catalog.ingest(
        series=[{"series_id": 70, "name": "EN - Seinfeld (1989–1998)", "category_id": "6"}],
        series_categories=[{"category_id": "6", "category_name": "Comedy"}],
    )
    hub.tv_catalog.store_series({
        "info": {"name": "EN - Seinfeld (1989–1998)", "plot": plot},
        "episodes": {"9": [
            {"id": "917", "episode_num": 17, "title": "The Clip Show"},
            {"id": "918", "episode_num": 18, "title": "The Finale", "info": {"plot": "From the provider."}},
        ]},
    }, "series:thomas-creek:70")


def _tvmaze(asked: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(f"{request.url.path}?{request.url.query.decode()}")
        if request.url.host != "api.tvmaze.com":
            return httpx.Response(404)
        if request.url.path == "/search/shows":
            return httpx.Response(200, json=[
                {"show": {"id": 1, "name": "Seinfeld", "premiered": "1989-07-05"}}])
        if request.url.path == "/shows/1":
            return httpx.Response(200, json={
                "id": 1, "summary": "<p>A stand-up comedian and his <b>three</b> friends &amp; life in New York.</p>",
                "_embedded": {"episodes": [
                    {"season": 9, "number": 17, "summary": "<p>Jerry looks back.</p>",
                     "image": {"medium": "https://static.tvmaze.test/917m.jpg",
                               "original": "https://static.tvmaze.test/917.jpg"}},
                    {"season": 9, "number": 18, "summary": "<p>The trial.</p>", "image": None},
                ]},
            })
        return httpx.Response(404)
    return handler


def test_a_run_of_years_comes_off_a_series_name():
    assert tvnames.polish("Seinfeld (1989–1998)") == ("Seinfeld", 1989)
    assert tvnames.polish("EN - The Office (2005 - 2013)") == ("The Office", 2005)
    assert tvnames.polish("Show (2019-)") == ("Show", 2019)
    assert tvnames.title("EN - Seinfeld (1989-1998)")["name"] == "Seinfeld"
    assert tvnames.polish("Blade Runner 2049") == ("Blade Runner 2049", None)


def test_series_page_takes_missing_descriptions_from_tvmaze_once(hub, people):
    _seinfeld(hub)
    asked: list[str] = []
    hub.artwork._transport = httpx.MockTransport(_tvmaze(asked))
    dylan = people["phones"]["Dylan"]
    page = dylan.client.get("/v1/tv/series/series:thomas-creek:70", headers=dylan.h)
    assert page.status_code == 200, page.text
    body = page.json()
    assert body["plot"] == "A stand-up comedian and his three friends & life in New York."
    episodes = {ep["number"]: ep for ep in body["seasons"][0]["episodes"]}
    assert episodes[17]["plot"] == "Jerry looks back."
    assert episodes[18]["plot"] == "From the provider."  # the provider's own words win
    # Searched by the name people read, not "EN - Seinfeld (1989–1998)"
    assert asked[0].startswith("/search/shows?q=Seinfeld")
    again = dylan.client.get("/v1/tv/series/series:thomas-creek:70", headers=dylan.h).json()
    assert again["plot"] == body["plot"]
    assert len(asked) == 2  # one search and one show read, kept for the week


def test_episode_still_comes_from_the_same_tvmaze_read(hub, people):
    _seinfeld(hub)
    asked: list[str] = []
    tvmaze = _tvmaze(asked)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "static.tvmaze.test":
            return httpx.Response(200, content=b"still-917", headers={"content-type": "image/jpeg"})
        return tvmaze(request)

    hub.artwork._transport = httpx.MockTransport(handler)
    dylan = people["phones"]["Dylan"]
    page = dylan.client.get("/v1/tv/series/series:thomas-creek:70", headers=dylan.h).json()
    still = next(ep for ep in page["seasons"][0]["episodes"] if ep["number"] == 17)["still_url"]
    shot = dylan.client.get(still, headers=dylan.h)
    assert shot.status_code == 200, shot.text
    assert shot.content == b"still-917"
    assert sum(1 for a in asked if a.startswith("/search/shows")) == 1


def test_a_page_with_every_description_never_asks_tvmaze(hub, people):
    hub.tv_catalog.ingest(
        series=[{"series_id": 71, "name": "Monk", "category_id": "6"}],
        series_categories=[{"category_id": "6", "category_name": "Comedy"}],
    )
    hub.tv_catalog.store_series({
        "info": {"name": "Monk", "plot": "A detective."},
        "episodes": {"1": [{"id": "1001", "episode_num": 1, "title": "Pilot", "info": {"plot": "Starts."}}]},
    }, "series:thomas-creek:71")
    asked: list[str] = []
    hub.artwork._transport = httpx.MockTransport(_tvmaze(asked))
    dylan = people["phones"]["Dylan"]
    body = dylan.client.get("/v1/tv/series/series:thomas-creek:71", headers=dylan.h).json()
    assert body["plot"] == "A detective." and asked == []


def test_tvmaze_down_leaves_the_page_as_the_provider_sent_it(hub, people):
    _seinfeld(hub)
    hub.artwork._transport = httpx.MockTransport(lambda request: httpx.Response(503))
    dylan = people["phones"]["Dylan"]
    page = dylan.client.get("/v1/tv/series/series:thomas-creek:70", headers=dylan.h)
    assert page.status_code == 200
    assert page.json()["plot"] is None
