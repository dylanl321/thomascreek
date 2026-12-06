"""Play one title on every provider and measure it, for the Playlists lab's Stream test (Dec 6 2026).

Dylan: "be able to test the performance for a piece of media or live stream across the providers". The approach
follows kristofferR/IPTVChecker (MIT): open the stream as a player would, and read what ffmpeg finds (codec,
picture size, frame rate) and how the bytes arrive. Here one ffmpeg run per copy does it all:

- `opened_ms`: until ffmpeg had read the stream's header (the provider answered and the stream could be probed);
- `first_ms`: until the first picture's packet was read (what a person waits for before the picture starts);
- `picture`: codec, width x height and frame rate, and the audio codec;
- `kbps`: bytes read per second of the title over the sample;
- `speed`: seconds of the title read per second of wall time after the start (below 1 a live channel falls behind);
- `stalls`: for a live channel, seconds in which less than half a second of it arrived;
- `label`: whether the name's "4K", "FHD" or "HD" matches the picture measured.

Each copy takes a free login from the lease pool (`hub/iptvplay.py`) as the holder `hub:streamtest`, this copy and
no other (`lease(..., exact=True)`), one at a time, touched while it plays and freed at once after. A login
someone is using is never taken, so nobody watching is moved; a provider with no free login is reported as busy.
The provider address goes to ffmpeg and nowhere else: ffmpeg's own words are read in memory for the stream lines
and never logged or kept (an error line can carry the address). Results hold numbers, codec names and short
reasons only.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import time
from typing import Any

from . import iptvaddr, iptvcanon, iptvplay

log = logging.getLogger("hub.streamtest")

HOLDER = "hub:streamtest"
KV = "iptv.stream_tests"
KV_HISTORY = "iptv.stream_history"
KEEP_TITLES = 40
KEEP_HISTORY = 400  # per provider, for the grades
SAMPLE_S = {"live": 15, "movie": 10, "series": 10}
OPEN_TIMEOUT_S = 20
MAX_COPIES = 2  # per provider: the best two by quality

_VIDEO = re.compile(r"Stream #\d+:\d+.*?: Video: (\w+).*?, (\d{2,5})x(\d{2,5})(?:.*?, ([\d.]+) fps)?")
_AUDIO = re.compile(r"Stream #\d+:\d+.*?: Audio: (\w+)")
_LABELS = (("4k", 2160), ("uhd", 2160), ("2160p", 2160), ("fhd", 1080), ("1080p", 1080), ("1080", 1080),
           ("720p", 720), ("hd", 720))

_lock = asyncio.Lock()
_state: dict[str, Any] = {"running": None}


def label_check(name: str, height: int | None) -> str | None:
    """None when the name claims nothing or the picture matches; else a few words ("says 4K, plays 1080p")."""
    if not height:
        return None
    words = set(re.findall(r"[a-z0-9]+", name.casefold()))
    for word, wanted in _LABELS:
        if word in words:
            if height + 40 >= wanted:
                return None
            return f"says {word.upper()}, plays {height}p"
    return None


def parse_stream_lines(text: str) -> dict[str, Any]:
    """Codec, size and frame rate of the first video stream and the first audio codec, from ffmpeg's header lines."""
    out: dict[str, Any] = {}
    video = _VIDEO.search(text)
    if video:
        out.update({"codec": video.group(1).upper(), "width": int(video.group(2)), "height": int(video.group(3))})
        if video.group(4):
            out["fps"] = round(float(video.group(4)))
    audio = _AUDIO.search(text)
    if audio:
        out["audio"] = audio.group(1).upper()
    return out


def command(ffmpeg: str, source: str, seconds: int) -> list[str]:
    return [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "info", "-nostats", "-rw_timeout", "10000000",
            "-i", source, "-t", str(seconds), "-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy",
            "-f", "null", "-progress", "pipe:1", "-"]


