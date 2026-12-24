"""The last answer of a slow page, shown at once while a new one is read behind it.

Pages that ask services outside the hub (the download pipeline, the family calendar) took one to two seconds on
every open (Nov 24 2026, the house app walk). The hub keeps the last answer per key: young, it is the answer;
older, it is still the answer and a new one is read behind it; past `keep_s` the caller waits for a new one.
A read somebody waits for goes on when that caller gives up (a wall tile waits 4 s), and everybody asking
meanwhile waits for the same one: a service slower than its callers' patience still gets its answer kept.
Only for reads that are the same for every caller of the key, and never for anything a child must not see
through another person's key.
"""

from __future__ import annotations

import asyncio
import copy
import time
from typing import Any, Awaitable, Callable

MAX_KEYS = 200


def _store(h: Any) -> dict[str, Any]:
    store = h.__dict__.get("_kept_answers")
    if store is None:
        store = h.__dict__["_kept_answers"] = {"answers": {}, "behind": {}, "first": {}}
    return store  # type: ignore[no-any-return]


async def answer(h: Any, key: str, fresh_s: float, keep_s: float, make: Callable[[], Awaitable[Any]]) -> Any:
    store = _store(h)
    answers: dict[str, tuple[float, Any]] = store["answers"]
    behind: dict[str, asyncio.Task[None]] = store["behind"]
    now = time.time()
    hit = answers.get(key)
    if hit and now - hit[0] < keep_s:
        if now - hit[0] >= fresh_s and key not in behind:
            behind[key] = asyncio.create_task(_behind(answers, behind, key, make))
        return copy.deepcopy(hit[1])
    first: dict[str, asyncio.Task[Any]] = store["first"]
    task = first.get(key)
    if task is None:
        task = first[key] = asyncio.create_task(_first(answers, first, key, make))
        task.add_done_callback(_heard)
    return copy.deepcopy(await asyncio.shield(task))


async def _first(answers: dict[str, tuple[float, Any]], first: dict[str, "asyncio.Task[Any]"], key: str,
                 make: Callable[[], Awaitable[Any]]) -> Any:
    try:
        value = await make()
        if first.get(key) is asyncio.current_task():  # else forgotten meanwhile: what it read may be out of date
            _put(answers, key, value)
        return value
    finally:
        if first.get(key) is asyncio.current_task():
            first.pop(key, None)


def _heard(task: "asyncio.Task[Any]") -> None:
    """A read that failed after everybody left has nobody to tell; asking here keeps asyncio from complaining."""
    if not task.cancelled():
        task.exception()


def _put(answers: dict[str, tuple[float, Any]], key: str, value: Any) -> None:
    answers[key] = (time.time(), value)
    if len(answers) > MAX_KEYS:
        for old in sorted(answers, key=lambda k: answers[k][0])[:MAX_KEYS // 4]:
            answers.pop(old, None)


async def _behind(answers: dict[str, tuple[float, Any]], behind: dict[str, "asyncio.Task[None]"], key: str,
                  make: Callable[[], Awaitable[Any]]) -> None:
    try:
        _put(answers, key, await make())
    except Exception:  # noqa: BLE001  the kept answer stays until it ages out; the next wait shows the reason
        pass
    finally:
        behind.pop(key, None)


def forget(h: Any, prefix: str) -> None:
    store = _store(h)
    for kind in ("answers", "first"):
        for key in [k for k in store[kind] if k.startswith(prefix)]:
            store[kind].pop(key, None)
