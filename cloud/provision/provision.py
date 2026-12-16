"""TCTV provisioning server: which playlists a TCTV TV outside the house should load, by its device id.

TCTV's "outside" build (thomascreek-tv, `-Ptctv.distribution=outside`) has no hub. On start it asks this server,
by its network card address (`mac:aa:bb:..`) or, where the system hides that, its system id (`aid:<hex>`). The TV's
side of the contract is `tc-shared/.../Provision.kt` in the TV repository.

* `POST /v1/device`: the TV's signed ask. The first ask binds the TV's own signing key to its id; a later ask with
  another key is refused, so knowing an address is not enough to read that TV's logins. Answers `ready` with the
  lists assigned to it, `waiting` with its short code (shown on the TV and here), or `off`.
* `/admin`: one admin password (environment `ADMIN_PASSWORD`). A left menu of areas: Overview (what needs you: new TVs
  waiting with their code, set up in place with a name and lists; reinstalled TVs to accept; find a TV by its code),
  TVs (a list, then one page per TV with tabs: General, Playlists, Apps, Home screen; each tab saves only its own
  part), Playlists and Apps. A TV can be added by address before it ever calls, named, switched off, given lists,
  and have a reinstalled TV's new key accepted or its key reset. Playlists (Xtream logins
  or M3U addresses, kept once and given to as many devices as needed).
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
download links; default: the address the TV asked).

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
               max_waiting: int | None = None, release_token: str | None = None) -> FastAPI:
    state = state_dir or Path(os.environ.get("STATE_DIR", "/data"))
    release = release_token if release_token is not None else os.environ.get("RELEASE_TOKEN", "")
    tctv_package = os.environ.get("TCTV_PACKAGE", "me.dlewis.tctv")
    public_url = os.environ.get("PUBLIC_URL", "").rstrip("/")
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
        store.x("UPDATE devices SET name = ?, model = ?, app_version = ?, last_seen = ?, version_code = ?, "
                "installed = ? WHERE id = ?", (*info, now, version_code, json.dumps(installed), row["id"]))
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
            f"<title>{e(title)}</title><style>{CSS}</style></head><body>{body}</body></html>",
            headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                     "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'"})

    def plain(body: str) -> HTMLResponse:
        return page("TCTV", f"<main class=solo>{body}</main>")

    def safe_next(raw: Any, default: str = "/admin") -> str:
        """Where a form goes back to: a page of this admin site only."""
        s = str(raw or "")
        if s == "/admin" or (s.startswith("/admin/") and "//" not in s and "\\" not in s and len(s) < 200):
            return s
        return default

    def back(msg: str = "", to: str = "/admin") -> RedirectResponse:
        if msg:
            to += ("&" if "?" in to else "?") + f"m={quote(msg)}"
        return RedirectResponse(to, status_code=303)

    # ------------------------------------------------------------ what the pages share

    def given_of(d: sqlite3.Row) -> dict[int, int]:
        return {r["playlist"]: r["main"] for r in store.q(
            "SELECT playlist, main FROM device_playlists WHERE device = ?", (d["id"],))}

    def wants_of(d: sqlite3.Row) -> set[str]:
        return {r["package"] for r in store.q("SELECT package FROM device_apps WHERE device = ?", (d["id"],))}

    def state_of(d: sqlite3.Row) -> str:
        if d["pending_key"]:
            return "new key"
        if not d["enabled"]:
            return "off"
        if given_of(d) or wants_of(d) or d["launcher_on"]:
            return "ready"
        return "waiting" if d["public_key"] else "not seen"

    STATE_WORDS = {"ready": "Ready", "waiting": "Waiting", "off": "Off", "new key": "Reinstalled",
                   "not seen": "Not seen yet"}

    def pill(state: str) -> str:
        return f"<span class='pill {state.replace(' ', '')}'>{STATE_WORDS.get(state, state)}</span>"

    def tv_name(d: sqlite3.Row) -> str:
        return d["label"] or d["name"] or "Unnamed TV"

    def address_of(d: sqlite3.Row) -> str:
        return d["device_id"][4:].upper() if d["device_id"].startswith("mac:") else "hidden by the TV (Android 11+)"

    def shelf() -> list[sqlite3.Row]:
        return [r for r in (store.newest_apk(x["package"]) for x in store.q(
            "SELECT DISTINCT package FROM apks ORDER BY package")) if r]

    def hidden(t: str, nxt: str) -> str:
        return f"<input type=hidden name=t value={t}><input type=hidden name=next value='{e(nxt)}'>"

    def needs_you() -> list[sqlite3.Row]:
        return [d for d in store.q("SELECT * FROM devices ORDER BY last_seen DESC, id DESC")
                if state_of(d) in ("waiting", "new key")]

    def shell(request: Request, area: str, title: str, body: str, m: str = "", crumb: str = "") -> HTMLResponse:
        t = e(csrf(request))
        need = len(needs_you())
        n_tvs = store.q("SELECT COUNT(*) AS n FROM devices")[0]["n"]
        n_lists = store.q("SELECT COUNT(*) AS n FROM playlists")[0]["n"]
        n_apps = len(shelf())
        items = [("overview", "/admin", "Overview", f"<b class=badge>{need}</b>" if need else ""),
                 ("tvs", "/admin/tvs", "TVs", f"<i>{n_tvs}</i>"),
                 ("playlists", "/admin/playlists", "Playlists", f"<i>{n_lists}</i>"),
                 ("apps", "/admin/apps", "Apps", f"<i>{n_apps}</i>")]
        nav = "".join(f"<a href={href}{' class=on' if key == area else ''}>{label}{extra}</a>"
                      for key, href, label, extra in items)
        note = f"<p class=note>{e(m)}</p>" if m else ""
        return page(f"{title} · TCTV", (
            "<div class=shell><nav class=side><div class=brand>TCTV <span>setup</span></div>"
            f"{nav}<form method=post action=/admin/logout class=out><input type=hidden name=t value={t}>"
            "<button class=link>Sign out</button></form></nav>"
            f"<main>{crumb}<h1>{e(title)}</h1>{note}{body}</main></div>"))

    def playlist_picker(given: dict[int, int], lists: list[sqlite3.Row], compact: bool = False) -> str:
        if not lists:
            return "<p class=muted>No playlists yet. <a href=/admin/playlists>Add one first</a>.</p>"
        rows = []
        for p in lists:
            pid = p["id"]
            n = store.q("SELECT COUNT(*) AS n FROM device_playlists WHERE playlist = ?", (pid,))[0]["n"]
            rows.append(
                f"<tr><td><label class=chk><input type=checkbox name=playlist value={pid}"
                f"{' checked' if pid in given else ''}> {e(p['name'])}</label></td>"
                f"<td class=muted>{'Xtream' if p['type'] == 'xtream' else 'M3U'}</td>"
                + ("" if compact else f"<td class=muted>{n} TV{'' if n == 1 else 's'}</td>")
                + f"<td><label class=chk title='Opens first on the TV'><input type=radio name=main value={pid}"
                f"{' checked' if given.get(pid) else ''}> main</label></td></tr>")
        return f"<table class='grid pick'>{''.join(rows)}</table>"

    @app.get("/")
    def root() -> RedirectResponse:
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/login")
    def login(request: Request, password_in: str = Form("", alias="password")) -> Response:
        if not password:
            return plain("<h1>TCTV setup</h1><p>Set ADMIN_PASSWORD on the server to use this page.</p>")
        if not login_limit.ok(client_ip(request, proxy)):
            return plain("<h1>Too many tries</h1><p>Wait five minutes and try again.</p>")
        if not hmac.compare_digest(password_in.encode(), password.encode()):
            log.warning("admin sign-in refused")
            return plain(LOGIN.replace("{m}", "<p class=bad>That password is not right.</p>"))
        resp = RedirectResponse("/admin", status_code=303)
        resp.set_cookie("tctv_admin", session_token(int(time.time())), max_age=SESSION_S, httponly=True,
                        secure=request.url.scheme == "https" or proxy, samesite="strict", path="/")
        return resp

    @app.post("/admin/logout")
    def logout() -> Response:
        resp = RedirectResponse("/admin", status_code=303)
        resp.delete_cookie("tctv_admin", path="/")
        return resp

    def gate(request: Request) -> Response | None:
        if not password:
            return plain("<h1>TCTV setup</h1><p>Set ADMIN_PASSWORD on the server to use this page.</p>")
        if not signed_in(request):
            return plain(LOGIN.replace("{m}", ""))
        return None

    # ------------------------------------------------------------ Overview: what needs you, then the numbers

    @app.get("/admin")
    def admin(request: Request, m: str = "") -> Response:
        if (shut := gate(request)) is not None:
            return shut
        t = e(csrf(request))
        devices = store.q("SELECT * FROM devices ORDER BY (last_seen IS NULL), last_seen DESC, id DESC")
        lists = store.q("SELECT * FROM playlists ORDER BY name")
        states = [state_of(d) for d in devices]
        newest = store.newest_apk(tctv_package)
        out = ["<div class=tiles>"]
        for label, n, href in (("Ready", states.count("ready"), "/admin/tvs"),
                               ("Waiting", states.count("waiting") + states.count("new key"), "/admin"),
                               ("Off", states.count("off"), "/admin/tvs"),
                               ("Playlists", len(lists), "/admin/playlists")):
            out.append(f"<a class=tile href={href}><b>{n}</b><span>{label}</span></a>")
        out.append(f"<a class=tile href=/admin/apps><b>{e(newest['version_name'] or newest['version_code']) if newest else '–'}"
                   "</b><span>Newest TCTV</span></a></div>")
        out.append("<form method=get action=/admin/find class='row find'>"
                   "<input name=code placeholder='Code on the TV, like 4YR-KGA' required autocomplete=off>"
                   "<button>Find TV</button></form>")
        need = needs_you()
        out.append(f"<h2>Needs you <span class=muted>{len(need) or ''}</span></h2>")
        if not need:
            out.append("<p class='card muted'>Nothing needs you. A new TV shows up here with the code on its screen "
                       "as soon as TCTV opens on it.</p>")
        for d in need:
            code = code_for(d["device_id"])
            meta = f"{e(d['model'] or 'Unknown model')} · {e(d['app_version'] or 'TCTV')} · seen {ago(d['last_seen'])}"
            if d["pending_key"]:
                out.append(
                    f"<div class='card need'><div class=needhead><code class=big>{code}</code>"
                    f"<div><b><a href=/admin/tv/{d['id']}>{e(tv_name(d))}</a></b> {pill('new key')}"
                    f"<br><span class=muted>TCTV was installed again ({e(d['pending_model'])}, "
                    f"{ago(d['pending_seen'])}, key {key_print(d['pending_key'])}). Accept it only if you expected "
                    "this TV to be reinstalled.</span></div></div>"
                    f"<form method=post action=/admin/device/{d['id']}/accept class=row>{hidden(t, '/admin')}"
                    "<button>Accept new key</button></form></div>")
                continue
            out.append(
                f"<div class='card need'><div class=needhead><code class=big>{code}</code>"
                f"<div><b>{e(d['name'] or 'New TV')}</b> {pill('waiting')}<br><span class=muted>{meta}</span></div>"
                f"</div><form method=post action=/admin/device/{d['id']}>{hidden(t, '/admin')}"
                "<input type=hidden name=part value=adopt>"
                f"<p><label>Name <input name=label placeholder='Grandma, den' value='{e(d['label'])}'></label></p>"
                f"{playlist_picker({}, lists, compact=True)}"
                f"<div class=row><button>Set up this TV</button><a href=/admin/tv/{d['id']}>More settings</a>"
                "</div></form></div>")
        seen = [d for d in devices if d["last_seen"]][:6]
        if seen:
            out.append("<h2>Recently seen</h2>" + tv_table(seen))
        return shell(request, "overview", "Overview", "".join(out), m)

    def tv_table(devices: list[sqlite3.Row]) -> str:
        rows = []
        for d in devices:
            st = state_of(d)
            n = len(given_of(d))
            rows.append(
                f"<tr><td><a href=/admin/tv/{d['id']}><b>{e(tv_name(d))}</b></a></td><td>{pill(st)}</td>"
                f"<td><code>{code_for(d['device_id'])}</code></td><td class=muted>{e(d['model'])}</td>"
                f"<td class=muted>{e(d['app_version'])}</td>"
                f"<td class=muted>{n} playlist{'' if n == 1 else 's'}</td>"
                f"<td class=muted>{ago(d['last_seen'])}</td></tr>")
        return ("<table class=grid><thead><tr><th>TV</th><th>Status</th><th>Code</th><th>Model</th><th>TCTV</th>"
                f"<th>Lists</th><th>Seen</th></tr></thead><tbody>{''.join(rows)}</tbody></table>")

    @app.get("/admin/find")
    def find(request: Request, code: str = "") -> Response:
        if (shut := gate(request)) is not None:
            return shut
        want = "".join(ch for ch in code.upper().replace("O", "0").replace("I", "1").replace("L", "1")
                       if ch.isalnum())
        for d in store.q("SELECT id, device_id FROM devices"):
            if code_for(d["device_id"]).replace("-", "") == want:
                return back("", f"/admin/tv/{d['id']}")
        return back(f"No TV has asked with the code {code.strip()[:12]} yet. Open TCTV on that TV first, "
                    "or add it by its address on the TVs page.")

    # ------------------------------------------------------------ TVs

    @app.get("/admin/tvs")
    def tvs(request: Request, m: str = "") -> Response:
        if (shut := gate(request)) is not None:
            return shut
        t = e(csrf(request))
        devices = store.q("SELECT * FROM devices ORDER BY (last_seen IS NULL), last_seen DESC, id DESC")
        out = [f"<details class=card><summary><b>Add a TV by its address</b> <span class=muted>before it ever "
               "opens TCTV</span></summary>"
               f"<form method=post action=/admin/device/new class=row>{hidden(t, '/admin/tvs')}"
               "<input name=device_id placeholder='AA:BB:CC:DD:EE:FF' required>"
               "<input name=label placeholder='Name (Grandma, den)'><button>Add</button></form>"
               "<p class=muted>Or just open TCTV on the TV: it shows up on the Overview with the code on its screen."
               "</p></details>"]
        out.append(tv_table(devices) if devices else "<p class='card muted'>No TVs yet.</p>")
        return shell(request, "tvs", "TVs", "".join(out), m)

    TV_TABS = (("general", "General"), ("playlists", "Playlists"), ("apps", "Apps"), ("home", "Home screen"))

    @app.get("/admin/tv/{row}")
    def tv_page(request: Request, row: int, tab: str = "general", m: str = "") -> Response:
        if (shut := gate(request)) is not None:
            return shut
        rows = store.q("SELECT * FROM devices WHERE id = ?", (row,))
        if not rows:
            return back("That TV is gone.", "/admin/tvs")
        d = rows[0]
        tab = tab if tab in dict(TV_TABS) else "general"
        t = e(csrf(request))
        here = f"/admin/tv/{row}?tab={tab}"
        st = state_of(d)
        crumb = "<p class=crumb><a href=/admin/tvs>TVs</a> /</p>"
        head = (f"<div class=tvhead>{pill(st)} <code>{code_for(d['device_id'])}</code> <span class=muted>"
                f"{e(address_of(d)) + ' · ' if d['device_id'].startswith('mac:') else ''}"
                f"{e(d['model'] or 'Unknown model')} · {e(d['app_version'] or 'TCTV not seen')} · seen "
                f"{ago(d['last_seen'])}</span></div>")
        tabs = "<div class=tabs>" + "".join(
            f"<a href='/admin/tv/{row}?tab={k}'{' class=on' if k == tab else ''}>{label}</a>"
            for k, label in TV_TABS) + "</div>"
        form = (f"<form method=post action=/admin/device/{row} class=card>{hidden(t, here)}"
                f"<input type=hidden name=part value={tab}>")
        out = [head]
        if d["pending_key"]:
            out.append(
                f"<div class='card warn'><form method=post action=/admin/device/{row}/accept class=row>"
                f"{hidden(t, here)}<b>TCTV was installed again</b> <span class=muted>({e(d['pending_model'])}, "
                f"{ago(d['pending_seen'])}, key {key_print(d['pending_key'])}). Accept it only if you expected this "
                "TV to be reinstalled.</span> <button>Accept new key</button></form></div>")
        out.append(tabs)
        if tab == "general":
            out.append(
                form + f"<p><label>Name <input name=label value='{e(d['label'])}' "
                f"placeholder='{e(d['name'] or 'Grandma, den')}'></label></p>"
                f"<p><label class=chk><input type=checkbox name=enabled value=1{' checked' if d['enabled'] else ''}>"
                " On <span class=muted>(off: the TV is told it was switched off and gets nothing)</span></label></p>"
                f"<p><label class=chk><input type=checkbox name=hold_updates value=1"
                f"{' checked' if d['hold_updates'] else ''}> Hold TCTV updates</label></p>"
                "<button>Save</button></form>")
            out.append(
                "<div class=card><dl class=facts>"
                f"<dt>Code</dt><dd><code>{code_for(d['device_id'])}</code></dd>"
                f"<dt>Address</dt><dd>{e(address_of(d))}</dd>"
                f"<dt>Name on the TV</dt><dd>{e(d['name'] or '–')}</dd>"
                f"<dt>Model</dt><dd>{e(d['model'] or '–')}</dd>"
                f"<dt>TCTV</dt><dd>{e(d['app_version'] or '–')}"
                f"{' · build ' + str(d['version_code']) if d['version_code'] else ''}</dd>"
                f"<dt>Last seen</dt><dd>{ago(d['last_seen'])}</dd>"
                f"<dt>Added</dt><dd>{ago(d['created'])}{' by you' if d['added_by_admin'] else ''}</dd>"
                f"<dt>Key</dt><dd>{key_print(d['public_key']) or 'none yet'}</dd></dl></div>")
            out.append(
                "<details class='card danger'><summary><b>Reset or delete</b></summary>"
                "<div class=row>"
                f"<form method=post action=/admin/device/{row}/reset>{hidden(t, here)}"
                f"<button class=ghost{' disabled' if not d['public_key'] else ''}>Reset key</button></form>"
                "<span class=muted>The next TV that asks with this id keeps it.</span></div><div class=row>"
                f"<form method=post action=/admin/device/{row}/delete>{hidden(t, '/admin/tvs')}"
                "<button class='ghost bad'>Delete this TV</button></form>"
                "<span class=muted>If it asks again it shows up as new and waiting.</span></div></details>")
        elif tab == "playlists":
            lists = store.q("SELECT * FROM playlists ORDER BY name")
            out.append(form + "<p class=muted>Tick the lists this TV loads. The main one opens first.</p>"
                       f"{playlist_picker(given_of(d), lists)}<button>Save</button></form>")
        elif tab == "apps":
            wants = wants_of(d)
            has = {a["package"]: a for a in json.loads(d["installed"] or "[]")}
            others = [a for a in shelf() if a["package"] != tctv_package]
            boxes = "".join(
                f"<tr><td><label class=chk><input type=checkbox name=install value='{e(a['package'])}'"
                f"{' checked' if a['package'] in wants else ''}> {e(a['name'])}</label></td>"
                f"<td class=muted>{e(a['version_name'])}</td>"
                f"<td class=muted>{'on the TV' if a['package'] in has else ''}</td></tr>"
                for a in others)
            out.append(form + "<p class=muted>Install these apps. The TV asks the person to confirm each one.</p>"
                       + (f"<table class='grid pick'>{boxes}</table>" if boxes else
                          "<p class=muted>No other apps uploaded. <a href=/admin/apps>Upload one</a>.</p>")
                       + "<button>Save</button></form>")
            listed = "".join(f"<li>{e(a['label'] or p)} <span class=muted>{e(p)}</span></li>"
                             for p, a in sorted(has.items(), key=lambda kv: (kv[1]["label"] or kv[0]).lower()))
            out.append(f"<details class=card><summary><b>On the TV now</b> <span class=muted>{len(has)} apps"
                       "</span></summary>" + (f"<ul class=apps>{listed}</ul>" if listed else
                                              "<p class=muted>The TV lists its apps the next time it asks.</p>")
                       + "</details>")
        else:
            has = {a["package"]: a for a in json.loads(d["installed"] or "[]")}
            tiles_on = [a for a in d["launcher_apps"].split("\n") if a]
            names = {**{a["package"]: a["name"] for a in shelf()}, **{p: a["label"] for p, a in has.items()}}
            tiles = "".join(
                f"<label class='chk tilechk'><input type=checkbox name=tile value='{e(pkg)}'"
                f"{' checked' if pkg in tiles_on else ''}> {e(label or pkg)}</label>"
                for pkg, label in sorted(names.items(), key=lambda kv: (kv[0] not in tiles_on, kv[1].lower()))
                if pkg != tctv_package) or "<p class=muted>The TV lists its apps the next time it asks.</p>"
            out.append(
                form + f"<p><label class=chk><input type=checkbox name=launcher_on value=1"
                f"{' checked' if d['launcher_on'] else ''}> TCTV is this TV's home screen</label></p>"
                f"<p><label class=chk><input type=checkbox name=launcher_guard value=1"
                f"{' checked' if d['launcher_guard'] else ''}> Only these apps</label></p>"
                "<p class=muted>Tiles on its home screen (none ticked: every app)</p>"
                f"<div class=tilegrid>{tiles}</div><button>Save</button></form>")
        return shell(request, "tvs", tv_name(d), "".join(out), m, crumb)

    @app.post("/admin/device/new")
    def device_new(request: Request, t: str = Form(""), device_id: str = Form(""), label: str = Form(""),
                   next: str = Form("")) -> Response:
        to = safe_next(next, "/admin/tvs")
        if not admin_ok(request, t):
            return back("", to)
        did = normalize_device_id(device_id)
        if not did:
            return back("That address is not a network card address (six pairs like AA:BB:CC:DD:EE:FF).", to)
        if (have := store.device(did)) is not None:
            return back(f"{code_for(did)} is already in the list.", f"/admin/tv/{have['id']}")
        rid = store.x("INSERT INTO devices (device_id, label, created, added_by_admin) VALUES (?, ?, ?, 1)",
                      (did, label.strip()[:80], time.time()))
        return back(f"Added {code_for(did)}. Give it playlists; it loads them the next time TCTV starts.",
                    f"/admin/tv/{rid}?tab=playlists")

    @app.post("/admin/device/{row}")
    async def device_save(request: Request, row: int) -> Response:
        """One TV's settings. `part` says which tab sent the form, so a tab saves only its own boxes
        (no `part`: everything, as the first page did)."""
        form = await request.form()
        to = safe_next(form.get("next"), f"/admin/tv/{row}")
        if not admin_ok(request, str(form.get("t") or "")):
            return back("", to)
        if not store.q("SELECT 1 FROM devices WHERE id = ?", (row,)):
            return back("That TV is gone.", "/admin/tvs")
        part = str(form.get("part") or "all")
        if part in ("all", "general"):
            store.x("UPDATE devices SET label = ?, enabled = ?, hold_updates = ? WHERE id = ?",
                    (str(form.get("label") or "").strip()[:80], 1 if form.get("enabled") else 0,
                     1 if form.get("hold_updates") else 0, row))
        if part == "adopt":
            store.x("UPDATE devices SET label = ?, enabled = 1 WHERE id = ?",
                    (str(form.get("label") or "").strip()[:80], row))
        if part in ("all", "playlists", "adopt"):
            picked = {int(str(v)) for v in form.getlist("playlist") if str(v).isdigit()}
            main = str(form.get("main") or "")
            main_id = int(main) if main.isdigit() and int(main) in picked else (min(picked) if picked else None)
            store.x("DELETE FROM device_playlists WHERE device = ?", (row,))
            known = {r["id"] for r in store.q("SELECT id FROM playlists")}
            for pid in sorted(picked & known):
                store.x("INSERT INTO device_playlists (device, playlist, main) VALUES (?, ?, ?)",
                        (row, pid, int(pid == main_id)))
        if part in ("all", "apps"):
            uploaded = {r["package"] for r in store.q("SELECT DISTINCT package FROM apks")}
            store.x("DELETE FROM device_apps WHERE device = ?", (row,))
            for pkg in sorted({str(v) for v in form.getlist("install")} & uploaded - {tctv_package}):
                store.x("INSERT INTO device_apps (device, package) VALUES (?, ?)", (row, pkg))
        if part in ("all", "home"):
            tiles = [str(v) for v in form.getlist("tile") if valid_package(str(v))][:40]
            store.x("UPDATE devices SET launcher_on = ?, launcher_guard = ?, launcher_apps = ? WHERE id = ?",
                    (1 if form.get("launcher_on") else 0, 1 if form.get("launcher_guard") else 0,
                     "\n".join(dict.fromkeys(tiles)), row))
        if part == "all":
            store.x("UPDATE devices SET hold_updates = ? WHERE id = ?", (1 if form.get("hold_updates") else 0, row))
        if part == "adopt":
            d = store.q("SELECT * FROM devices WHERE id = ?", (row,))[0]
            if state_of(d) != "ready":
                return back(f"Saved the name. Tick at least one playlist so {code_for(d['device_id'])} has "
                            "something to load.", f"/admin/tv/{row}?tab=playlists")
            return back(f"{tv_name(d)} is set up. It loads its lists within a minute.", to)
        return back("Saved. The TV picks it up the next time TCTV starts (a waiting TV within a minute).", to)

    @app.post("/admin/device/{row}/reset")
    def device_reset(request: Request, row: int, t: str = Form(""), next: str = Form("")) -> Response:
        to = safe_next(next, f"/admin/tv/{row}")
        if not admin_ok(request, t):
            return back("", to)
        store.x("UPDATE devices SET public_key = NULL, pending_key = NULL WHERE id = ?", (row,))
        return back("Key reset. The next TV that asks with this id keeps it.", to)

    @app.post("/admin/device/{row}/accept")
    def device_accept(request: Request, row: int, t: str = Form(""), next: str = Form("")) -> Response:
        to = safe_next(next, f"/admin/tv/{row}")
        if not admin_ok(request, t):
            return back("", to)
        store.x("UPDATE devices SET public_key = pending_key, pending_key = NULL WHERE id = ? "
                "AND pending_key IS NOT NULL", (row,))
        return back("New key accepted. The TV gets its lists within a minute.", to)

    @app.post("/admin/device/{row}/delete")
    def device_delete(request: Request, row: int, t: str = Form(""), next: str = Form("")) -> Response:
        to = safe_next(next, "/admin/tvs")
        if not admin_ok(request, t):
            return back("", to)
        store.x("DELETE FROM devices WHERE id = ?", (row,))
        return back("Deleted. If that TV asks again it shows up as new and waiting.",
                    "/admin/tvs" if to.startswith(f"/admin/tv/{row}") else to)

    # ------------------------------------------------------------ Apps

    @app.get("/admin/apps")
    def apps_page(request: Request, m: str = "") -> Response:
        if (shut := gate(request)) is not None:
            return shut
        t = e(csrf(request))
        out = [f"<p class=muted>A new TCTV ({e(tctv_package)}) goes to every TV that isn't holding updates. "
               "Other apps go to the TVs they're ticked for (TV, Apps tab).</p>"]
        rows = []
        for a in shelf():
            n = store.q("SELECT COUNT(*) AS n FROM device_apps WHERE package = ?", (a["package"],))[0]["n"]
            who = "every TV" if a["package"] == tctv_package else f"{n} TV{'' if n == 1 else 's'}"
            rows.append(
                f"<tr><td><b>{e(a['name'])}</b><br><span class=muted>{e(a['package'])}</span></td>"
                f"<td>{e(a['version_name'])} <span class=muted>({a['version_code']})</span></td>"
                f"<td class=muted>{a['size'] // (1024 * 1024)} MB</td><td class=muted>{who}</td>"
                f"<td class=muted>{ago(a['created'])}</td>"
                f"<td><form method=post action=/admin/apk/{a['id']}/delete>{hidden(t, '/admin/apps')}"
                "<button class='link bad'>Delete</button></form></td></tr>")
        out.append("<table class=grid><thead><tr><th>App</th><th>Version</th><th>Size</th><th>Goes to</th>"
                   f"<th>Uploaded</th><th></th></tr></thead><tbody>{''.join(rows)}</tbody></table>" if rows else
                   "<p class='card muted'>No apps uploaded yet.</p>")
        out.append(f"<div class=card><b>Upload an APK</b><form method=post action=/admin/apk "
                   f"enctype=multipart/form-data class=row>{hidden(t, '/admin/apps')}"
                   "<input type=file name=file accept='.apk' required>"
                   "<input name=name placeholder='Name (optional)'><button>Upload</button></form></div>")
        return shell(request, "apps", "Apps", "".join(out), m)

    @app.post("/admin/apk")
    async def apk_upload(request: Request) -> Response:
        form = await request.form()
        to = safe_next(form.get("next"), "/admin/apps")
        if not admin_ok(request, str(form.get("t") or "")):
            return back("", to)
        upload = form.get("file")
        if upload is None or isinstance(upload, str):
            return back("Pick an APK file to upload.", to)
        row, why = await save_apk(upload, str(form.get("name") or ""))  # type: ignore[arg-type]
        if row is None:
            return back(why, to)
        return back(f"Uploaded {row['name']} {row['version_name']} ({row['package']}, version {row['version_code']}).",
                    to)

    @app.post("/admin/apk/{aid}/delete")
    def apk_delete(request: Request, aid: int, t: str = Form(""), next: str = Form("")) -> Response:
        to = safe_next(next, "/admin/apps")
        if not admin_ok(request, t):
            return back("", to)
        rows = store.q("SELECT * FROM apks WHERE id = ?", (aid,))
        if rows:
            store.x("DELETE FROM apks WHERE id = ?", (aid,))
            (apk_dir / f"{rows[0]['sha256']}.apk").unlink(missing_ok=True)
        return back("Deleted. TVs keep what they installed; an older upload of the same app is offered again.", to)

    # ------------------------------------------------------------ Playlists

    def playlist_form(t: str, p: sqlite3.Row | None) -> str:
        pid = p["id"] if p else "new"
        servers = "\n".join(json.loads(p["servers"] or "[]")) if p else ""
        xt = not p or p["type"] == "xtream"
        return (
            f"<form method=post action=/admin/playlist/{pid} class=card>{hidden(t, '/admin/playlists')}"
            f"<div class=cols><label>Name <input name=name required value='{e(p['name'] if p else '')}'></label>"
            f"<label>Kind <select name=type><option value=xtream{' selected' if xt else ''}>Xtream login</option>"
            f"<option value=m3u{'' if xt else ' selected'}>M3U address</option></select></label></div>"
            "<fieldset><legend>Xtream login</legend><div class=cols>"
            f"<label>Server <input name=server placeholder='http://provider.example:8080' "
            f"value='{e(p['server'] if p else '')}'></label>"
            f"<label>User <input name=username autocomplete=off value='{e(p['username'] if p else '')}'></label>"
            f"<label>Password <input name=password type=password autocomplete=new-password "
            f"placeholder='{'saved, leave empty to keep' if p and p['password'] else ''}'></label></div>"
            f"<label>Backup servers <span class=muted>(one per line)</span><textarea name=servers rows=2>"
            f"{e(servers)}</textarea></label></fieldset>"
            "<fieldset><legend>M3U address</legend>"
            f"<label>Address <input name=url type=password autocomplete=off "
            f"placeholder='{'saved, leave empty to keep' if p and p['url'] else 'https://…/get.php?…'}'></label>"
            "</fieldset>"
            f"<label>Guide (XMLTV) <span class=muted>optional</span><input name=epg_url "
            f"value='{e(p['epg_url'] if p else '')}'></label>"
            f"<div class=row><button>{'Save' if p else 'Add playlist'}</button></div></form>")

    @app.get("/admin/playlists")
    def playlists_page(request: Request, m: str = "") -> Response:
        if (shut := gate(request)) is not None:
            return shut
        t = e(csrf(request))
        lists = store.q("SELECT * FROM playlists ORDER BY name")
        out = ["<p class=muted>A playlist is kept once here and given to as many TVs as needed. Passwords and M3U "
               "addresses are never shown again.</p>"]
        rows = []
        for p in lists:
            n = store.q("SELECT COUNT(*) AS n FROM device_playlists WHERE playlist = ?", (p["id"],))[0]["n"]
            where = p["server"].split("//", 1)[-1] if p["type"] == "xtream" else "saved address"
            rows.append(
                f"<tr><td><a href=/admin/playlist/{p['id']}><b>{e(p['name'])}</b></a></td>"
                f"<td>{'Xtream' if p['type'] == 'xtream' else 'M3U'}</td><td class=muted>{e(where)}</td>"
                f"<td class=muted>{e(p['username'])}</td><td class=muted>{n} TV{'' if n == 1 else 's'}</td>"
                f"<td class=muted>{'guide' if p['epg_url'] else ''}</td></tr>")
        if rows:
            out.append("<table class=grid><thead><tr><th>Name</th><th>Kind</th><th>Server</th><th>User</th>"
                       f"<th>Given to</th><th></th></tr></thead><tbody>{''.join(rows)}</tbody></table>")
        out.append(f"<details class=add{' open' if not lists else ''}><summary><b>Add a playlist</b></summary>"
                   f"{playlist_form(t, None)}</details>")
        return shell(request, "playlists", "Playlists", "".join(out), m)

    @app.get("/admin/playlist/{pid}")
    def playlist_page(request: Request, pid: int, m: str = "") -> Response:
        if (shut := gate(request)) is not None:
            return shut
        rows = store.q("SELECT * FROM playlists WHERE id = ?", (pid,))
        if not rows:
            return back("That playlist is gone.", "/admin/playlists")
        p = rows[0]
        t = e(csrf(request))
        tvs_on = store.q("SELECT d.* FROM device_playlists dp JOIN devices d ON d.id = dp.device "
                         "WHERE dp.playlist = ? ORDER BY d.label, d.name", (pid,))
        on = ", ".join(f"<a href=/admin/tv/{d['id']}?tab=playlists>{e(tv_name(d))}</a>" for d in tvs_on)
        out = [playlist_form(t, p),
               f"<p class=muted>Given to: {on or 'no TV yet'}.</p>",
               "<details class='card danger'><summary><b>Delete</b></summary>"
               f"<form method=post action=/admin/playlist/{pid}/delete class=row>{hidden(t, '/admin/playlists')}"
               "<button class='ghost bad'>Delete this playlist</button><span class=muted>TVs that had it drop it "
               "the next time they start.</span></form></details>"]
        return shell(request, "playlists", p["name"], "".join(out), m,
                     "<p class=crumb><a href=/admin/playlists>Playlists</a> /</p>")

    @app.post("/admin/playlist/{pid}")
    def playlist_save(request: Request, pid: str, t: str = Form(""), name: str = Form(""), type: str = Form("xtream"),
                      server: str = Form(""), username: str = Form(""), password: str = Form(""),
                      servers: str = Form(""), url: str = Form(""), epg_url: str = Form(""),
                      next: str = Form("")) -> Response:
        to = safe_next(next, "/admin/playlists")
        if not admin_ok(request, t):
            return back("", to)
        old = store.q("SELECT * FROM playlists WHERE id = ?", (int(pid),))[0] if pid.isdigit() else None
        if pid != "new" and old is None:
            return back("That playlist is gone.", to)
        again = f"/admin/playlist/{old['id']}" if old else to
        kind = "m3u" if type == "m3u" else "xtream"
        name = name.strip()[:80]
        server, url, epg_url = server.strip().rstrip("/"), url.strip(), epg_url.strip()
        pw = password or (old["password"] if old else "")
        url = url or (old["url"] if old else "")
        backups = [s.strip().rstrip("/") for s in servers.splitlines() if good_url(s.strip())][:8]
        if not name:
            return back("Give the playlist a name.", again)
        if kind == "xtream" and not (good_url(server) and username.strip() and pw):
            return back("An Xtream login needs a server (http:// or https://), a user and a password.", again)
        if kind == "m3u" and not good_url(url):
            return back("An M3U playlist needs an address starting with http:// or https://.", again)
        if epg_url and not good_url(epg_url):
            return back("The guide address must start with http:// or https://.", again)
        vals = (name, kind, server if kind == "xtream" else "", username.strip() if kind == "xtream" else "",
                pw if kind == "xtream" else "", url if kind == "m3u" else "", json.dumps(backups), epg_url)
        if old is None:
            store.x("INSERT INTO playlists (name, type, server, username, password, url, servers, epg_url) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", vals)
        else:
            store.x("UPDATE playlists SET name = ?, type = ?, server = ?, username = ?, password = ?, url = ?, "
                    "servers = ?, epg_url = ? WHERE id = ?", (*vals, old["id"]))
        return back(f"Playlist {name} saved.", to)

    @app.post("/admin/playlist/{pid}/delete")
    def playlist_delete(request: Request, pid: int, t: str = Form(""), next: str = Form("")) -> Response:
        to = safe_next(next, "/admin/playlists")
        if not admin_ok(request, t):
            return back("", to)
        store.x("DELETE FROM playlists WHERE id = ?", (pid,))
        return back("Playlist deleted. TVs that had it drop it the next time they start.", to)

    return app


LOGIN = ("<h1>TCTV setup</h1>{m}<form method=post action=/admin/login class=row>"
         "<input type=password name=password placeholder=Password autofocus required><button>Sign in</button></form>")

CSS = """
*{box-sizing:border-box}
body{font:14px/1.45 system-ui,-apple-system,sans-serif;background:#0b1a14;color:#e8f0ec;margin:0}
a{color:#9fd3bb;text-decoration:none}a:hover{text-decoration:underline}
.shell{display:grid;grid-template-columns:200px 1fr;min-height:100vh}
.side{background:#081510;border-right:1px solid #1f3b30;padding:16px 10px;position:sticky;top:0;height:100vh;
display:flex;flex-direction:column;gap:2px}
.brand{font-weight:700;font-size:17px;padding:4px 10px 14px}.brand span{color:#8aa89a;font-weight:400}
.side a{display:flex;justify-content:space-between;align-items:center;gap:6px;padding:8px 10px;border-radius:8px;
color:#cfe1d8}
.side a:hover{background:#10241c;text-decoration:none}.side a.on{background:#163428;color:#fff;font-weight:600}
.side a i{font-style:normal;color:#8aa89a;font-size:12px}
.badge{background:#c9922b;color:#1a1000;border-radius:9px;padding:0 7px;font-size:12px}
.side .out{margin-top:auto}
main{max-width:1060px;padding:18px 26px 40px}main.solo{max-width:420px;margin:12vh auto}
h1{font-size:21px;margin:4px 0 12px}h2{font-size:15px;margin:22px 0 8px;text-transform:uppercase;
letter-spacing:.04em;color:#b5cdc1}
.crumb{margin:0;color:#8aa89a;font-size:13px}
input,select,textarea{background:#12271f;color:#e8f0ec;border:1px solid #2c4a3d;border-radius:6px;padding:6px 8px;
font:inherit;max-width:100%}
label input:not([type=checkbox]):not([type=radio]),label select,label textarea{display:block;width:100%;margin-top:3px}
textarea{width:100%}
button{background:#3fa47a;color:#05110c;border:0;border-radius:6px;padding:7px 14px;font-weight:600;cursor:pointer;
font:inherit;font-weight:600}
button.link{background:none;color:#9fd3bb;padding:4px 6px;font-weight:400}
button.ghost{background:none;border:1px solid #2c4a3d;color:#cfe1d8}
button.bad,.bad{color:#ff9a8a}button.ghost.bad{border-color:#7a3a33}button.disabled{opacity:.4}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:6px 0}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px;margin-bottom:8px}
.card{background:#10241c;border:1px solid #1f3b30;border-radius:10px;padding:12px 14px;margin:10px 0}
.card p:first-child{margin-top:0}
.card.warn{border-color:#8a4f1f}.card.danger summary{color:#ff9a8a}
fieldset{border:1px solid #1f3b30;border-radius:8px;margin:8px 0;padding:8px 12px}legend{color:#8aa89a;padding:0 4px}
details>summary{cursor:pointer}details.add{margin:12px 0}details.add>summary{padding:6px 0}
.muted{color:#8aa89a}.note{background:#163428;border:1px solid #2f7d5b;padding:8px 12px;border-radius:8px}
.chk{margin-right:12px;white-space:nowrap}code{background:#163428;padding:1px 6px;border-radius:5px}
code.big{font-size:20px;padding:6px 10px;letter-spacing:.06em;white-space:nowrap}
.pill{font-size:12px;padding:1px 8px;border-radius:9px;background:#2c4a3d;white-space:nowrap}
.pill.ready{background:#2f7d5b}.pill.waiting{background:#8a6d1f}.pill.off{background:#7a3a33}
.pill.newkey{background:#8a4f1f}.pill.notseen{background:#33443d}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin-bottom:14px}
.tile{background:#10241c;border:1px solid #1f3b30;border-radius:10px;padding:10px 14px;color:#e8f0ec}
.tile:hover{border-color:#2f7d5b;text-decoration:none}.tile b{display:block;font-size:22px}
.tile span{color:#8aa89a;font-size:12px}
.find input{flex:1;min-width:220px}
.need{border-color:#8a6d1f}.needhead{display:flex;gap:14px;align-items:center;margin-bottom:8px}
table.grid{width:100%;border-collapse:collapse;background:#10241c;border:1px solid #1f3b30;border-radius:10px;
overflow:hidden;margin:8px 0}
.grid th{text-align:left;font-weight:600;color:#8aa89a;font-size:12px;padding:8px 10px;border-bottom:1px solid #1f3b30}
.grid td{padding:8px 10px;border-top:1px solid #16302a;vertical-align:middle}.grid tr:first-child td{border-top:0}
table.pick{background:none;border:0;width:auto;min-width:340px}
.need label input{max-width:360px}.pick td{padding:5px 8px 5px 0}
.tvhead{margin:-4px 0 10px}
.tabs{display:flex;gap:2px;border-bottom:1px solid #1f3b30;margin:10px 0 4px}
.tabs a{padding:8px 14px;border-radius:8px 8px 0 0;color:#cfe1d8}
.tabs a.on{background:#10241c;border:1px solid #1f3b30;border-bottom-color:#10241c;margin-bottom:-1px;color:#fff;
font-weight:600}
dl.facts{display:grid;grid-template-columns:140px 1fr;gap:4px 12px;margin:0}dl.facts dt{color:#8aa89a}
dl.facts dd{margin:0}
.tilegrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:4px;margin-bottom:10px}
ul.apps{columns:2;margin:6px 0;padding-left:18px}
@media (max-width:760px){.shell{grid-template-columns:1fr}.side{position:static;height:auto;flex-direction:row;
flex-wrap:wrap;border-right:0;border-bottom:1px solid #1f3b30}.brand{width:100%;padding-bottom:6px}
.side .out{margin:0 0 0 auto}main{padding:14px}.grid th:nth-child(n+4),.grid td:nth-child(n+4){display:none}
ul.apps{columns:1}}
"""


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    port = int(os.environ.get("PORT", "8080"))
    # The access log would carry nothing secret (no query strings carry logins here), but it is noise.
    uvicorn.run(create_app(), host="0.0.0.0", port=port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
