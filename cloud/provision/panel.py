"""Server-side client for the activation panel's reseller API.

The API key is only ever sent in the request to the configured HTTPS endpoint, as that API requires.
No request URL, response body, returned M3U address, or credential is logged or included in an error.
Creating a login is a separate, explicit admin action: this module never creates or renews on its own.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_RESPONSE = 64 * 1024
TIMEOUT_S = 15
SUBSCRIPTIONS = ("1", "3", "6", "12")


class PanelError(Exception):
    """A failure that is safe to show an administrator, without keys, URLs, or provider answers."""


@dataclass(frozen=True)
class Login:
    server: str
    username: str
    password: str
    user_id: str = ""
    expires: str = ""


@dataclass(frozen=True)
class Reseller:
    username: str
    enabled: str
    credits: str


class _NoRedirect(HTTPRedirectHandler):
    """Do not forward the key-bearing request URL to a redirect target."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


_opener = build_opener(_NoRedirect())


def _endpoint(base_url: str, api_key: str, params: dict[str, str]) -> str:
    try:
        parts = urlsplit(base_url.strip())
    except ValueError:
        raise PanelError("Set PANEL_API_URL to the panel's HTTPS API address.") from None
    if (parts.scheme.lower() != "https" or not parts.hostname or parts.username or parts.password
            or not api_key or len(api_key) > 500 or any(ord(c) < 32 for c in api_key)):
        raise PanelError("Set PANEL_API_URL and PANEL_API_KEY on the provisioning server.")
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() != "api_key"]
    query.extend(params.items())
    query.append(("api_key", api_key))
    return urlunsplit(("https", parts.netloc, parts.path, urlencode(query), ""))


def api_get(base_url: str, api_key: str, **params: str) -> Any:
    """Call the API once and decode JSON. Errors deliberately omit the URL and response body."""
    url = _endpoint(base_url, api_key, params)
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "TCTV-provisioning/1.0"})
    try:
        with _opener.open(request, timeout=TIMEOUT_S) as response:
            raw = response.read(MAX_RESPONSE + 1)
    except HTTPError as exc:
        raise PanelError(f"The panel request failed (HTTP {exc.code}).") from None
    except (URLError, TimeoutError, OSError, HTTPException):
        raise PanelError("Could not reach the activation panel.") from None
    if len(raw) > MAX_RESPONSE:
        raise PanelError("The panel's answer was too large.")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise PanelError("The panel returned an unreadable answer.") from None


def _answer_row(payload: Any) -> dict[str, Any]:
    row = payload[0] if isinstance(payload, list) and payload else payload
    if not isinstance(row, dict):
        raise PanelError("The panel returned an unexpected answer.")
    if str(row.get("status", "")).lower() not in ("true", "1"):
        raise PanelError("The panel refused the request. Check its API address, key, and account balance.")
    return row


def _credential(value: str) -> bool:
    return bool(value) and len(value) <= 300 and not any(ord(c) < 32 for c in value)


def _login_from_m3u(value: Any) -> Login:
    """The panel returns an M3U URL containing the new Xtream username and password."""
    if not isinstance(value, str):
        raise PanelError("The panel did not return an M3U login with a username and password.")
    try:
        parts = urlsplit(value)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
    except ValueError:
        raise PanelError("The panel did not return an M3U login with a username and password.") from None
    username, password = query.get("username", ""), query.get("password", "")
    if (parts.scheme.lower() not in ("http", "https") or not parts.hostname or parts.username or parts.password
            or not _credential(username) or not _credential(password)):
        raise PanelError("The panel did not return an M3U login with a username and password.")
    return Login(server=f"{parts.scheme.lower()}://{parts.netloc}", username=username, password=password)


def new_m3u(base_url: str, api_key: str, sub: str, package: str, note: str) -> Login:
    """Create one M3U login. Only call this after an explicit admin request: it can spend credit."""
    sub, package = sub.strip(), package.strip()
    if sub not in SUBSCRIPTIONS or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", package):
        raise PanelError("Choose a valid subscription and package for the panel login.")
    note = "".join(c for c in note if c.isprintable()).strip()[:80]
    payload = api_get(base_url, api_key, action="new", type="m3u", sub=sub, pack=package, note=note)
    row = _answer_row(payload)
    login = _login_from_m3u(row.get("url"))
    return Login(server=login.server, username=login.username, password=login.password,
                 user_id=str(row.get("user_id") or "")[:40], expires=str(row.get("expire") or "")[:40])


def reseller_info(base_url: str, api_key: str) -> Reseller:
    """Read account status without creating or renewing a subscription."""
    row = _answer_row(api_get(base_url, api_key, action="reseller_info"))
    return Reseller(username=str(row.get("username") or "")[:80], enabled=str(row.get("enabled") or "")[:20],
                    credits=str(row.get("credits") or "")[:40])
