"""The provider's lists for the Android TVs, through the hub, so no provider login is ever kept on a TV.

The Android TV app loads its channels, films and series with the stock Xtream client it came with (the upstream
IPVIO code). It used to get each provider's address, username and password in its config. Now a TV that says it
can (`caps: ["hub_xtream"]` on /v1/tv/config) gets a login of its own instead, made here for that TV and that
provider, and loads everything from the hub's plain feed port with it:

  - `player_api.php`: each action is asked of the provider with the house's login, and every trace of that login in
    the answer (an episode's `direct_source`, the account block) is replaced with the TV's own;
  - `xmltv.php`: the provider's guide, passed through;
  - `live/`, `movie/`, `series/`, `timeshift/`: the stream takes a login from the lease pool (`iptvplay.lease`, one
    stream per login, the same pool the TVs, phones and Threadfin use) and is redirected to the provider, the way
    /v1/tv/stream/<session> already hands a TV its stream (AGENTS.md security rules).

A TV login is `<install id>~<provider id>` with a password derived from a key only the hub holds; it works only for
an approved TV, only from the home network, and stops when the TV is removed. A kids' TV gets kids' categories only.
Nothing here logs an address, a username or a password.
"""

from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

CAP = "hub_xtream"
KEY = "tv.xtream.key"
SEP = "~"
# The actions the Android client asks for, and the parameters each may carry on to the provider.
ACTIONS = {
    None: (), "get_live_categories": (), "get_vod_categories": (), "get_series_categories": (),
    "get_live_streams": ("category_id",), "get_vod_streams": ("category_id",), "get_series": ("category_id",),
    "get_series_info": ("series_id",), "get_vod_info": ("vod_id",), "get_short_epg": ("stream_id", "limit"),
    "get_simple_data_table": ("stream_id",),
}
KEPT_S = 120  # the same list asked by several TVs at start is fetched once
KEPT_MAX = 8
# Whole lists (every channel, film or series of a provider, and the category lists) are kept on the hub's disk, packed,
# and handed out at once: a new TV no longer waits for the provider to build tens of megabytes for it, then for the
# Wi-Fi to carry them unpacked (Dec 13 2026: a new onn box sat on "Loading your channels" for minutes). A kept list
# older than SHELF_FRESH_S is still handed out and read again behind it; one older than SHELF_KEEP_S is not used.
SHELF_ACTIONS = frozenset({"get_live_categories", "get_vod_categories", "get_series_categories",
                           "get_live_streams", "get_vod_streams", "get_series"})
SHELF_FRESH_S = 30 * 60
SHELF_KEEP_S = 24 * 3600
GZIP_FROM = 32 * 1024
KIDS_LISTS = {"get_live_streams": "get_live_categories", "get_vod_streams": "get_vod_categories",
              "get_series": "get_series_categories"}
EXTENSIONS = frozenset({"ts", "m3u8", "mp4", "mkv", "avi", "mov", "m4v", "webm", "flv", "wmv", "mpg", "mpeg"})


class XtreamError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _key(h: Any) -> bytes:
    """The key every TV login is made from: one, in the vault. Whoever asks must bring the vault: the TV config once
    asked without it, found the database's copy moved away and made a second key, so a TV that read its settings again
    was refused with 401 (Dec 27 2026)."""
    stored = h.vault.get(KEY)
    if stored is not None and len(str(stored)) >= 32:
        if h.db.kv_get(KEY):
            h.db.kv_set(KEY, "")  # the second key, never to be used
        return str(stored).encode()
    legacy = h.db.kv_get(KEY)
    raw = legacy if isinstance(legacy, str) and len(legacy) >= 32 else secrets.token_hex(32)
    h.vault.set(KEY, raw)
    if legacy:
        h.db.kv_set(KEY, "")
    return raw.encode()


