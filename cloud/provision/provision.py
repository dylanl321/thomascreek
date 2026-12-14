"""TCTV provisioning server: which playlists a TCTV TV outside the house should load, by its device id.

TCTV's "outside" build (thomascreek-tv, `-Ptctv.distribution=outside`) has no hub. On start it asks this server,
by its network card address (`mac:aa:bb:..`) or, where the system hides that, its system id (`aid:<hex>`). The TV's
side of the contract is `tc-shared/.../Provision.kt` in the TV repository.

* `POST /v1/device`: the TV's signed ask. The first ask binds the TV's own signing key to its id; a later ask with
  another key is refused, so knowing an address is not enough to read that TV's logins. Answers `ready` with the
  lists assigned to it, `waiting` with its short code (shown on the TV and here), or `off`.
* `/admin`: one admin password (environment `ADMIN_PASSWORD`). Devices (add one by address before it ever calls, name
  it, switch it off, give it lists, accept a reinstalled TV's new key, reset its key) and playlists (Xtream logins
  or M3U addresses, kept once and given to as many devices as needed). An optional activation-panel section creates a
  new M3U login through the reseller API and can assign it to a TV in the same step; the API key stays on the server.
* Apps: APKs uploaded on the admin page (or by a release script, `POST /v1/release` with RELEASE_TOKEN) are served
  at `/apk/<sha256>.apk`. The newest TCTV (package TCTV_PACKAGE) is offered to every TV not held back, as `update`;
  other apps are installed on the TVs they are ticked for, as `apps`. The TV checks the file's SHA-256, its package and
  version, and for its own update that it is signed like itself.
* Launcher: a TV can be its own home screen (`launcher`: on, which apps show as tiles, and "only these apps").
* `GET /health`.

Settings (environment): ADMIN_PASSWORD (required for the admin page), STATE_DIR (default /data: the database, the
cookie secret and the APKs), TRUST_PROXY (default 1: the client address is the last hop in X-Forwarded-For, as behind
Traefik), MAX_WAITING (default 200 unknown devices before new ones are turned away), RELEASE_TOKEN (optional: lets a
release script upload an APK), TCTV_PACKAGE (default me.dlewis.tctv), PUBLIC_URL (this server's https address, for
download links; default: the address the TV asked), PANEL_API_URL (optional: the panel's HTTPS API address),
PANEL_API_KEY (the reseller API key; enables creating an M3U login on the admin page), PANEL_SUB (default 12),
PANEL_PACK (default all), PANEL_NOTE (optional note for newly created panel logins).

Nothing here logs a login, a password, a list address or a device key. Device ids are logged by their short code.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import sqlite3
import struct
import threading
import time
import zipfile
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import quote

import panel as panel_api  # the server runs from this directory; tests add it to sys.path
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

VERSION = "1.0"
log = logging.getLogger("provision")

SKEW_S = 600
SESSION_S = 12 * 3600
READY_CHECK_S = 6 * 3600
WAITING_CHECK_S = 30
OFF_CHECK_S = 6 * 3600
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


# ---------------------------------------------------------------- ids and codes (same rules as Provision.kt)

def normalize_mac(raw: str | None) -> str | None:
    """`aa:bb:cc:dd:ee:ff` from any common way of writing it; None for a made-up or broken address."""
    if not raw:
        return None
    raw = raw.strip()
    hexpart = "".join(ch for ch in raw.lower() if ch in "0123456789abcdef")
    seps = sum(raw.count(s) for s in ":-.")
    if len(hexpart) != 12 or len(raw) != 12 + seps:
        return None
    if hexpart in ("020000000000", "000000000000", "ffffffffffff"):
        return None
    return ":".join(hexpart[i:i + 2] for i in range(0, 12, 2))


def normalize_device_id(raw: str | None) -> str | None:
    """`mac:..` or `aid:<hex>` as the TV sends it; a bare address typed on the admin page becomes `mac:..`."""
    if not raw:
        return None
    raw = raw.strip()
    low = raw.lower()
    if low.startswith("mac:"):
        mac = normalize_mac(raw[4:])
        return f"mac:{mac}" if mac else None
    if low.startswith("aid:"):
        aid = "".join(ch for ch in low[4:] if ch in "0123456789abcdef")
        return f"aid:{aid}" if 8 <= len(aid) <= 64 and len(aid) == len(low[4:]) else None
    mac = normalize_mac(raw)
    return f"mac:{mac}" if mac else None


def code_for(device_id: str) -> str:
    h = hashlib.sha256(f"tctv-code:{device_id}".encode()).digest()
    v = int.from_bytes(h[:4], "big") >> 2
    s = "".join(CROCKFORD[(v >> (25 - 5 * i)) & 31] for i in range(6))
    return f"{s[:3]}-{s[3:]}"


def proof(device_id: str, ts: int) -> str:
    return f"tctv-provision:{device_id}:{ts}"


def verify(public_key_b64: str, text: str, signature_b64: str) -> bool:
    try:
        key = serialization.load_der_public_key(base64.b64decode(public_key_b64, validate=True))
        if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != "secp256r1":
            return False
        key.verify(base64.b64decode(signature_b64, validate=True), text.encode(), ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def key_print(public_key_b64: str | None) -> str:
    if not public_key_b64:
        return ""
    return hashlib.sha256(public_key_b64.encode()).hexdigest()[:12]


# ---------------------------------------------------------------- APK manifest (binary XML) reader

MAX_APK = 300 * 1024 * 1024
_RES_VERSION_CODE = 0x0101021B
_RES_VERSION_NAME = 0x0101021C
_TYPE_STRING = 0x03
_TYPE_INT_DEC = 0x10
_TYPE_INT_HEX = 0x11


def _string_pool(data: bytes, at: int) -> list[str]:
    _, header, _, count, _, flags, start, _ = struct.unpack_from("<HHIIIIII", data, at)
    utf8 = bool(flags & 0x100)
    out = []
    for i in range(count):
        (off,) = struct.unpack_from("<I", data, at + header + 4 * i)
        p = at + start + off
        if utf8:
            n = data[p]
            p += 2 if n & 0x80 else 1
            n = data[p]
            if n & 0x80:
                n = ((n & 0x7F) << 8) | data[p + 1]
                p += 1
            p += 1
            out.append(data[p:p + n].decode("utf-8", "replace"))
        else:
            (n,) = struct.unpack_from("<H", data, p)
            if n & 0x8000:
                (lo,) = struct.unpack_from("<H", data, p + 2)
                n = ((n & 0x7FFF) << 16) | lo
                p += 2
            p += 2
            out.append(data[p:p + 2 * n].decode("utf-16-le", "replace"))
    return out


def manifest_info(axml: bytes) -> tuple[str, int, str] | None:
    """(package, versionCode, versionName) from a compiled AndroidManifest.xml, or None when it can't be read."""
    try:
        if struct.unpack_from("<H", axml, 0)[0] != 0x0003:
            return None
        strings: list[str] = []
        res_ids: list[int] = []
        at = struct.unpack_from("<H", axml, 2)[0]
        while at + 8 <= len(axml):
            kind, header, size = struct.unpack_from("<HHI", axml, at)
            if size < 8:
                return None
            if kind == 0x0001:
                strings = _string_pool(axml, at)
            elif kind == 0x0180:
                res_ids = list(struct.unpack_from(f"<{(size - header) // 4}I", axml, at + header))
            elif kind == 0x0102:
                _, _, _, name, a_start, a_size, a_count = struct.unpack_from("<IIIIHHH", axml, at + 8)
                if strings[name] == "manifest":
                    pkg, code, vname = "", -1, ""
                    for i in range(a_count):
                        a = at + 16 + a_start + i * a_size
                        _, a_name, raw, _, _, dtype, value = struct.unpack_from("<IIIHBBI", axml, a)
                        label = strings[a_name] if a_name < len(strings) else ""
                        rid = res_ids[a_name] if a_name < len(res_ids) else 0
                        text = strings[raw] if raw != 0xFFFFFFFF and raw < len(strings) else (
                            strings[value] if dtype == _TYPE_STRING and value < len(strings) else "")
                        if label == "package":
                            pkg = text
                        elif label == "versionCode" or rid == _RES_VERSION_CODE:
                            code = value if dtype in (_TYPE_INT_DEC, _TYPE_INT_HEX) else int(text or -1)
                        elif label == "versionName" or rid == _RES_VERSION_NAME:
                            vname = text
                    return (pkg, code, vname) if pkg and code > 0 else None
            at += size
    except (struct.error, IndexError, ValueError, UnicodeDecodeError):
        return None
    return None


def apk_info(path: Path) -> tuple[str, int, str] | None:
    try:
        with zipfile.ZipFile(path) as z:
            return manifest_info(z.read("AndroidManifest.xml"))
    except (zipfile.BadZipFile, KeyError, OSError):
        return None


def valid_package(p: str) -> bool:
    parts = p.split(".")
    return len(p) <= 200 and len(parts) >= 2 and all(
        x and x[0].isascii() and x[0].isalpha() and all(c.isascii() and (c.isalnum() or c == "_") for c in x)
        for x in parts)


def installed_of(raw: Any) -> list[dict[str, Any]]:
    """The apps a TV says it has: [{package, label, version_code?}], checked and capped."""
    out: list[dict[str, Any]] = []
    for a in raw if isinstance(raw, list) else []:
        if not isinstance(a, dict) or not valid_package(str(a.get("package") or "")):
            continue
        item: dict[str, Any] = {"package": str(a["package"]), "label": str(a.get("label") or "")[:60]}
        if isinstance(a.get("version_code"), int):
            item["version_code"] = a["version_code"]
        out.append(item)
        if len(out) >= 200:
            break
    return out