async def measure(args: list[str], kind: str, seconds: int, keep_alive: Any = None) -> dict[str, Any]:
    """Run ffmpeg and time it. Never raises; `ok` False with a short `why` when it didn't play."""
    started = time.monotonic()
    try:
        proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
    except OSError:
        return {"ok": False, "why": "ffmpeg isn't installed on the hub"}
    header: list[str] = []
    opened: float | None = None
    first: float | None = None
    marks: list[tuple[float, float]] = []  # (wall, title seconds read)
    size = 0

    async def read_err() -> None:
        nonlocal opened
        assert proc.stderr is not None
        while True:
            line = await proc.stderr.readline()
            if not line:
                return
            text = line.decode(errors="replace")
            if opened is None and text.startswith("Input #"):
                opened = time.monotonic()
            if len(header) < 60 and "Stream #" in text:
                header.append(text)

    async def read_out() -> None:
        nonlocal first, size
        assert proc.stdout is not None
        at_us = 0
        while True:
            line = await proc.stdout.readline()
            if not line:
                return
            key, _, value = line.decode(errors="replace").strip().partition("=")
            if key in ("out_time_us", "out_time_ms"):
                try:
                    at_us = int(value)
                except ValueError:
                    continue
            elif key == "total_size":
                try:
                    size = int(value)
                except ValueError:
                    pass
            elif key == "progress":
                now = time.monotonic()
                if at_us > 0 and first is None:
                    first = now
                marks.append((now, at_us / 1e6))

    readers = asyncio.gather(read_err(), read_out())
    limit = OPEN_TIMEOUT_S + seconds * 3
    try:
        while True:
            try:
                await asyncio.wait_for(asyncio.shield(readers), 3)
                break
            except asyncio.TimeoutError:
                elapsed = time.monotonic() - started
                if elapsed > limit or (opened is None and elapsed > OPEN_TIMEOUT_S):
                    break
                if keep_alive is not None:
                    await keep_alive()
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()
        readers.cancel()
        try:
            await readers
        except (asyncio.CancelledError, Exception):  # noqa: BLE001 - the pipes closed with the process
            pass
    out: dict[str, Any] = parse_stream_lines("".join(header))
    header.clear()  # the lines can carry the address: not kept past here
    if opened is None:
        return {**out, "ok": False, "why": "didn't open in time" if time.monotonic() - started >= OPEN_TIMEOUT_S
                else "the provider refused or ended the stream"}
    out["opened_ms"] = round((opened - started) * 1000)
    if first is None:
        return {**out, "ok": False, "why": "opened, but no picture arrived"}
    out["first_ms"] = round((first - started) * 1000)
    read_s = marks[-1][1] if marks else 0.0
    wall = (marks[-1][0] - first) if marks else 0.0
    if read_s > 0:
        out["kbps"] = round(size * 8 / read_s / 1000)
    if wall > 0.5:
        out["speed"] = round(read_s / wall, 2)
    if kind == "live":
        stalls = 0
        for (w0, t0), (w1, t1) in zip(marks, marks[1:], strict=False):
            if w1 - w0 >= 0.8 and (t1 - t0) < 0.5 * (w1 - w0):
                stalls += 1
        out["stalls"] = stalls
    out["ok"] = read_s >= min(seconds * 0.6, 4)
    if not out["ok"]:
        out["why"] = f"stopped after {read_s:.0f} s"
    return out


