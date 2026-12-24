"""Frigate (events, snapshots, clips) and go2rtc (WebRTC signalling).

Video does not pass through the hub: the hub only relays the WebRTC offer and
answer, then the media flows between the phone and go2rtc directly. Frigate's
credential stays in the hub.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any
from urllib.parse import parse_qsl, quote

import httpx

from ..config import FrigateConfig
from .base import Adapter, AdapterError, ServiceError


class Frigate(Adapter):
    name = "frigate"
    ping_path = "/api/version"
    title = "Cameras"
    cfg: FrigateConfig

    def __init__(self, cfg: FrigateConfig, vault):
        super().__init__(cfg, vault)
        self._jwt: str | None = None
        self._jwt_at = 0.0
        self._go2rtc: httpx.AsyncClient | None = None
        self._names: set[str] = set()
        self._names_at = 0.0
        self._info: dict[str, dict[str, Any]] = {}
        self._info_at = 0.0
        self.last_event: dict[str, dict[str, Any]] = {}
        self.mqtt_connected = False

    async def _login(self) -> None:
        # Only needed on Frigate's authenticated port (8971). Port 5000 is open.
        if not self.cfg.username:
            return
        if self._jwt and time.time() - self._jwt_at < 6 * 3600:
            return
        password = self.secret(self.cfg.password_secret)
        resp = await self.client().post("/api/login", json={"user": self.cfg.username, "password": password})
        if resp.status_code != 200:
            self._fail("Frigate refused the hub's login")
            raise AdapterError(self.last_error)
        token = resp.cookies.get("frigate_token")
        if not token:
            for name, value in resp.cookies.items():
                token = value if "token" in name else token
        self._jwt, self._jwt_at = token, time.time()

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._jwt}"} if self._jwt else {}

    async def request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        await self._login()
        return await super().request(method, path, **kw)

    async def cameras(self) -> list[str]:
        if self.cfg.cameras:
            return self.cfg.cameras
        cfg = await self.get_json("/api/config")
        return sorted(cfg.get("cameras", {}).keys())

    async def has_camera(self, camera: str) -> bool:
        """Whether Frigate has a camera of this name (Home Assistant may list others)."""
        if not self.enabled:
            return False
        if time.time() - self._names_at > 300:
            try:
                self._names = set(await self.cameras())
                self._names_at = time.time()
            except AdapterError:
                if not self._names:
                    return False
        return camera in self._names

    async def camera_info(self, max_age: float = 300) -> dict[str, dict[str, Any]]:
        """name -> {width, height, enabled, online}, from Frigate's config and stats."""
        if self._info and time.time() - self._info_at < max_age:
            return self._info
        cfg = await self.get_json("/api/config")
        try:
            stats = await self.get_json("/api/stats")
        except AdapterError:
            stats = {}
        out = {}
        for name, c in (cfg.get("cameras") or {}).items():
            det = c.get("detect") or {}
            st = (stats.get("cameras") or {}).get(name) or {}
            out[name] = {
                "width": det.get("width"), "height": det.get("height"),
                "enabled": c.get("enabled", True) is not False,
                "online": bool(st.get("camera_fps", 0)) if st else None,
                "name": (c.get("ui") or {}).get("name") or c.get("friendly_name"),
                "order": (c.get("ui") or {}).get("order", 0),
            }
        self._info, self._info_at = out, time.time()
        self._names, self._names_at = set(out), time.time()
        return out

    async def events(self, camera: str | None = None, limit: int = 25, before: float | None = None,
                     label: str | None = None, *, after: float | None = None,
                     sub_label: str | None = None) -> list[dict[str, Any]]:
        """Newest first. `camera`, `label` and `sub_label` take one value or a comma-separated list."""
        params: dict[str, Any] = {"limit": limit, "include_thumbnails": 0}
        if camera:
            params["cameras"] = camera
        if before:
            params["before"] = before
        if after:
            params["after"] = after
        if label:
            params["labels"] = label
        if sub_label:
            params["sub_labels"] = sub_label
        return await self.get_json("/api/events", params=params)

    async def events_summary(self, timezone: str | None = None) -> list[dict[str, Any]]:
        """Frigate's count of events per day, camera, label (and zones), for everything it still keeps."""
        params = {"timezone": timezone} if timezone else None
        return await self.get_json("/api/events/summary", params=params)

    async def recordings_summary(self, camera: str, timezone: str | None = None) -> list[dict[str, Any]]:
        """Per day and hour, how much recording Frigate keeps for a camera."""
        params = {"timezone": timezone} if timezone else None
        return await self.get_json(f"/api/{quote(camera)}/recordings/summary", params=params)

    async def recording_clip(self, camera: str, start: float, end: float) -> httpx.Response:
        return await self.request("GET", f"/api/{quote(camera)}/start/{start:.0f}/end/{end:.0f}/clip.mp4")

    async def event(self, event_id: str) -> dict[str, Any]:
        return await self.get_json(f"/api/events/{quote(event_id)}")

    async def mark_false_positive(self, event_id: str) -> None:
        """Send the event to Frigate+ as a false positive (needs Frigate+ and a snapshot)."""
        await self.request("PUT", f"/api/events/{quote(event_id)}/false_positive")

    async def event_snapshot(self, event_id: str, height: int | None = None) -> bytes:
        params: dict[str, Any] = {"bbox": 1}
        if height:
            params["height"] = height
        return (await self.request("GET", f"/api/events/{quote(event_id)}/snapshot.jpg", params=params)).content

    async def latest_jpg(self, camera: str, height: int | None = None, quality: int | None = None) -> bytes:
        """The latest frame at the camera's own size, or `height` tall. Frigate takes `height`; the `h` this used to
        send was ignored, so every caller got the full frame (checked on the live Frigate, Dec 23 2026)."""
        params = {k: v for k, v in (("height", height), ("quality", quality)) if v}
        return (await self.request("GET", f"/api/{quote(camera)}/latest.jpg", params=params)).content

    async def event_thumb(self, event_id: str) -> bytes:
        return (await self.request("GET", f"/api/events/{quote(event_id)}/thumbnail.jpg")).content

    async def event_clip(self, event_id: str) -> httpx.Response:
        return await self.request("GET", f"/api/events/{quote(event_id)}/clip.mp4")

    async def _open(self, path: str) -> httpx.Response | None:
        """A file as Frigate sends it, unread: the caller passes it on and closes it. None when there is none."""
        await self._login()
        client = self.client()
        try:
            resp = await client.send(client.build_request("GET", path, headers=self.auth_headers()), stream=True)
        except httpx.HTTPError as exc:
            self._fail(f"no answer from {self.title}: {type(exc).__name__}")
            return None
        if resp.status_code != 200:
            await resp.aclose()
            return None
        return resp

    async def open_event_clip(self, event_id: str) -> httpx.Response | None:
        """An event's clip as Frigate writes it."""
        return await self._open(f"/api/events/{quote(event_id, safe='')}/clip.mp4")

    # -- looking back (hub/wallfootage.py) ---------------------------------
    async def open_vod(self, camera: str, start: int, end: int, name: str) -> httpx.Response | None:
        """One file of a recording as HLS: `master.m3u8`, or a name out of a playlist it sent."""
        return await self._open(f"/vod/{quote(camera, safe='')}/start/{start}/end/{end}/{quote(name, safe='')}")

    async def recorded_jpg(self, camera: str, ts: float, height: int) -> bytes:
        """The recording's picture at one moment."""
        return (await self.request("GET", f"/api/{quote(camera, safe='')}/recordings/{ts:.0f}/snapshot.jpg",
                                   params={"height": height})).content

    async def previews(self, camera: str, start: float, end: float) -> list[dict[str, Any]]:
        """Frigate's small preview of each hour that is over: [{src, start, end}]."""
        try:
            got = await self.get_json(f"/api/preview/{quote(camera, safe='')}/start/{start:.0f}/end/{end:.0f}")
        except ServiceError as exc:
            if exc.status == 404:
                return []
            raise
        return [p for p in got if p.get("src") and p.get("start") and p.get("end")] if isinstance(got, list) else []

    async def preview_file(self, src: str) -> bytes | None:
        if not re.fullmatch(r"/clips/previews/[\w.\-]+/[\w.\-]+\.mp4", src) or ".." in src:
            return None
        return (await self.request("GET", src)).content

    async def preview_frames(self, camera: str, start: float, end: float) -> list[tuple[float, str]]:
        """The loose pictures of the hour that isn't over: (when, name), oldest first."""
        got = await self.get_json(f"/api/preview/{quote(camera, safe='')}/start/{start:.0f}/end/{end:.0f}/frames")
        out = []
        for name in got if isinstance(got, list) else []:
            m = re.fullmatch(r"preview_[\w\-]+?-(\d+\.\d+)\.(webp|jpg)", str(name))
            if m and start <= float(m.group(1)) <= end:
                out.append((float(m.group(1)), str(name)))
        return sorted(out)

    async def preview_frame(self, name: str) -> bytes:
        return (await self.request("GET", f"/api/preview/{quote(name, safe='')}/thumbnail.webp")).content

    async def stats(self) -> dict[str, Any]:
        return await self.get_json("/api/stats")

    async def webrtc_answer(self, camera: str, offer_sdp: str) -> str:
        if not self.cfg.go2rtc_url:
            raise AdapterError("go2rtc address is not set")
        if self._go2rtc is None:
            self._go2rtc = httpx.AsyncClient(base_url=self.cfg.go2rtc_url.rstrip("/"), timeout=10, verify=self.cfg.verify_tls)
        try:
            resp = await self._go2rtc.post(
                "/api/webrtc", params={"src": camera},
                json={"type": "offer", "sdp": offer_sdp},
            )
        except httpx.HTTPError as exc:
            raise AdapterError("cannot reach the camera server") from exc
        if resp.status_code >= 400:
            raise AdapterError(f"camera server answered {resp.status_code}")
        data = resp.json()
        return data.get("sdp", "")

    def _stream_client(self) -> httpx.AsyncClient | None:
        if not self.cfg.go2rtc_url:
            return None
        if getattr(self, "_stream", None) is None:
            self._stream = httpx.AsyncClient(
                base_url=self.cfg.go2rtc_url.rstrip("/"),
                timeout=httpx.Timeout(8.0, read=None), verify=self.cfg.verify_tls)
        return self._stream

    async def hls_playlist(self, camera: str) -> str | None:
        """go2rtc's HLS playlist, or None when it isn't there. The TV never sees this host."""
        client = self._stream_client()
        if client is None:
            return None
        try:
            resp = await client.get("/api/stream.m3u8", params={"src": camera})
        except httpx.HTTPError:
            return None
        if resp.status_code != 200 or not resp.text.lstrip().startswith("#EXTM3U"):
            return None
        return resp.text

    async def open_go2rtc(self, path: str, params: dict[str, str] | None = None):
        """A go2rtc path (a playlist segment or MJPEG), streamed. None when the path isn't safe."""
        client = self._stream_client()
        if client is None or not path or "://" in path or path.startswith("//") or ".." in path:
            return None
        try:
            # go2rtc ties a playlist and its segments to `?id=`; keep the query when no params are given.
            route, _, query = path.partition("?")
            if params is None and query:
                params = dict(parse_qsl(query, keep_blank_values=True))
            resp = await client.send(
                client.build_request("GET", "/" + route.lstrip("/"), params=params), stream=True)
        except httpx.HTTPError:
            return None
        if resp.status_code != 200:
            await resp.aclose()
            return None
        return resp

    async def close(self) -> None:
        await super().close()
        if self._go2rtc:
            await self._go2rtc.aclose()
            self._go2rtc = None
        stream = getattr(self, "_stream", None)
        if stream is not None:
            await stream.aclose()
            self._stream = None


