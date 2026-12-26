"""Subtitles the hub fetches when a film or episode has none of its own.

The player asks for the list when the person opens Subtitles and the stream has no track in their language (Dylan,
Nov 19 2026: fetched on request, English first), or when the title starts and subtitles were on for it before
(`subchoice.py`; Dylan, Dec 25 2026: "Should search for available if not"). The hub searches OpenSubtitles and SubDL
with its own keys, puts text files that lie beside a Plex title first, keeps the list for a day, and downloads a file
only when it is wanted (the services count downloads per day). A picked file is kept on the hub as WebVTT, so the
next screen that plays the title gets it without a download.

No key, no match and a service that is down all give an empty list with a short `reason` the player can show."""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from . import subdl
from .adapters.base import AdapterError

API = "https://api.opensubtitles.com/api/v1"
AGENT = "ThomasCreekHub v1"            # the service wants an app name and version
KEY = "opensubtitles.api_key"
KV = "player.subtitles"
SPENT = "player.subtitles_spent"       # until when OpenSubtitles gives no more files today
KEEP_S = 86400
KEEP_FAILED_S = 300
MAX_TITLES = 500
MAX_HITS = 8
MAX_ALL = 14
MAX_FILE = 2_000_000
_LANG = re.compile(r"[a-z]{2,3}(-[a-z]{2})?")
_PLEX_FILE = re.compile(r"/library/streams/\d{1,12}")
_FORCED = re.compile(r"\bforced\b", re.I)
_WORD = re.compile(r"[a-z0-9]+")
_STAMP = re.compile(r"(\d{1,2}:\d{2}:\d{2}),(\d{3})")


def hits(body: object) -> list[dict[str, Any]]:
    """OpenSubtitles' search answer as our list: single-file subtitles made by people, most downloaded first,
    and plain ones before those for the hard of hearing."""
    rows = body.get("data") if isinstance(body, dict) else None
    out: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, list) else []:
        at = row.get("attributes") if isinstance(row, dict) else None
        files = at.get("files") if isinstance(at, dict) else None
        if not isinstance(at, dict) or not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict):
            continue                      # a subtitle in several files does not fit one stream
        if at.get("machine_translated") or at.get("ai_translated"):
            continue
        file_id = files[0].get("file_id")
        lang = str(at.get("language") or "").lower()
        if isinstance(file_id, bool) or not isinstance(file_id, int) or file_id <= 0 or not _LANG.fullmatch(lang):
            continue
        label = str(at.get("release") or files[0].get("file_name") or "").strip()[:80]
        downloads = at.get("download_count")
        out.append({"id": str(file_id), "lang": lang, "label": label or "Subtitles",
                    "hearing_impaired": bool(at.get("hearing_impaired")),
                    "downloads": downloads if isinstance(downloads, int) and not isinstance(downloads, bool) else 0})
    out.sort(key=lambda h: (h["hearing_impaired"], -h["downloads"]))
    return out[:MAX_HITS]


def to_vtt(data: bytes) -> str | None:
    """A subtitle file (SubRip or WebVTT, any common encoding) as WebVTT text, or None when it is neither."""
    if len(data) > MAX_FILE:
        return None
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        return None
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if "-->" not in text:
        return None
    if text.startswith("WEBVTT"):
        return text + "\n"
    return "WEBVTT\n\n" + _STAMP.sub(r"\1.\2", text) + "\n"


def _doc(h: Any) -> dict[str, Any]:
    doc = h.db.kv_get(KV)
    return doc if isinstance(doc, dict) else {}


def _cached(h: Any, key: str, now: float) -> dict[str, Any] | None:
    row = _doc(h).get(key)
    return row if isinstance(row, dict) and float(row.get("until") or 0) > now else None


def _keep(h: Any, key: str, row: dict[str, Any]) -> None:
    doc = _doc(h)
    doc[key] = row
    if len(doc) > MAX_TITLES:
        for old in sorted(doc, key=lambda k: float((doc[k] or {}).get("until") or 0))[:len(doc) - MAX_TITLES]:
            doc.pop(old, None)
    h.db.kv_set(KV, doc)


def _headers(key: str) -> dict[str, str]:
    return {"Api-Key": key, "User-Agent": AGENT, "Accept": "application/json"}


