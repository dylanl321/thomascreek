"""A film or episode straight off the NAS, without the hub or Plex in the way (Dylan, Dec 24 2026).

A Plex title used to reach a TV through the hub, so a hub update froze whatever was playing. Now a small web server on
the NAS (nginx, the `media-files` app in `compose.media-files.yaml`) has the film and show folders read-only, and the
hub hands a TV an address there that opens that one file and nothing else until it runs out. Nobody signs in on a TV,
no Plex token leaves the hub, and the hub still decides who may play what before it signs anything.

    <url>/f/<signature>/<expires>/movies/Some Film (2008)/Some Film.mkv

nginx checks the signature itself (`secure_link`), so an address keeps working while the hub restarts. The hub makes the
signing key once and writes it with the rest of nginx's settings to `<data>/media-files/nginx.conf`, which the
`media-files` app reads. No `media_files.url` in the config, a server that doesn't answer, or a file outside the listed
folders: no address, and the title streams through the hub as before.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
import secrets
import time
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

import httpx

if TYPE_CHECKING:
    from .config import MediaFilesConfig

log = logging.getLogger("hub.mediafiles")

TTL_S = 8 * 3600
CHECK_S = 1.5
KEY = re.compile(r"# key ([0-9a-f]{64})\b")

CONF = """\
# Written by the hub (hub/mediafiles.py). It holds the signing key: keep it on the NAS.
# key {key}
user root;
worker_processes 2;
pid /tmp/nginx.pid;
error_log /dev/stderr crit;
events {{ worker_connections 256; }}
http {{
    access_log off;
    server_tokens off;
    sendfile on;
    tcp_nopush on;
    # A paused TV stops reading once its buffer is full; nginx's own limit (60 s) would then cut the stream
    send_timeout 8h;
    default_type application/octet-stream;
    types {{ video/x-matroska mkv; video/mp4 mp4 m4v; video/quicktime mov; video/mp2t ts m2ts; video/x-msvideo avi; }}
    client_body_temp_path /tmp/body;
    proxy_temp_path /tmp/proxy;
    fastcgi_temp_path /tmp/fastcgi;
    uwsgi_temp_path /tmp/uwsgi;
    scgi_temp_path /tmp/scgi;
    server {{
        listen {port};
        location / {{ return 404; }}
        location ~ "^/f/(?<sig>[A-Za-z0-9_-]{{22}})/(?<until>[0-9]{{10}})(?<file>/.+[^/])$" {{
            limit_except GET {{ deny all; }}
            secure_link $sig,$until;
            secure_link_md5 "$secure_link_expires$file {key}";
            if ($secure_link = "") {{ return 403; }}
            if ($secure_link = "0") {{ return 410; }}
            alias {root}$file;
        }}
    }}
}}
"""


class MediaFiles:
    def __init__(self, cfg: MediaFilesConfig, folder: Path | None):
        self.cfg = cfg
        self.folder = folder
        self._key: str | None = None
        self._said: str | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.url and self.folder is not None)

    def prepare(self) -> None:
        """Writes nginx's settings, keeping the key already there so addresses handed out stay good."""
        if not self.enabled or self.folder is None:
            return
        path = self.folder / "nginx.conf"
        old = path.read_text() if path.exists() else ""
        found = KEY.search(old)
        key = found.group(1) if found else secrets.token_hex(32)
        text = CONF.format(key=key, port=self.cfg.port, root=self.cfg.root.rstrip("/"))
        if text != old:
            self.folder.mkdir(parents=True, exist_ok=True)
            fresh = path.with_suffix(".new")
            fresh.unlink(missing_ok=True)
            with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
                out.write(text)
            fresh.replace(path)
        self._key = key

    def address(self, file: str | None, now: float | None = None) -> str | None:
        """The signed address of one file, or None for one outside the folders in the config."""
        if not self.enabled or self._key is None or not file:
            return None
        parts = file.split("/")
        if not file.startswith("/") or any(p in ("", ".", "..") for p in parts[1:]):
            return None
        if any(ord(ch) < 32 for ch in file) or parts[1] not in self.cfg.folders:
            return None
        until = int(now if now is not None else time.time()) + TTL_S
        digest = hashlib.md5(f"{until}{file} {self._key}".encode(), usedforsecurity=False).digest()
        sig = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        return f"{str(self.cfg.url).rstrip('/')}/f/{sig}/{until}{quote(file)}"

    async def offer(self, file: str | None) -> str | None:
        """`address`, once the file server has shown it can send that file. Its failure never fails the play."""
        url = self.address(file)
        if url is None:
            if self.enabled:
                self._say("no file path from Plex" if not file else "a file outside media_files.folders")
            return None
        try:
            async with httpx.AsyncClient(timeout=CHECK_S) as client, \
                    client.stream("GET", url, headers={"Range": "bytes=0-0"}) as got:
                good = got.status_code == 206
                why = None if good else f"the file server answered {got.status_code}"
        except httpx.HTTPError as exc:
            good, why = False, f"the file server didn't answer ({type(exc).__name__})"
        self._say(why)
        return url if good else None

    def _say(self, why: str | None) -> None:
        """Logged when it changes, never with an address or a file name."""
        if why != self._said:
            self._said = why
            if why:
                log.warning("media files: %s; Plex titles stream through the hub", why)
            else:
                log.info("media files: titles stream straight from the file server")
