"""Looking back on a wall tablet (Dec 2026): a camera's day to drag through, the visits on it, and the footage itself.

Dylan, Dec 24 2026: "how can we view previous cameras, how can we zoom". Frigate keeps two things and this uses both:

- a small, light preview of every hour. The hub lays its pictures out on one sheet (`film`), so a tablet that is dragged
  through a day shows where it lands from pictures it already has;
- the recording, at the camera's full size. The tablet plays it over HLS, passed on by the hub (`footage`), and asks for
  one sharp picture (`at`) when the finger rests.

Nothing is written down: sheets live in memory, and the preview file they are cut from is gone when the sheet is done.
Who may see which camera is decided in the routes (hub/routes/wallcameras.py), as for live video.
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
import re
import shutil
import tempfile
import time
from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PIL import Image

from .adapters.base import AdapterError
from .camerasense import KIND_LABELS, frigate_description, kind_of
from .policy import Subject

log = logging.getLogger("hub.wallfootage")

STEP_S = 30                     # one small picture this often
ACROSS = 12
SHEET_H = 120                   # pixels tall, each
FILM_MAX_S = 2 * 3600           # a preview is an hour; anything much longer isn't one
SHEETS = 48                     # kept in memory, about 25 MB
SHEET_JOBS = 2
SHEET_LIMIT_S = 20
NOW_SHEET_S = 30                # the hour that is still going is laid out again this often
FRAMES_AT_ONCE = 8

DAY_FRESH_S = 60
EVENTS_MAX = 1000               # a day on one camera
SAME_VISIT_S = 60               # the same kind of thing on the same camera again this soon is one visit
LONG_S = 300                    # a parked car is one event for hours
PAGE_EVENTS = 200
PAGE_VISITS = 40
LEAD_IN_S = 5                   # a visit plays from a little before it
PLAY_MAX_S = 3600               # one playlist
KINDS = (("person", "People"), ("package", "Packages"), ("animal", "Animals"), ("car", "Cars"))

NAME = re.compile(r"[0-9A-Za-z_\-]{1,80}\.(m3u8|m4s|mp4|ts)")
_RATE = re.compile(r",FRAME-RATE=[\d.]+")


class WallFootage:
    def __init__(self, hub: Any):
        self.hub = hub
        self._sheets: OrderedDict[tuple[str, int], tuple[float, bytes]] = OrderedDict()
        self._locks: dict[tuple[str, int], asyncio.Lock] = {}
        self._jobs = asyncio.Semaphore(SHEET_JOBS)
        self._days: tuple[float, list[dict[str, Any]]] = (0.0, [])
        self._counting: asyncio.Task[list[dict[str, Any]]] | None = None

    # ------------------------------------------------------------ days

    def _start(self, day: str | None) -> datetime:
        """Midnight of a day (YYYY-MM-DD), house time. Raises ValueError."""
        now = self.hub.policy.now()
        d = datetime.strptime(day, "%Y-%m-%d").date() if day else now.date()
        return datetime(d.year, d.month, d.day, tzinfo=self.hub.policy.tz)

    def title(self, day: datetime) -> str:
        ago = (self.hub.policy.now().date() - day.date()).days
        if ago in (0, 1):
            return ("Today", "Yesterday")[ago]
        return f"{day:%A}" if 0 < ago < 7 else f"{day:%a, %b} {day.day}"

    def _clock(self, ts: float) -> str:
        at = datetime.fromtimestamp(ts, self.hub.policy.tz)
        return f"{at.hour % 12 or 12}:{at.minute:02d} {'AM' if at.hour < 12 else 'PM'}"

    # ------------------------------------------------------------ visits

    def _visits(self, events: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
        """Newest first. One person walking about is a handful of events, and one visit here."""
        from .routes.cameras import camera_name
        from .wallcameras import short

        out: list[dict[str, Any]] = []
        last: dict[tuple[str, str], dict[str, Any]] = {}
        for e in events:
            cam, kind, start = str(e.get("camera") or ""), kind_of(str(e.get("label") or "")), e.get("start_time")
            if kind not in KIND_LABELS or not isinstance(start, (int, float)):
                continue
            end = float(e.get("end_time") or min(now, start + LONG_S))
            v = last.get((cam, kind))
            if v and v["start"] - end <= SAME_VISIT_S:
                v["count"] += 1
                v["start"] = min(v["start"], float(start))
                v["line"] = v["line"] or frigate_description(e)
                known = _first(e.get("sub_label"))
                if known and not v["known"]:
                    v["what"], v["known"] = known, True
            else:
                v = {"id": str(e["id"]), "camera": cam, "kind": kind,
                     "camera_name": short(camera_name(self.hub, cam)),
                     "what": _first(e.get("sub_label")) or _word(str(e.get("label") or ""), kind),
                     "line": frigate_description(e), "start": float(start), "end": end, "count": 1,
                     "known": bool(_first(e.get("sub_label"))), "newest": float(start),
                     "thumb_url": f"/v1/cameras/events/{e['id']}/thumb.jpg"}
                last[(cam, kind)] = v
                out.append(v)
        for v in out:
            del v["known"]
            v["at"] = self._clock(v["start"])
            v["play_from"] = v["start"] - LEAD_IN_S
        return out

    async def visits(self, s: Subject, *, day: str | None = None, kind: str | None = None,
                     camera: str | None = None, before: float | None = None) -> dict[str, Any]:
        """What the cameras saw, newest first, over every camera this caller may see, and what to pick from."""
        from .routes.cameras import camera_list
        from .wallcameras import short

        allowed = self.hub.camera_sense.allowed_cameras(s)
        cams = sorted(allowed & {camera} if camera else allowed)
        now = time.time()
        frm = to = None
        if day:
            at = self._start(day)
            frm, to = at.timestamp(), (at + timedelta(days=1)).timestamp()
        until = min(x for x in (before, to, now + 60) if x is not None)
        labels = KIND_LABELS[kind] if kind else [x for k in KIND_LABELS.values() for x in k]
        events: list[dict[str, Any]] = []
        if cams:
            events = await self.hub.frigate.events(",".join(cams), PAGE_EVENTS, before=until, after=frm,
                                                   label=",".join(labels))
        seen = self.hub.camera_sense.lines([e for e in events if e.get("camera") in allowed])
        rows = self._visits(seen, now)
        # Where the next page starts: after the last one shown here, else after the last event read.
        after = rows[PAGE_VISITS - 1]["newest"] if len(rows) > PAGE_VISITS else \
            events[-1].get("start_time") if len(events) >= PAGE_EVENTS else None
        rows = rows[:PAGE_VISITS]
        for v in rows:
            v["day"] = self.title(datetime.fromtimestamp(v["start"], self.hub.policy.tz))
        out: dict[str, Any] = {"visits": rows, "next": after}
        if before is None:
            names = {c["id"]: short(c["name"]) for c in camera_list(self.hub)}
            days = await self._summary(s)
            picked = [d for d in days if not day or d["day"] == day]
            out["days"] = [{"day": d["day"], "title": self.title(self._start(d["day"])),
                            "count": _total(d["rows"], kind, camera)} for d in days]
            out["kinds"] = [{"id": k, "name": n, "count": sum(_total(d["rows"], k, camera) for d in picked)}
                            for k, n in KINDS]
            out["cameras"] = [{"id": c, "name": n, "count": sum(_total(d["rows"], kind, c) for d in picked)}
                              for c, n in names.items() if c in allowed]
        return out

    async def _count(self) -> list[dict[str, Any]]:
        try:
            got = await self.hub.frigate.events_summary(str(self.hub.policy.tz))
        except AdapterError as exc:
            log.info("wall visits: %s", type(exc).__name__)
            return self._days[1]
        self._days = (time.monotonic(), got if isinstance(got, list) else [])
        return self._days[1]

    async def _summary(self, s: Subject) -> list[dict[str, Any]]:
        """Each day with events, newest first: its counts by camera and kind, of this caller's cameras."""
        at, rows = self._days
        if not rows:
            rows = await self._count()
        elif time.monotonic() - at > DAY_FRESH_S and (self._counting is None or self._counting.done()):
            # Two weeks of counts is a second's work for Frigate: nobody waits for it twice.
            self._counting = asyncio.create_task(self._count())
        allowed = self.hub.camera_sense.allowed_cameras(s)
        days: dict[str, dict[tuple[str, str], int]] = {}
        for r in rows:
            cam, day, k = str(r.get("camera") or ""), str(r.get("day") or ""), kind_of(str(r.get("label") or ""))
            if cam in allowed and k in KIND_LABELS and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                counts = days.setdefault(day, {})
                counts[(cam, k)] = counts.get((cam, k), 0) + int(r.get("count") or 0)
        return [{"day": d, "rows": days[d]} for d in sorted(days, reverse=True)]

    # ------------------------------------------------------------ one camera's day

    async def day(self, cam: str, day: str | None) -> dict[str, Any]:
        """Everything the timeline needs, in one answer: the sheets of small pictures and the visits."""
        from .routes.cameras import camera_name
        from .wallcameras import short

        at = self._start(day)
        now = time.time()
        start, end = at.timestamp(), min((at + timedelta(days=1)).timestamp(), now)
        if end <= start:
            raise ValueError("that day hasn't started")
        labels = ",".join(x for k in KIND_LABELS.values() for x in k)
        films, events, oldest = await asyncio.gather(
            self._films(cam, start, end),
            self.hub.frigate.events(cam, EVENTS_MAX, before=end, after=start, label=labels), self._oldest(cam))
        base = f"/v1/wall/cameras/{cam}"
        before = at - timedelta(days=1)
        after = at + timedelta(days=1)
        days, d = [], self._start(None)
        while oldest is not None and (d + timedelta(days=1)).timestamp() > oldest:
            days.append({"day": f"{d:%Y-%m-%d}", "title": self.title(d)})
            d -= timedelta(days=1)
        return {"camera": {"id": cam, "name": short(camera_name(self.hub, cam))}, "days": days[::-1],
                "day": f"{at:%Y-%m-%d}", "title": self.title(at),
                "start": start, "end": end,
                "earlier": f"{before:%Y-%m-%d}" if oldest is not None and oldest < start else None,
                "later": f"{after:%Y-%m-%d}" if after.timestamp() < now else None,
                "films": [{**f, "url": f"{base}/film/{int(f['start'])}.jpg", "step_s": STEP_S, "columns": ACROSS,
                           "rows": _rows(f["start"], f["end"])} for f in films],
                "visits": self._visits(self.hub.camera_sense.lines(events), now),
                "footage_url": f"{base}/footage", "at_url": f"{base}/at.jpg"}

    async def _oldest(self, cam: str) -> float | None:
        files = await self.hub.frigate.previews(cam, time.time() - 60 * 86400, time.time())
        return min((float(p["start"]) for p in files), default=None)

    async def _films(self, cam: str, start: float, end: float) -> list[dict[str, float]]:
        """The stretches there are small pictures for, oldest first. Where nothing was recorded there is no film."""
        files = [{"start": float(p["start"]), "end": float(p["end"])}
                 for p in await self.hub.frigate.previews(cam, start, end)
                 if 0 < float(p["end"]) - float(p["start"]) <= FILM_MAX_S]
        files.sort(key=lambda p: p["start"])
        done = files[-1]["end"] if files else start
        now = time.time()
        if end >= now - 1 and now - done > STEP_S:
            # The hour that is still going has no file yet, only loose pictures.
            loose = await self.hub.frigate.preview_frames(cam, max(done, now - FILM_MAX_S), now)
            if loose:
                files.append({"start": loose[0][0], "end": now})
        return files

    async def film(self, cam: str, start: int) -> bytes | None:
        """One sheet: picture n is what the camera showed `n * STEP_S` after the film's start, along the rows."""
        key = (cam, start)
        async with self._locks.setdefault(key, asyncio.Lock()):
            hit = self._sheets.get(key)
            if hit and (hit[0] == 0.0 or time.monotonic() - hit[0] < NOW_SHEET_S):
                self._sheets.move_to_end(key)
                return hit[1]
            file = next((p for p in await self.hub.frigate.previews(cam, start, start + 2)
                         if int(float(p["start"])) == start), None)
            if file:
                data, made = await self._from_file(file), 0.0
            else:
                data, made = await self._from_frames(cam, start), time.monotonic()
            if data:
                self._sheets[key] = (made, data)
                self._sheets.move_to_end(key)
                while len(self._sheets) > SHEETS:
                    self._locks.pop(self._sheets.popitem(last=False)[0], None)
            else:
                self._sheets.pop(key, None)
            return data

    async def _from_file(self, p: dict[str, Any]) -> bytes | None:
        ffmpeg = shutil.which("ffmpeg")
        raw = await self.hub.frigate.preview_file(str(p["src"]))
        if not ffmpeg or not raw:
            return None
        rows = _rows(float(p["start"]), float(p["end"]))
        async with self._jobs:
            with tempfile.TemporaryDirectory(prefix="film") as d:
                src, out = Path(d) / "in.mp4", Path(d) / "out.jpg"
                await asyncio.to_thread(src.write_bytes, raw)
                # The preview keeps real time but is sparse: each picture is the last one at or before its moment.
                proc = await asyncio.create_subprocess_exec(
                    ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "quiet", "-threads", "2", "-i", str(src), "-vf",
                    f"fps=1/{STEP_S}:start_time=0:round=up,scale=-2:{SHEET_H},tile={ACROSS}x{rows}", "-frames:v", "1",
                    "-q:v", "5", str(out), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                try:
                    await asyncio.wait_for(proc.wait(), SHEET_LIMIT_S)
                except (TimeoutError, asyncio.CancelledError) as exc:
                    proc.kill()
                    await proc.wait()
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                    log.info("wall film: too slow")
                    return None
                return await asyncio.to_thread(out.read_bytes) if out.is_file() else None

    async def _from_frames(self, cam: str, start: int) -> bytes | None:
        now = time.time()
        if not 0 <= now - start <= FILM_MAX_S:
            return None
        frames = await self.hub.frigate.preview_frames(cam, start - 1, now)
        if not frames or abs(frames[0][0] - start) > 1.5:
            return None
        picks: list[str] = []
        i = 0
        for n in range(math.ceil((now - start) / STEP_S)):
            while i + 1 < len(frames) and frames[i + 1][0] <= start + n * STEP_S + 1:
                i += 1
            picks.append(frames[i][1])
        gate = asyncio.Semaphore(FRAMES_AT_ONCE)

        async def one(name: str) -> tuple[str, bytes | None]:
            async with gate:
                try:
                    return name, await self.hub.frigate.preview_frame(name)
                except AdapterError:
                    return name, None

        got = dict(await asyncio.gather(*(one(n) for n in dict.fromkeys(picks))))
        return await asyncio.to_thread(_sheet, [got.get(n) for n in picks])

    # ------------------------------------------------------------ the recording

    async def footage(self, cam: str, start: int, end: int, name: str) -> Any:
        """One file of a recording's HLS, unread, or None. The playlist's own lines are plain names beside it."""
        if not NAME.fullmatch(name) or not 0 < end - start <= PLAY_MAX_S:
            return None
        return await self.hub.frigate.open_vod(cam, start, end, name)

    async def at(self, cam: str, ts: float, height: int) -> bytes:
        """One sharp picture out of the recording."""
        from .wallcameras import step

        return await self.hub.frigate.recorded_jpg(cam, ts, step(height))


def playlist(text: str) -> str:
    """Only lines that name a file beside this one. Frigate works the frame rate out wrongly (432 a second), and a
    player may believe it and refuse."""
    out = []
    for line in text.splitlines():
        ref = re.search(r'URI="([^"]*)"', line) if line.startswith("#") else None
        name = ref.group(1) if ref else None if line.startswith("#") else line.strip()
        if name and not NAME.fullmatch(name):
            continue
        out.append(_RATE.sub("", line))
    return "\n".join(out) + "\n"


def _first(v: Any) -> str | None:
    v = v[0] if isinstance(v, list) and v else v
    return v if isinstance(v, str) and v else None


def _word(label: str, kind: str) -> str:
    """"Cat", not "Animal": on a list of visits it matters which."""
    from .wallcameras import WORDS

    return label.replace("_", " ").capitalize() if kind == "animal" else WORDS.get(kind) or label.capitalize()


def _rows(start: float, end: float) -> int:
    return max(1, math.ceil(math.ceil((end - start) / STEP_S) / ACROSS))


def _total(rows: dict[tuple[str, str], int], kind: str | None, camera: str | None) -> int:
    return sum(n for (c, k), n in rows.items() if (not kind or k == kind) and (not camera or c == camera))


def _sheet(pictures: list[bytes | None]) -> bytes | None:
    """The loose pictures side by side. A missing one leaves its place black."""
    sheet: Image.Image | None = None
    w = 0
    for n, raw in enumerate(pictures):
        if raw is None:
            continue
        try:
            with Image.open(io.BytesIO(raw)) as im:
                if sheet is None:
                    w = 2 * round(im.width * SHEET_H / im.height / 2)
                    sheet = Image.new("RGB", (w * ACROSS, SHEET_H * math.ceil(len(pictures) / ACROSS)))
                sheet.paste(im.convert("RGB").resize((w, SHEET_H)), (n % ACROSS * w, n // ACROSS * SHEET_H))
        except (OSError, ValueError):
            continue
    if sheet is None:
        return None
    out = io.BytesIO()
    sheet.save(out, "JPEG", quality=70)
    return out.getvalue()