async def _opensubtitles(key: str, *, tmdb: str | None, name: str | None, year: str | None, season: int | None,
                         number: int | None, lang: str,
                         client: httpx.AsyncClient) -> tuple[list[dict[str, Any]], str | None]:
    """The hits, and why there are none when the service (not the title) is the cause. Never raises."""
    params: dict[str, Any] = {"languages": lang}
    if tmdb and str(tmdb).isdigit():
        params["parent_tmdb_id" if season and number else "tmdb_id"] = tmdb
    else:
        params["query"] = (name or "")[:120]
        if year and not (season and number) and str(year)[:4].isdigit():
            params["year"] = str(year)[:4]
    if season and number:
        params.update(season_number=season, episode_number=number)
    try:
        answer = await client.get(f"{API}/subtitles", params=params, headers=_headers(key), timeout=8)
        if answer.status_code == 200:
            return hits(answer.json()), None
        if answer.status_code in (401, 403):
            return [], "The subtitle service refused the hub's key"
        if answer.status_code == 429:
            return [], "The subtitle service is busy. Try again in a minute"
        return [], "The subtitle service didn't answer"
    except (httpx.HTTPError, ValueError):
        return [], "The subtitle service didn't answer"


def ranked(rows: list[dict[str, Any]], file: str | None) -> list[dict[str, Any]]:
    """Best first: files beside the title itself, then made for one episode before a season's pack, whole ones before
    "forced" ones, plain before hard of hearing, the release closest to the file playing (`file`, its name, when it
    is known), then the most downloaded."""
    playing = set(_WORD.findall(file.rsplit("/", 1)[-1].lower().rsplit(".", 1)[0])) if file else set()

    def order(row: dict[str, Any]) -> tuple[Any, ...]:
        close = len(playing & set(_WORD.findall(row["label"].lower()))) if playing else 0
        return (row.get("from") != "plex", bool(row.get("pack")), bool(_FORCED.search(row["label"])),
                row["hearing_impaired"], -close, row.get("from") == "subdl", -row["downloads"])
    return sorted(rows, key=order)[:MAX_ALL]


def plex_files(raw: dict[str, Any] | None, lang: str) -> list[dict[str, Any]]:
    """The text files Plex keeps beside a title in `lang`. The TV plays the video file alone, so it never sees them;
    tracks inside the file carry no `key` and are left to the player."""
    part = (((raw or {}).get("Media") or [{}])[0].get("Part") or [{}])[0]
    out = []
    for track in part.get("Stream") or []:
        ref = str(track.get("key") or "")
        if track.get("streamType") != 3 or not _PLEX_FILE.fullmatch(ref):
            continue
        if str(track.get("codec") or "").lower() not in ("srt", "subrip", "vtt", "webvtt"):
            continue
        if str(track.get("languageTag") or "")[:2].lower() != lang[:2]:
            continue
        out.append({"id": subdl.small_id("8", ref), "ref": ref, "from": "plex", "lang": lang,
                    "label": "From your Plex library", "hearing_impaired": bool(track.get("hearingImpaired")),
                    "downloads": 0})
    return out


def _shown(h: Any, folder: Path | None, row: dict[str, Any], now: float) -> dict[str, Any]:
    """The kept list as it goes out: without the hub's own notes, and OpenSubtitles' files last while the day's
    downloads are used up (those already on the hub stay where they are)."""
    subs = [s for s in row.get("subtitles") or [] if isinstance(s, dict)]
    spent = h.db.kv_get(SPENT)
    if isinstance(spent, (int, float)) and spent > now:
        subs.sort(key=lambda s: not s.get("from") and not (folder and (folder / f"{s['id']}.vtt").is_file()))
    out: dict[str, Any] = {"subtitles": [{k: s[k] for k in ("id", "lang", "label", "hearing_impaired", "downloads")}
                                         for s in subs]}
    if row.get("reason"):
        out["reason"] = row["reason"]
    return out


async def search(h: Any, title_id: str, *, tmdb: str | None, name: str | None, year: str | None,
                 season: int | None, number: int | None, lang: str, client: httpx.AsyncClient,
                 plex: dict[str, Any] | None = None, folder: Path | None = None,
                 now: float | None = None) -> dict[str, Any]:
    """`{"subtitles":[{id, lang, label, hearing_impaired, downloads}], "reason"?}` for one title and language.
    `plex` is the title as Plex has it, for the files beside it and the name of the file that plays."""
    lang = lang if _LANG.fullmatch(lang or "") else "en"
    now = time.time() if now is None else now
    cache_key = f"{title_id}|{lang}"
    cached = await asyncio.to_thread(_cached, h, cache_key, now)
    if cached is not None:
        return await asyncio.to_thread(_shown, h, folder, cached, now)
    found = plex_files(plex, lang)
    key, second = str(h.vault.get(KEY) or "").strip(), str(h.vault.get(subdl.KEY) or "").strip()
    known = bool((tmdb and str(tmdb).isdigit()) or name)
    if not (key or second) or not known:
        reason = ("The hub doesn't know this title well enough to search" if key or second
                  else "The hub has no subtitle service key yet")
        if not found:
            return {"subtitles": [], "reason": reason}
        row = {"subtitles": found}
        await asyncio.to_thread(_keep, h, cache_key, {**row, "until": now + KEEP_FAILED_S})
        return _shown(h, folder, row, now)
    if not (season and number and season > 0 and number > 0):
        season = number = None

    async def none() -> tuple[list[dict[str, Any]], str | None]:
        return [], None
    ask: dict[str, Any] = {"tmdb": tmdb, "name": name, "year": year, "season": season, "number": number,
                           "lang": lang, "client": client}
    first, other = await asyncio.gather(_opensubtitles(key, **ask) if key else none(),
                                        subdl.search(second, **ask) if second else none())
    file = str(((((plex or {}).get("Media") or [{}])[0].get("Part") or [{}])[0]).get("file") or "") or None
    out: dict[str, Any] = {"subtitles": ranked(found + first[0] + other[0], file)}
    failed = first[1] or other[1]
    if not out["subtitles"]:
        out["reason"] = failed or "No subtitles were found for this one"
    # A service that was down is asked again soon, also when the other one had something
    await asyncio.to_thread(_keep, h, cache_key, {**out, "until": now + (KEEP_FAILED_S if failed else KEEP_S)})
    return await asyncio.to_thread(_shown, h, folder, out, now)


