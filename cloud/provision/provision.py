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

    def back(msg: str = "") -> RedirectResponse:
        return RedirectResponse("/admin" + (f"?m={quote(msg)}" if msg else ""), status_code=303)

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
        out = ["<header><h1>TCTV devices</h1>",
               "<form method=post action=/admin/logout><button class=link>Sign out</button></form></header>"]
        if m:
            out.append(f"<p class=note>{e(m)}</p>")
        out.append("<section><h2>Add a TV by its address</h2><form method=post action=/admin/device/new class=row>"
                   f"<input type=hidden name=t value={t}>"
                   "<input name=device_id placeholder='AA:BB:CC:DD:EE:FF' required>"
                   "<input name=label placeholder='Name (Grandma, den)'><button>Add</button></form>"
                   "<p class=muted>Or just open TCTV on the TV: it shows up below with the code on its screen.</p>"
                   "</section>")
        out.append("<section><h2>Devices</h2>")
        if not devices:
            out.append("<p class=muted>No TVs yet.</p>")
        for d in devices:
            given = {r["playlist"]: r["main"] for r in store.q(
                "SELECT playlist, main FROM device_playlists WHERE device = ?", (d["id"],))}
            seen = "waiting" if d["public_key"] else "not seen"
            wants = {r["package"] for r in store.q("SELECT package FROM device_apps WHERE device = ?", (d["id"],))}
            state = "off" if not d["enabled"] else ("ready" if given or wants or d["launcher_on"] else seen)
            if d["pending_key"]:
                state = "new key"
            has = {a["package"]: a for a in json.loads(d["installed"] or "[]")}
            tiles_on = [a for a in d["launcher_apps"].split("\n") if a]
            installs = "".join(
                f"<label class=chk><input type=checkbox name=install value='{e(a['package'])}'"
                f"{' checked' if a['package'] in wants else ''}> {e(a['name'])} {e(a['version_name'])}"
                f"{' <span class=muted>(on the TV)</span>' if a['package'] in has else ''}</label>"
                for a in shelf if a["package"] != tctv_package) or "<span class=muted>Upload an app below first.</span>"
            tile_names = {**{a["package"]: a["name"] for a in shelf}, **{p: a["label"] for p, a in has.items()}}
            tiles = "".join(
                f"<label class=chk><input type=checkbox name=tile value='{e(pkg)}'"
                f"{' checked' if pkg in tiles_on else ''}> {e(label or pkg)}</label>"
                for pkg, label in sorted(tile_names.items(), key=lambda kv: (kv[0] not in tiles_on, kv[1].lower()))
                if pkg != tctv_package) or "<span class=muted>The TV lists its apps the next time it asks.</span>"
            tv_version = f"TCTV {d['version_code']}" if d["version_code"] else ""
            mac = (d["device_id"][4:].upper() if d["device_id"].startswith("mac:")
                   else d["reported_mac"].upper() if d["reported_mac"] else "address hidden by the TV")
            boxes = "".join(
                f"<label class=chk><input type=checkbox name=playlist value={p['id']}"
                f"{' checked' if p['id'] in given else ''}> {e(p['name'])}</label>"
                f"<label class=chk><input type=radio name=main value={p['id']}"
                f"{' checked' if given.get(p['id']) else ''}> main</label><br>"
                for p in lists) or "<span class=muted>Add a playlist below first.</span>"
            out.append(
                f"<details class=card{' open' if state in ('waiting', 'new key') else ''}><summary>"
                f"<b>{e(d['label'] or d['name'] or 'Unnamed TV')}</b> "
                f"<span class='pill {state.replace(' ', '')}'>{state}</span>"
                f" <code>{code_for(d['device_id'])}</code> <span class=muted>{e(mac)} · {e(d['model'])} · "
                f"{e(d['app_version'])} · seen {ago(d['last_seen'])}</span></summary>"
                f"<form method=post action=/admin/device/{d['id']}><input type=hidden name=t value={t}>"
                f"<p><label>Name <input name=label value='{e(d['label'])}'></label> "
                f"<label class=chk><input type=checkbox name=enabled value=1"
                f"{' checked' if d['enabled'] else ''}> on</label></p>"
                f"<p><b>Playlists</b><br>{boxes}</p>"
                f"<p><b>Install these apps</b> <span class=muted>(the TV asks the person to confirm)</span><br>"
                f"{installs}</p>"
                f"<p><b>Launcher</b> <label class=chk><input type=checkbox name=launcher_on value=1"
                f"{' checked' if d['launcher_on'] else ''}> TCTV is this TV's home screen</label>"
                f"<label class=chk><input type=checkbox name=launcher_guard value=1"
                f"{' checked' if d['launcher_guard'] else ''}> only these apps</label><br>"
                f"<span class=muted>Tiles on its home screen (none ticked: every app)</span><br>{tiles}</p>"
                f"<p><label class=chk><input type=checkbox name=hold_updates value=1"
                f"{' checked' if d['hold_updates'] else ''}> hold TCTV updates</label>"
                f"<span class=muted>{e(tv_version)}</span></p>"
                f"<button>{'Adopt &amp; save' if state == 'waiting' else 'Save'}</button></form>"
                + (f"<div class=row><form method=post action=/admin/device/{d['id']}/accept>"
                   f"<input type=hidden name=t value={t}><b>TCTV was installed again</b> "
                   f"<span class=muted>({e(d['pending_model'])}, {ago(d['pending_seen'])}, key "
                   f"{key_print(d['pending_key'])}). Accept it only if you expected this TV to be reinstalled.</span> "
                   f"<button>Accept new key</button></form></div>" if d["pending_key"] else "")
                + f"<div class=row><form method=post action=/admin/device/{d['id']}/reset>"
                f"<input type=hidden name=t value={t}>"
                f"<button class=link{'' if d['public_key'] else ' disabled'}>Reset key "
                f"<span class=muted>{key_print(d['public_key'])}</span></button></form>"
                f"<form method=post action=/admin/device/{d['id']}/delete><input type=hidden name=t value={t}>"
                f"<button class='link bad'>Delete</button></form></div></details>")
        sub_options = "".join(
            f"<option value={n}{' selected' if n == panel_sub else ''}>{n} month{'s' if n != '1' else ''}</option>"
            for n in panel_api.SUBSCRIPTIONS)
        out.append(
            "</section><section><h2>Activation panel</h2>"
            + ("<p class=muted>Set <code>PANEL_API_URL</code> and <code>PANEL_API_KEY</code> on the server "
               "to create a panel login from this page. The key is never shown or sent to a TV.</p>"
               if not panel_url or not panel_key else
               "<p class=muted>Create a new M3U login through the panel, then assign it to a TV. "
               "This uses panel credit. The panel's API key stays on this server.</p>"
               f"<form method=post action=/admin/panel/new class=row><input type=hidden name=t value={t}>"
               "<input name=name maxlength=80 placeholder='Playlist name (optional)'>"
               f"<select name=sub>{sub_options}</select>"
               f"<input name=pack value='{e(panel_pack)}' size=10 title='Package id, or all'>"
               f"<input name=note value='{e(panel_note)}' maxlength=80 placeholder='Panel note (optional)'>"
               "<select name=device><option value=''>Save without assigning</option>"
               + "".join(f"<option value={d['id']}>{e(d['label'] or d['name'] or 'Unnamed TV')} · "
                         f"{code_for(d['device_id'])}</option>" for d in devices)
               + "</select><label class=chk><input type=checkbox name=main value=1> main</label>"
               "<label class=chk><input type=checkbox name=adopt value=1> Adopt the waiting TV</label>"
               "<button>Pull new login</button></form>"
               f"<form method=post action=/admin/panel/check><input type=hidden name=t value={t}>"
               "<button class=link>Check panel connection</button></form>")
            + "</section><section><h2>Apps</h2>"
            f"<p class=muted>A new TCTV ({e(tctv_package)}) goes to every TV that isn't holding updates. "
            "Other apps go to the TVs they're ticked for.</p>")
        for a in shelf:
            n = len(store.q("SELECT 1 FROM device_apps WHERE package = ?", (a["package"],)))
            who = "every TV" if a["package"] == tctv_package else f"{n} TV(s)"
            out.append(
                f"<div class='card row'><b>{e(a['name'])}</b> <span class=muted>{e(a['package'])} · "
                f"{e(a['version_name'])} ({a['version_code']}) · {a['size'] // (1024 * 1024)} MB · {who}</span>"
                f"<form method=post action=/admin/apk/{a['id']}/delete><input type=hidden name=t value={t}>"
                f"<button class='link bad'>Delete</button></form></div>")
        out.append(f"<form method=post action=/admin/apk enctype=multipart/form-data class=row>"
                   f"<input type=hidden name=t value={t}><input type=file name=file accept='.apk' required>"
                   "<input name=name placeholder='Name (optional)'><button>Upload</button></form>")
        out.append("</section><section><h2>Playlists</h2>"
                   "<p class=muted>Passwords are never shown again; leave the box empty to keep the saved one.</p>")
        for p in [*lists, None]:
            pid = p["id"] if p else "new"
            n = len(store.q("SELECT 1 FROM device_playlists WHERE playlist = ?", (p["id"],))) if p else 0
            servers = "\n".join(json.loads(p["servers"] or "[]")) if p else ""
            meta = f" <span class=muted>{e(p['type'])} · {n} TV(s)</span>" if p else ""
            out.append(
                f"<details class=card{' open' if not lists and not p else ''}><summary><b>"
                f"{e(p['name']) if p else 'Add a playlist'}</b>"
                f"{meta}"
                f"</summary><form method=post action=/admin/playlist/{pid}><input type=hidden name=t value={t}>"
                f"<p><label>Name <input name=name required value='{e(p['name'] if p else '')}'></label> "
                f"<label>Kind <select name=type><option value=xtream"
                f"{' selected' if not p or p['type'] == 'xtream' else ''}>"
                f"Xtream login</option><option value=m3u{' selected' if p and p['type'] == 'm3u' else ''}>M3U address"
                "</option></select></label></p>"
                f"<p><label>Server <input name=server placeholder='http://provider.example:8080' "
                f"value='{e(p['server'] if p else '')}'></label> "
                f"<label>User <input name=username autocomplete=off value='{e(p['username'] if p else '')}'></label> "
                f"<label>Password <input name=password type=password autocomplete=new-password "
                f"placeholder='{'saved' if p and p['password'] else ''}'></label></p>"
                f"<p><label>Backup servers (one per line) <textarea name=servers rows=2>{e(servers)}</textarea>"
                "</label></p>"
                f"<p><label>M3U address <input name=url type=password autocomplete=off "
                f"placeholder='{'saved' if p and p['url'] else 'https://…/get.php?…'}'></label></p>"
                f"<p><label>Guide (XMLTV) <input name=epg_url value='{e(p['epg_url'] if p else '')}'></label></p>"
                f"<button>{'Save' if p else 'Add'}</button></form>"
                + (f"<form method=post action=/admin/playlist/{pid}/delete><input type=hidden name=t value={t}>"
                   f"<button class='link bad'>Delete</button></form>" if p else "")
                + "</details>")
        out.append("</section>")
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
                      servers: str = Form(""), url: str = Form(""), epg_url: str = Form("")) -> Response:
        if not admin_ok(request, t):
            return back()
        old = store.q("SELECT * FROM playlists WHERE id = ?", (int(pid),))[0] if pid.isdigit() else None
        if pid != "new" and old is None:
            return back("That playlist is gone.")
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
            store.x("INSERT INTO playlists (name, type, server, username, password, url, servers, epg_url) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", vals)
        else:
            store.x("UPDATE playlists SET name = ?, type = ?, server = ?, username = ?, password = ?, url = ?, "
                    "servers = ?, epg_url = ? WHERE id = ?", (*vals, old["id"]))
        return back("Playlist saved.")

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
body{font:15px/1.45 system-ui,sans-serif;background:#0b1a14;color:#e8f0ec;margin:0}
main{max-width:980px;margin:0 auto;padding:20px}
header{display:flex;justify-content:space-between;align-items:center}
h1{font-size:22px;margin:8px 0}h2{font-size:17px;margin:22px 0 8px}
input,select,textarea{background:#12271f;color:#e8f0ec;border:1px solid #2c4a3d;border-radius:6px;padding:6px 8px;
font:inherit}
textarea{width:100%;box-sizing:border-box}
button{background:#3fa47a;color:#05110c;border:0;border-radius:6px;padding:7px 14px;font-weight:600;cursor:pointer}
button.link{background:none;color:#9fd3bb;padding:4px 6px;font-weight:400}
button.bad,.bad{color:#ff9a8a}button.disabled{opacity:.4}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.card{background:#10241c;border:1px solid #1f3b30;border-radius:10px;padding:10px 14px;margin:8px 0}
summary{cursor:pointer}.muted{color:#8aa89a}.note{background:#163428;padding:8px 12px;border-radius:8px}
.chk{margin-right:10px}code{background:#163428;padding:1px 6px;border-radius:5px}
.pill{font-size:12px;padding:1px 8px;border-radius:9px;background:#2c4a3d}
.pill.ready{background:#2f7d5b}.pill.waiting{background:#8a6d1f}.pill.off{background:#7a3a33}.pill.newkey{background:#8a4f1f}
"""


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    port = int(os.environ.get("PORT", "8080"))
    # The access log would carry nothing secret (no query strings carry logins here), but it is noise.
    uvicorn.run(create_app(), host="0.0.0.0", port=port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
