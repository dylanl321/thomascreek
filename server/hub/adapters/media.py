"""Plex (browse, continue watching, artwork) and Jellyseerr (requests)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from .base import Adapter, AdapterError



def episode_line(season: Any, episode: Any, name: Any) -> str | None:
    """ "S2 E5 · The Name" for an episode; whichever parts Plex knows."""
    num = " ".join(p for p in (f"S{season}" if isinstance(season, int) else "",
                               f"E{episode}" if isinstance(episode, int) else "") if p)
    name = name.strip() if isinstance(name, str) else ""
    return " · ".join(p for p in (num, name) if p) or None

class Plex(Adapter):
    name = "plex"
    ping_path = "/library/sections"
    title = "Plex"

    def auth_headers(self) -> dict[str, str]:
        token = self.secret(self.cfg.token_secret)
        h = {"Accept": "application/json", "X-Plex-Product": "Thomas Creek Hub", "X-Plex-Client-Identifier": "thomascreek-hub"}
        if token:
            h["X-Plex-Token"] = token
        return h

    @staticmethod
    def _item(m: dict[str, Any]) -> dict[str, Any]:
        kind = m.get("type", "movie")
        title = m.get("title", "")
        if kind == "episode":
            title = f"{m.get('grandparentTitle', '')}: {title}".strip(": ")
        return {
            "id": str(m.get("ratingKey")),
            "title": title,
            "year": m.get("year"),
            "kind": kind,
            "poster_url": f"/v1/media/art?path={quote(m.get('grandparentThumb') or m.get('thumb') or '', safe='')}" if (m.get("thumb") or m.get("grandparentThumb")) else None,
            "rating": m.get("contentRating"),
            "summary": m.get("summary"),
            "library": m.get("librarySectionTitle"),
            "show": m.get("grandparentTitle"),
            "show_id": str(m["grandparentRatingKey"]) if m.get("grandparentRatingKey") else None,
            "season": m.get("parentIndex"),
            "episode": m.get("index"),
            "episode_title": m.get("title") if kind == "episode" else None,
            # The episode's own picture (not the show's poster), for the TVs' episode lists through /v1/art/still
            "still_path": (m.get("thumb") if kind == "episode" and str(m.get("thumb") or "").startswith("/library/")
                           else None),
            # The line under an episode's card: "S2 E5 · The Name", so Continue watching says which episode it is.
            "subtitle": (episode_line(m.get("parentIndex"), m.get("index"), m.get("title"))
                         if kind == "episode" else None),
            "view_offset_s": int(m.get("viewOffset", 0)) // 1000 if m.get("viewOffset") else None,
            "duration_s": int(m["duration"]) // 1000 if m.get("duration") else None,
            # How far in, 0-1, for the bar on a Continue watching card.
            "progress": round(min(1.0, int(m["viewOffset"]) / int(m["duration"])), 3)
            if m.get("viewOffset") and m.get("duration") else None,
        }

    async def continue_watching(self) -> list[dict[str, Any]]:
        data = await self.get_json("/library/onDeck")
        return [self._item(m) for m in data.get("MediaContainer", {}).get("Metadata", [])]

    async def recently_added(self, limit: int = 20) -> list[dict[str, Any]]:
        data = await self.get_json("/library/recentlyAdded", params={"X-Plex-Container-Size": limit})
        out = []
        for raw in data.get("MediaContainer", {}).get("Metadata", [])[:limit]:
            item = self._item(raw)
            item["thumb_path"] = raw.get("grandparentThumb") or raw.get("thumb")
            item["art_path"] = raw.get("art") or raw.get("grandparentArt")
            # When Plex added it, and for an episode or a season the show it belongs to, so a "just added" line
            # can say so truthfully (hub/tvhero.py).
            item["added_at"] = int(raw["addedAt"]) if str(raw.get("addedAt") or "").isdigit() else None
            if item["kind"] == "season":
                item["show"] = raw.get("parentTitle")
                item["show_id"] = str(raw["parentRatingKey"]) if raw.get("parentRatingKey") else None
                item["thumb_path"] = raw.get("parentThumb") or raw.get("thumb")
            out.append(item)
        return out

    async def search(self, q: str, limit: int = 30) -> list[dict[str, Any]]:
        data = await self.get_json("/hubs/search", params={"query": q, "limit": limit})
        out: list[dict[str, Any]] = []
        for hub in data.get("MediaContainer", {}).get("Hub", []):
            if hub.get("type") not in ("movie", "show", "episode"):
                continue
            out.extend(self._item(m) for m in hub.get("Metadata", []))
        return out

    async def search_with_ids(self, q: str, limit: int = 20) -> list[dict[str, Any]]:
        """Search plus TMDB / IMDb / TVDB ids and the file's resolution, for universal search."""
        data = await self.get_json("/hubs/search", params={"query": q, "limit": limit})
        out: list[dict[str, Any]] = []
        for hub in data.get("MediaContainer", {}).get("Hub", []):
            if hub.get("type") not in ("movie", "show", "episode"):
                continue
            for raw in hub.get("Metadata", []):
                item = self._item(raw)
                tmdb, imdb, tvdb = _external_ids(raw)
                media = (raw.get("Media") or [{}])[0]
                item.update(tmdb=tmdb, imdb=imdb, tvdb=tvdb, resolution=(media.get("videoResolution") or None),
                            original_title=raw.get("originalTitle"))
                out.append(item)
        return out

    async def library(self, kind: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        sections = (await self.get_json("/library/sections")).get("MediaContainer", {}).get("Directory", [])
        out: list[dict[str, Any]] = []
        for sec in sections:
            if sec.get("type") not in ("movie", "show") or (kind and sec.get("type") != kind):
                continue
            data = await self.get_json(f"/library/sections/{quote(str(sec['key']))}/all",
                                       params={"X-Plex-Container-Start": 0, "X-Plex-Container-Size": limit,
                                               "sort": "titleSort"})
            for m in data.get("MediaContainer", {}).get("Metadata", []):
                m.setdefault("librarySectionTitle", sec.get("title"))
                out.append(self._item(m))
        return out[:limit]

    async def metadata(self, item_id: str) -> dict[str, Any] | None:
        data = await self.get_json(f"/library/metadata/{quote(item_id)}")
        items = data.get("MediaContainer", {}).get("Metadata", [])
        return self._item(items[0]) if items else None

    async def marked(self, item_id: str) -> dict[str, Any] | None:
        """One film or episode as Plex has it, with the intro and credits marks Plex found (`Marker`)."""
        data = await self.get_json(f"/library/metadata/{quote(item_id)}", params={"includeMarkers": 1})
        items = data.get("MediaContainer", {}).get("Metadata", [])
        return items[0] if items else None

    async def episodes(self, show_id: str) -> list[dict[str, Any]]:
        data = await self.get_json(f"/library/metadata/{quote(show_id)}/allLeaves")
        return [self._item(m) for m in data.get("MediaContainer", {}).get("Metadata", [])]

    async def media_info(self, item_id: str) -> dict[str, Any] | None:
        """The first file behind a title: what the hub needs to offer it for download."""
        data = await self.get_json(f"/library/metadata/{quote(item_id)}")
        items = data.get("MediaContainer", {}).get("Metadata", [])
        if not items:
            return None
        m = items[0]
        media = (m.get("Media") or [{}])[0]
        part = (media.get("Part") or [{}])[0]
        if not part.get("key"):
            return None
        return {
            "duration_ms": m.get("duration") or media.get("duration"),
            "container": part.get("container") or media.get("container"),
            "video_codec": media.get("videoCodec"),
            "audio_codec": media.get("audioCodec"),
            "resolution": f"{media['videoResolution']}p" if str(media.get("videoResolution", "")).isdigit() else (media.get("videoResolution") or "").upper() or None,
            "size": part.get("size"),
            "part_key": part["key"],
            # The path on the NAS as Plex's container sees it. Plex may leave it out for a login that isn't the owner's.
            "file": part.get("file"),
        }

    async def report_progress(self, item_id: str, offset_ms: int, duration_ms: int | None, watched: bool) -> None:
        """Where someone stopped in a downloaded title, so Plex resumes from there on the TV."""
        if watched:
            await self.request("GET", "/:/scrobble", params={"identifier": "com.plexapp.plugins.library", "key": item_id})
            return
        params: dict[str, Any] = {"ratingKey": item_id, "key": f"/library/metadata/{item_id}", "state": "stopped",
                                  "time": max(0, offset_ms)}
        if duration_ms:
            params["duration"] = duration_ms
        await self.request("GET", "/:/timeline", params=params)

    async def art(self, path: str, width: int = 400) -> tuple[bytes, str]:
        if not path.startswith("/library/"):
            raise ValueError("bad art path")
        resp = await self.request(
            "GET", "/photo/:/transcode",
            params={"url": path, "width": width, "height": int(width * 1.5), "minSize": 1},
        )
        return resp.content, resp.headers.get("content-type", "image/jpeg")

    async def sessions(self) -> list[dict[str, Any]]:
        data = await self.get_json("/status/sessions")
        return data.get("MediaContainer", {}).get("Metadata", [])

    # -- playing on a TV's Plex app (Plex's own remote-control API, relayed by the server) ---------------
    async def identity(self) -> str:
        data = await self.get_json("/identity")
        return str(data.get("MediaContainer", {}).get("machineIdentifier") or "")

    async def clients(self) -> list[dict[str, Any]]:
        """Plex players on the network right now (the TV's Plex app shows up once it's open)."""
        data = await self.get_json("/clients")
        return list(data.get("MediaContainer", {}).get("Server") or [])

    async def streams(self, item_id: str) -> dict[str, Any] | None:
        """The audio and subtitle tracks of a title's first file: {part_id, audio: [...], subtitles: [...]}."""
        data = await self.get_json(f"/library/metadata/{quote(item_id)}")
        items = data.get("MediaContainer", {}).get("Metadata", [])
        if not items:
            return None
        part = ((items[0].get("Media") or [{}])[0].get("Part") or [{}])[0]
        if not part.get("id"):
            return None
        tracks = part.get("Stream") or []
        pick = lambda kind: [{"id": t.get("id"), "language": t.get("languageCode") or t.get("languageTag"),  # noqa: E731
                              "title": t.get("displayTitle") or t.get("extendedDisplayTitle") or "",
                              "forced": bool(t.get("forced")), "hearing_impaired": bool(t.get("hearingImpaired")),
                              "default": bool(t.get("default")), "selected": bool(t.get("selected"))}
                             for t in tracks if t.get("streamType") == kind]
        return {"part_id": part["id"], "audio": pick(2), "subtitles": pick(3),
                "view_offset": items[0].get("viewOffset") or 0}

    async def set_streams(self, part_id: int | str, audio_id: int | None, subtitle_id: int | None) -> None:
        """Remember the tracks for this title (0 = subtitles off); Plex apps start with them."""
        params: dict[str, Any] = {"allParts": 1}
        if audio_id is not None:
            params["audioStreamID"] = audio_id
        if subtitle_id is not None:
            params["subtitleStreamID"] = subtitle_id
        await self.request("PUT", f"/library/parts/{quote(str(part_id))}", params=params)

    def _server_params(self) -> dict[str, Any]:
        from urllib.parse import urlparse

        u = urlparse(self.cfg.url or "")
        return {"address": u.hostname or "", "port": u.port or (443 if u.scheme == "https" else 32400),
                "protocol": u.scheme or "http"}

    async def play_on_client(self, client_id: str, item_id: str, offset_ms: int = 0) -> None:
        """Start a title on a Plex player, through the server (so the hub never talks to the TV itself)."""
        mid = await self.identity()
        uri = f"server://{mid}/com.plexapp.plugins.library/library/metadata/{item_id}"
        pq = await self.request("POST", "/playQueues", params={"type": "video", "uri": uri, "shuffle": 0,
                                                               "continuous": 0, "repeat": 0, "own": 1})
        q = pq.json().get("MediaContainer", {}).get("playQueueID")
        params = {"key": f"/library/metadata/{item_id}", "offset": int(offset_ms or 0), "machineIdentifier": mid,
                  "type": "video", "commandID": 1, **self._server_params()}
        if q:
            params["containerKey"] = f"/playQueues/{q}?own=1&window=200"
        await self.request("GET", "/player/playback/playMedia", params=params,
                           headers={"X-Plex-Target-Client-Identifier": client_id})

    async def client_streams(self, client_id: str, audio_id: int | None, subtitle_id: int | None) -> None:
        """Switch tracks on what a Plex player is playing now."""
        params: dict[str, Any] = {"type": "video", "commandID": 2}
        if audio_id is not None:
            params["audioStreamID"] = audio_id
        if subtitle_id is not None:
            params["subtitleStreamID"] = subtitle_id
        await self.request("GET", "/player/playback/setStreams", params=params,
                           headers={"X-Plex-Target-Client-Identifier": client_id})

    @staticmethod
    def ha_play_payload(item: dict[str, Any]) -> tuple[str, str]:
        """media_content_type and media_content_id for HA's Plex play_media."""
        import json as _json

        if item["kind"] == "episode":
            return "episode", _json.dumps({
                "library_name": item.get("library"), "show_name": item.get("show"),
                "season_number": item.get("season"), "episode_number": item.get("episode"),
                "resume": True,
            })
        if item["kind"] == "show":
            return "episode", _json.dumps({"library_name": item.get("library"), "show_name": item["title"], "unwatched": True, "maxresults": 1})
        return "movie", _json.dumps({"library_name": item.get("library"), "title": item["title"], "resume": True})


class Jellyseerr(Adapter):
    name = "jellyseerr"
    title = "Requests"
    ping_path = "/api/v1/request?take=1"

    def auth_headers(self) -> dict[str, str]:
        key = self.secret(self.cfg.token_secret)
        return {"X-Api-Key": key} if key else {}

    async def search(self, q: str) -> list[dict[str, Any]]:
        data = await self.get_json(_search_path(q))
        out = []
        for r in data.get("results", []):
            if r.get("mediaType") not in ("movie", "tv"):
                continue
            out.append({
                "id": f"{r['mediaType']}:{r['id']}",
                "title": r.get("title") or r.get("name"),
                "year": (r.get("releaseDate") or r.get("firstAirDate") or "")[:4] or None,
                "kind": r["mediaType"],
                "poster_url": f"https://image.tmdb.org/t/p/w342{r['posterPath']}" if r.get("posterPath") else None,
                "summary": r.get("overview"),
            })
        return out

    async def create_request(self, media_id: str) -> dict[str, Any]:
        kind, tmdb = media_id.split(":", 1)
        body: dict[str, Any] = {"mediaType": kind, "mediaId": int(tmdb)}
        if kind == "tv":
            body["seasons"] = "all"
        return await self.post_json("/api/v1/request", body)

    async def request_status(self, request_id: str) -> dict[str, Any]:
        return await self.get_json(f"/api/v1/request/{quote(request_id)}")

    # -- full request handling (list, detail, cancel, retry, discover) ---------
    def __init__(self, cfg, vault):
        super().__init__(cfg, vault)
        self._details: dict[str, tuple[float, dict[str, Any]]] = {}
        self._broken: dict[str, float] = {}

    async def details(self, kind: str, tmdb: int, fresh: bool = False) -> dict[str, Any]:
        """Movie or show details (overview, seasons, ratings, mediaInfo). Cached 10 minutes."""
        import time as _t

        if kind not in ("movie", "tv"):
            raise ValueError("bad kind")
        key = f"{kind}:{int(tmdb)}"
        hit = self._details.get(key)
        if hit and not fresh and _t.time() - hit[0] < 600:
            return hit[1]
        bad = self._broken.get(key)
        if bad and _t.time() - bad < 1800:
            raise AdapterError(f"Jellyseerr can't look up {key}")
        before = self.last_error
        try:
            data = await self.get_json(f"/api/v1/{kind}/{int(tmdb)}")
        except AdapterError as exc:
            # One title Jellyseerr can't look up (it answers 500 when TMDB has dropped or changed it) is not
            # Jellyseerr being down: don't put it on Home or the status page, and don't ask again for a while.
            if "answered" in str(exc):
                self.last_error = before
                self._broken[key] = _t.time()
                import logging
                logging.getLogger("hub.adapters").info("jellyseerr: no details for %s (%s)", key, exc)
            raise
        self._broken.pop(key, None)
        if len(self._details) > 500:
            self._details.clear()
        self._details[key] = (_t.time(), data)
        return data

    @staticmethod
    def content_rating(kind: str, d: dict[str, Any]) -> str | None:
        """US certification: PG-13 for films, TV-Y7 for shows."""
        if kind == "tv":
            for r in (d.get("contentRatings") or {}).get("results", []):
                if r.get("iso_3166_1") == "US" and r.get("rating"):
                    return r["rating"]
            return None
        for r in (d.get("releases") or {}).get("results", []):
            if r.get("iso_3166_1") == "US":
                for x in r.get("release_dates", []):
                    if x.get("certification"):
                        return x["certification"]
        return None

    async def all_requests(self, take: int = 100) -> list[dict[str, Any]]:
        data = await self.get_json("/api/v1/request", params={"take": take, "skip": 0, "sort": "added",
                                                              "sortDirection": "desc", "filter": "all"})
        return data.get("results", [])

    async def one_request(self, request_id: int) -> dict[str, Any]:
        return await self.get_json(f"/api/v1/request/{int(request_id)}")

    async def submit(self, kind: str, tmdb: int, seasons: list[int] | None) -> dict[str, Any]:
        body: dict[str, Any] = {"mediaType": kind, "mediaId": int(tmdb)}
        if kind == "tv":
            body["seasons"] = seasons if seasons else "all"
        return await self.post_json("/api/v1/request", body)

    async def cancel(self, request_id: int) -> None:
        await self.request("DELETE", f"/api/v1/request/{int(request_id)}")

    async def retry(self, request_id: int) -> dict[str, Any]:
        return await self.post_json(f"/api/v1/request/{int(request_id)}/retry", {})

    async def search_raw(self, q: str) -> list[dict[str, Any]]:
        data = await self.get_json(_search_path(q))
        return [r for r in data.get("results", []) if r.get("mediaType") in ("movie", "tv")]

    async def trending(self) -> list[dict[str, Any]]:
        data = await self.get_json("/api/v1/discover/trending", params={"page": 1})
        return [r for r in data.get("results", []) if r.get("mediaType") in ("movie", "tv")]

    REQUEST_STATUS = {1: "pending", 2: "approved", 3: "declined", 4: "failed", 5: "completed"}
    MEDIA_STATUS = {1: "unknown", 2: "pending", 3: "processing", 4: "partly available", 5: "available", 6: "deleted"}

    async def recent_requests(self, take: int = 15) -> list[dict[str, Any]]:
        """Newest requests with their titles (Jellyseerr's list leaves titles out)."""
        import asyncio

        data = await self.get_json("/api/v1/request", params={"take": take, "skip": 0, "sort": "added", "filter": "all"})
        rows = data.get("results", [])

        async def title(r: dict[str, Any]) -> dict[str, Any]:
            media = r.get("media") or {}
            kind, tmdb = media.get("mediaType") or r.get("type"), media.get("tmdbId")
            info: dict[str, Any] = {}
            if kind in ("movie", "tv") and tmdb:
                try:
                    info = await self.details(kind, int(tmdb))
                except Exception:  # noqa: BLE001
                    info = {}
            return {
                "id": str(r.get("id")), "kind": kind,
                "title": info.get("title") or info.get("name"),
                "year": (info.get("releaseDate") or info.get("firstAirDate") or "")[:4] or None,
                "poster_url": f"https://image.tmdb.org/t/p/w342{info['posterPath']}" if info.get("posterPath") else None,
                "status": self.REQUEST_STATUS.get(r.get("status"), "unknown"),
                "media_status": self.MEDIA_STATUS.get(media.get("status"), "unknown"),
                "requested_by": (r.get("requestedBy") or {}).get("displayName"),
                "requested_at": r.get("createdAt"),
            }

        return list(await asyncio.gather(*(title(r) for r in rows)))


def _external_ids(raw: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    """Plex Guid values look like imdb://tt0133093, tmdb://603 or com.plexapp.agents.thetvdb://169?lang=en."""
    tmdb = imdb = tvdb = None
    guids = [raw.get("guid") or ""]
    guids += [g.get("id") for g in raw.get("Guid") or [] if isinstance(g, dict)]
    for guid in guids:
        if not isinstance(guid, str) or "://" not in guid:
            continue
        body = guid.split("://", 1)[1].split("?", 1)[0].strip("/")
        agent = guid.split("://", 1)[0]
        if body.startswith("tt") or "imdb" in agent:
            imdb = body
        elif "tmdb" in agent or "themoviedb" in agent:
            tmdb = body.split("/")[-1]
        elif "tvdb" in agent or "thetvdb" in agent:
            tvdb = body.split("/")[-1]
    return tmdb or None, imdb or None, tvdb or None


def _hms(v: str | None) -> int | None:
    """Sonarr/Radarr timeleft ("1.02:03:04" or "02:03:04") in seconds."""
    if not v:
        return None
    days = 0
    if "." in v.split(":")[0]:
        d, v = v.split(".", 1)
        days = int(d)
    try:
        h, m, sec = (int(float(x)) for x in v.split(":"))
    except ValueError:
        return None
    return days * 86400 + h * 3600 + m * 60 + sec


class Arr(Adapter):
    """Sonarr or Radarr (v3 API): the download queue for the pipeline screen."""

    title = "Downloads"
    ping_path = "/api/v3/system/status"

    def __init__(self, name: str, cfg, vault):
        super().__init__(cfg, vault)
        self.name = name

    def auth_headers(self) -> dict[str, str]:
        key = self.secret(self.cfg.token_secret)
        return {"X-Api-Key": key} if key else {}

    async def queue(self) -> list[dict[str, Any]]:
        data = await self.get_json("/api/v3/queue", params={"pageSize": 50})
        out = []
        for rec in data.get("records", []):
            size, left = rec.get("size") or 0, rec.get("sizeleft") or 0
            row: dict[str, Any] = {
                "title": rec.get("title"), "progress": round(1 - left / size, 3) if size else None,
                "eta_s": None, "state": rec.get("trackedDownloadState") or rec.get("status"), "source": self.name,
            }
            left_s = _hms(rec.get("timeleft"))
            row["eta_s"] = left_s
            if rec.get("trackedDownloadStatus") in ("warning", "error"):
                row["error"] = "; ".join(m.get("title", "") for m in rec.get("statusMessages", [])) or "stalled"
            out.append(row)
        return out

    async def upcoming(self, days: int = 7) -> list[dict[str, Any]]:
        import datetime as dt

        start = dt.datetime.now(dt.timezone.utc)
        end = start + dt.timedelta(days=days)
        params: dict[str, Any] = {"start": start.date().isoformat(), "end": end.date().isoformat()}
        if self.name == "sonarr":
            params["includeSeries"] = "true"
        out = []
        for it in await self.get_json("/api/v3/calendar", params=params):
            if self.name == "sonarr":
                series = it.get("series") or {}
                out.append({"kind": "episode", "title": series.get("title"),
                            "detail": f"S{it.get('seasonNumber', 0):02d}E{it.get('episodeNumber', 0):02d} {it.get('title') or ''}".strip(),
                            "at": it.get("airDateUtc"), "has_file": bool(it.get("hasFile")), "source": self.name})
            else:
                at = it.get("digitalRelease") or it.get("physicalRelease") or it.get("inCinemas")
                out.append({"kind": "movie", "title": it.get("title"), "detail": str(it.get("year") or ""),
                            "at": at, "has_file": bool(it.get("hasFile")), "source": self.name})
        return out

    async def recent(self, limit: int = 15) -> list[dict[str, Any]]:
        """Recently imported (downloaded and added to the library)."""
        params: dict[str, Any] = {"pageSize": limit, "sortKey": "date", "sortDirection": "descending", "eventType": 3}
        params["includeSeries" if self.name == "sonarr" else "includeMovie"] = "true"
        if self.name == "sonarr":
            params["includeEpisode"] = "true"
        data = await self.get_json("/api/v3/history", params=params)
        out = []
        for rec in data.get("records", []):
            if self.name == "sonarr":
                series, ep = rec.get("series") or {}, rec.get("episode") or {}
                title = series.get("title") or rec.get("sourceTitle")
                detail = f"S{ep.get('seasonNumber', 0):02d}E{ep.get('episodeNumber', 0):02d} {ep.get('title') or ''}".strip() if ep else None
            else:
                movie = rec.get("movie") or {}
                title, detail = movie.get("title") or rec.get("sourceTitle"), str(movie.get("year") or "") or None
            out.append({"kind": "episode" if self.name == "sonarr" else "movie", "title": title, "detail": detail,
                        "at": rec.get("date"), "source": self.name})
        return out


def _search_path(q: str) -> str:
    """Jellyseerr's search wants spaces as %20: with httpx's usual "+" it rejects "Peppa Pig" and every other
    two-word title (live, Dec 23 2026: one-word titles found, two-word ones nothing)."""
    from urllib.parse import quote

    return f"/api/v1/search?query={quote(q, safe='')}&page=1"
