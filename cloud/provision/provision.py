"""TCTV provisioning server: which playlists a TCTV TV outside the house should load, by its device id.

TCTV's "outside" build (thomascreek-tv, `-Ptctv.distribution=outside`) has no hub. On start it asks this server,
by its network card address (`mac:aa:bb:..`) or, where the system hides that, its system id (`aid:<hex>`). The TV's
side of the contract is `tc-shared/.../Provision.kt` in the TV repository.

* `POST /v1/device`: the TV's signed ask. The first ask binds the TV's own signing key to its id; a later ask with
  another key is refused, so knowing an address is not enough to read that TV's logins. Answers `ready` with the
  lists assigned to it, `waiting` with its short code (shown on the TV and here), or `off`.
* `/admin`: one admin password (environment `ADMIN_PASSWORD`). Devices (add one by address before it ever calls, name
  it, switch it off, give it lists, reset its key) and playlists (Xtream logins or M3U addresses, kept once and given
  to as many devices as needed).
* `GET /health`.

Settings (environment): ADMIN_PASSWORD (required for the admin page), STATE_DIR (default /data: the database and the
cookie secret), TRUST_PROXY (default 1: the client address is the last hop in X-Forwarded-For, as behind Traefik),
MAX_WAITING (default 200 unknown devices before new ones are turned away).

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
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import quote

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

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
"""


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.db.execute("PRAGMA foreign_keys = ON")
            self.db.executescript(SCHEMA)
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
               max_waiting: int | None = None) -> FastAPI:
    state = state_dir or Path(os.environ.get("STATE_DIR", "/data"))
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

    # ------------------------------------------------------------ device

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
            log.warning("device %s refused: another key", code)
            return answer(403, {"status": "refused", "code": code,
                                "message": "Another TV already uses this id. Ask whoever set up your TV to reset it."})
        store.x("UPDATE devices SET name = ?, model = ?, app_version = ?, last_seen = ? WHERE id = ?",
                (*info, now, row["id"]))
        label = row["label"] or None
        if not row["enabled"]:
            log.info("device %s off", code)
            return answer(200, {"status": "off", "code": code, "label": label, "check_after_s": OFF_CHECK_S,
                                "message": "This TV was switched off. Ask whoever set it up."})
        lists = store.lists_for(row["id"])
        if not lists:
            return answer(200, {"status": "waiting", "code": code, "label": label, "check_after_s": WAITING_CHECK_S,
                                "message": f"Not set up yet. Give the code {code} to whoever gave you the app."})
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
        if not any(i["main"] for i in out):
            out[0]["main"] = True
        log.info("device %s ready, %d lists", code, len(out))
        body_out: dict[str, Any] = {"status": "ready", "code": code, "label": label, "playlists": out,
                                    "check_after_s": READY_CHECK_S}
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
            state = "off" if not d["enabled"] else ("ready" if given else seen)
            mac = d["device_id"][4:].upper() if d["device_id"].startswith("mac:") else "address hidden by the TV"
            boxes = "".join(
                f"<label class=chk><input type=checkbox name=playlist value={p['id']}"
                f"{' checked' if p['id'] in given else ''}> {e(p['name'])}</label>"
                f"<label class=chk><input type=radio name=main value={p['id']}"
                f"{' checked' if given.get(p['id']) else ''}> main</label><br>"
                for p in lists) or "<span class=muted>Add a playlist below first.</span>"
            out.append(
                f"<details class=card{' open' if state == 'waiting' else ''}><summary>"
                f"<b>{e(d['label'] or d['name'] or 'Unnamed TV')}</b> "
                f"<span class='pill {state.replace(' ', '')}'>{state}</span>"
                f" <code>{code_for(d['device_id'])}</code> <span class=muted>{e(mac)} · {e(d['model'])} · "
                f"{e(d['app_version'])} · seen {ago(d['last_seen'])}</span></summary>"
                f"<form method=post action=/admin/device/{d['id']}><input type=hidden name=t value={t}>"
                f"<p><label>Name <input name=label value='{e(d['label'])}'></label> "
                f"<label class=chk><input type=checkbox name=enabled value=1"
                f"{' checked' if d['enabled'] else ''}> on</label></p>"
                f"<p>{boxes}</p><button>Save</button></form>"
                f"<div class=row><form method=post action=/admin/device/{d['id']}/reset>"
                f"<input type=hidden name=t value={t}>"
                f"<button class=link{'' if d['public_key'] else ' disabled'}>Reset key "
                f"<span class=muted>{key_print(d['public_key'])}</span></button></form>"
                f"<form method=post action=/admin/device/{d['id']}/delete><input type=hidden name=t value={t}>"
                f"<button class='link bad'>Delete</button></form></div></details>")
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
        return back("Saved. The TV picks it up the next time TCTV starts (a waiting TV within a minute).")

    @app.post("/admin/device/{row}/reset")
    def device_reset(request: Request, row: int, t: str = Form("")) -> Response:
        if not admin_ok(request, t):
            return back()
        store.x("UPDATE devices SET public_key = NULL WHERE id = ?", (row,))
        return back("Key reset. The next TV that asks with this id keeps it.")

    @app.post("/admin/device/{row}/delete")
    def device_delete(request: Request, row: int, t: str = Form("")) -> Response:
        if not admin_ok(request, t):
            return back()
        store.x("DELETE FROM devices WHERE id = ?", (row,))
        return back("Deleted. If that TV asks again it shows up as new and waiting.")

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
.pill.ready{background:#2f7d5b}.pill.waiting{background:#8a6d1f}.pill.off{background:#7a3a33}
"""


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    port = int(os.environ.get("PORT", "8080"))
    # The access log would carry nothing secret (no query strings carry logins here), but it is noise.
    uvicorn.run(create_app(), host="0.0.0.0", port=port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