def offered(h: Any, title_id: str, file_id: str, now: float | None = None) -> dict[str, Any] | None:
    """The hub's row for `file_id` when it offered it for this title (in any language) and the list is still kept:
    the only files it will download, so nobody spends the day's downloads on an id of their own."""
    now = time.time() if now is None else now
    for key, row in _doc(h).items():
        if key.startswith(f"{title_id}|") and isinstance(row, dict) and float(row.get("until") or 0) > now:
            for sub in row.get("subtitles") or []:
                if isinstance(sub, dict) and sub.get("id") == file_id:
                    return sub
    return None


class SubtitleError(Exception):
    def __init__(self, status: int, error: str, message: str):
        super().__init__(message)
        self.status, self.error, self.message = status, error, message


def _spend(h: Any, answer: httpx.Response) -> None:
    """The day's OpenSubtitles downloads are used up: noted until the service says they start again."""
    until = time.time() + 6 * 3600
    try:
        said = datetime.fromisoformat(str(answer.json().get("reset_time_utc") or "").replace("Z", "+00:00"))
        until = min(max(said.timestamp(), time.time() + 600), time.time() + 86400)
    except (ValueError, AttributeError):
        pass
    h.db.kv_set(SPENT, until)


async def _from_opensubtitles(h: Any, file_id: str, client: httpx.AsyncClient) -> bytes | None:
    key = str(h.vault.get(KEY) or "").strip()
    if not key:
        raise SubtitleError(503, "no_key", "The hub has no subtitle service key yet")
    ticket = await client.post(f"{API}/download", json={"file_id": int(file_id)}, headers=_headers(key), timeout=10)
    if ticket.status_code == 406:
        await asyncio.to_thread(_spend, h, ticket)
        raise SubtitleError(429, "limit", "Today's subtitle downloads are used up. Try again tomorrow")
    link = ticket.json().get("link") if ticket.status_code == 200 else None
    if not isinstance(link, str) or not link.startswith("https://"):
        raise SubtitleError(502, "unavailable", "The subtitle service didn't hand over the file")
    got = await client.get(link, headers={"User-Agent": AGENT}, timeout=15)
    return got.content if got.status_code == 200 else None


async def fetch(h: Any, folder: Path, row: dict[str, Any], client: httpx.AsyncClient) -> str:
    """The WebVTT text of one offered file (`offered`): from the hub's folder, or downloaded once and kept there."""
    file_id = str(row.get("id") or "")
    if not file_id.isdigit() or len(file_id) > 12:
        raise SubtitleError(404, "not_found", "That subtitle isn't on offer")
    path = folder / f"{file_id}.vtt"
    if row.get("pack"):                   # one ZIP for a season: the file kept is this episode's
        path = folder / f"{file_id}-{row.get('season')}-{row.get('number')}.vtt"
    if path.is_file():
        return await asyncio.to_thread(path.read_text, "utf-8")
    ref = str(row.get("ref") or "")
    try:
        if row.get("from") == "subdl":
            data = await subdl.download(ref, row.get("season"), row.get("number"), str(row.get("lang") or "en"), client)
        elif row.get("from") == "plex":
            data = (await h.plex.request("GET", ref)).content if _PLEX_FILE.fullmatch(ref) else None
        else:
            data = await _from_opensubtitles(h, file_id, client)
    except (httpx.HTTPError, ValueError, AdapterError):
        raise SubtitleError(502, "unavailable", "The subtitle service didn't answer") from None
    text = to_vtt(data) if data else None
    if text is None:
        raise SubtitleError(502, "unavailable", "That subtitle file couldn't be read. Try another one")

    def save() -> None:
        folder.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")
        files = sorted(folder.glob("*.vtt"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[2000:]:
            old.unlink(missing_ok=True)
    await asyncio.to_thread(save)
    return text