def parse_frigate_mqtt(payload: bytes | str) -> tuple[str, dict[str, Any]] | None:
    """`(type, after)` from a `frigate/events` payload, or None when it isn't one."""
    try:
        msg = json.loads(payload)
    except (ValueError, TypeError):
        return None
    if not isinstance(msg, dict):
        return None
    after = msg.get("after")
    if isinstance(after, dict) and after.get("id"):
        return str(msg.get("type") or "update"), after
    if msg.get("id") and msg.get("camera"):
        return str(msg.get("type") or "new"), msg
    return None


def _relative_box(box: Any, size: tuple[float, float] | None) -> list[float] | None:
    """MQTT's pixel box `[x1, y1, x2, y2]` as the API's relative `[x, y, w, h]`.

    A box that is already in 0..1 (the HTTP shape) is kept. Without a frame size,
    a pixel box is dropped: suppression compares relative boxes, and a pixel box
    would never match.
    """
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    try:
        x1, y1, x2, y2 = (float(v) for v in box)
    except (TypeError, ValueError):
        return None
    if max(abs(x1), abs(y1), abs(x2), abs(y2)) <= 1.5:
        return [round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4)]
    if not size or size[0] <= 0 or size[1] <= 0:
        return None
    width, height = size
    return [round(x1 / width, 4), round(y1 / height, 4), round((x2 - x1) / width, 4), round((y2 - y1) / height, 4)]


def mqtt_to_event(after: dict[str, Any], size: tuple[float, float] | None = None) -> dict[str, Any]:
    """Frigate's MQTT `after` object in the shape `/api/events` and the alerter use."""
    box = _relative_box(after.get("box"), size)
    data: dict[str, Any] = {}
    if after.get("top_score") is not None:
        data["top_score"] = after["top_score"]
    if after.get("score") is not None:
        data["score"] = after["score"]
    if box:
        data["box"] = box
    zones = after.get("entered_zones")
    if not isinstance(zones, list):
        zones = after.get("zones") if isinstance(after.get("zones"), list) else []
    return {
        "id": after.get("id"),
        "camera": after.get("camera") or "",
        "label": after.get("label") or "",
        "sub_label": after.get("sub_label"),
        "top_score": after.get("top_score"),
        "false_positive": bool(after.get("false_positive")),
        "start_time": after.get("start_time"),
        "end_time": after.get("end_time"),
        "has_snapshot": bool(after.get("has_snapshot")),
        "has_clip": bool(after.get("has_clip")),
        "frame_time": after.get("frame_time"),
        "zones": zones,
        "data": data,
    }