def password_for(h: Any, install_id: str, provider: str) -> str:
    """The TV's own password for one provider: stable, so the TV keeps its lists, and useless anywhere but here."""
    return hmac.new(_key(h), f"xt:{install_id}:{provider}".encode(), hashlib.sha256).hexdigest()[:32]


def username_for(install_id: str, provider: str) -> str:
    return f"{install_id}{SEP}{provider}"


def legacy_url(server: str, username: str, password: str) -> str:
    """The address the Android TV saved its list under when the config carried the provider's login
    (`PlaylistLogic.xtreamUrl`), so the TV can find and drop that list once the hub's list is in."""
    from urllib.parse import quote_plus

    def enc(value: str) -> str:  # java.net.URLEncoder: keeps * and encodes ~
        return quote_plus(value.strip(), safe="*").replace("~", "%7E")

    host = server.strip().rstrip("/")
    if not host.lower().startswith(("http://", "https://")):
        host = "http://" + host
    return f"{host}/get.php?username={enc(username)}&password={enc(password)}&type=m3u_plus&output=ts"


def replaces(server_list: list[str], username: str, password: str) -> list[str]:
    """Short hashes of the old list addresses (one per address the provider had), never the addresses."""
    out = []
    for server in server_list:
        digest = hashlib.sha256(legacy_url(server, username, password).encode()).hexdigest()[:24]
        if digest not in out:
            out.append(digest)
    return out


def entry(h: Any, install_id: str, login: dict[str, Any], password: str, port: int) -> dict[str, Any]:
    """The config playlist for one provider: the TV builds `http://<hub host>:<port>` and adds the login."""
    provider = str(login.get("provider"))
    servers = [str(s) for s in [login.get("primary"), login.get("server"), *(login.get("servers") or [])] if s]
    return {"type": CAP, "name": str(login.get("name") or provider), "provider": provider, "port": port,
            "username": username_for(install_id, provider), "password": password_for(h, install_id, provider),
            "replaces": replaces(servers, str(login.get("username") or ""), password)}


def check(h: Any, username: str, password: str, ip: str | None) -> tuple[str, str, dict[str, Any]]:
    """(install id, provider, TV) for a TV login from the home network, or XtreamError."""
    if not h.is_home(ip):
        raise XtreamError(404, "Not here")
    install_id, sep, provider = str(username or "").rpartition(SEP)
    if not sep or not install_id or not provider:
        raise XtreamError(401, "Unknown login")
    tv = h.tv_app.tvs().get(install_id)
    good = hmac.compare_digest(password_for(h, install_id, provider), str(password or ""))
    if not good or not tv or tv.get("status") != "approved":
        raise XtreamError(401, "Unknown login")
    return install_id, provider, tv


def provider_login(h: Any, provider: str) -> tuple[str, str, str]:
    """(server, username, password) the hub reads this provider's lists with: its first login, as the TVs did."""
    from .iptvplay import credentials, logins

    first = sorted(logins(h), key=lambda r: (r.get("password_secret") != "iptv.xtream_password", str(r.get("login"))))
    for row in first:
        if row["provider"] != provider:
            continue
        found = credentials(h, provider, row["login"])
        if found:
            return found
    raise XtreamError(404, "That provider isn't set up on the hub")


def scrub(body: bytes, username: str, password: str, own_user: str, own_password: str) -> bytes:
    """The answer with the house's login replaced by the TV's own wherever it appears: raw, URL-encoded and in
    JSON's escaped form. A username alone is only replaced where it sits in a path or a field, so a title that
    happens to contain it stays as it is."""
    for form in forms_of(password):
        body = body.replace(form, own_password.encode())
    for form in forms_of(username):
        mine = own_user.encode()
        for left, right in ((b"/", b"/"), (b"\\/", b"\\/"), (b"username=", b""), (b'"username":"', b'"'),
                            (b'"username": "', b'"')):
            body = body.replace(left + form + right, left + mine + right)
    return body