def copies_for(h: Any, item_id: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """The folded title and the copies to test: the best MAX_COPIES of each provider."""
    found = iptvcanon.recent(h.db)
    item = next((i for i in found.items if i.get("id") == item_id), None)
    if item is None:
        return None, []
    per: dict[str, list[dict[str, Any]]] = {}
    for source in sorted(item.get("sources") or [],
                         key=lambda s: iptvplay.QUALITY.get(str(s.get("quality") or "").lower(), 4)):
        rows = per.setdefault(str(source.get("provider")), [])
        if len(rows) < MAX_COPIES:
            rows.append(source)
    return item, [s for rows in per.values() for s in rows]


def _note(h: Any, item: dict[str, Any], results: list[dict[str, Any]], at: float, done: bool) -> None:
    tests = h.db.kv_get(KV) or {}
    tests = tests if isinstance(tests, dict) else {}
    tests[str(item["id"])] = {"at": round(at), "done": done, "title": item.get("title"), "kind": item.get("kind"),
                              "results": results}
    if len(tests) > KEEP_TITLES:
        for old in sorted(tests, key=lambda k: tests[k].get("at") or 0)[:len(tests) - KEEP_TITLES]:
            tests.pop(old, None)
    h.db.kv_set(KV, tests)


def _history(h: Any, results: list[dict[str, Any]], kind: str, at: float) -> None:
    hist = h.db.kv_get(KV_HISTORY) or {}
    hist = hist if isinstance(hist, dict) else {}
    for r in results:
        if r.get("state") in ("busy", "skipped"):
            continue
        rows = list(hist.get(r["provider"]) or [])
        rows.append({"at": round(at), "kind": kind, "ok": bool(r.get("ok")), "first_ms": r.get("first_ms"),
                     "height": r.get("height"), "kbps": r.get("kbps"), "stalls": r.get("stalls"),
                     "label": r.get("label")})
        hist[r["provider"]] = rows[-KEEP_HISTORY:]
    h.db.kv_set(KV_HISTORY, hist)


def last(h: Any, item_id: str) -> dict[str, Any] | None:
    tests = h.db.kv_get(KV) or {}
    got = tests.get(item_id) if isinstance(tests, dict) else None
    if isinstance(got, dict) and not got.get("done") and _state.get("running") != item_id:
        got = {**got, "done": True}  # cut short by a restart
    return got if isinstance(got, dict) else None


def running() -> str | None:
    return _state.get("running")


async def run(h: Any, item_id: str) -> dict[str, Any]:
    """Test every provider's copy of one folded title, one copy at a time. Progress is saved after each copy."""
    if _lock.locked():
        return {"ok": False, "message": "A stream test is already running. Its results are shown as they come."}
    async with _lock:
        _state["running"] = item_id
        try:
            return await _run(h, item_id)
        finally:
            _state["running"] = None


async def _run(h: Any, item_id: str) -> dict[str, Any]:
    item, copies = await asyncio.to_thread(copies_for, h, item_id)
    if item is None:
        return {"ok": False, "message": "That title isn't in the folded catalog any more."}
    kind = str(item.get("kind") or "movie")
    seconds = SAMPLE_S.get(kind, 10)
    ffmpeg = shutil.which("ffmpeg")
    started = time.time()
    names = iptvplay.provider_names(h)
    results: list[dict[str, Any]] = [{"provider": str(s.get("provider")), "provider_name": names.get(
        str(s.get("provider")), str(s.get("provider"))), "ref": s.get("ref"), "name": s.get("name"),
        "quality": s.get("quality"), "state": "waiting"} for s in copies]
    await asyncio.to_thread(_note, h, item, results, started, False)
    for r in results:
        r["state"] = "playing"
        await asyncio.to_thread(_note, h, item, results, started, False)
        r.update(await _one(h, r, kind, seconds, ffmpeg))
        await asyncio.to_thread(_note, h, item, results, started, False)
    await asyncio.to_thread(_note, h, item, results, started, True)
    await asyncio.to_thread(_history, h, results, kind, started)
    ok = sum(1 for r in results if r.get("ok"))
    log.info("stream test: %d of %d copies played", ok, len(results))
    return {"ok": True, "message": f"{ok} of {len(results)} copies played."}


async def _one(h: Any, r: dict[str, Any], kind: str, seconds: int, ffmpeg: str | None) -> dict[str, Any]:
    if not ffmpeg:
        return {"state": "failed", "ok": False, "why": "ffmpeg isn't installed on the hub"}
    pid, ref = r["provider"], str(r["ref"])
    login_row = next((lg for lg in iptvplay.logins(h) if lg["provider"] == pid), None)
    if login_row is not None:
        primary = login_row.get("primary") or login_row["server"]
        if iptvaddr.all_down(h.db, pid, primary):
            why = next((a.get("why") for a in iptvaddr.status(h.db, pid, primary) if a.get("why")), None)
            return {"state": "failed", "ok": False, "why": f"no address answering ({why or 'down'})"}
    row = await asyncio.to_thread(iptvplay.lease, h, ref, HOLDER, exact=True)
    if row is None:
        return {"state": "busy", "ok": False, "why": "every login of this provider is in use; nobody was moved"}
    try:
        source = await asyncio.to_thread(iptvplay.target, h, row["session"], HOLDER)
        if not source:
            return {"state": "failed", "ok": False, "why": "no saved password for the login"}

        async def keep_alive() -> None:
            await asyncio.to_thread(iptvplay.touch, h, HOLDER)

        got = await measure(command(ffmpeg, source, seconds), kind, seconds, keep_alive)
        source = ""
    finally:
        await asyncio.to_thread(iptvplay.release_tv, h, HOLDER)
    got["state"] = "ok" if got.get("ok") else "failed"
    got["login"] = str(row.get("login"))
    mismatch = label_check(str(r.get("name") or ""), got.get("height"))
    if mismatch:
        got["label"] = mismatch
    return got
