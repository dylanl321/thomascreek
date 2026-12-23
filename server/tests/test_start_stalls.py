"""Right after a deploy, sign-in and ping waited up to 29 s (Dec 23 2026): the loop was walking every guide programme
for the picture prefetch, and Ask reduced every title in the library on the loop. Neither may hold the loop."""

from __future__ import annotations

import asyncio

from hub import artwork, tvask


def test_the_picture_walk_lets_requests_in_between_kept_pictures(hub, monkeypatch):
    async def kept(kind, key, size):  # a picture already in the cache answers without awaiting anything
        return None

    monkeypatch.setattr(hub.artwork, "file", kept)
    ticks = 0

    async def other_request():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0)

    async def run():
        task = asyncio.create_task(other_request())
        await asyncio.sleep(0)
        for n in range(300):
            await hub.artwork._try("logo", f"ch{n}")
        task.cancel()

    asyncio.run(run())
    assert ticks >= 250


def test_the_first_picture_walk_waits_for_the_start_up_builds():
    assert artwork.PREFETCH_AFTER_S >= 120


def test_asks_library_walks_run_off_the_loop(hub, people, monkeypatch):
    from tests.test_ask_rows import _brain
    from tests.test_tv_api import _library

    _library(hub)
    on_loop: list[bool] = []

    def where() -> bool:
        try:
            asyncio.get_running_loop()
            return True
        except RuntimeError:
            return False

    real_pool, real_named = tvask._pool, tvask.named_matches

    def pool(*a):
        on_loop.append(where())
        return real_pool(*a)

    def named(*a):
        on_loop.append(where())
        return real_named(*a)

    monkeypatch.setattr(tvask, "_pool", pool)
    monkeypatch.setattr(tvask, "named_matches", named)
    monkeypatch.setattr(hub, "brain", _brain({"picks": [0], "named": ["Drama Movie"], "reply": "One drama"}, []),
                        raising=False)
    dylan = people["phones"]["Dylan"]
    body = dylan.client.post("/v1/tv/ask", headers=dylan.h, json={"text": "a drama movie"}).json()
    assert body["by"] == "ai", body
    assert len(on_loop) == 2 and not any(on_loop)
