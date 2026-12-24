"""Slow pages show their last answer at once and read a new one behind it (hub/kept.py, the NAS page, the
forecast), found slow in the house app walk of Nov 24 2026."""

from __future__ import annotations

import asyncio
import time
import types

import pytest

from hub import kept
from hub.forecast import Forecasts, TTL


def test_a_kept_answer_is_shown_at_once_and_read_again_behind_it():
    async def run():
        h = types.SimpleNamespace()
        made = []

        async def make():
            made.append(1)
            return {"n": len(made)}

        first = await kept.answer(h, "page", 10, 300, make)
        first["n"] = 99  # a caller's copy is its own
        assert await kept.answer(h, "page", 10, 300, make) == {"n": 1} and len(made) == 1
        store = h._kept_answers["answers"]
        store["page"] = (time.time() - 60, store["page"][1])  # no longer young
        assert await kept.answer(h, "page", 10, 300, make) == {"n": 1}  # shown at once
        await asyncio.sleep(0.01)
        assert len(made) == 2 and await kept.answer(h, "page", 10, 300, make) == {"n": 2}
        store["page"] = (time.time() - 301, store["page"][1])  # too old to show
        assert await kept.answer(h, "page", 10, 300, make) == {"n": 3}
        kept.forget(h, "pa")
        assert await kept.answer(h, "page", 10, 300, make) == {"n": 4}

    asyncio.run(run())


def test_a_failed_read_behind_keeps_the_old_answer_and_a_failed_wait_says_so():
    async def run():
        h = types.SimpleNamespace()
        state = {"fail": False}

        async def make():
            if state["fail"]:
                raise RuntimeError("down")
            return "ok"

        assert await kept.answer(h, "k", 0, 300, make) == "ok"
        state["fail"] = True
        assert await kept.answer(h, "k", 0, 300, make) == "ok"
        await asyncio.sleep(0.01)
        assert not h._kept_answers["behind"] and h._kept_answers["answers"]["k"][1] == "ok"
        kept.forget(h, "k")
        try:
            await kept.answer(h, "k", 0, 300, make)
        except RuntimeError:
            return
        raise AssertionError("a caller with nothing kept must see the failure")

    asyncio.run(run())


def test_a_forecast_that_aged_out_is_shown_while_a_new_one_is_read_but_never_old_alerts(tmp_path):
    async def run():
        f = Forecasts(types.SimpleNamespace(), tmp_path)
        reads = []

        async def load():
            reads.append(1)
            return len(reads)

        assert await f._cached("forecast:1,2", TTL["forecast"], load) == 1
        f._c["forecast:1,2"] = (time.time() - TTL["forecast"] - 5, 1)
        assert await f._cached("forecast:1,2", TTL["forecast"], load) == 1  # at once
        await asyncio.sleep(0.01)
        assert await f._cached("forecast:1,2", TTL["forecast"], load) == 2 and not f._behind
        assert await f._cached("alerts:1,2", TTL["alerts"], load) == 3
        f._c["alerts:1,2"] = (time.time() - TTL["alerts"] - 5, 3)
        assert await f._cached("alerts:1,2", TTL["alerts"], load) == 4  # waited for

    asyncio.run(run())


def test_the_slow_pages_are_read_without_anyone_asking_and_a_failed_read_stops_nothing():
    from hub.keepyoung import KeepYoung

    async def run():
        read = []

        async def overview():
            read.append("nas")
            return {}

        async def page(subject, place):
            read.append(f"forecast:{subject.role}:{place}")
            raise RuntimeError("the forecast service is away")

        h = types.SimpleNamespace(
            config=types.SimpleNamespace(truenas=types.SimpleNamespace(enabled=True)),
            truenas=types.SimpleNamespace(overview=overview),
            forecasts=types.SimpleNamespace(page=page),
        )
        keeper = KeepYoung(h)

        async def pipeline():
            read.append("pipeline")
            return {}

        async def calendars():
            read.append("calendar")

        keeper._pipeline = pipeline  # type: ignore[method-assign]
        keeper._calendars = calendars  # type: ignore[method-assign]
        assert await keeper.once() == {"nas": True, "pipeline": True, "calendar": True, "forecast": False}
        assert sorted(read) == ["calendar", "forecast:admin:home", "nas", "pipeline"]
        h.config.truenas.enabled = False
        assert "nas" not in await keeper.once()

    asyncio.run(run())


def test_a_read_slower_than_its_callers_patience_is_kept_and_read_once():
    """A wall tile waits 4 s. Given up on, the read used to be thrown away, so a slow board never got through."""
    async def go():
        h, reads = types.SimpleNamespace(), []

        async def slow():
            reads.append(1)
            await asyncio.sleep(0.05)
            return {"n": 1}

        async def hurried():
            return await asyncio.wait_for(kept.answer(h, "wall:x", 60, 600, slow), 0.01)

        got = await asyncio.gather(hurried(), hurried(), return_exceptions=True)
        assert all(isinstance(g, asyncio.TimeoutError) for g in got)
        await asyncio.sleep(0.08)
        assert await hurried() == {"n": 1} and reads == [1]

        async def broken():
            await asyncio.sleep(0.01)
            raise RuntimeError("down")

        for _ in range(2):  # a failed read is asked again, not kept
            with pytest.raises(RuntimeError):
                await kept.answer(h, "wall:y", 60, 600, broken)

    asyncio.run(go())