def forms_of(value: str) -> list[bytes]:
    """The ways a login can appear in a provider's answer (see `scrub`)."""
    out = [value, quote(value, safe=""), json.dumps(value)[1:-1], json.dumps(value)[1:-1].replace("/", "\\/")]
    return [f.encode() for f in dict.fromkeys(out) if f]


def carries_login(body: bytes, username: str, password: str) -> bool:
    """True when the house's password (or its username in a path or field) is anywhere in this answer. Such an answer
    is never kept on disk and is changed per TV; one without it is the same for every TV."""
    if any(form in body for form in forms_of(password)):
        return True
    for form in forms_of(username):
        for left, right in ((b"/", b"/"), (b"\\/", b"\\/"), (b"username=", b""), (b'"username":"', b'"'),
                            (b'"username": "', b'"')):
            if left + form + right in body:
                return True
    return False


def account(body: bytes, own_user: str, own_password: str, port: int) -> bytes:
    """The answer to a plain login: the provider's account with the TV's login and the hub as the server."""
    try:
        data = json.loads(body)
    except ValueError:
        raise XtreamError(502, "The provider's answer wasn't readable") from None
    if not isinstance(data, dict):
        raise XtreamError(502, "The provider's answer wasn't readable")
    found_user, found_server = data.get("user_info"), data.get("server_info")
    user: dict[str, Any] = found_user if isinstance(found_user, dict) else {}
    server: dict[str, Any] = found_server if isinstance(found_server, dict) else {}
    keep_user: dict[str, Any] = {k: user.get(k) for k in ("status", "exp_date", "is_trial", "active_cons", "created_at",
                                          "max_connections", "allowed_output_formats", "auth") if k in user}
    keep_server: dict[str, Any] = {k: server.get(k) for k in ("timezone", "timestamp_now", "time_now") if k in server}
    out: dict[str, Any] = {"user_info": {**keep_user, "username": own_user, "password": own_password,
                                         "auth": user.get("auth", 1), "message": ""},
                           "server_info": {**keep_server, "url": "", "port": str(port), "https_port": "",
                                           "server_protocol": "http", "rtmp_port": ""}}
    return json.dumps(out).encode()


def kids_only(body: bytes, kid_categories: set[str], *, categories: bool) -> bytes:
    """A kids' TV's list: kids' categories only, and only the titles filed under them."""
    try:
        data = json.loads(body)
    except ValueError:
        return b"[]"
    if not isinstance(data, list):
        return b"[]"
    if categories:
        kept = [row for row in data if isinstance(row, dict) and str(row.get("category_id")) in kid_categories]
    else:
        kept = []
        for row in data:
            if not isinstance(row, dict):
                continue
            ids = {str(row.get("category_id"))} | {str(c) for c in row.get("category_ids") or [] if c is not None}
            if ids & kid_categories:
                kept.append(row)
    return json.dumps(kept).encode()


def kids_rated(body: bytes, provider: str, action: str, allowed: set[str], certs: Any) -> bytes:
    """The rows of a kids' list this level allows. A provider files teen series under its kids' category too, so
    each film and series is judged by its age rating like everywhere else (`kidratings.allows_item`)."""
    from .kidratings import allows_item

    films, shows = ("movie", "stream_id", "vod"), ("series", "series_id", "series")
    kind, id_field, prefix = {"get_vod_streams": films, "get_series": shows}.get(action, ("live", "stream_id", "live"))
    kept = []
    for row in json.loads(body):
        year = row.get("year") or row.get("releaseDate") or row.get("release_date")
        item = {"id": f"{prefix}:{provider}:{row.get(id_field)}", "kind": kind, "name": row.get("name"), "year": year,
                "rating": row.get("rating"), "tmdb": row.get("tmdb") or row.get("tmdb_id")}
        if allows_item(allowed, item, certs):
            kept.append(row)
    return json.dumps(kept).encode()