# ---------------------------------------------------------------- storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
  id INTEGER PRIMARY KEY,
  device_id TEXT UNIQUE NOT NULL,
  label TEXT NOT NULL DEFAULT '',
  public_key TEXT,
  enabled INTEGER NOT NULL DEFAULT 1,
  name TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  app_version TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL,
  last_seen REAL,
  added_by_admin INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS playlists (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  type TEXT NOT NULL,
  server TEXT NOT NULL DEFAULT '',
  username TEXT NOT NULL DEFAULT '',
  password TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL DEFAULT '',
  servers TEXT NOT NULL DEFAULT '[]',
  epg_url TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS device_playlists (
  device INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
  playlist INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
  main INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (device, playlist)
);
CREATE TABLE IF NOT EXISTS apks (
  id INTEGER PRIMARY KEY,
  package TEXT NOT NULL,
  name TEXT NOT NULL,
  version_code INTEGER NOT NULL,
  version_name TEXT NOT NULL DEFAULT '',
  sha256 TEXT UNIQUE NOT NULL,
  size INTEGER NOT NULL,
  created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS device_apps (
  device INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
  package TEXT NOT NULL,
  PRIMARY KEY (device, package)
);
"""

# Columns added after the first release; added to an older database on start.
DEVICE_COLUMNS = {
    "version_code": "INTEGER",
    "installed": "TEXT NOT NULL DEFAULT '[]'",
    "launcher_on": "INTEGER NOT NULL DEFAULT 0",
    "launcher_guard": "INTEGER NOT NULL DEFAULT 0",
    "launcher_apps": "TEXT NOT NULL DEFAULT ''",
    "hold_updates": "INTEGER NOT NULL DEFAULT 0",
    "pending_key": "TEXT",
    "pending_seen": "REAL",
    "pending_model": "TEXT NOT NULL DEFAULT ''",
    "reported_mac": "TEXT",
}


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.db.execute("PRAGMA foreign_keys = ON")
            self.db.executescript(SCHEMA)
            have = {r[1] for r in self.db.execute("PRAGMA table_info(devices)")}
            for col, decl in DEVICE_COLUMNS.items():
                if col not in have:
                    self.db.execute(f"ALTER TABLE devices ADD COLUMN {col} {decl}")
            self.db.commit()

    def q(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self.lock:
            return list(self.db.execute(sql, args).fetchall())

    def x(self, sql: str, args: tuple[Any, ...] = ()) -> int:
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur.lastrowid or 0

    def device(self, device_id: str) -> sqlite3.Row | None:
        rows = self.q("SELECT * FROM devices WHERE device_id = ?", (device_id,))
        return rows[0] if rows else None

    def newest_apk(self, package: str) -> sqlite3.Row | None:
        rows = self.q("SELECT * FROM apks WHERE package = ? ORDER BY version_code DESC, id DESC LIMIT 1", (package,))
        return rows[0] if rows else None

    def lists_for(self, device: int) -> list[sqlite3.Row]:
        return self.q(
            "SELECT p.*, dp.main FROM device_playlists dp JOIN playlists p ON p.id = dp.playlist "
            "WHERE dp.device = ? ORDER BY dp.main DESC, p.name", (device,))


# ---------------------------------------------------------------- small helpers

class Limiter:
    """At most `n` hits per `per` seconds for one key (a client address)."""

    def __init__(self, n: int, per: float):
        self.n, self.per = n, per
        self.hits: dict[str, deque[float]] = {}
        self.lock = threading.Lock()

    def ok(self, key: str) -> bool:
        now = time.monotonic()
        with self.lock:
            if len(self.hits) > 10_000:
                self.hits.clear()
            d = self.hits.setdefault(key, deque())
            while d and now - d[0] > self.per:
                d.popleft()
            if len(d) >= self.n:
                return False
            d.append(now)
            return True


def client_ip(request: Request, trust_proxy: bool) -> str:
    if trust_proxy:
        fwd = request.headers.get("x-forwarded-for", "")
        last = fwd.split(",")[-1].strip() if fwd else ""
        if last:
            return last
    return request.client.host if request.client else "?"


def good_url(u: str) -> bool:
    return u.startswith("http://") or u.startswith("https://")


def e(s: Any) -> str:
    return html.escape("" if s is None else str(s), quote=True)


def ago(t: float | None) -> str:
    if not t:
        return "never"
    s = int(time.time() - t)
    if s < 90:
        return "just now"
    if s < 5400:
        return f"{s // 60} min ago"
    if s < 172800:
        return f"{s // 3600} h ago"
    return f"{s // 86400} days ago"


# ---------------------------------------------------------------- the app

def create_app(state_dir: Path | None = None, admin_password: str | None = None, trust_proxy: bool | None = None,
               max_waiting: int | None = None, release_token: str | None = None,
               panel_api_url: str | None = None, panel_api_key: str | None = None) -> FastAPI:
    state = state_dir or Path(os.environ.get("STATE_DIR", "/data"))
    release = release_token if release_token is not None else os.environ.get("RELEASE_TOKEN", "")
    tctv_package = os.environ.get("TCTV_PACKAGE", "me.dlewis.tctv")
    public_url = os.environ.get("PUBLIC_URL", "").rstrip("/")
    panel_url = panel_api_url if panel_api_url is not None else os.environ.get("PANEL_API_URL", "")
    panel_key = panel_api_key if panel_api_key is not None else os.environ.get("PANEL_API_KEY", "")
    panel_sub = os.environ.get("PANEL_SUB", "12")
    if panel_sub not in panel_api.SUBSCRIPTIONS:
        panel_sub = "12"
    panel_pack = os.environ.get("PANEL_PACK", "all").strip() or "all"
    panel_note = os.environ.get("PANEL_NOTE", "")
    apk_dir = state / "apks"
    apk_dir.mkdir(parents=True, exist_ok=True)
    password = admin_password if admin_password is not None else os.environ.get("ADMIN_PASSWORD", "")
    proxy = trust_proxy if trust_proxy is not None else os.environ.get("TRUST_PROXY", "1") != "0"
    waiting_cap = max_waiting if max_waiting is not None else int(os.environ.get("MAX_WAITING", "200"))
    store = Store(state / "provision.db")
    secret_file = state / "cookie.secret"
    if not secret_file.exists():
        secret_file.write_bytes(secrets.token_bytes(32))
        secret_file.chmod(0o600)
    cookie_secret = secret_file.read_bytes()
    device_limit = Limiter(30, 60)
    login_limit = Limiter(5, 300)
    seen_sigs: dict[str, float] = {}
    seen_lock = threading.Lock()

    app = FastAPI(title="TCTV provisioning", version=VERSION, docs_url=None, redoc_url=None, openapi_url=None)

    def answer(status: int, body: dict[str, Any]) -> JSONResponse:
        return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})

    def base_url(request: Request) -> str:
        if public_url:
            return public_url
        host = request.headers.get("x-forwarded-host") if proxy else None
        if host:
            return f"{request.headers.get('x-forwarded-proto', 'https').split(',')[0].strip()}://{host.split(',')[0].strip()}"
        return str(request.base_url).rstrip("/")

    def apk_json(a: sqlite3.Row, base: str) -> dict[str, Any]:
        return {"package": a["package"], "name": a["name"], "version_code": a["version_code"],
                "version_name": a["version_name"], "url": f"{base}/apk/{a['sha256']}.apk", "sha256": a["sha256"]}

    async def save_apk(upload: UploadFile, name: str = "") -> tuple[sqlite3.Row | None, str]:
        """Stores an uploaded APK under its SHA-256. (row, "") or (None, why not)."""
        tmp = apk_dir / f".upload-{secrets.token_hex(8)}"
        h = hashlib.sha256()
        size = 0
        try:
            with tmp.open("wb") as f:
                while chunk := await upload.read(1 << 20):
                    size += len(chunk)
                    if size > MAX_APK:
                        return None, "That file is too big (300 MB at most)."
                    h.update(chunk)
                    f.write(chunk)
            info = apk_info(tmp)
            if info is None:
                return None, "That is not an Android app (APK) this server can read."
            pkg, code, vname = info
            if not valid_package(pkg):
                return None, "The app's package name looks wrong."
            sha = h.hexdigest()
            dest = apk_dir / f"{sha}.apk"
            if not store.q("SELECT 1 FROM apks WHERE sha256 = ?", (sha,)):
                tmp.replace(dest)
                label = name.strip()[:80] or ("TCTV" if pkg == tctv_package else pkg)
                store.x("INSERT INTO apks (package, name, version_code, version_name, sha256, size, created) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)", (pkg, label, code, vname[:40], sha, size, time.time()))
            log.info("apk %s %d stored", pkg, code)
            return store.q("SELECT * FROM apks WHERE sha256 = ?", (sha,))[0], ""
        finally:
            tmp.unlink(missing_ok=True)

    # ------------------------------------------------------------ device

    @app.get("/apk/{name}")
    def apk_file(name: str) -> Response:
        sha = name.removesuffix(".apk")
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            return Response(status_code=404)
        path = apk_dir / f"{sha}.apk"
        if not path.is_file() or not store.q("SELECT 1 FROM apks WHERE sha256 = ?", (sha,)):
            return Response(status_code=404)
        return FileResponse(path, media_type="application/vnd.android.package-archive",
                            headers={"Cache-Control": "public, max-age=31536000, immutable"})

    @app.post("/v1/release")
    async def release_upload(request: Request, file: UploadFile, name: str = Form("")) -> JSONResponse:
        """A release script's upload: `Authorization: Bearer <RELEASE_TOKEN>`, multipart field `file`."""
        auth = request.headers.get("authorization", "")
        if not release or not hmac.compare_digest(auth.encode(), f"Bearer {release}".encode()):
            return answer(401, {"ok": False, "message": "Release uploads need RELEASE_TOKEN."})
        row, why = await save_apk(file, name)
        if row is None:
            return answer(400, {"ok": False, "message": why})
        return answer(200, {"ok": True, "package": row["package"], "version_code": row["version_code"],
                            "sha256": row["sha256"]})

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "version": VERSION}

    @app.post("/v1/device")
    async def device(request: Request) -> JSONResponse:
        ip = client_ip(request, proxy)
        if not device_limit.ok(ip):
            return answer(429, {"status": "busy", "message": "Too many tries. Try again in a minute."})
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return answer(400, {"status": "bad", "message": "The TV sent a request this server can't read."})
        device_id = normalize_device_id(str(body.get("device_id") or ""))
        key = str(body.get("public_key") or "")
        sig = str(body.get("signature") or "")
        try:
            ts = int(body.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0
        if not device_id or not key or not sig or len(key) > 400 or len(sig) > 200:
            return answer(400, {"status": "bad", "message": "The TV sent a request this server can't read."})
        now = time.time()
        if abs(now - ts) > SKEW_S:
            return answer(400, {"status": "bad",
                                "message": "This TV's clock is off. Check the date and time in its settings."})
        if not verify(key, proof(device_id, ts), sig):
            return answer(400, {"status": "bad", "message": "The TV's signature did not check out."})
        with seen_lock:
            for s, t in list(seen_sigs.items()):
                if now - t > 2 * SKEW_S:
                    del seen_sigs[s]
            if sig in seen_sigs:
                return answer(400, {"status": "bad", "message": "This request was already used."})
            seen_sigs[sig] = now
        code = code_for(device_id)
        info = (str(body.get("name") or "")[:80], str(body.get("model") or "")[:80],
                str(body.get("app_version") or "")[:40])
        row = store.device(device_id)
        if row is None:
            waiting = store.q("SELECT COUNT(*) AS n FROM devices WHERE public_key IS NOT NULL AND id NOT IN "
                              "(SELECT device FROM device_playlists)")[0]["n"]
            if waiting >= waiting_cap:
                log.warning("device %s turned away: %d waiting", code, waiting)
                return answer(429, {"status": "busy", "code": code, "message": "This server is full. Try again later."})
            store.x("INSERT INTO devices (device_id, public_key, name, model, app_version, created, last_seen) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)", (device_id, key, *info, now, now))
            log.info("device %s new, waiting", code)
            row = store.device(device_id)
            assert row is not None
        elif row["public_key"] is None:
            store.x("UPDATE devices SET public_key = ? WHERE id = ?", (key, row["id"]))
            log.info("device %s key bound", code)
        elif not hmac.compare_digest(row["public_key"], key):
            # A reinstall or "clear data" makes a new key for the same id. The old key keeps the lists; the new one
            # waits until an admin accepts it on the page (knowing a TV's address is still not enough for its logins).
            store.x("UPDATE devices SET pending_key = ?, pending_seen = ?, pending_model = ? WHERE id = ?",
                    (key, now, info[1], row["id"]))
            log.info("device %s new key waiting for approval", code)
            return answer(200, {"status": "waiting", "code": code, "label": row["label"] or None,
                                "check_after_s": WAITING_CHECK_S,
                                "message": f"TCTV was installed again on this TV. Give the code {code} to whoever "
                                           "gave you the app so they can approve it."})
        try:
            version_code = int(body.get("version_code") or 0) or None
        except (TypeError, ValueError):
            version_code = None
        installed = installed_of(body.get("installed"))
        # A modern Android hides its card address and signs with aid:...; the TV may still report a MAC it can
        # read, but that is metadata only. It never chooses the id, proves ownership, or selects another device.
        raw_mac = body.get("mac")
        reported_mac = normalize_mac(raw_mac if isinstance(raw_mac, str) else None) or row["reported_mac"]
        store.x("UPDATE devices SET name = ?, model = ?, app_version = ?, last_seen = ?, version_code = ?, "
                "installed = ?, reported_mac = ? WHERE id = ?",
                (*info, now, version_code, json.dumps(installed), reported_mac, row["id"]))
        row = store.device(device_id)
        assert row is not None
        label = row["label"] or None
        if not row["enabled"]:
            log.info("device %s off", code)
            return answer(200, {"status": "off", "code": code, "label": label, "check_after_s": OFF_CHECK_S,
                                "message": "This TV was switched off. Ask whoever set it up."})
        base = base_url(request)
        extra: dict[str, Any] = {}
        newest = store.newest_apk(tctv_package)
        if newest and not row["hold_updates"] and newest["version_code"] > (version_code or 0):
            extra["update"] = apk_json(newest, base)
        lists = store.lists_for(row["id"])
        apps = [a for a in (store.newest_apk(r["package"]) for r in store.q(
            "SELECT package FROM device_apps WHERE device = ? ORDER BY package", (row["id"],))) if a]
        if apps:
            extra["apps"] = [apk_json(a, base) for a in apps]
        extra["launcher"] = {"on": bool(row["launcher_on"]), "guard": bool(row["launcher_guard"]),
                             "apps": [a for a in row["launcher_apps"].split("\n") if valid_package(a)]}
        if not lists and not apps and not row["launcher_on"]:
            extra.pop("apps", None)
            extra.pop("launcher", None)
            return answer(200, {"status": "waiting", "code": code, "label": label, "check_after_s": WAITING_CHECK_S,
                                "message": f"Give the code {code} to whoever gave you the app.",
                                **extra})
        out = []
        epg = ""
        for p in lists:
            item: dict[str, Any] = {"type": p["type"], "name": p["name"], "main": bool(p["main"])}
            if p["type"] == "xtream":
                item.update(server=p["server"], username=p["username"], password=p["password"])
                servers = json.loads(p["servers"] or "[]")
                if servers:
                    item["servers"] = [p["server"], *[s for s in servers if s != p["server"]]]
            else:
                item["url"] = p["url"]
            if p["epg_url"] and (not epg or p["main"]):
                epg = p["epg_url"]
            out.append(item)
        if out and not any(i["main"] for i in out):
            out[0]["main"] = True
        log.info("device %s ready, %d lists, %d apps", code, len(out), len(apps))
        body_out: dict[str, Any] = {"status": "ready", "code": code, "label": label, "playlists": out,
                                    "check_after_s": READY_CHECK_S, **extra}
        if epg:
            body_out["epg_url"] = epg
        return answer(200, body_out)

    # ------------------------------------------------------------ admin sign-in

    def session_token(issued: int) -> str:
        mac = hmac.new(cookie_secret, f"admin:{issued}".encode(), hashlib.sha256).hexdigest()
        return f"{issued}.{mac}"

    def signed_in(request: Request) -> bool:
        tok = request.cookies.get("tctv_admin", "")
        issued, _, mac = tok.partition(".")
        if not issued.isdigit() or not mac:
            return False
        if time.time() - int(issued) > SESSION_S:
            return False
        return hmac.compare_digest(session_token(int(issued)), tok)

    def csrf(request: Request) -> str:
        tok = request.cookies.get("tctv_admin", "")
        return hmac.new(cookie_secret, f"csrf:{tok}".encode(), hashlib.sha256).hexdigest()[:32]

    def admin_ok(request: Request, token: str) -> bool:
        return signed_in(request) and hmac.compare_digest(csrf(request), token or "")

    def page(title: str, body: str) -> HTMLResponse:
        return HTMLResponse(
            f"<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>{e(title)}</title><style>{CSS}</style></head><body><main>{body}</main></body></html>",
            headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                     "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'"})

    def back(msg: str = "", anchor: str = "") -> RedirectResponse:
        url = "/admin" + (f"?m={quote(msg)}" if msg else "")
        return RedirectResponse(url + (f"#{quote(anchor)}" if anchor else ""), status_code=303)

    @app.get("/")
    def root() -> RedirectResponse:
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/login")
    def login(request: Request, password_in: str = Form("", alias="password")) -> Response:
        if not password:
            return page("TCTV", "<h1>TCTV provisioning</h1><p>Set ADMIN_PASSWORD on the server to use this page.</p>")
        if not login_limit.ok(client_ip(request, proxy)):
            return page("TCTV", "<h1>Too many tries</h1><p>Wait five minutes and try again.</p>")
        if not hmac.compare_digest(password_in.encode(), password.encode()):
            log.warning("admin sign-in refused")
            return page("TCTV", LOGIN.replace("{m}", "<p class=bad>That password is not right.</p>"))
        resp = RedirectResponse("/admin", status_code=303)
        resp.set_cookie("tctv_admin", session_token(int(time.time())), max_age=SESSION_S, httponly=True,
                        secure=request.url.scheme == "https" or proxy, samesite="strict", path="/")
        return resp

    @app.post("/admin/logout")
    def logout() -> Response:
        resp = RedirectResponse("/admin", status_code=303)
        resp.delete_cookie("tctv_admin", path="/")
        return resp

    # ------------------------------------------------------------ admin pages

    @app.get("/admin")
    def admin(request: Request, m: str = "") -> Response:
        if not password:
            return page("TCTV", "<h1>TCTV provisioning</h1><p>Set ADMIN_PASSWORD on the server to use this page.</p>")
        if not signed_in(request):
            return page("TCTV", LOGIN.replace("{m}", ""))
        t = e(csrf(request))
        lists = store.q("SELECT * FROM playlists ORDER BY name")
        devices = store.q("SELECT * FROM devices ORDER BY (last_seen IS NULL), last_seen DESC, id DESC")
        shelf = [r for r in (store.newest_apk(x["package"]) for x in store.q(
            "SELECT DISTINCT package FROM apks ORDER BY package")) if r]
        sub_options = "".join(
            f"<option value={n}{' selected' if n == panel_sub else ''}>{n} month{'s' if n != '1' else ''}</option>"
            for n in panel_api.SUBSCRIPTIONS)
        assigned_count = store.q("SELECT COUNT(*) AS n FROM device_playlists")[0]["n"]
        needs_setup = 0
        for d in devices:
            if d["pending_key"]:
                needs_setup += 1
            elif d["public_key"] and d["enabled"]:
                has_setup = (store.q("SELECT 1 FROM device_playlists WHERE device = ?", (d["id"],)) or
                             store.q("SELECT 1 FROM device_apps WHERE device = ?", (d["id"],)) or
                             d["launcher_on"])
                if not has_setup:
                    needs_setup += 1

        def playlist_form(p=None, device_id: int = 0, main_on: bool = False) -> str:
            """One playlist editor; a device_id makes it a create-and-assign action for that TV."""
            pid = p["id"] if p else "new"
            action = f"/admin/playlist/{pid}"
            kind = p["type"] if p else "xtream"
            name = e(p["name"] if p else "")
            server = e(p["server"] if p else "")
            username = e(p["username"] if p else "")
            servers = e("\n".join(json.loads(p["servers"] or "[]")) if p else "")
            epg_url = e(p["epg_url"] if p else "")
            password_hint = "saved" if p and p["password"] else "Provider password"
            url_hint = "saved" if p and p["url"] else "https://…/get.php?…"
            target = f"<input type=hidden name=device value={int(device_id)}>" if device_id else ""
            main_choice = (f"<label class=check><input type=checkbox name=main value=1"
                           f"{' checked' if main_on else ''}> Make this the main playlist on this TV</label>"
                           if device_id else "")
            submit = "Add to this TV" if device_id else ("Add playlist" if not p else "Save changes")
            return (
                f"<form method=post action={action} class=stack><input type=hidden name=t value={t}>{target}"
                f"<div class=form-grid><label>Playlist name <input name=name required value='{name}' "
                f"placeholder='Living room, Den, Kids'></label>"
                f"<label>Playlist kind <select name=type><option value=xtream"
                f"{' selected' if kind == 'xtream' else ''}>Xtream login</option>"
                f"<option value=m3u{' selected' if kind == 'm3u' else ''}>M3U address</option></select></label></div>"
                f"<fieldset><legend>Xtream login</legend><div class=form-grid three>"
                f"<label>Server <input name=server placeholder='http://provider.example:8080' value='{server}'></label>"
                f"<label>Username <input name=username autocomplete=off value='{username}'></label>"
                f"<label>Password <input name=password type=password autocomplete=new-password "
                f"placeholder='{password_hint}'></label></div>"
                f"<label>Backup servers <span class=muted>(one per line, optional)</span>"
                f"<textarea name=servers rows=2 placeholder='http://backup.example:8080'>{servers}</textarea></label></fieldset>"
                f"<fieldset><legend>M3U address</legend>"
                f"<label>Playlist address <input name=url type=password autocomplete=off "
                f"placeholder='{url_hint}'></label>"
                f"<p class=hint>The address is stored like a password and is never shown again.</p></fieldset>"
                f"<label>Guide (XMLTV) <span class=muted>(optional)</span>"
                f"<input name=epg_url value='{epg_url}' placeholder='https://…/guide.xml'></label>"
                f"{main_choice}<div class=form-actions><button>{submit}</button>"
                f"<span class=hint>Passwords are kept when you leave a saved password blank.</span></div></form>")

        def panel_form(d, state: str, has_lists: bool) -> str:
            if not panel_url or not panel_key:
                return ""
            adopt = ("<label class=check><input type=checkbox name=adopt value=1> "
                     "Adopt the waiting TV and give it this first login</label>" if state == "waiting" else "")
            main = " checked" if not has_lists else ""
            return (
                f"<details class=add-box><summary>Pull an Activation Panel login for this TV</summary>"
                f"<p class=hint>This creates a <b>new</b> paid M3U login and assigns it to this TV. "
                f"It can use panel credit. The panel API key stays on this server.</p>"
                f"<form method=post action=/admin/panel/new class=stack><input type=hidden name=t value={t}>"
                f"<input type=hidden name=device value={d['id']}>"
                f"<div class=form-grid three><label>Playlist name <input name=name maxlength=80 "
                f"placeholder='Panel {code_for(d['device_id'])}'></label>"
                f"<label>Subscription <select name=sub>{sub_options}</select></label>"
                f"<label>Package <input name=pack value='{e(panel_pack)}' maxlength=40 "
                f"title='Package id, or all'></label></div>"
                f"<label>Panel note <span class=muted>(optional)</span>"
                f"<input name=note value='{e(panel_note)}' maxlength=80></label>"
                f"<label class=check><input type=checkbox name=main value=1{main}> Make this the main playlist</label>"
                f"{adopt}<div class=form-actions><button>Pull new login</button>"
                f"<span class=hint>Nothing is requested until you press this button.</span></div></form></details>")

        out = [
            ("<header class=topbar><a class=brand href=/admin><span class=brand-mark>T</span>"
             "<span>TCTV <small>Admin</small></span></a>"
             "<form method=post action=/admin/logout><button class='button quiet'>Sign out</button></form></header>"),
            ("<nav class=nav aria-label='Admin sections'><a href=#overview>Overview</a>"
             "<a href=#tvs>TVs</a><a href=#add-tv>Add a TV</a><a href=#apps>Apps</a>"
             "<a href=#playlists>Playlists</a><a href=#panel>Panel</a></nav>")]
        if m:
            out.append(f"<p class=note role=status>{e(m)}</p>")
        out.append(
            "<section class=hero id=overview><div><p class=eyebrow>Provisioning</p>"
            "<h1>Every TV, set up in one place.</h1>"
            "<p>Add a TV, choose its apps, and give it playlists. Each TV has its own assignments; "
            "nothing is sent until you save it.</p></div>"
            "<a class='button primary hero-action' href=#add-tv>Add a TV</a></section>")
        out.append(
            f"<section class=stats aria-label=Overview><a class=stat href=#tvs><strong>{len(devices)}</strong>"
            f"<span>TV{'s' if len(devices) != 1 else ''}</span></a>"
            f"<a class=stat href=#tvs><strong>{needs_setup}</strong><span>Need setup</span></a>"
            f"<a class=stat href=#playlists><strong>{len(lists)}</strong><span>Saved playlists</span></a>"
            f"<a class=stat href=#apps><strong>{len(shelf)}</strong><span>Apps</span></a>"
            f"<span class=stat><strong>{assigned_count}</strong><span>TV playlist assignments</span></span></section>")
        out.append(
            "<section class=panel id=add-tv><div class=section-heading><div><p class=eyebrow>Get started</p>"
            "<h2>Add a TV</h2></div><span class=soft-badge>Discovery is automatic</span></div>"
            "<div class=steps><div><b>1</b><span><strong>Open TCTV</strong>"
            "<small>Launch it on the TV.</small></span></div>"
            "<div><b>2</b><span><strong>Find its code</strong>"
            "<small>Match the code on the TV to the card below.</small></span></div>"
            "<div><b>3</b><span><strong>Adopt &amp; configure</strong>"
            "<small>Add playlists and apps, then save.</small></span></div></div>"
            "<details class=manual><summary>Add a TV by its network address instead</summary>"
            "<form method=post action=/admin/device/new class=inline-form>"
            f"<input type=hidden name=t value={t}>"
            "<label>Network address <input name=device_id placeholder='AA:BB:CC:DD:EE:FF' required></label>"
            "<label>TV name <input name=label placeholder='Den, Grandma, Bedroom'></label>"
            "<button>Add TV</button></form>"
            "<p class=hint>This is only a fallback. Most TVs hide their address; opening TCTV is the easiest way.</p>"
            "</details></section>")
        out.append(
            "<section id=tvs><div class=section-heading><div><p class=eyebrow>Your screens</p>"
            "<h2>TVs</h2></div><span class=muted>Open a TV to configure everything it receives.</span></div>")
        if not devices:
            out.append("<div class=empty><strong>No TVs yet.</strong>"
                       "<span>Open TCTV on a TV and it will appear here.</span></div>")
        for d in devices:
            given = {r["playlist"]: r["main"] for r in store.q(
                "SELECT playlist, main FROM device_playlists WHERE device = ?", (d["id"],))}
            seen = "waiting" if d["public_key"] else "not seen"
            wants = {r["package"] for r in store.q("SELECT package FROM device_apps WHERE device = ?", (d["id"],))}
            state = "off" if not d["enabled"] else ("ready" if given or wants or d["launcher_on"] else seen)
            if d["pending_key"]:
                state = "new key"
            state_class = state.replace(" ", "")
            has = {a["package"]: a for a in json.loads(d["installed"] or "[]")}
            tiles_on = [a for a in d["launcher_apps"].split("\n") if a]
            installs = "".join(
                f"<label class=check><input type=checkbox name=install value='{e(a['package'])}'"
                f"{' checked' if a['package'] in wants else ''}> <span>{e(a['name'])} "
                f"<small>{e(a['version_name'])}{' · on the TV' if a['package'] in has else ''}</small></span></label>"
                for a in shelf if a["package"] != tctv_package) or "<span class=muted>Upload an app below first.</span>"
            tile_names = {**{a["package"]: a["name"] for a in shelf}, **{p: a["label"] for p, a in has.items()}}
            tiles = "".join(
                f"<label class=check><input type=checkbox name=tile value='{e(pkg)}'"
                f"{' checked' if pkg in tiles_on else ''}> <span>{e(label or pkg)}</span></label>"
                for pkg, label in sorted(tile_names.items(), key=lambda kv: (kv[0] not in tiles_on, kv[1].lower()))
                if pkg != tctv_package) or "<span class=muted>The TV lists its apps the next time it asks.</span>"
            tv_version = f"TCTV {d['version_code']}" if d["version_code"] else ""
            mac = (d["device_id"][4:].upper() if d["device_id"].startswith("mac:")
                   else d["reported_mac"].upper() if d["reported_mac"] else "address hidden by the TV")
            tv_name = d["label"] or d["name"] or "Unnamed TV"
            assigned_rows = "".join(
                f"<li><span><strong>{e(p['name'])}</strong><small>{e(p['type'])}"
                f"{' · main playlist' if given.get(p['id']) else ''}</small></span>"
                f"<a href=#playlist-{p['id']}>Edit</a></li>"
                for p in lists if p["id"] in given)
            if not assigned_rows:
                assigned_rows = "<li class=empty-row>No playlists assigned yet. Add one below.</li>"
            choices = "".join(
                f"<div class=playlist-choice><label class=check><input type=checkbox name=playlist value={p['id']}"
                f"{' checked' if p['id'] in given else ''}> <span>{e(p['name'])}"
                f"<small>{e(p['type'])}</small></span></label>"
                f"<label class=check main-choice><input type=radio name=main value={p['id']}"
                f"{' checked' if given.get(p['id']) else ''}> main</label></div>"
                for p in lists) or "<p class=hint>No saved playlists yet. Use “Add a playlist to this TV” below.</p>"
            code = code_for(d["device_id"])
            out.append(
                f"<details class=tv-card id=tv-{d['id']} open><summary>"
                f"<span class=tv-mark aria-hidden=true>TV</span><span class=tv-title>"
                f"<strong>{e(tv_name)}</strong><span class=muted>{e(d['model'] or 'Unknown model')} · "
                f"{e(d['app_version'] or 'version not reported')} · seen {ago(d['last_seen'])}</span></span>"
                f"<span class=tv-status><span class='pill {state_class}'>{state}</span>"
                f"<code>{code}</code></span></summary><div class=tv-body>"
                f"<div class=device-meta><span>{e(mac)}</span><span>{e(tv_version or 'TCTV version unknown')}</span>"
                f"<span>{len(given)} playlist{'s' if len(given) != 1 else ''} · "
                f"{len(wants)} app{'s' if len(wants) != 1 else ''}</span></div>"
                f"<form method=post action=/admin/device/{d['id']} class=stack><input type=hidden name=t value={t}>"
                f"<section class=tv-section><div class=section-heading compact><div>"
                f"<p class=eyebrow>Basics</p><h3>TV settings</h3></div></div>"
                f"<div class=form-grid><label>TV name <input name=label value='{e(d['label'])}' "
                f"placeholder='{e(d['name'] or 'Unnamed TV')}'></label>"
                f"<label class=check enabled><input type=checkbox name=enabled value=1"
                f"{' checked' if d['enabled'] else ''}> <span>TV is on"
                f"<small>Turn off to stop delivery</small></span></label></div></section>"
                f"<section class=tv-section id=tv-{d['id']}-playlists><div class=section-heading compact><div>"
                f"<p class=eyebrow>TV-specific</p><h3>Playlists for this TV</h3></div>"
                f"<span class=soft-badge>per TV</span></div>"
                f"<p class=hint>These assignments belong to <strong>{e(tv_name)}</strong> only. "
                f"They are <strong>per TV, not shared with Home</strong>.</p>"
                f"<ul class=assigned-list>{assigned_rows}</ul>"
                f"<details class=chooser><summary>Assign from saved playlists ({len(lists)})</summary>"
                f"<p class=hint>Tick a saved playlist to assign it to this TV. Changes apply when you save this TV.</p>"
                f"{choices}</details></section>"
                f"<section class=tv-section><div class=section-heading compact><div>"
                f"<p class=eyebrow>Applications</p><h3>Install these apps</h3></div></div>"
                f"<p class=hint>The TV asks the person using it to confirm each install.</p>"
                f"<div class=choice-grid>{installs}</div></section>"
                f"<section class=tv-section><div class=section-heading compact><div>"
                f"<p class=eyebrow>Home screen</p><h3>Launcher</h3></div></div>"
                f"<label class=check><input type=checkbox name=launcher_on value=1"
                f"{' checked' if d['launcher_on'] else ''}> <span>TCTV is this TV's home screen</span></label>"
                f"<label class=check><input type=checkbox name=launcher_guard value=1"
                f"{' checked' if d['launcher_guard'] else ''}> <span>Only show the apps ticked below</span></label>"
                f"<details class=chooser><summary>Choose launcher tiles</summary>"
                f"<p class=hint>None ticked means every app. TCTV itself is not a tile.</p>"
                f"<div class=choice-grid>{tiles}</div></details></section>"
                f"<section class=tv-section><label class=check><input type=checkbox name=hold_updates value=1"
                f"{' checked' if d['hold_updates'] else ''}> <span>Hold TCTV updates on this TV</span></label>"
                f"<p class=hint>{e(tv_version or 'No TCTV version reported yet.')}</p></section>"
                f"<div class=savebar><button>{'Adopt &amp; save' if state == 'waiting' else 'Save changes'}</button>"
                f"<span class=hint>The TV picks this up the next time it checks in.</span></div></form>"
                f"<details class=add-box{'' if given else ' open'}><summary>Add a playlist to this TV</summary>"
                f"<p class=hint>Create a playlist for <strong>{e(tv_name)}</strong>. It starts on this TV only; "
                f"it is not added to any other TV.</p>"
                f"{playlist_form(None, device_id=d['id'], main_on=not any(given.values()))}</details>"
                + panel_form(d, state, bool(given))
                + (f"<div class=key-alert><form method=post action=/admin/device/{d['id']}/accept>"
                   f"<input type=hidden name=t value={t}><div><strong>TCTV was installed again</strong>"
                   f"<span>{e(d['pending_model'])}, {ago(d['pending_seen'])}, key "
                   f"{key_print(d['pending_key'])}. Accept it only if you expected this TV to be "
                   f"reinstalled.</span></div>"
                   f"<button>Accept new key</button></form></div>" if d["pending_key"] else "")
                + f"<div class=device-footer><span>Device key {key_print(d['public_key'])}</span>"
                f"<div class=row><form method=post action=/admin/device/{d['id']}/reset>"
                f"<input type=hidden name=t value={t}><button class='button quiet'>Reset key</button></form>"
                f"<form method=post action=/admin/device/{d['id']}/delete><input type=hidden name=t value={t}>"
                f"<button class='button danger'>Delete TV</button></form></div></div></div></details>")
        out.append("</section>")
        out.append(
            "<section class=panel id=panel><div class=section-heading><div><p class=eyebrow>Provider accounts</p>"
            "<h2>Activation panel</h2></div><span class=soft-badge>Server-side key</span></div>")
        if not panel_url or not panel_key:
            out.append("<p class=muted>Set <code>PANEL_API_URL</code> and <code>PANEL_API_KEY</code> on the server "
                       "to create panel logins from a TV. The key is never shown or sent to a TV.</p>")
        else:
            out.append("<p class=muted>Configured. Connection checks are read-only and do not use credit. "
                       "To create a login, open a TV and use "
                       "<strong>Pull an Activation Panel login for this TV</strong>. "
                       "The panel API key stays on this server.</p>"
                       f"<form method=post action=/admin/panel/check><input type=hidden name=t value={t}>"
                       "<button class='button quiet'>Check panel connection</button></form>")
        out.append("</section>")
        out.append(
            "<section class=panel id=apps><div class=section-heading><div><p class=eyebrow>Packages</p>"
            "<h2>Apps</h2></div><a class='button quiet' href=#upload-app>Upload an app</a></div>"
            f"<p class=muted>A new TCTV ({e(tctv_package)}) goes to every TV that isn't holding updates. "
            "Other apps go only to the TVs ticked in their app settings.</p>")
        if not shelf:
            out.append("<div class=empty><strong>No apps uploaded.</strong>"
                       "<span>Upload an APK to make it available to your TVs.</span></div>")
        for a in shelf:
            n = len(store.q("SELECT 1 FROM device_apps WHERE package = ?", (a["package"],)))
            who = "every TV" if a["package"] == tctv_package else f"{n} TV(s)"
            out.append(
                f"<div class=app-row><div><strong>{e(a['name'])}</strong>"
                f"<span class=muted>{e(a['package'])} · {e(a['version_name'])} ({a['version_code']}) · "
                f"{a['size'] // (1024 * 1024)} MB · {who}</span></div>"
                f"<form method=post action=/admin/apk/{a['id']}/delete><input type=hidden name=t value={t}>"
                f"<button class='button danger quiet'>Delete</button></form></div>")
        out.append(
            f"<form id=upload-app method=post action=/admin/apk enctype=multipart/form-data class=upload>"
            f"<input type=hidden name=t value={t}><div><strong>Upload an app</strong>"
            "<span class=muted>Choose an APK from this computer.</span></div>"
            "<label>APK file <input type=file name=file accept='.apk' required></label>"
            "<label>Display name <input name=name placeholder='Name (optional)'></label>"
            "<button>Upload</button></form></section>")
        out.append(
            "<section class=panel id=playlists><div class=section-heading><div><p class=eyebrow>Saved logins</p>"
            "<h2>Playlists</h2></div><span class=soft-badge>Assignment is per TV</span></div>"
            "<p class=muted>This is the saved-playlist library. Add a playlist from a TV to assign it immediately, "
            "or save one here and assign it inside that TV. Each TV has its own assignments; these are not "
            "Home-wide playlists. Passwords are never shown again.</p>")
        if not lists:
            out.append("<div class=empty><strong>No saved playlists yet.</strong>"
                       "<span>Open a TV and choose “Add a playlist to this TV”.</span></div>")
        for p in lists:
            who = [r["label"] or r["name"] or f"TV {r['id']}" for r in store.q(
                "SELECT d.id, d.label, d.name FROM devices d JOIN device_playlists dp ON dp.device = d.id "
                "WHERE dp.playlist = ? ORDER BY d.id", (p["id"],))]
            assignment = f"Assigned to {e(', '.join(who))}" if who else "Not assigned to a TV"
            out.append(
                f"<details class=playlist-item id=playlist-{p['id']}><summary><span><strong>{e(p['name'])}</strong>"
                f"<small>{e(p['type'])} · {assignment}</small></span>"
                f"<span class=soft-badge>{len(who)} TV{'s' if len(who) != 1 else ''}</span></summary>"
                f"<div class=playlist-editor>{playlist_form(p)}"
                f"<form method=post action=/admin/playlist/{p['id']}/delete>"
                f"<input type=hidden name=t value={t}><button class='button danger quiet'>"
                "Delete playlist</button></form>"
                f"</div></details>")
        out.append(
            f"<details class=playlist-item><summary><span><strong>Add a saved playlist</strong>"
            "<small>Optional: save it now, then assign it inside a TV.</small></span></summary>"
            f"<div class=playlist-editor>{playlist_form()}</div></details></section>")
        out.append("<footer>TCTV provisioning · Signed TV requests only · "
                   "Changes wait for the TV to check in.</footer>")
        return page("TCTV devices", "".join(out))
    @app.post("/admin/device/new")
    def device_new(request: Request, t: str = Form(""), device_id: str = Form(""), label: str = Form("")) -> Response:
        if not admin_ok(request, t):
            return back()
        did = normalize_device_id(device_id)
        if not did:
            return back("That address is not a network card address (six pairs like AA:BB:CC:DD:EE:FF).")
        if store.device(did):
            return back(f"{code_for(did)} is already in the list.")
        store.x("INSERT INTO devices (device_id, label, created, added_by_admin) VALUES (?, ?, ?, 1)",
                (did, label.strip()[:80], time.time()))
        return back(f"Added {code_for(did)}. Give it playlists below; it loads them the next time TCTV starts.")

    @app.post("/admin/device/{row}")
    async def device_save(request: Request, row: int) -> Response:
        form = await request.form()
        if not admin_ok(request, str(form.get("t") or "")):
            return back()
        if not store.q("SELECT 1 FROM devices WHERE id = ?", (row,)):
            return back("That TV is gone.")
        picked = {int(str(v)) for v in form.getlist("playlist") if str(v).isdigit()}
        main = str(form.get("main") or "")
        main_id = int(main) if main.isdigit() and int(main) in picked else (min(picked) if picked else None)
        store.x("UPDATE devices SET label = ?, enabled = ? WHERE id = ?",
                (str(form.get("label") or "").strip()[:80], 1 if form.get("enabled") else 0, row))
        store.x("DELETE FROM device_playlists WHERE device = ?", (row,))
        known = {r["id"] for r in store.q("SELECT id FROM playlists")}
        for pid in sorted(picked & known):
            store.x("INSERT INTO device_playlists (device, playlist, main) VALUES (?, ?, ?)",
                    (row, pid, int(pid == main_id)))
        uploaded = {r["package"] for r in store.q("SELECT DISTINCT package FROM apks")}
        store.x("DELETE FROM device_apps WHERE device = ?", (row,))
        for pkg in sorted({str(v) for v in form.getlist("install")} & uploaded - {tctv_package}):
            store.x("INSERT INTO device_apps (device, package) VALUES (?, ?)", (row, pkg))
        tiles = [str(v) for v in form.getlist("tile") if valid_package(str(v))][:40]
        store.x("UPDATE devices SET launcher_on = ?, launcher_guard = ?, launcher_apps = ?, hold_updates = ? "
                "WHERE id = ?", (1 if form.get("launcher_on") else 0, 1 if form.get("launcher_guard") else 0,
                                 "\n".join(dict.fromkeys(tiles)), 1 if form.get("hold_updates") else 0, row))
        return back("Saved. The TV picks it up the next time TCTV starts (a waiting TV within a minute).")

    @app.post("/admin/device/{row}/reset")
    def device_reset(request: Request, row: int, t: str = Form("")) -> Response:
        if not admin_ok(request, t):
            return back()
        store.x("UPDATE devices SET public_key = NULL, pending_key = NULL WHERE id = ?", (row,))
        return back("Key reset. The next TV that asks with this id keeps it.")

    @app.post("/admin/device/{row}/accept")
    def device_accept(request: Request, row: int, t: str = Form("")) -> Response:
        if not admin_ok(request, t):
            return back()
        store.x("UPDATE devices SET public_key = pending_key, pending_key = NULL WHERE id = ? "
                "AND pending_key IS NOT NULL", (row,))
        return back("New key accepted. The TV gets its lists within a minute.")

    @app.post("/admin/device/{row}/delete")
    def device_delete(request: Request, row: int, t: str = Form("")) -> Response:
        if not admin_ok(request, t):
            return back()
        store.x("DELETE FROM devices WHERE id = ?", (row,))
        return back("Deleted. If that TV asks again it shows up as new and waiting.")

    @app.post("/admin/apk")
    async def apk_upload(request: Request) -> Response:
        form = await request.form()
        if not admin_ok(request, str(form.get("t") or "")):
            return back()
        upload = form.get("file")
        if upload is None or isinstance(upload, str):
            return back("Pick an APK file to upload.")
        row, why = await save_apk(upload, str(form.get("name") or ""))  # type: ignore[arg-type]
        if row is None:
            return back(why)
        return back(f"Uploaded {row['name']} {row['version_name']} ({row['package']}, version {row['version_code']}).")

    @app.post("/admin/apk/{aid}/delete")
    def apk_delete(request: Request, aid: int, t: str = Form("")) -> Response:
        if not admin_ok(request, t):
            return back()
        rows = store.q("SELECT * FROM apks WHERE id = ?", (aid,))
        if rows:
            store.x("DELETE FROM apks WHERE id = ?", (aid,))
            (apk_dir / f"{rows[0]['sha256']}.apk").unlink(missing_ok=True)
        return back("Deleted. TVs keep what they installed; an older upload of the same app is offered again.")

    @app.post("/admin/panel/check")
    def panel_check(request: Request, t: str = Form("")) -> Response:
        if not admin_ok(request, t):
            return back()
        if not panel_url or not panel_key:
            return back("Set PANEL_API_URL and PANEL_API_KEY on the server first.")
        try:
            panel_api.reseller_info(panel_url, panel_key)
        except panel_api.PanelError as exc:
            return back(str(exc))
        return back("The panel connection works. No subscription was created.")

    @app.post("/admin/panel/new")
    def panel_new(request: Request, t: str = Form(""), name: str = Form(""), sub: str = Form("12"),
                  pack: str = Form("all"), note: str = Form(""), device: str = Form(""),
                  main: str = Form(""), adopt: str = Form("")) -> Response:
        if not admin_ok(request, t):
            return back()
        if not panel_url or not panel_key:
            return back("Set PANEL_API_URL and PANEL_API_KEY on the server first.")
        target = int(device) if device.isdigit() and len(device) <= 10 else None
        if device and target is None:
            return back("Choose a TV from the list.")
        if target is not None:
            rows = store.q("SELECT * FROM devices WHERE id = ?", (target,))
            if not rows:
                return back("That TV is gone. No panel login was created.")
            d = rows[0]
            already_set_up = (store.q("SELECT 1 FROM device_playlists WHERE device = ?", (target,)) or
                              store.q("SELECT 1 FROM device_apps WHERE device = ?", (target,)) or
                              d["launcher_on"])
            if d["public_key"] and d["enabled"] and not d["pending_key"] and not already_set_up and adopt != "1":
                return back("Tick 'Adopt the waiting TV' to give this new TV its first login.")
        try:
            login = panel_api.new_m3u(panel_url, panel_key, sub, pack, note)
        except panel_api.PanelError as exc:
            return back(str(exc))
        # Only reuse the exact same account (a retried request); never rewrite a playlist other TVs may use.
        found = store.q("SELECT id FROM playlists WHERE type = 'xtream' AND server = ? AND username = ? "
                        "AND password = ?", (login.server, login.username, login.password))
        pid = found[0]["id"] if found else store.x(
            "INSERT INTO playlists (name, type, server, username, password, url, servers, epg_url) "
            "VALUES (?, 'xtream', ?, ?, ?, '', '[]', '')",
            (name.strip()[:80] or f"Panel {login.username}"[:80], login.server, login.username, login.password))
        if target is not None:
            assigned = store.q("SELECT main FROM device_playlists WHERE device = ?", (target,))
            make_main = main == "1" or not assigned
            if make_main:
                store.x("UPDATE device_playlists SET main = 0 WHERE device = ?", (target,))
            store.x("INSERT OR REPLACE INTO device_playlists (device, playlist, main) VALUES (?, ?, ?)",
                    (target, pid, int(make_main)))
            return back("Panel login created and assigned. The TV loads it the next time TCTV starts.")
        return back("Panel login created and saved. Assign it to a TV below.")

    @app.post("/admin/playlist/{pid}")
    def playlist_save(request: Request, pid: str, t: str = Form(""), name: str = Form(""), type: str = Form("xtream"),
                      server: str = Form(""), username: str = Form(""), password: str = Form(""),
                      servers: str = Form(""), url: str = Form(""), epg_url: str = Form(""),
                      device: str = Form(""), main: str = Form("")) -> Response:
        if not admin_ok(request, t):
            return back()
        old = store.q("SELECT * FROM playlists WHERE id = ?", (int(pid),))[0] if pid.isdigit() else None
        if pid != "new" and old is None:
            return back("That playlist is gone.")
        target = None
        if device:
            if not device.isdigit() or len(device) > 10:
                return back("Choose a TV from the list.")
            rows = store.q("SELECT * FROM devices WHERE id = ?", (int(device),))
            if not rows:
                return back("That TV is gone. The playlist was not saved.")
            target = rows[0]
        kind = "m3u" if type == "m3u" else "xtream"
        name = name.strip()[:80]
        server, url, epg_url = server.strip().rstrip("/"), url.strip(), epg_url.strip()
        pw = password or (old["password"] if old else "")
        url = url or (old["url"] if old else "")
        backups = [s.strip().rstrip("/") for s in servers.splitlines() if good_url(s.strip())][:8]
        if not name:
            return back("Give the playlist a name.")
        if kind == "xtream" and not (good_url(server) and username.strip() and pw):
            return back("An Xtream login needs a server (http:// or https://), a user and a password.")
        if kind == "m3u" and not good_url(url):
            return back("An M3U playlist needs an address starting with http:// or https://.")
        if epg_url and not good_url(epg_url):
            return back("The guide address must start with http:// or https://.")
        vals = (name, kind, server if kind == "xtream" else "", username.strip() if kind == "xtream" else "",
                pw if kind == "xtream" else "", url if kind == "m3u" else "", json.dumps(backups), epg_url)
        if old is None:
            saved_id = store.x("INSERT INTO playlists (name, type, server, username, password, url, servers, epg_url) "
                               "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", vals)
        else:
            saved_id = old["id"]
            store.x("UPDATE playlists SET name = ?, type = ?, server = ?, username = ?, password = ?, url = ?, "
                    "servers = ?, epg_url = ? WHERE id = ?", (*vals, saved_id))
        if target is None:
            return back("Playlist saved.")
        assigned = store.q("SELECT main FROM device_playlists WHERE device = ?", (target["id"],))
        make_main = main == "1" or not assigned or not any(r["main"] for r in assigned)
        if make_main:
            store.x("UPDATE device_playlists SET main = 0 WHERE device = ?", (target["id"],))
        store.x("INSERT OR REPLACE INTO device_playlists (device, playlist, main) VALUES (?, ?, ?)",
                (target["id"], saved_id, int(make_main)))
        label = target["label"] or target["name"] or f"TV {target['id']}"
        return back(f"Playlist saved for {label}. It was not added to any other TV.", f"tv-{target['id']}-playlists")

    @app.post("/admin/playlist/{pid}/delete")
    def playlist_delete(request: Request, pid: int, t: str = Form("")) -> Response:
        if not admin_ok(request, t):
            return back()
        store.x("DELETE FROM playlists WHERE id = ?", (pid,))
        return back("Playlist deleted. TVs that had it drop it the next time they start.")

    return app


LOGIN = ("<h1>TCTV provisioning</h1>{m}<form method=post action=/admin/login class=row>"
         "<input type=password name=password placeholder=Password autofocus required><button>Sign in</button></form>")

CSS = """
body {
  font:15px/1.5 system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
  background:#08130f;
  color:#e7f0eb;
  margin:0
}
main {
  max-width:1080px;
  margin:0 auto;
  padding:0 24px 48px
}
a {
  color:#8dd5b6
}
a:hover {
  color:#b4e8d1
}
.topbar {
  height:72px;
  display:flex;
  align-items:center;
  justify-content:space-between;
  border-bottom:1px solid #1b3329
}
.brand {
  display:flex;
  align-items:center;
  gap:10px;
  color:#eff8f3;
  text-decoration:none;
  font-weight:750;
  font-size:19px;
  letter-spacing:-.02em
}
.brand small {
  display:block;
  color:#819d8f;
  font-size:11px;
  font-weight:500;
  letter-spacing:.04em;
  text-transform:uppercase
}
.brand-mark {
  display:grid;
  place-items:center;
  width:34px;
  height:34px;
  border-radius:10px;
  background:#63c598;
  color:#07130d;
  font-weight:850
}
.nav {
  display:flex;
  gap:4px;
  overflow:auto;
  padding:14px 0 4px;
  scrollbar-width:thin
}
.nav a {
  color:#8fa99b;
  text-decoration:none;
  white-space:nowrap;
  font-size:13px;
  padding:7px 12px;
  border-radius:8px
}
.nav a:hover {
  background:#12251d;
  color:#e7f0eb
}
.hero {
  display:flex;
  align-items:end;
  justify-content:space-between;
  gap:24px;
  padding:42px 0 28px
}
.hero h1 {
  font-size:34px;
  line-height:1.12;
  letter-spacing:-.035em;
  margin:4px 0 10px;
  max-width:650px
}
.hero p {
  max-width:700px;
  color:#91a99c;
  margin:0;
  font-size:16px
}
.eyebrow {
  color:#72b894;
  font-size:11px;
  text-transform:uppercase;
  letter-spacing:.12em;
  font-weight:750;
  margin:0 0 4px
}
h1,h2,h3,p {
  overflow-wrap:anywhere
}
h2 {
  font-size:21px;
  letter-spacing:-.02em;
  margin:0
}
h3 {
  font-size:16px;
  margin:0
}
.button,button {
  display:inline-flex;
  align-items:center;
  justify-content:center;
  gap:6px;
  background:#5fc294;
  color:#07130d;
  border:1px solid transparent;
  border-radius:8px;
  padding:9px 15px;
  font:inherit;
  font-size:13px;
  font-weight:700;
  line-height:1.3;
  text-decoration:none;
  cursor:pointer;
  box-sizing:border-box
}
.button:hover,button:hover {
  background:#76d3a8;
  color:#07130d
}
.button.primary {
  background:#68ca9d
}
.button.quiet,button.quiet {
  background:#13271f;
  color:#b8cec2;
  border-color:#284437;
  font-weight:550
}
.button.quiet:hover,button.quiet:hover {
  background:#1a3328;
  color:#eff8f3
}
button.danger,.button.danger {
  background:#3a1c1a;
  color:#ffab9e;
  border-color:#5d2d28
}
button.danger:hover,.button.danger:hover {
  background:#51241f;
  color:#ffd2cb
}
.hero-action {
  flex:none;
  margin-bottom:4px
}
.note {
  background:#153528;
  border:1px solid #2a5a43;
  padding:12px 16px;
  border-radius:10px;
  margin:12px 0 0
}
.stats {
  display:grid;
  grid-template-columns:repeat(5,minmax(0,1fr));
  gap:10px;
  margin:0 0 24px
}
.stat {
  display:flex;
  flex-direction:column;
  gap:1px;
  background:#0e2019;
  border:1px solid #1c352a;
  border-radius:12px;
  padding:15px 17px;
  color:#90a89b;
  text-decoration:none;
  min-width:0
}
a.stat:hover {
  border-color:#345b49;
  background:#12271f
}
.stat strong {
  color:#edf6f1;
  font-size:24px;
  line-height:1.2
}
.stat span {
  font-size:12px;
  white-space:nowrap;
  overflow:hidden;
  text-overflow:ellipsis
}
.panel,.tv-card {
  background:#0e2019;
  border:1px solid #1c352a;
  border-radius:14px;
  margin:16px 0
}
.panel {
  padding:22px
}
.section-heading {
  display:flex;
  align-items:center;
  justify-content:space-between;
  gap:14px;
  margin-bottom:16px
}
.section-heading.compact {
  margin-bottom:10px
}
.section-heading .eyebrow {
  margin-bottom:2px
}
.soft-badge {
  display:inline-flex;
  align-items:center;
  border:1px solid #2b493b;
  background:#142a21;
  border-radius:99px;
  color:#94b6a4;
  padding:4px 9px;
  font-size:11px;
  white-space:nowrap
}
.muted,.hint {
  color:#839c8e
}
.hint {
  font-size:12px;
  margin:7px 0 0
}
.muted {
  font-size:13px
}
.steps {
  display:grid;
  grid-template-columns:repeat(3,1fr);
  gap:10px
}
.steps>div {
  display:flex;
  gap:11px;
  align-items:flex-start;
  background:#11261e;
  border-radius:10px;
  padding:14px
}
.steps b {
  display:grid;
  place-items:center;
  flex:none;
  width:25px;
  height:25px;
  border-radius:50%;
  background:#1c4030;
  color:#83d7af;
  font-size:12px
}
.steps span {
  display:flex;
  flex-direction:column
}
.steps strong {
  font-size:13px
}
.steps small {
  color:#829b8d;
  margin-top:2px
}
.manual,.chooser,.add-box,.playlist-item {
  margin-top:14px;
  border:1px solid #233d31;
  border-radius:10px;
  background:#10241c
}
summary {
  cursor:pointer;
  list-style:none
}
summary::-webkit-details-marker {
  display:none
}
summary::marker {
  content:""
}
.manual>summary,.chooser>summary,.add-box>summary {
  padding:11px 14px;
  color:#a9c5b6;
  font-size:13px;
  font-weight:600
}
.manual>summary:hover,.chooser>summary:hover,.add-box>summary:hover {
  color:#e7f0eb
}
.manual[open]>summary,.chooser[open]>summary,.add-box[open]>summary {
  border-bottom:1px solid #203a2f
}
.manual form,.manual>.hint,.chooser>p,.chooser>div,.chooser>label {
  margin-left:14px;
  margin-right:14px
}
.manual form {
  padding:14px 0 4px
}
.manual>.hint {
  padding-bottom:14px
}
.chooser>p {
  margin-top:12px
}
.chooser>div:last-child,.chooser>label:last-child {
  margin-bottom:14px
}
.inline-form {
  display:flex;
  align-items:end;
  gap:10px;
  flex-wrap:wrap
}
.inline-form label {
  min-width:210px;
  flex:1
}
.inline-form button {
  margin-bottom:1px
}
input,select,textarea {
  width:100%;
  box-sizing:border-box;
  background:#0b1a14;
  color:#e7f0eb;
  border:1px solid #2a4739;
  border-radius:8px;
  padding:9px 10px;
  font:inherit;
  font-size:13px;
  margin-top:5px
}
input:focus,select:focus,textarea:focus {
  outline:2px solid #3c795b;
  outline-offset:1px;
  border-color:#5aa77f
}
input[type=checkbox],input[type=radio] {
  width:16px;
  height:16px;
  flex:none;
  accent-color:#63c598;
  margin:0;
  padding:0
}
input::placeholder,textarea::placeholder {
  color:#5f786b
}
textarea {
  resize:vertical
}
label {
  font-size:12px;
  color:#b4c9bd
}
fieldset {
  border:1px solid #264134;
  border-radius:10px;
  padding:12px 14px 14px;
  margin:0
}
legend {
  padding:0 6px;
  color:#b4c9bd;
  font-size:12px
}
.form-grid {
  display:grid;
  grid-template-columns:repeat(2,minmax(0,1fr));
  gap:12px
}
.form-grid.three {
  grid-template-columns:repeat(3,minmax(0,1fr))
}
.stack {
  display:flex;
  flex-direction:column;
  gap:13px
}
.form-actions {
  display:flex;
  align-items:center;
  gap:12px;
  flex-wrap:wrap
}
.form-actions .hint {
  margin:0
}
.check {
  display:flex;
  align-items:flex-start;
  gap:9px;
  cursor:pointer;
  font-size:13px;
  line-height:1.4;
  margin:0
}
.check>span {
  display:flex;
  flex-direction:column;
  min-width:0
}
.check small {
  color:#7f998b;
  font-size:11px;
  margin-top:2px
}
.check.enabled {
  min-height:42px;
  padding:10px 12px;
  border:1px solid #264134;
  border-radius:8px;
  margin-top:21px
}
.choice-grid {
  display:grid;
  grid-template-columns:repeat(2,minmax(0,1fr));
  gap:8px 18px
}
.choice-grid .check {
  padding:4px 0
}
.tv-card {
  overflow:hidden
}
.tv-card>summary {
  display:flex;
  align-items:center;
  gap:13px;
  padding:17px 20px;
  background:#11251d
}
.tv-card[open]>summary {
  border-bottom:1px solid #233d31
}
.tv-card>summary:hover {
  background:#142a21
}
.tv-mark {
  display:grid;
  place-items:center;
  flex:none;
  width:40px;
  height:40px;
  border-radius:10px;
  background:#1b3b2d;
  border:1px solid #2b5340;
  color:#8addb9;
  font-size:12px;
  font-weight:800;
  letter-spacing:.04em
}
.tv-title {
  display:flex;
  flex-direction:column;
  min-width:0;
  flex:1
}
.tv-title>strong {
  font-size:16px;
  letter-spacing:-.01em;
  overflow:hidden;
  text-overflow:ellipsis;
  white-space:nowrap
}
.tv-title .muted {
  overflow:hidden;
  text-overflow:ellipsis;
  white-space:nowrap
}
.tv-status {
  display:flex;
  align-items:center;
  gap:10px;
  flex:none
}
.tv-body {
  padding:20px
}
.device-meta {
  display:flex;
  gap:8px;
  flex-wrap:wrap;
  margin-bottom:18px
}
.device-meta span {
  font-size:11px;
  color:#89a292;
  background:#10241c;
  border:1px solid #213a2f;
  padding:4px 8px;
  border-radius:6px
}
.tv-section {
  border-top:1px solid #1e372c;
  padding-top:18px
}
.tv-section:first-child {
  border-top:0;
  padding-top:0
}
.pill {
  font-size:11px;
  font-weight:700;
  padding:3px 9px;
  border-radius:99px;
  background:#2b4a3a;
  text-transform:capitalize;
  white-space:nowrap
}
.pill.ready {
  background:#1f5a40;
  color:#9ae4bf
}
.pill.waiting {
  background:#5a481c;
  color:#f1d486
}
.pill.off {
  background:#572a25;
  color:#ffb0a5
}
.pill.newkey {
  background:#68401d;
  color:#ffc78f
}
.pill.notseen {
  background:#2d3a34;
  color:#a9b8b0
}
code {
  background:#173428;
  color:#a9d9c0;
  padding:2px 6px;
  border-radius:5px;
  font-size:12px
}
.assigned-list {
  list-style:none;
  padding:0;
  margin:12px 0
}
.assigned-list li {
  display:flex;
  align-items:center;
  justify-content:space-between;
  gap:12px;
  padding:10px 0;
  border-bottom:1px solid #1e372c
}
.assigned-list li>span {
  display:flex;
  flex-direction:column
}
.assigned-list li strong {
  font-size:13px
}
.assigned-list li small {
  color:#819b8c;
  margin-top:2px
}
.assigned-list li a {
  font-size:12px
}
.assigned-list .empty-row {
  display:block;
  color:#7f998b;
  font-size:13px;
  border-bottom:0;
  padding:8px 0
}
.playlist-choice {
  display:flex;
  align-items:center;
  justify-content:space-between;
  gap:12px;
  border-bottom:1px solid #1d362b;
  padding:8px 0
}
.playlist-choice .main-choice {
  flex:none;
  color:#8fa99b;
  font-size:11px
}
.playlist-choice .main-choice input {
  margin-right:4px
}
.savebar {
  display:flex;
  align-items:center;
  gap:14px;
  position:sticky;
  bottom:12px;
  background:#11271fea;
  border:1px solid #2a493a;
  border-radius:10px;
  padding:12px 14px;
  backdrop-filter:blur(8px);
  z-index:2
}
.savebar .hint {
  margin:0
}
.add-box {
  margin:16px 0 0;
  border-color:#2c5240;
  background:#102a20
}
.add-box>summary {
  color:#91d7b4
}
.add-box form {
  padding:16px
}
.add-box>p {
  margin:12px 16px 0
}
.device-footer {
  display:flex;
  align-items:center;
  justify-content:space-between;
  gap:12px;
  border-top:1px solid #1e372c;
  padding-top:16px;
  margin-top:18px;
  color:#6f8b7c;
  font-size:11px
}
.row {
  display:flex;
  gap:7px;
  flex-wrap:wrap;
  align-items:center
}
.key-alert {
  margin-top:16px;
  border:1px solid #705027;
  background:#2d2515;
  border-radius:10px;
  padding:14px
}
.key-alert form {
  display:flex;
  align-items:center;
  justify-content:space-between;
  gap:14px
}
.key-alert div {
  display:flex;
  flex-direction:column;
  gap:3px
}
.key-alert span {
  font-size:12px;
  color:#c5ae7d
}
.app-row {
  display:flex;
  align-items:center;
  justify-content:space-between;
  gap:14px;
  padding:13px 0;
  border-top:1px solid #1e372c
}
.app-row>div {
  display:flex;
  flex-direction:column;
  min-width:0
}
.app-row strong {
  font-size:13px
}
.upload {
  display:grid;
  grid-template-columns:1.4fr 1fr 1fr auto;
  gap:12px;
  align-items:end;
  border-top:1px solid #1e372c;
  margin-top:14px;
  padding-top:18px
}
.upload>div {
  display:flex;
  flex-direction:column;
  padding-bottom:8px
}
.playlist-item>summary {
  display:flex;
  align-items:center;
  justify-content:space-between;
  gap:14px;
  padding:14px 16px
}
.playlist-item>summary>span:first-child {
  display:flex;
  flex-direction:column;
  min-width:0
}
.playlist-item>summary strong {
  font-size:13px
}
.playlist-item>summary small {
  color:#819b8c;
  margin-top:2px
}
.playlist-editor {
  padding:16px;
  border-top:1px solid #233d31
}
.playlist-editor form+form {
  margin-top:12px
}
.empty {
  display:flex;
  flex-direction:column;
  gap:4px;
  padding:24px;
  border:1px dashed #2b493b;
  border-radius:10px;
  color:#8ba296
}
.empty strong {
  color:#c8ddd1
}
footer {
  color:#647d6f;
  text-align:center;
  font-size:11px;
  padding:28px 0 0
}
@media(max-width:800px) {
  .stats {
    grid-template-columns:repeat(3,1fr)
  }
  .form-grid.three {
    grid-template-columns:1fr
  }
  .upload {
    grid-template-columns:1fr 1fr
  }
  .upload>div {
    grid-column:1/-1
  }
}
@media(max-width:600px) {
  main {
    padding:0 14px 36px
  }
  .topbar {
    height:62px
  }
  .hero {
    display:block;
    padding:28px 0 22px
  }
  .hero h1 {
    font-size:28px
  }
  .hero-action {
    margin-top:18px
  }
  .stats {
    grid-template-columns:repeat(2,1fr);
    gap:8px
  }
  .stat {
    padding:12px 14px
  }
  .stat strong {
    font-size:21px
  }
  .panel {
    padding:16px
  }
  .steps {
    grid-template-columns:1fr
  }
  .form-grid {
    grid-template-columns:1fr
  }
  .choice-grid {
    grid-template-columns:1fr
  }
  .tv-card>summary {
    align-items:flex-start;
    flex-wrap:wrap;
    padding:14px
  }
  .tv-title {
    min-width:calc(100% - 55px)
  }
  .tv-status {
    width:100%;
    padding-left:53px;
    justify-content:space-between
  }
  .tv-body {
    padding:14px
  }
  .device-meta {
    display:none
  }
  .savebar {
    position:static;
    align-items:flex-start;
    flex-direction:column
  }
  .inline-form {
    display:block
  }
  .inline-form label {
    display:block;
    margin-bottom:10px
  }
  .upload {
    grid-template-columns:1fr
  }
  .upload>div {
    grid-column:auto
  }
  .app-row {
    align-items:flex-start
  }
  .device-footer {
    align-items:flex-start;
    flex-direction:column
  }
  .key-alert form {
    align-items:flex-start;
    flex-direction:column
  }
}
"""


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    port = int(os.environ.get("PORT", "8080"))
    # The access log would carry nothing secret (no query strings carry logins here), but it is noise.
    uvicorn.run(create_app(), host="0.0.0.0", port=port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
