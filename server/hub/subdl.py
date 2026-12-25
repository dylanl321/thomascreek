"""SubDL, the hub's second subtitle service: its search answer as our list, and the right file out of its ZIPs.

SubDL's search needs the hub's key; the files don't. A file comes as a ZIP that may hold a whole season or several
languages, so the one named after the episode wins (the rules come from the Android player's own search, which this
replaces)."""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from typing import Any

import httpx

API = "https://api.subdl.com/api/v1/subtitles"
FILES = "https://dl.subdl.com"
KEY = "subdl.api_key"
PATH = re.compile(r"/subtitle/[A-Za-z0-9._-]{1,120}\.zip")
MAX_ZIP = 6_000_000
MAX_FILE = 2_000_000
MAX_ENTRIES = 300
_EP = re.compile(r"\bS(\d{1,3})\s*E(\d{1,4})\b", re.I)
# SubDL's own codes where they are not ISO 639-1
_CODES = {"br_pt": "pt"}


def small_id(prefix: str, ref: str) -> str:
    """An all-digit id for a file that has none: the apps take digits only, so installed ones can use it too.
    Twelve digits, which OpenSubtitles' own numbers are far from."""
    return prefix + str(int(hashlib.sha256(ref.encode()).hexdigest()[:15], 16) % 10**11).zfill(11)


def _number(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    return int(value) if isinstance(value, str) and value.isdigit() and len(value) < 6 else 0


def covers(row: dict[str, Any], release: str, season: int, number: int) -> bool | None:
    """False: exactly this episode. True: a pack that should hold it. None: another episode."""
    if _number(row.get("season")) not in (0, season):
        return None
    episode = _number(row.get("episode"))
    if episode and not row.get("full_season"):
        return False if episode == number else None
    first, last = _number(row.get("episode_from")), _number(row.get("episode_end"))
    if first and last >= first:
        return (first != last) if first <= number <= last else None
    tag = _EP.search(release)
    if tag:
        return False if (int(tag[1]), int(tag[2])) == (season, number) else None
    return True


def hits(body: object, lang: str, season: int | None, number: int | None) -> list[dict[str, Any]]:
    rows = body.get("subtitles") if isinstance(body, dict) and body.get("status") else None
    out: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        path = str(row.get("url") or "").split("?")[0].strip()
        if not PATH.fullmatch(path):
            continue
        code = str(row.get("language") or "").strip().lower()
        if _CODES.get(code, code)[:2] != lang[:2]:
            continue
        release = str(row.get("release_name") or "").strip()
        pack: bool | None = False
        if season and number:
            pack = covers(row, release, season, number)
            if pack is None:
                continue
        elif _EP.search(release):
            continue                      # an episode of some series, for a film
        out.append({"id": small_id("7", path), "ref": path, "from": "subdl", "lang": lang,
                    "label": release[:80] or "Subtitles", "hearing_impaired": bool(row.get("hi")), "downloads": 0,
                    "pack": pack, "season": season, "number": number})
    return out


async def search(key: str, *, tmdb: str | None, name: str | None, year: str | None, season: int | None,
                 number: int | None, lang: str, client: httpx.AsyncClient) -> tuple[list[dict[str, Any]], str | None]:
    """The hits, and why there are none when the service (not the title) is the cause. Never raises."""
    params: dict[str, Any] = {"api_key": key, "languages": lang[:2].upper(), "subs_per_page": 30, "hi": 1,
                              "type": "tv" if season and number else "movie"}
    if tmdb and str(tmdb).isdigit():
        params["tmdb_id"] = tmdb
    elif name:
        params["film_name"] = name[:120]
        if year and not season and str(year)[:4].isdigit():
            params["year"] = str(year)[:4]
    else:
        return [], None
    if season and number:
        params.update(season_number=season, episode_number=number)
    try:
        answer = await client.get(API, params=params, headers={"Accept": "application/json"}, timeout=8)
        if answer.status_code in (401, 403):
            return [], "SubDL refused the hub's key"
        if answer.status_code == 429:
            return [], "The subtitle service is busy. Try again in a minute"
        if answer.status_code >= 500:
            return [], "The subtitle service didn't answer"
        return hits(answer.json(), lang, season, number), None
    except (httpx.HTTPError, ValueError):
        return [], "The subtitle service didn't answer"


def from_zip(data: bytes, season: int | None, number: int | None, lang: str) -> bytes | None:
    """The subtitle file inside: the one named after the episode and the language, else the largest. A pack that
    names its episodes but not this one gives nothing, rather than another episode's words."""
    episode = (re.compile(rf"(?:s0*{season}\W?e0*{number}|\b0*{season}x0*{number})(?!\d)", re.I)
               if season and number else None)
    any_episode = re.compile(r"s\d{1,3}\W?e\d{1,4}|\b\d{1,2}x\d{2}\b", re.I)
    tags = _TAGS.get(lang[:2], {lang[:2]})
    best: tuple[tuple[int, int], bytes] | None = None
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as box:
            for info in box.infolist()[:MAX_ENTRIES]:
                name = info.filename.rsplit("/", 1)[-1]
                if info.is_dir() or not name.lower().endswith((".srt", ".vtt")) or info.file_size > MAX_FILE:
                    continue
                score = 0
                if episode:
                    if episode.search(name):
                        score += 4
                    elif any_episode.search(name):
                        continue
                words = set(re.split(r"[^a-z]+", name.lower().rsplit(".", 1)[0]))
                if words & tags:
                    score += 2
                elif words & _OTHERS - tags:
                    score -= 2
                if best is not None and (score, info.file_size) <= best[0]:
                    continue
                with box.open(info) as file:
                    text = file.read(MAX_FILE + 1)      # the size in the ZIP is only its word for it
                if len(text) <= MAX_FILE:
                    best = ((score, info.file_size), text)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError, ValueError):
        return None
    return best[1] if best else None


_TAGS = {
    "en": {"en", "eng", "english"}, "de": {"de", "ger", "deu", "german"}, "es": {"es", "spa", "spanish"},
    "fr": {"fr", "fre", "fra", "french"}, "it": {"it", "ita", "italian"}, "pt": {"pt", "por", "portuguese"},
    "nl": {"nl", "dut", "nld", "dutch"}, "ar": {"ar", "ara", "arabic"}, "ru": {"ru", "rus", "russian"},
    "pl": {"pl", "pol", "polish"}, "sv": {"sv", "swe", "swedish"}, "tr": {"tr", "tur", "turkish"},
}
# Words that mark a language in a file name; "it" and "de" are left out as they are words in titles too.
_OTHERS = {word for tags in _TAGS.values() for word in tags if len(word) > 2}


async def download(path: str, season: int | None, number: int | None, lang: str,
                   client: httpx.AsyncClient) -> bytes | None:
    if not PATH.fullmatch(path):
        return None
    async with client.stream("GET", FILES + path, timeout=15) as got:
        if got.status_code != 200:
            return None
        data = b""
        async for chunk in got.aiter_bytes():
            data += chunk
            if len(data) > MAX_ZIP:
                return None
    return from_zip(data, season, number, lang)