def kids_xmltv(body: bytes, epg_ids: set[str]) -> bytes:
    """Filter an XMLTV guide to only channels and programmes whose id is in epg_ids."""
    import xml.etree.ElementTree as ET

    empty = b'<?xml version="1.0" encoding="utf-8"?>\n<tv></tv>'
    if not epg_ids or not body:
        return empty
    try:
        parsed = ET.fromstring(body)
    except ET.ParseError:
        return empty
    if parsed.tag != "tv":
        return empty
    root = ET.Element("tv", dict(parsed.attrib))
    for elem in parsed:
        if elem.tag == "channel" and (elem.attrib.get("id") or "").strip() in epg_ids:
            root.append(elem)
        elif elem.tag == "programme" and (elem.attrib.get("channel") or "").strip() in epg_ids:
            root.append(elem)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def episode_ids_from_info(body: bytes) -> set[str]:
    """Extract raw episode ID strings from a get_series_info JSON response."""
    try:
        data = json.loads(body)
    except ValueError:
        return set()
    if not isinstance(data, dict):
        return set()
    episodes = data.get("episodes")
    out: set[str] = set()
    buckets = episodes.values() if isinstance(episodes, dict) else [episodes] if isinstance(episodes, list) else []
    for bucket in buckets:
        if not isinstance(bucket, list):
            continue
        for ep in bucket:
            if isinstance(ep, dict) and ep.get("id") is not None and str(ep.get("id")):
                out.add(str(ep["id"]))
    return out


class Kept:
    """The last few provider answers, for a minute or two."""

    def __init__(self) -> None:
        self._rows: dict[tuple, tuple[float, bytes]] = {}

    def get(self, key: tuple, now: float | None = None) -> bytes | None:
        now = time.time() if now is None else now
        hit = self._rows.get(key)
        return hit[1] if hit and now - hit[0] < KEPT_S else None

    def put(self, key: tuple, body: bytes, now: float | None = None) -> None:
        now = time.time() if now is None else now
        for old in [k for k, (at, _b) in self._rows.items() if now - at >= KEPT_S]:
            self._rows.pop(old, None)
        while len(self._rows) >= KEPT_MAX:
            self._rows.pop(min(self._rows, key=lambda k: self._rows[k][0]), None)
        self._rows[key] = (now, body)


def stream_ref(folder: str, provider: str, stream: str) -> str:
    kind = {"live": "live", "timeshift": "live", "movie": "vod", "series": "ep"}[folder]
    return f"{kind}:{provider}:{stream}"


@dataclass
class Shelved:
    """One kept whole list: packed bytes and when the provider sent it."""
    packed: bytes
    at: float

    def body(self) -> bytes:
        return gzip.decompress(self.packed)


class Shelf:
    """Whole provider lists without a login in them, packed on the hub's disk (see SHELF_ACTIONS)."""

    def __init__(self, root: Path):
        self.root = root

    def _path(self, provider: str, action: str) -> Path:
        name = hashlib.sha256(f"{provider}|{action}".encode()).hexdigest()[:24]
        return self.root / f"{name}.json.gz"

    def get(self, provider: str, action: str, now: float | None = None) -> Shelved | None:
        now = time.time() if now is None else now
        path = self._path(provider, action)
        try:
            at = path.stat().st_mtime
            if now - at > SHELF_KEEP_S:
                return None
            return Shelved(path.read_bytes(), at)
        except OSError:
            return None

    def put(self, provider: str, action: str, body: bytes, now: float | None = None) -> Shelved:
        now = time.time() if now is None else now
        packed = gzip.compress(body, compresslevel=5)
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path(provider, action)
        tmp = path.with_name(f"{path.name}.{secrets.token_hex(6)}.part")
        try:
            tmp.write_bytes(packed)
            os.utime(tmp, (now, now))
            tmp.replace(path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return Shelved(packed, now)

    def drop(self, provider: str, action: str) -> None:
        self._path(provider, action).unlink(missing_ok=True)
