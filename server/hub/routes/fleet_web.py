"""The Devices page: health, one-tap commands, rollout, and device-owner setup."""

from __future__ import annotations

import base64
import html
import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import segno
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from ..state import Hub
from .. import tvlauncher, tvnights, tvplace, tvstate, tvs as tvsettings
from ..tvapp import TvAppError
from ..tvbuilds import builds
from ..tvfleet import (SHELL_TEMPLATES, FleetError, _last_command, _shot_path, command, kill_list, policy, rollout,
                       set_kill_list, set_policy, shell, shot_path, start_rollout)
from .admin_ui import Col, Stat, bars, empty, filters, head, section, split, stats, table, tabs
from .admin_web import _csrf, _form_session, _headers, _home_only, _login_page, _nav, _page, _session
from .deps import hub

pages = APIRouter(tags=["admin-web"], include_in_schema=False)
OWNER = "adb shell dpm set-device-owner me.dlewis.thomascreek.tv/.DeviceAdminReceiver"


def _go(path: str, msg: str, tab: str | None = None) -> RedirectResponse:
    return RedirectResponse(f"{path}?m={quote(msg)}" + (f"&tab={quote(tab)}" if tab else ""), status_code=303)


def _open(request: Request, h: Hub) -> dict[str, Any] | None | HTMLResponse:
    _home_only(request, h)
    claims = _session(request, h)
    if not claims:
        return HTMLResponse(_login_page(), headers=_headers())
    return claims


@pages.get("/admin/devices")
async def devices_page(request: Request, h: Hub = Depends(hub)) -> Response:
    claims = _open(request, h)
    if not isinstance(claims, dict):
        return claims
    return HTMLResponse(_devices_html(h, claims, request.query_params.get("m")), headers=_headers())


@pages.get("/admin/devices/provision")
async def provision_page(request: Request, h: Hub = Depends(hub)) -> Response:
    claims = _open(request, h)
    if not isinstance(claims, dict):
        return claims
    return HTMLResponse(_provision_html(h, claims, request, None, None), headers=_headers())


@pages.post("/admin/devices/provision")
async def provision_qr(request: Request, h: Hub = Depends(hub)) -> Response:
    _claims, form = await _form_session(request, h)
    ssid = str(form.get("ssid") or "").strip()
    password = str(form.get("password") or "")
    return HTMLResponse(_provision_html(h, _claims, request, ssid or None, password or None), headers=_headers())


@pages.post("/admin/devices/rollout")
async def devices_rollout(request: Request, h: Hub = Depends(hub)) -> Response:
    _claims, form = await _form_session(request, h)
    stage = form.getlist("stage") if hasattr(form, "getlist") else [form.get("stage")]
    try:
        start_rollout(h, {
            "version_code": form.get("version_code"),
            "stage": [str(item) for item in stage if item],
            "then": "all" if form.get("then") else None,
            "now": bool(form.get("now")),
        })
    except FleetError as exc:
        return _go("/admin/devices", exc.message)
    return _go("/admin/devices", "The first rooms will get that build.")


@pages.post("/admin/devices/kill-list")
async def devices_kill(request: Request, h: Hub = Depends(hub)) -> Response:
    _claims, form = await _form_session(request, h)
    names = [line.strip() for line in str(form.get("packages") or "").splitlines() if line.strip()]
    try:
        set_kill_list(h, names)
    except FleetError as exc:
        return _go("/admin/devices", exc.message)
    return _go("/admin/devices", "Saved the block list.")


@pages.post("/admin/devices/policy")
async def devices_policy(request: Request, h: Hub = Depends(hub)) -> Response:
    _claims, form = await _form_session(request, h)
    blocked = [line.strip() for line in str(form.get("blocked") or "").splitlines() if line.strip()]
    try:
        set_policy(h, {
            "blocked": blocked,
            "restrict_settings": bool(form.get("restrict_settings")),
            "hide_status_bar": bool(form.get("hide_status_bar")),
            "disable_keyguard": bool(form.get("disable_keyguard")),
        })
    except FleetError as exc:
        return _go("/admin/devices", exc.message)
    return _go("/admin/devices", "Saved the policy.")


@pages.post("/admin/devices/{install_id}/command")
async def devices_command(install_id: str, request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    params: dict[str, Any] = {}
    action = str(form.get("action") or "")
    if action == "show_message":
        params = {"style": str(form.get("style") or "toast"), "text": str(form.get("text") or "")}
    elif action == "tv_volume" and str(form.get("level") or "").isdigit():
        params = {"level": int(form.get("level"))}
    elif action == "set_kiosk":
        params = {"on": form.get("on") == "true"}
    elif action == "tv_power":
        params = {"on": form.get("on") == "true"}
    try:
        command(h, install_id, action, params, claims.get("name"))
    except FleetError as exc:
        return _go(f"/admin/devices/{install_id}", exc.message, "remote")
    return _go(f"/admin/devices/{install_id}", "Asked the TV.", "remote")


@pages.post("/admin/devices/{install_id}/remove")
async def devices_remove(install_id: str, request: Request, h: Hub = Depends(hub)) -> Response:
    """Take a test TV or an older copy of a TV off the hub. A house TV in use is never removed from here."""
    _claims, form = await _form_session(request, h)
    r = next((x for x in tvstate.rows(h, include_test=True) if x["id"] == install_id), None)
    if r is None:
        return _go("/admin/devices", "That TV isn't on the hub any more.")
    if not (r["test"] or r["copy_of"]):
        return _go("/admin/devices", f"{r['name']} is a house TV, so it stays. Only test TVs and older copies go "
                                     "from here.")
    h.tv_app.set_tv(install_id, status="revoked")
    h.db.log("tv.remove", "ok", device_id=f"tv:{install_id}", target=install_id,
             params={"why": "test" if r["test"] else "copy", "by": _claims.get("name")}, source="admin")
    return _go("/admin/devices", f"Removed {r['name']}.")


@pages.post("/admin/devices/{install_id}/name")
async def devices_name(install_id: str, request: Request, h: Hub = Depends(hub)) -> Response:
    """A person's name for the TV: every list shows it, and the hub never replaces it (hub/tvboxnames.py)."""
    claims, form = await _form_session(request, h)
    name = " ".join(str(form.get("name") or "").split())[:80]
    if not name:
        return _go(f"/admin/devices/{install_id}", "Type a name first.")
    try:
        h.tv_app.set_tv(install_id, name=name)
    except TvAppError as exc:
        return _go(f"/admin/devices/{install_id}", exc.message)
    h.db.log("tvapp.set_tv", "ok", target=install_id, params={"name": name, "by": claims.get("name")}, source="web")
    return _go(f"/admin/devices/{install_id}", f"Renamed to {name}.")


@pages.post("/admin/devices/{install_id}/room")
async def devices_room(install_id: str, request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    room = str(form.get("room") or "").strip()
    if room and room not in (getattr(h.home, "areas", {}) or {}):
        return _go(f"/admin/devices/{install_id}", "That room isn't in the house.")
    try:
        h.tv_app.set_tv(install_id, room=room or None)
    except TvAppError as exc:
        return _go(f"/admin/devices/{install_id}", exc.message)
    h.db.log("tvapp.set_tv", "ok", target=install_id, params={"room": room or None, "by": claims.get("name")},
             source="web")
    name = ((getattr(h.home, "areas", {}) or {}).get(room) or {}).get("name") or room
    return _go(f"/admin/devices/{install_id}", f"Room set to {name}." if room else "Room cleared.")


@pages.post("/admin/devices/{install_id}/who")
async def devices_who(install_id: str, request: Request, h: Hub = Depends(hub)) -> Response:
    """Who the TV is for: the kids or everyone, and who it opens as (hub/tvplace.py)."""
    claims, form = await _form_session(request, h)
    profile = str(form.get("profile") or "")
    person = str(form.get("opens_as") or "") or None
    try:
        h.tv_app.set_tv(install_id, profile=profile or None, opens_as=person)
    except TvAppError as exc:
        return _go(f"/admin/devices/{install_id}", exc.message)
    h.db.log("tvapp.set_tv", "ok", target=install_id,
             params={"profile": profile or None, "opens_as": person, "by": claims.get("name")}, source="web")
    return _go(f"/admin/devices/{install_id}", "Saved. This is a kids' TV." if profile == "kids" else "Saved.")


@pages.post("/admin/devices/{install_id}/updates")
async def devices_updates(install_id: str, request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    on = str(form.get("updates") or "on") != "off"
    try:
        h.tv_app.set_updates(install_id, on)
    except TvAppError as exc:
        return _go("/admin/devices", exc.message)
    h.db.log("tvapp.set_tv", "ok", target=install_id, params={"updates": on, "by": claims.get("name")}, source="web")
    return _go(f"/admin/devices/{install_id}",
               "This TV gets new builds overnight." if on else "This TV no longer updates by itself.")


@pages.post("/admin/devices/{install_id}/screen")
async def devices_screen(install_id: str, request: Request, h: Hub = Depends(hub)) -> Response:
    """The TV set the box is plugged into: one Home Assistant has, or a typed name."""
    claims, form = await _form_session(request, h)
    if install_id not in h.tv_app.tvs():
        return _go("/admin/devices", "That TV isn't in the house.")
    eid, typed = str(form.get("entity_id") or ""), str(form.get("name") or "").strip()
    old = tvplace.view(h, install_id) or {}
    value: dict[str, Any] | None = None
    if eid:
        value = {"entity_id": eid, "input": old.get("input") if old.get("entity_id") == eid else None}
    elif typed:
        value = {"name": typed}
    try:
        tvplace.set_screen(h, install_id, value)
    except TvAppError as exc:
        return _go(f"/admin/devices/{install_id}", exc.message)
    shown = tvplace.view(h, install_id)
    h.db.log("tvapp.set_tv", "ok", target=install_id, params={"screen": shown, "by": claims.get("name")}, source="web")
    return _go(f"/admin/devices/{install_id}", f"Plugged into {shown['name']}." if shown else "Not plugged into a TV.")


@pages.post("/admin/devices/{install_id}/launcher")
async def devices_launcher(install_id: str, request: Request, h: Hub = Depends(hub)) -> Response:
    _claims, form = await _form_session(request, h)
    picked = form.getlist("app") if hasattr(form, "getlist") else []
    tv = h.tv_app.tvs().get(install_id) or {}
    before = tvlauncher.view(tv)["apps"]
    # Keep the order the tiles already had; new picks go at the end.
    apps = [p for p in before if p in picked] + [str(p) for p in picked if p not in before]
    extra = str(form.get("other") or "").strip()
    if extra:
        apps.append(extra)
    try:
        mode = str(form.get("mode") or "")
        on = mode in ("all", "only") if mode else bool(form.get("on"))
        guard = mode == "only" if mode else bool(form.get("guard"))
        saved = tvlauncher.set_launcher(h, install_id, {
            "on": on,
            "person_id": str(form.get("person_id") or "") or None,
            "apps": apps,
            "guard": guard,
        })
    except tvlauncher.LauncherError as exc:
        return _go(f"/admin/devices/{install_id}", exc.message, "home")
    if not saved["on"]:
        return _go(f"/admin/devices/{install_id}", "The launcher is off. The TV's own home screen comes back.", "home")
    return _go(f"/admin/devices/{install_id}", "Saved. The TV switches in a few seconds.", "home")


@pages.post("/admin/devices/{install_id}/launcher/drop-missing")
async def devices_launcher_drop(install_id: str, request: Request, h: Hub = Depends(hub)) -> Response:
    """Take the picked apps that aren't installed on this TV off its home row."""
    _claims, _form = await _form_session(request, h)
    tv = h.tv_app.tvs().get(install_id) or {}
    hs = tvstate.home_screen(tv)
    if not hs["missing"]:
        return _go(f"/admin/devices/{install_id}", "Every picked app is on this TV.", "home")
    block = tvlauncher.view(tv)
    keep = [p for p in block["apps"] if p not in hs["missing"]]
    try:
        tvlauncher.set_launcher(h, install_id, {**block, "apps": keep, "guard": block["guard"] and bool(keep)})
    except tvlauncher.LauncherError as exc:
        return _go(f"/admin/devices/{install_id}", exc.message, "home")
    gone = len(hs["missing"])
    extra = "" if keep or not block["guard"] else " With nothing left to allow, \"only the picked apps\" is off."
    done = f"Took {gone} app{'s' if gone != 1 else ''} off the list.{extra}"
    return _go(f"/admin/devices/{install_id}", done, "home")


@pages.post("/admin/devices/{install_id}/launcher/store")
async def devices_launcher_store(install_id: str, request: Request, h: Hub = Depends(hub)) -> Response:
    """Open one app's Play Store page on the TV, so someone there can press Install."""
    _claims, form = await _form_session(request, h)
    result = await tvlauncher.open_store(h, install_id, str(form.get("package") or ""))
    return _go(f"/admin/devices/{install_id}", result, "home")


@pages.post("/admin/devices/{install_id}/settings")
async def devices_settings(install_id: str, request: Request, h: Hub = Depends(hub)) -> Response:
    """The settings card: every field in the hub's settings schema. Unticked boxes save as off."""
    _claims, form = await _form_session(request, h)
    path = f"/admin/devices/{install_id}"
    source = str(form.get("copy_from") or "")
    try:
        if source:
            tvsettings.copy(h, install_id, source, by="admin")
            return _go(path, "Copied. The TV takes the settings in a few seconds.", "settings")
        tv = h.tv_app.tvs().get(install_id) or {}
        current = tvsettings.settings_of(tv)
        changes: dict[str, Any] = {}
        for field in tvsettings.SCHEMA:
            key = field["key"]
            top, _, sub = key.partition(".")
            held = current.get(top)
            held = held.get(sub) if sub and isinstance(held, dict) else (None if sub else held)
            if field["type"] == "bool":
                value: Any = bool(form.get(key))
                if not value and held is None:
                    continue  # unticked and never set: the TV keeps its own default
            elif field["type"] == "multi":
                value = [v for v in (form.getlist(key) if hasattr(form, "getlist") else []) if v in field["choices"]]
                if not value and held is None:
                    continue
            else:
                value = str(form.get(key) or "") or None
                if value is None and held is None:
                    continue
            if sub:
                block = dict(changes.get(top) or current.get(top) or {})
                if value is None:
                    block.pop(sub, None)
                else:
                    block[sub] = value
                changes[top] = block
            else:
                changes[top] = value
        changes = {k: v for k, v in changes.items() if v != current.get(k) and not (v is None and k not in current)}
        if changes:
            tvsettings.change(h, install_id, {"settings": changes}, by="admin")
    except tvsettings.TvsError as exc:
        return _go(path, exc.message, "settings")
    return _go(path, "Saved. The TV takes it in a few seconds." if changes else "Nothing changed.", "settings")


def _settings_card(h: Hub, csrf: str, install_id: str) -> str:
    """The TV's settings as the hub keeps them: one form from the shared schema, plus copy from another TV."""
    tv = h.tv_app.tvs().get(install_id) or {}
    current = tvsettings.settings_of(tv)

    def value(key: str) -> Any:
        top, _, sub = key.partition(".")
        v = current.get(top)
        return v.get(sub) if sub and isinstance(v, dict) else (None if sub else v)

    rows = []
    for field in tvsettings.SCHEMA:
        key, label, kind = field["key"], html.escape(field["label"]), field["type"]
        v = value(key)
        name = html.escape(key)
        if kind == "bool":
            rows.append(f"<label><input type=checkbox name={name} value=1 {'checked' if v else ''}> {label}"
                        f"{'' if v is not None else ' <span class=dim>(TV default)</span>'}</label>")
        elif kind == "choice":
            opts = "<option value=''>TV default</option>" + "".join(
                f"<option {'selected' if v == c else ''}>{html.escape(c)}</option>" for c in field["choices"])
            rows.append(f"<label>{label} <select name={name}>{opts}</select></label>")
        else:
            boxes = " ".join(
                f"<label style='display:inline-flex;gap:4px'><input type=checkbox name={name} value='{html.escape(c)}' "
                f"{'checked' if isinstance(v, list) and c in v else ''}> {html.escape(c)}</label>" for c in field["choices"])
            rows.append(f"<div>{label}: {boxes}</div>")
    device = current.get("device") if isinstance(current.get("device"), dict) else {}
    kept = ", ".join(f"{html.escape(p)} {len(v)}" for p, v in device.items() if isinstance(v, dict))
    others = [(i, t.get("name") or i) for i, t in h.tv_app.tvs().items()
              if i != install_id and t.get("status") == "approved" and tvsettings.settings_of(t)]
    copy = ""
    if others:
        options = "".join(f"<option value='{html.escape(i)}'>{html.escape(str(n))}</option>" for i, n in others)
        copy = (f"<form method=post action='/admin/devices/{html.escape(install_id)}/settings' class=fform>"
                f"<input type=hidden name=csrf value={csrf}><select name=copy_from>{options}</select>"
                f"<button class=ghost>Copy every setting from that TV</button></form>")
    rev = int(tv.get("settings_rev") or 0)
    return f"""<h2>Settings</h2>
<div class=card><form method=post action='/admin/devices/{html.escape(install_id)}/settings' class=edit>
<input type=hidden name=csrf value={csrf}>
<p class=dim>Kept on the hub; the TV only caches them. A person's own choices (on their phone) sit on top while they watch.
Change {rev}{f', last by {html.escape(str(tv.get("settings_by")))}' if tv.get('settings_by') else ''}.
{f'Other app settings kept: {kept}.' if kept else ''}</p>
{''.join(rows)}
<button>Save settings</button></form>{copy}</div>
"""


@pages.post("/admin/devices/{install_id}/shell")
async def devices_shell(install_id: str, request: Request, h: Hub = Depends(hub)) -> Response:
    claims, form = await _form_session(request, h)
    body: dict[str, Any] = {"template": str(form.get("template") or "")} if form.get("template") else {"command": str(form.get("command") or "")}
    try:
        result = shell(h, install_id, body, claims.get("name"), True)
    except FleetError as exc:
        return _go(f"/admin/devices/{install_id}", exc.message)
    if result.get("ok") is False:
        return _go(f"/admin/devices/{install_id}", result.get("message") or "Shell commands are off.")
    return _go(f"/admin/devices/{install_id}", "Asked the TV.")


@pages.get("/admin/devices/{install_id}")
async def device_page(install_id: str, request: Request, h: Hub = Depends(hub)) -> Response:
    claims = _open(request, h)
    if not isinstance(claims, dict):
        return claims
    q = request.query_params
    return HTMLResponse(_device_html(h, claims, install_id, q.get("m"), q.get("tab")), headers=_tv_headers())


@pages.get("/admin/devices/{install_id}/screenshot")
async def device_shot(install_id: str, request: Request, h: Hub = Depends(hub)) -> Response:
    """The TV's last screenshot, for the signed-in admin page only."""
    claims = _open(request, h)
    if not isinstance(claims, dict):
        return claims if claims is not None else Response(status_code=401)
    if install_id not in (h.tv_app.tvs() or {}):
        return Response(status_code=404)
    try:
        path = shot_path(h, install_id)
    except FleetError:
        return Response(status_code=404)
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


SIG_LABEL = (("app", "App"), ("report", "Device report"), ("link", "Network debugging"))
APPLE_SIG_LABEL = (("app", "App"), ("report", "Device report"), ("link", "Home Assistant"))
EXPLAIN = {
    "app": "The Thomas Creek TV app checks in every 30 seconds while it's open.",
    "report": "Sent by the app every 15 minutes, even when it's closed: health, and the apps the TV can open.",
    "link": "The hub's own link to the box. It sets the home screen and installs builds without anyone at the TV.",
}
# What an Apple TV can and can't do, said plainly (tvOS has no network debugging and no background reports).
APPLE_EXPLAIN = {
    "app": "The Thomas Creek TV app checks in every 30 seconds while it's open, and takes play, stop and messages "
           "from the phone then.",
    "report": "tvOS stops apps soon after they close and never lets one list the other apps, so an Apple TV has no "
              "background report. The App row above is what the hub hears.",
    "link": "Apple TV has no network debugging. Home Assistant's Apple TV remote is the hub's way in instead: it "
            "turns the TV on and off, opens apps and presses keys, even when Thomas Creek is closed. New builds "
            "come from TestFlight, which updates the app by itself.",
}


def _chip(level: str, text: str) -> str:
    return f"<span class='chip {html.escape(level)}'>{html.escape(text)}</span>"


def _sig(key: str, label: str, sig: dict[str, str]) -> str:
    tip = html.escape(f"{label}: {sig['text']}")
    return f"<span class='sig {html.escape(sig['state'])}' title='{tip}'><i></i>{html.escape(label)}</span>"


def _ico(label: str) -> str:
    return f"<span class=ico title='{html.escape(label)}'>{html.escape((label or '?')[:1].upper())}</span>"


TV_CSS = (Path(__file__).parent / "tvs_admin.css").read_text()


def _tv_page(title: str, body: str) -> str:
    """The suite page with the TVs styles added (kept in their own file so the shared CSS stays the menu's)."""
    if "</aside>" in body:
        return _page(title, body.replace("</aside>", f"</aside><style>{TV_CSS}</style>", 1))
    return _page(title, f"<style>{TV_CSS}</style>{body}")


def _tv_headers() -> dict[str, str]:
    """The admin headers, plus pictures from the hub itself (the TV's last screenshot)."""
    out = dict(_headers())
    out["Content-Security-Policy"] = out["Content-Security-Policy"] + "; img-src 'self'"
    return out


def _wifi(bars: int | None) -> str:
    if not bars:
        return ""
    return "<span class=tv-wifi aria-hidden=true>" + "".join(
        f"<i{' class=on' if n <= bars else ''}></i>" for n in range(1, 5)) + "</span>"


def _uptime(seconds: Any) -> str | None:
    if not isinstance(seconds, (int, float)) or seconds <= 0:
        return None
    s = int(seconds)
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s // 3600} h"
    return f"{s // 86400} d {s % 86400 // 3600} h"


def _now_card(r: dict[str, Any], link: bool = True) -> str:
    """A dark "on screen" card: the room, what plays, who is watching, how far in."""
    e = html.escape
    n = r["now"] or {}
    bits = [x for x in (n.get("kind"), f"Channel {n['number']}" if n.get("number") else None,
                        n.get("left")) if x]
    who = n.get("watcher") or r.get("picked")
    room = r["room_name"] if r["room_name"] and (not link or r["room_name"] != r["name"]) else None
    sub = " · ".join(([e(room)] if room else []) + ([f"for {e(who)}"] if who else []))
    prog = (f"<div class=tv-prog><i style='width:{int(n['progress'])}%'></i></div>"
            if n.get("progress") is not None else "")
    bg = "" if r["foreground"] else " · in the background"
    tag = "a" if link else "div"
    href = f" href='/admin/devices/{e(r['id'])}'" if link else ""
    return (f"<{tag} class=tv-card{href}><div class=k><i></i>{e(r['name'] if link else 'On screen now')}{e(bg)}</div>"
            f"<div class=t>{e(n.get('title') or '')}</div>"
            f"<div class=s>{e(' · '.join(bits))}{'<br>' if bits else ''}{sub}</div>{prog}</{tag}>")


def _meters(r: dict[str, Any]) -> str:
    d = r.get("device") or {}
    out = []
    if isinstance(d.get("temperature"), (int, float)):
        hot = " class=hot" if r.get("health") == "hot" else ""
        out.append(f"<span{hot} title='Temperature'><em>{int(d['temperature'])}°</em></span>")
    if isinstance(d.get("storage"), int):
        out.append(f"<span title='Storage used'>disk <em>{d['storage']}%</em></span>")
    if d.get("net_kind") == "ethernet":
        out.append("<span title='Wired network'>wired</span>")
    elif d.get("bars"):
        out.append(f"<span title='Wi-Fi {html.escape(str(d.get('rssi')))} dBm'>{_wifi(d['bars'])}</span>")
    if not out:
        return "<span class=dim>—</span>"
    stale = " tv-dim' title='From its last report, before it went quiet" if r["state"] == "off" else ""
    return f"<div class='tv-meters{stale}'>{''.join(out)}</div>"


def _group(r: dict[str, Any]) -> str:
    """One filter group per TV by its state. What is playing has its own strip above the table."""
    if r["state"] in ("bad", "warn"):
        return "attn"
    return "off" if r["state"] == "off" else "on"


GROUPS = (("attn", "Needs a look"), ("on", "Working"), ("off", "Off"))
# Screens other than TVs (the wall tablets, Dec 23 2026) will join this list as their own kind; the search box
# already narrows by kind words ("apple", "android", "kids").

LIVE_JS = """<script>
(()=>{const box=document.getElementById('live');if(!box)return;
async function tick(){if(document.hidden||document.activeElement&&document.activeElement.closest('form'))return;
const bar=box.querySelector('.filters'),on=bar&&bar.querySelector('.fchip.on'),q=bar&&bar.querySelector('input');
const g=on?on.dataset.group:'',text=q?q.value:'';
try{const r=await fetch(location.href,{credentials:'same-origin',cache:'no-store'});if(!r.ok)return;
const d=new DOMParser().parseFromString(await r.text(),'text/html').getElementById('live');if(!d)return;
box.innerHTML=d.innerHTML;const nb=box.querySelector('.filters');if(!nb)return;
const ni=nb.querySelector('input');if(ni)ni.value=text;
const c=[...nb.querySelectorAll('.fchip')].find(x=>x.dataset.group===g);if(c)c.click();else if(ni)ni.dispatchEvent(new Event('input',{bubbles:true}))
}catch(e){}}
document.addEventListener('click',ev=>{const p=ev.target.closest('[data-pick]');if(!p)return;
const c=[...box.querySelectorAll('.fchip')].find(x=>x.dataset.group===p.dataset.pick);if(c)c.click()});
setInterval(tick,20000);})();
</script>"""


def _summary(rows: list[dict[str, Any]]) -> str:
    total = len(rows)
    apple = sum(1 for r in rows if r["apple"])
    on = sum(1 for r in rows if r["state"] != "off")
    playing = sum(1 for r in rows if r["playing"])
    attn = [r for r in rows if r["state"] in ("bad", "warn")]
    late = sum(1 for r in rows if r["behind"] and not r["updated"])
    kinds = " · ".join(x for x in (f"{total - apple} Android" if total - apple else "",
                                   f"{apple} Apple" if apple else "") if x)
    level = "bad" if any(r["state"] == "bad" for r in attn) else "warn" if attn else "ok"
    return stats([
        Stat("TVs", total, kinds),
        Stat("On now", on, f"{total - on} off or asleep" if total - on else "every TV"),
        Stat("Playing", playing, ", ".join(r["name"] for r in rows if r["playing"])[:60]),
        Stat("Need a look", len(attn), ", ".join(r["name"] for r in attn)[:60] or "nothing to do", level,
             "#tvlist" if attn else ""),
        Stat("Update waiting", late, "Android TVs behind the newest build" if late else "all up to date",
             "warn" if late else "ok", "#updates"),
    ]).replace("href='#tvlist'", "href='#tvlist' data-pick=attn", 1)


def _tv_cell(r: dict[str, Any]) -> str:
    e = html.escape
    where = " · ".join(e(x) for x in (r["room_name"], r["model_name"] or r["platform"]) if x)
    kid = " <span class=tag>Kids</span>" if r.get("kids") else ""
    return (f"<a class=name data-ref='tv:{e(r['id'])}' href='/admin/devices/{e(r['id'])}'>{e(r['name'])}</a>{kid}"
            f"<div class=s>{where}</div>")


def _state_cell(r: dict[str, Any]) -> str:
    return f"{_chip(r['state'], r['label'])}<div class=s>heard {html.escape(r['last_text'])}</div>"


def _now_cell(r: dict[str, Any]) -> str:
    e = html.escape
    if r["playing"]:
        n = r["now"] or {}
        extra = " · ".join(x for x in (n.get("kind"), n.get("left")) if x)
        return f"<div>{e(r['playing'])}</div>" + (f"<div class=s>{e(extra)}</div>" if extra else "")
    if r["last_played"]:
        return f"<span class=tv-last>Last: {e(r['last_played'])}</span>"
    return "<span class=dim>Nothing playing</span>"


def _signals_cell(r: dict[str, Any]) -> str:
    short = (("app", "App"), ("report", "Report"), ("link", "Home Assistant" if r["apple"] else "Debugging"))
    return "".join(_sig(k, label, r["signals"][k]) for k, label in short)


def _home_cell(r: dict[str, Any]) -> str:
    home = r["home"]
    if r["apple"]:
        return "<span class=dim>Apple TV home</span>"
    if home["mode"] == "tv_own":
        return "<span class=dim>TV's own home</span>"
    tone = "bad" if home["state"] == "bad" else "warn"
    cls = "" if home["state"] == "ok" else f" style='color:var(--{tone})'"
    return (f"<div>{'Only picked apps' if home['mode'] == 'only' else 'Thomas Creek home'}</div>"
            f"<div class=s{cls}>{html.escape(home['line'])}</div>")


def _version_cell(r: dict[str, Any]) -> str:
    version = f"<code>{html.escape(str(r['version'] or '?'))}</code>"
    if r["updated"]:
        return version + " <span class='chip'>updated</span><div class=s>counts once it's opened</div>"
    return version + (f" <span class='chip warn'>{r['behind']} behind</span>" if r["behind"] else "")


TV_COLS = (
    Col("TV", _tv_cell, sort=lambda r: str(r["name"]).lower()),
    Col("State", _state_cell, sort=lambda r: tvstate.RANK.get(r["state"], 9)),
    Col("On screen", _now_cell, sort=lambda r: r["playing"] or ""),
    Col("Signals", _signals_cell, wide=True),
    Col("Health", lambda r: _meters(r), sort=lambda r: (r.get("device") or {}).get("temperature") or 0, wide=True),
    Col("Home screen", _home_cell, wide=True),
    Col("Version", _version_cell, sort=lambda r: r["behind"], wide=True),
)


def _search_words(r: dict[str, Any]) -> str:
    return " ".join(str(x) for x in (r["name"], r["room_name"], r["model_name"], r["platform"], r["version"],
                                     r["playing"], r["label"], "kids" if r.get("kids") else "",
                                     "apple" if r["apple"] else "android") if x)


def _extra_html(extra: list[dict[str, Any]], rows: list[dict[str, Any]], csrf: str) -> str:
    """Test TVs and stale copies, folded away and out of every count."""
    if not extra:
        return ""
    e = html.escape
    names = {r["id"]: r["name"] for r in rows}
    items = []
    for r in sorted(extra, key=lambda x: (not x["test"], str(x["name"]).lower())):
        why = ("Older copy of the live " + e(names.get(r["copy_of"], r["name"])) + ", from before a reinstall"
               if r["copy_of"] else "Test TV (an agent let it in, or an emulator or simulator)")
        remove = (f"<form method=post action='/admin/devices/{e(r['id'])}/remove' class=inline>"
                  f"<input type=hidden name=csrf value={csrf}><button class='light small'>Remove</button></form>")
        items.append(f"<div class=item><div class=grow><div class=t>{_tv_cell(r)}</div><div class=s>{why}</div></div>"
                     f"<div class=s>heard {e(r['last_text'])}</div>{remove}</div>")
    tests = sum(1 for r in extra if r["test"])
    copies = len(extra) - tests
    words = " and ".join(x for x in (f"{tests} test TV{'s' if tests != 1 else ''}" if tests else "",
                                      f"{copies} older cop{'ies' if copies != 1 else 'y'}" if copies else "") if x)
    return (f"<details class=tv-extra style='margin-top:12px'><summary>{e(words)}, not counted above</summary>"
            "<div class='card list pad'>" + "".join(items) + "</div>"
            "<p class=dim>The hub forgets test TVs after a week without use. Remove takes one off now; a real TV "
            "that comes back simply asks to join again.</p></details>")


def _devices_html(h: Hub, claims: dict[str, Any], msg: str | None) -> str:
    csrf = _csrf(claims)
    e = html.escape
    every = tvstate.rows(h, include_test=True)
    rows = [r for r in every if not r["test"] and not r["copy_of"]]
    extra = [r for r in every if r["test"] or r["copy_of"]]
    if rows:
        counts = {g: sum(1 for r in rows if _group(r) == g) for g, _ in GROUPS}
        groups = [("", "All", len(rows))] + [(g, label, counts[g]) for g, label in GROUPS if counts[g]]
        table_html = (filters("tvs", placeholder="Find a TV, room, model or show", groups=groups)
                      + table(TV_COLS, rows, id="tvs", search=_search_words, group=_group,
                              row_level=lambda r: r["state"] if r["state"] in ("bad", "warn") else ""))
    else:
        table_html = empty("No TVs have joined yet",
                           "Install Thomas Creek TV on a box, open it once on the home Wi-Fi, and approve it on the "
                           "iPhone.", action="<a class='btn light' href=/admin/devices/provision>Set up a new box</a>")
    playing = [r for r in rows if r["playing"]]
    now_html = ("<div class=tv-now>" + "".join(_now_card(r) for r in playing) + "</div>") if playing else (
        empty("Nothing is playing on any TV right now.", compact=True))
    live = (f"<div id=live>{_summary(rows) if rows else ''}{section('On the TVs now')}{now_html}"
            f"{section('Every TV', 'Click a heading to sort.', id='tvlist')}{table_html}{_extra_html(extra, rows, csrf)}</div>")
    blocked = "\n".join(kill_list(h)["packages"])
    chosen = policy(h)
    top = head("TVs", "Every TV in the house, what's on it, and whether it needs anything. A TV counts as off only "
                      "when its app and its background report are both quiet. The page refreshes by itself.",
               actions="<a class='btn light' href=/admin/devices/apps>Other apps</a> "
                       "<a class='btn light' href=/admin/devices/provision>Set up a new box</a>", flash=msg)
    return _tv_page("TVs · Thomas Creek Hub", f"""
{_nav("/admin/devices", h)}
{top}
{live}
{_updates_html(h, csrf, rows)}
<details style="margin-top:18px"><summary>Rules for every Android TV: blocked apps and lock-down</summary>
<h3>Block list</h3>
<div class=card><form method=post action=/admin/devices/kill-list class=edit>
<input type=hidden name=csrf value={csrf}>
<div class=dim>Apps removed from every TV on sight (one package name a line).</div>
<textarea name=packages rows=6>{e(blocked)}</textarea>
<div><button>Save block list</button></div></form></div>
<h3>Policy</h3>
<div class=card><form method=post action=/admin/devices/policy class=edit>
<input type=hidden name=csrf value={csrf}>
<textarea name=blocked rows=3 placeholder="Blocked apps">{e(chr(10).join(chosen['blocked']))}</textarea>
<label><input type=checkbox name=restrict_settings {'checked' if chosen['restrict_settings'] else ''}> Restrict settings</label>
<label><input type=checkbox name=hide_status_bar {'checked' if chosen['hide_status_bar'] else ''}> Hide the status bar</label>
<label><input type=checkbox name=disable_keyguard {'checked' if chosen['disable_keyguard'] else ''}> Keyguard off</label>
<div><button>Save policy</button></div></form></div></details>
{LIVE_JS}
""")


def _updates_html(h: Hub, csrf: str, rows: list[dict[str, Any]]) -> str:
    """Which build each Android TV runs, next to the newest on the hub, and the rollout form."""
    e = html.escape
    android = [r for r in rows if not r["apple"]]
    latest = h.tv_app.latest() or {}
    newest = str(latest.get("versionName") or "")
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in android:
        groups.setdefault(str(r["version"] or "Unknown"), []).append(r)
    order = sorted(groups.items(), key=lambda kv: (kv[1][0]["behind"], kv[0] == "Unknown", kv[0]))

    def level(version: str, members: list[dict[str, Any]]) -> str:
        if version == "Unknown" or not newest:
            return "off"
        return "ok" if all(m["updated"] or not m["behind"] for m in members) else "warn"

    parts = [(f"{version} · {', '.join(m['name'] for m in members)}", len(members), level(version, members))
             for version, members in order]
    behind = [r for r in android if r["behind"] and not r["updated"]]
    updated = [r for r in android if r["updated"]]
    if not android:
        state = "<p class=dim>No Android TVs yet. Apple TVs update themselves from TestFlight.</p>"
    elif not newest:
        state = ("<div class=dim>No TV build is stored on the hub yet, so it can't tell which TVs are behind. "
                 f"Apple TVs update themselves from TestFlight.</div>{split(parts)}")
    else:
        line = " ".join(x for x in (
            f"{len(behind)} of {len(android)} Android TVs are behind." if behind else "",
            f"{len(updated)} updated, waiting to be opened." if updated else "",
            "" if behind or updated else f"All {len(android)} Android TVs run the newest build.") if x)
        state = (f"<div class=dim>Newest on the hub: <code>{e(newest)}</code> · {e(line)} "
                 f"Apple TVs update themselves from TestFlight.</div>{split(parts)}")
    tvs = h.tv_app.tvs()
    notes = [(r, tvnights.note(h, r["id"], tvs.get(r["id"]) or {}) or "It gets the new build tonight.")
             for r in behind + updated]
    held = "".join(f"<li><b>{e(r['name'])}</b> ({e(str(r['version']))}): {e(why)}</li>" for r, why in notes)
    if held:
        state += f"<ul class=dim>{held}</ul>"
    stored = builds(h.tv_app)
    current = rollout(h)["rollout"]
    roll = ""
    if current:
        stage = ", ".join(f"{s['name']} ({s['status']})" for s in current["stage"])
        roll = (f"<div class=callout>Rollout of build {e(str(current['version_code']))} is {e(str(current['state']))}: "
                f"{e(stage)}. The rest: {e(str(current['rest']))}.</div>")
    if not stored:
        form = ("<p class=dim>No TV builds are stored on the hub yet. A build appears here once it's published from "
                "the Mac.</p>")
    else:
        options = "".join(f"<option value={row['version_code']}>{e(str(row['version_name']))}</option>"
                          for row in stored)
        checks = "".join(
            f"<label><input type=checkbox name=stage value={e(r['id'])}> {e(r['name'])}"
            f"{' <span class=dim>(' + e(str(r['version'])) + ')</span>' if r['version'] else ''}</label>"
            for r in android)
        form = (f"<form method=post action=/admin/devices/rollout class=edit>"
                f"<input type=hidden name=csrf value={csrf}>"
                f"<label class=dim>Build <select name=version_code>{options}</select></label>"
                f"<div class=dim>First TVs:</div>{checks}"
                "<label><input type=checkbox name=then value=all checked> Then the rest, once those are fine</label>"
                "<label><input type=checkbox name=now value=1> Install now instead of the next quiet moment</label>"
                "<div><button>Start rollout</button></div></form>")
    return (f"{section('Updates', id='updates')}<div class='card pad'>{state}{roll}"
            f"<details style='margin-top:10px'{' open' if behind and stored else ''}>"
            "<summary>Roll out a build</summary>"
            f"{form}</details></div>")


TABS = (("status", "Status"), ("week", "Past week"), ("home", "Home screen"), ("settings", "Settings"),
        ("remote", "Remote and commands"))


def _device_html(h: Hub, claims: dict[str, Any], install_id: str, msg: str | None, tab: str | None = None) -> str:
    csrf = _csrf(claims)
    r = tvstate.one(h, install_id)
    if r is None:
        return _tv_page("TVs", _nav("/admin/devices", h) + head("TVs", crumbs=[("/admin/devices", "TVs")])
                        + empty("That TV isn't in the house", "It may have been removed.",
                                action="<a class='btn light' href=/admin/devices>All TVs</a>"))
    tabs_list = [t for t in TABS if not (r["apple"] and t[0] == "home")]
    tab = tab if tab in {t[0] for t in tabs_list} else "status"
    base = f"/admin/devices/{install_id}"
    nav = tabs([(f"{base}?tab={k}", label) for k, label in tabs_list], f"{base}?tab={tab}")
    if tab == "home":
        body = _launcher_card(h, csrf, install_id)
    elif tab == "settings":
        body = _settings_card(h, csrf, install_id)
    elif tab == "remote":
        body = _remote_html(h, csrf, install_id, r)
    elif tab == "week":
        body = _week_html(h, install_id)
    else:
        body = f"<div id=live>{_status_html(h, install_id, r, csrf)}</div>{LIVE_JS}"
    sub = " · ".join(str(x) for x in (r["room_name"], r["model_name"] or r["platform"], r["version"]) if x)
    top = head(str(r["name"]), sub, crumbs=[("/admin/devices", "TVs")], actions=_chip(r["state"], r["label"]),
               flash=msg)
    return _tv_page(f"{r['name']} · TVs", f"""
{_nav("/admin/devices", h)}
{top}
{nav}
{body}
""")


# How each chart reads: a fixed scale where one exists (percentages), and the line where the hub starts to worry.
CHARTS = (("cpu", "CPU", "%", (0, 100), None), ("ram", "Memory", "%", (0, 100), None),
          ("storage", "Storage used", "%", (0, 100), 90), ("temperature", "Temperature", " °C", None, "hot"),
          ("ping", "Ping to the hub", " ms", None, None), ("rssi", "Wi-Fi signal", " dBm", (-90, -30), None))


def _spark(points: list[tuple[float, float]], lo: float, hi: float, start: float, end: float,
           limit: float | None = None) -> str:
    """A small line chart as inline SVG: time across, value up, with the worry line dashed when there is one."""
    w, ht = 240.0, 56.0
    span = (hi - lo) or 1.0
    width = (end - start) or 1.0

    def xy(t: float, v: float) -> str:
        x = (t - start) / width * w
        y = ht - (min(max(v, lo), hi) - lo) / span * ht
        return f"{x:.1f},{y:.1f}"

    line = " ".join(xy(t, v) for t, v in points)
    first = (points[0][0] - start) / width * w
    last = (points[-1][0] - start) / width * w
    area = f"{first:.1f},{ht} {line} {last:.1f},{ht}"
    worry = ""
    if limit is not None and lo < limit < hi:
        y = ht - (limit - lo) / span * ht
        worry = f"<line class=limit x1=0 x2={w:.0f} y1={y:.1f} y2={y:.1f} />"
    return (f"<svg viewBox='0 0 {w:.0f} {ht:.0f}' preserveAspectRatio=none role=img>"
            f"<polygon class=area points='{area}' />{worry}<polyline class=line points='{line}' /></svg>")


def _charts_html(h: Hub, install_id: str, hours: int = 24) -> str:
    from ..tvfleet import _cfg, _history

    now = time.time()
    start = now - hours * 3600
    saved = [p for p in (_history(h).get(install_id) or []) if isinstance(p, dict) and float(p.get("t") or 0) >= start]
    hot = float(getattr(_cfg(h), "hot_c", 0) or 0) or None
    cards = []
    for key, label, unit, scale, limit in CHARTS:
        pts = [(float(p["t"]), float(p[key])) for p in saved if isinstance(p.get(key), (int, float))]
        if len(pts) < 2:
            continue
        values = [v for _, v in pts]
        worry = hot if limit == "hot" else limit if isinstance(limit, (int, float)) else None
        lo: float
        hi: float
        if scale:
            lo, hi = float(scale[0]), float(scale[1])
        else:
            lo, hi = min(values), max(values)
            pad = max(1.0, (hi - lo) * 0.25)
            lo, hi = max(0.0, lo - pad), hi + pad
            if worry and worry > hi:
                worry = None
        cur = values[-1]
        tone = ""
        if (key == "storage" and cur >= 90) or (key == "temperature" and hot and cur >= hot):
            tone = " bad"
        elif key == "rssi" and cur < -75:
            tone = " warn"
        cards.append(
            f"<div class='tv-chart{tone}'><div class=top><span>{label}</span><b>{cur:.0f}{unit}</b></div>"
            f"{_spark(pts, lo, hi, start, now, worry)}"
            f"<div class=foot><span>{hours} h ago</span><span>low {min(values):.0f} · high {max(values):.0f}</span>"
            f"<span>now</span></div></div>")
    if not cards:
        return ""
    return f"<h2>Last {hours} hours</h2><div class=tv-charts>{''.join(cards)}</div>"


def _facts_html(h: Hub, r: dict[str, Any]) -> str:
    e = html.escape
    d = r.get("device") or {}
    rows: list[tuple[str, str]] = []
    who = "Whoever picks"
    home = r["home"]
    if home and home.get("person_id"):
        person = next((p for p in tvlauncher._people(h) if str(p.get("id")) == home["person_id"]), None)
        if person:
            who = str(person.get("name"))
    opens = (h.tv_app.tvs().get(r["id"]) or {}).get("opens_as")
    if opens and who == "Whoever picks":
        who = next((str(p.get("name")) for p in tvlauncher._people(h) if str(p.get("id")) == opens), who)
    rows.append(("Opens as", e(who)))
    rows.append(("Profile", "Kids" if r["profile"] == "kids" else "Grown-ups"))
    screen = tvplace.view(h, r["id"])
    if screen:
        port = f" · {screen['input']}" if screen.get("input") else ""
        rows.append(("Plugged into", e(f"{screen['name']}{port}")))
    late = (" · updated, not opened yet" if r["updated"]
            else f" · <span style='color:var(--warn)'>{r['behind']} behind</span>" if r["behind"] else "")
    rows.append(("App", f"<code>{e(str(r['version'] or '?'))}</code>{late}"))
    if d.get("android"):
        rows.append(("Android", e(str(d["android"]))))
    if d.get("net_kind") == "ethernet":
        rows.append(("Network", "Wired"))
    elif d.get("ssid") or d.get("rssi") is not None:
        rssi = f" · {e(str(d['rssi']))} dBm" if d.get("rssi") is not None else ""
        rows.append(("Wi-Fi", f"{_wifi(d.get('bars'))}{e(str(d.get('ssid') or 'Wi-Fi'))}{rssi}"))
    up = _uptime(d.get("uptime_s"))
    if up:
        rows.append(("Up for", up))
    if isinstance(d.get("free_mb"), int):
        rows.append(("Free storage", f"{d['free_mb'] / 1024:.1f} GB"))
    if isinstance(d.get("remote_battery"), (int, float)):
        rows.append(("Remote battery", f"{int(d['remote_battery'])}%"))
    rows.append(("Control", e(r["control"])))
    return "<dl class=tv-facts>" + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in rows) + "</dl>"


def _status_html(h: Hub, install_id: str, r: dict[str, Any], csrf: str = "") -> str:
    e = html.escape
    why = ""
    if r["why"]:
        level = "bad" if r["state"] == "bad" else "warn" if r["state"] == "warn" else ""
        link = (f" <a href='/admin/devices/{e(install_id)}?tab=home'>Open the home screen</a>"
                if r["label"] == "Home screen differs" else "")
        why = f"<div class='callout {level}'><b>{e(r['label'])}.</b> {e(r['why'])}{link}</div>"
    explain = APPLE_EXPLAIN if r["apple"] else EXPLAIN
    labels = APPLE_SIG_LABEL if r["apple"] else SIG_LABEL
    rows = "".join(
        f"<div class=item><span class='sig {e(r['signals'][k]['state'])}'><i></i></span>"
        f"<div class=grow><div class=t>{label}</div><div class=s>{explain[k]}</div></div>"
        f"<div class=s style='max-width:45%;text-align:right'>{e(r['signals'][k]['text'])}</div></div>"
        for k, label in labels)
    if r["now"]:
        hero = _now_card(r, link=False)
    else:
        last = f"Last played {e(r['last_played'])}" if r["last_played"] else "Nothing playing"
        is_open = r["signals"]["app"]["state"] == "ok"
        state = "App open" if is_open else "App closed"
        hero = (f"<div class='tv-card idle{' open' if is_open else ''}'><div class=k><i></i>{state}</div>"
                f"<div class=t>{last}</div>"
                f"<div class=s>Last heard {e(r['last_text'])}</div></div>")
    return f"""{why}
<div class=tv-hero>{hero}{_facts_html(h, r)}</div>
<h2>Why it's in this state</h2><div class='card list'>{rows}</div>
{_charts_html(h, install_id)}
<h2>Name, room and who it's for</h2>
<div class='card pad tv-names'><form method=post action='/admin/devices/{e(install_id)}/name'
 class=tv-form><input type=hidden name=csrf value={csrf}>
<input name=name value='{e(r['name'], quote=True)}' maxlength=80 aria-label='Name'> <button class=light>Rename</button></form>{_room_form(h, csrf, install_id, r)}
{_who_form(h, csrf, install_id, r)}{_screen_form(h, csrf, install_id)}{_night_form(h, csrf, install_id, r)}</div>"""


EXIT_WORDS = {"anr": "Froze (not responding)", "crash": "Crashed", "crash_native": "Crashed (native)",
              "low_memory": "Closed for memory", "excessive_resource_usage": "Closed for using too much",
              "initialization_failure": "Failed to start", "package_updated": "Updated", "user_requested": "Closed",
              "user_stopped": "Force-stopped", "signaled": "Ended by the system", "exit_self": "Closed itself"}


def _week_html(h: Hub, install_id: str) -> str:
    from .. import tvweek

    w = tvweek.week(h, install_id)
    e = html.escape
    names = _channel_names(h, {str(p["key"]) for d in w["days"] for p in d["played"]})
    last = (h.tv_app.tvs().get(install_id) or {}).get("playing")
    if isinstance(last, dict) and last.get("channel_key") and last.get("name"):
        names.setdefault(str(last["channel_key"]), str(last["name"]))
    rows = []
    for d in w["days"]:
        first, last = (str(d[k] or "")[11:16] for k in ("first_heard", "last_heard"))
        played = ", ".join(f"{e(names.get(str(p['key']), str(p['key'])))} {p['min']} min" for p in d["played"]) or (
            "<span class=dim>nothing</span>")
        n = d["problems"]
        bad = f" <span class='chip bad'>{n} problem{'s' if n != 1 else ''}</span>" if n else ""
        rows.append(f"<tr><td><b>{e(d['day'])}</b>{bad}</td><td>{e(first)}–{e(last)}</td>"
                    f"<td>{d['on_screen_min']} min</td>"
                    f"<td>{d['playing_min']} min</td><td class=wide>{played}</td></tr>")
    table = (f"<div class='card scroll' style='padding:0'><table class=tvs><thead><tr><th>Day</th><th>App heard</th>"
             f"<th>On screen</th><th>Playing</th><th class=wide>Most played</th></tr></thead><tbody>{''.join(rows)}"
             "</tbody></table></div>") if rows else (
        "<div class='card pad dim'>The app hasn't checked in this week.</div>")
    items = []
    for ev in w["events"]:
        if ev["kind"] == "exit":
            what = EXIT_WORDS.get(str(ev.get("reason")), str(ev.get("reason")))
            extra = " · ".join(x for x in (str(ev.get("description") or ""),
                                           f"{ev['pss_mb']} MB" if ev.get("pss_mb") else "") if x)
        elif ev["kind"] == "version":
            what, extra = f"Updated to {ev.get('version')}", f"from {ev.get('from')}"
        else:
            what = "A film sent nothing at first" if ev.get("silent") else "A play didn't start"
            after = ev.get("after_s")
            extra = " · ".join(x for x in (
                f"login {ev['login']}" if ev.get("login") else "",
                f"after {after} s" if isinstance(after, int) else "",
                f"then login {ev['next']}" if ev.get("next") else "", str(ev.get("message") or "")) if x)
        tone = " style='color:var(--bad)'" if ev["problem"] else ""
        items.append(f"<div class=item><div class=grow><div class=t{tone}>{e(what)}</div>"
                     f"<div class=s>{e(extra)}</div></div>"
                     f"<div class=s>{e(str(ev['at'])[5:16].replace('T', ' '))}</div></div>")
    events = (f"<div class='card list'>{''.join(items)}</div>" if items
              else "<div class='card pad dim'>No crashes, freezes or failed plays.</div>")
    chart = _week_chart(h, w["days"]) if any(d["on_screen_min"] or d["playing_min"] for d in w["days"]) else ""
    return f"""{f"<h2>Seven days</h2>{chart}" if chart else ""}<h2>Each day</h2>{table}
<h2>Problems and updates</h2>{events}
<p class=dim>{e(w['note'])}</p>"""


def _channel_names(h: Hub, keys: set[str]) -> dict[str, str]:
    """Channel names for the keys a week played, from the house lineup (one read, no provider call)."""
    if not keys:
        return {}
    names: dict[str, str] = {}
    try:
        for row in h.tv_app._lineup().get("channels") or []:
            if row.get("key") in keys and row.get("name"):
                names[str(row["key"])] = str(row["name"])
    except Exception:  # noqa: BLE001
        return names
    return names


def _week_chart(h: Hub, days: list[dict[str, Any]]) -> str:
    """Minutes on screen for each of the last seven days; hover a day for playing time and problems."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    by_day = {d["day"]: d for d in days}
    today = datetime.now(ZoneInfo(h.config.hub.timezone)).date()
    points: list[tuple[str, float | None]] = []
    for n in range(6, -1, -1):
        day = today - timedelta(days=n)
        d = by_day.get(day.isoformat())
        label = day.strftime("%a")
        if d:
            label += f" ({d['playing_min']} min playing{', problems' if d.get('problems') else ''})"
        points.append((label, float(d["on_screen_min"]) if d else None))
    bad = any(d.get("problems") for d in days)
    return f"<div class='card pad'>{bars(points, unit='min on screen', every=1, level='warn' if bad else '')}</div>"


def _room_form(h: Hub, csrf: str, install_id: str, r: dict[str, Any]) -> str:
    """The house room the TV is in: Now playing, the remote's guess and Home's room cards use it."""
    house = getattr(h.home, "areas", {}) or {}
    areas = sorted(((aid, str((a or {}).get("name") or aid)) for aid, a in house.items()), key=lambda x: x[1].casefold())
    if not areas:
        return ""
    current = str(r.get("room") or "")
    opts = "<option value=''>No room</option>" + "".join(
        f"<option value='{html.escape(aid, quote=True)}'{' selected' if aid == current else ''}>"
        f"{html.escape(name)}</option>"
        for aid, name in areas)
    return (f"<form method=post action='/admin/devices/{html.escape(install_id)}/room' class=inline "
            "style='margin-top:10px'>"
            f"<input type=hidden name=csrf value={csrf}><select name=room aria-label='Room'>{opts}</select> "
            f"<button class=light>Set room</button></form>")


def _who_form(h: Hub, csrf: str, install_id: str, r: dict[str, Any]) -> str:
    """Kids or everyone, and who the app opens as. Both save together; a kids' TV only takes a child."""
    e = html.escape
    kids = r["profile"] == "kids"
    current = str((h.tv_app.tvs().get(install_id) or {}).get("opens_as") or "")
    opts = "<option value=''>Ask who's watching</option>" + "".join(
        f"<option value='{e(p['id'], quote=True)}'{' selected' if p['id'] == current else ''}>Open as {e(p['name'])}"
        "</option>" for p in tvplace.people(h))
    return (f"<form method=post action='/admin/devices/{e(install_id)}/who' class=inline style='margin-top:10px'>"
            f"<input type=hidden name=csrf value={csrf}><select name=profile aria-label='Who it is for'>"
            f"<option value=adult{'' if kids else ' selected'}>For everyone</option>"
            f"<option value=kids{' selected' if kids else ''}>Kids' TV</option></select> "
            f"<select name=opens_as aria-label='Opens as'>{opts}</select> <button class=light>Save</button></form>")


def _night_form(h: Hub, csrf: str, install_id: str, r: dict[str, Any]) -> str:
    """The switch for overnight updates (hub/tvnights.py). An Apple TV gets its app another way."""
    if r["apple"]:
        return ""
    off = bool((h.tv_app.tvs().get(install_id) or {}).get("updates_off"))
    return (f"<form method=post action='/admin/devices/{html.escape(install_id)}/updates' class=inline "
            f"style='margin-top:10px'><input type=hidden name=csrf value={csrf}>"
            f"<select name=updates aria-label='Updates'><option value=on>Install updates overnight</option>"
            f"<option value=off{' selected' if off else ''}>Don't update by itself</option></select> "
            "<button class=light>Save</button></form>")


def _screen_form(h: Hub, csrf: str, install_id: str) -> str:
    """Which TV set a box is plugged into: one from Home Assistant, or its name typed in."""
    e = html.escape
    now = tvplace.view(h, install_id) or {}
    listed = tvplace.screens(h, install_id)
    picked = now.get("entity_id") or next(
        (s["entity_id"] for s in listed if s.get("by_name") and s["name"] == now.get("name")), None)
    opts = "<option value=''>Not set, or not in this list</option>" + "".join(
        f"<option value='{e(s['entity_id'], quote=True)}'"
        f"{' selected' if s['entity_id'] == picked else ''}>{e(s['name'])}</option>"
        for s in listed)
    typed = "" if picked else str(now.get("name") or "")
    return (f"<form method=post action='/admin/devices/{e(install_id)}/screen' class=inline style='margin-top:10px'>"
            f"<input type=hidden name=csrf value={csrf}><span class=dim>Plugged into</span> "
            f"<select name=entity_id aria-label='Plugged into'>{opts}</select> "
            f"<input name=name value='{e(typed, quote=True)}' maxlength=80 placeholder='or type its name' "
            f"aria-label='TV name'> <button class=light>Save</button></form>")


def _remote_html(h: Hub, csrf: str, install_id: str, r: dict[str, Any]) -> str:
    buttons = [
        ("restart_app", "Restart the app", {}),
        ("screenshot", "Take a screenshot", {}),
        ("tv_power", "Turn the TV off", {"on": "false"}),
        ("reboot", "Reboot", {}),
        ("set_kiosk", "Lock to the launcher", {"on": "true"}),
        ("set_kiosk", "Leave the launcher", {"on": "false"}),
    ]
    forms = []
    for action, label, extra in buttons:
        hidden = "".join(f"<input type=hidden name={html.escape(key)} value={html.escape(value)}>" for key, value in extra.items())
        forms.append(
            f"<form method=post action='/admin/devices/{html.escape(install_id)}/command' class=inline>"
            f"<input type=hidden name=csrf value={csrf}><input type=hidden name=action value={action}>{hidden}"
            f"<button class=light>{label}</button></form>")
    note = (f"<form method=post action='/admin/devices/{html.escape(install_id)}/command' class=fform>"
            f"<input type=hidden name=csrf value={csrf}><input type=hidden name=action value=show_message>"
            f"<input name=text placeholder='Dinner in 5 minutes'><input type=hidden name=style value=toast>"
            f"<button class=light>Show it on the TV</button></form>")
    shell_html = ""
    if r.get("capability") == "root":
        shells = "".join(
            f"<form method=post action='/admin/devices/{html.escape(install_id)}/shell' class=inline>"
            f"<input type=hidden name=csrf value={csrf}><input type=hidden name=template value={html.escape(name)}>"
            f"<button class=light>{html.escape(name)}</button></form>"
            for name in SHELL_TEMPLATES)
        free = ""
        if h.config.tv_fleet.shell:
            free = (f"<form method=post action='/admin/devices/{html.escape(install_id)}/shell' class=fform>"
                    f"<input type=hidden name=csrf value={csrf}><input name=command placeholder='One command'>"
                    f"<button class=light>Run</button></form>")
        shell_html = (f"<details style='margin-top:18px'><summary>Advanced: shell commands</summary>"
                      f"<div class='card pad'><div class=factions>{shells}</div>{free}</div></details>")
    if r["apple"]:
        return ("<div class='card pad dim'>The Apple TV takes commands through the Thomas Creek app only "
                "(play, stop, notes from the phone).</div>")
    e = html.escape
    last = _last_command(h, install_id)
    done = ""
    if last:
        word = "worked" if last.get("ok") else "didn't work" if last.get("ok") is False else "sent"
        tone = "" if last.get("ok") is not False else " warn"
        detail = f" {e(str(last.get('detail')))}" if last.get("detail") else ""
        done = (f"<div class='callout{tone}'>Last command: <b>{e(str(last.get('action')).replace('_', ' '))}</b> "
                f"{word}.{detail} <span class=dim>{e(str(last.get('at') or '')[5:16].replace('T', ' '))}</span></div>")
    shot = ""
    path = _shot_path(h, install_id)
    if path.is_file():
        taken = tvstate.ago(path.stat().st_mtime, time.time())
        shot = (f"<h2>Last screenshot</h2><div class='card pad'><img class=tv-shot alt='The TV screen' loading=lazy "
                f"src='/admin/devices/{e(install_id)}/screenshot?t={int(path.stat().st_mtime)}'>"
                f"<div class=dim style='margin-top:6px'>Taken {e(taken)}. "
                "Take a new one with the button above.</div></div>")
    asleep = "" if r["state"] != "off" else (
        "<div class=callout>The app is quiet, so the TV will only see these once it opens Thomas Creek again.</div>")
    return f"""{asleep}{done}<h2>Quick</h2><div class='card pad'><div class=factions>{''.join(forms)}</div>
<div class=dim style='margin-top:8px'>The TV answers in a few seconds while the app is running.</div></div>
<h2>Show a note on screen</h2><div class='card pad'>{note}</div>{shot}{shell_html}"""


MODES = (
    ("tv_own", "The TV's own home screen", "Thomas Creek is just an app. Nothing is hidden or blocked."),
    ("all", "Thomas Creek home, every app allowed",
     "Thomas Creek opens when the TV turns on, with your picked apps as its tiles. "
     "Other apps still open from the TV's menu."),
    ("only", "Thomas Creek home, only the picked apps",
     "Good for a kids' TV. Any app that isn't picked sends the TV back home. Pick only apps installed on this TV."),
)


def _launcher_card(h: Hub, csrf: str, install_id: str) -> str:
    """The home screen: what you asked for next to what the TV reports, the three modes, who, and the app tiles."""
    tv = h.tv_app.tvs().get(install_id) or {}
    hs = tvstate.home_screen(tv)
    e = html.escape
    installed = {a["package"]: a["label"] for a in hs["installed"]}
    names = lambda pkgs: "".join(_ico(tvstate.app_name(p, installed)) for p in pkgs)  # noqa: E731
    mode_name = {k: t for k, t, _ in MODES}[hs["mode"]]
    applied = hs["applied"] or {}
    when = f" · {tvstate.ago(applied.get('at'), time.time())}" if applied.get("at") else ""
    listed = (f"Apps listed {tvstate.ago(hs['listed_at'], time.time())}" if hs["listed_at"]
              else "The TV hasn't listed its apps yet")
    asked = names(hs["asked"]) or "<span class=dim>Every app on the TV</span>"
    if hs["mode"] == "tv_own":
        asked, shows = "", "<span class=dim>Its own home screen</span>"
    else:
        shows = names(hs["shows"]) or "<span class=dim>No app tiles</span>"
    said = f"<div class=dim>{e(str(applied.get('note')))}{e(when)}</div>" if applied.get("note") else ""
    level = hs["state"]
    verdict = ("Matches" if level == "ok" else "Different")
    why = hs["why"] or "The TV can show what you asked for."
    versus = f"""<div class=versus>
<div><span class=dim>You asked for</span><b>{e(mode_name)}</b><div class=icos>{asked}</div></div>
<div><span class=dim>The TV reports · {e(listed)}</span><b>{e(hs['line'])}</b><div class=icos>{shows}</div></div>
<div class='why {e(level)}'>{_chip(level, verdict)}<div>{e(why)}{said}</div></div></div>"""
    fix = ""
    changed = applied.get("changes") or []
    if changed:
        # What the hub changed on the box, each with the line that undoes it, so a bad state can be put back by hand.
        rows = "".join(f"<div class=item><div class=grow>{e(str(c.get('what')))}"
                       f"<div class=dim>Undo over network debugging: <code>{e(str(c.get('undo')))}</code></div></div></div>"
                       for c in changed)
        fix += (f"<details class=card style='margin-top:12px'><summary class=pad><b>What the hub changed on this TV</b> "
                f"<span class=dim>{len(changed)}</span></summary><div class=list style='padding:0 16px'>{rows}</div>"
                "<div class='pad dim'>Choosing \"The TV's own home screen\" below puts the home app and the helper back.</div>"
                "</details>")
    if hs["missing"]:
        rows = "".join(
            f"<div class=item><div class=grow><b>{e(tvstate.app_name(p, installed))}</b> <span class=dim>{e(p)}</span></div>"
            f"<form method=post action='/admin/devices/{e(install_id)}/launcher/store' class=inline>"
            f"<input type=hidden name=csrf value={csrf}><input type=hidden name=package value='{e(p)}'>"
            f"<button class='light small'>Open in the Play Store on the TV</button></form></div>"
            for p in hs["missing"])
        them = "it" if len(hs["missing"]) == 1 else "them"
        fix += f"""<div class='card' style='margin-top:12px'><div class=pad><b>Not installed on this TV</b>
<div class=dim>Install them on the TV, then open Thomas Creek TV once so it lists them,
or take them off the list.</div></div>
<div class='list' style='padding:0 16px'>{rows}</div>
<div class=pad><form method=post action='/admin/devices/{e(install_id)}/launcher/drop-missing' class=inline>
<input type=hidden name=csrf value={csrf}><button class=light>Take {them} off the list</button></form></div></div>"""
    people = tvlauncher._people(h)
    choices = "<option value=''>Whoever picks on the TV</option>" + "".join(
        f"<option value='{e(p['id'])}' {'selected' if p['id'] == hs['person_id'] else ''}>"
        f"{e(p['name'])}{' (child: kids rows only)' if p['role'] == 'child' else ''}</option>" for p in people)
    modes = "".join(
        f"<label class=mode><input type=radio name=mode value={k} {'checked' if k == hs['mode'] else ''}>"
        f"<span><b>{e(t)}</b><span>{e(d)}</span></span></label>" for k, t, d in MODES)
    order = hs["asked"] + [p for p in installed if p not in hs["asked"] and p != h.tv_app.cfg.package]
    tiles = "".join(
        f"<label class='apptile{'' if p in installed or not hs['known'] else ' missing'}'>"
        f"<input type=checkbox name=app value='{e(p)}' "
        f"{'checked' if p in hs['asked'] else ''}>{_ico(tvstate.app_name(p, installed))}<span style='min-width:0'>"
        f"<span class=nm>{e(tvstate.app_name(p, installed))}</span><span class=st>"
        f"{'Installed' if p in installed else 'Not on this TV' if hs['known'] else 'Picked'}</span></span></label>"
        for p in order)
    if not tiles:
        tiles = "<p class=dim>The TV hasn't listed its apps yet. Open Thomas Creek TV on it once.</p>"
    on_row = hs["shows"] if hs["asked"] else list(installed)[:6]
    preview_apps = ["Thomas Creek"] + [tvstate.app_name(p, installed) for p in on_row]
    if hs["mode"] == "tv_own":
        inner = "<div style='color:#9fb0aa'>The TV's own launcher. Thomas Creek is one of its apps.</div>"
    else:
        inner = "<div class=tiles2>" + "".join(f"<div class=pt>{e(n)}</div>" for n in preview_apps) + "</div>"
        if hs["mode"] == "only":
            inner += "<div style='font-size:11px;color:#9fb0aa'>Other apps are blocked</div>"
    preview = ("<div class=preview><div class=row1><span>Thomas Creek</span><span>Home row as the TV shows it now</span></div>"
               + inner + "</div>")
    return f"""<h2>Right now</h2>{versus}{fix}
<h2>Preview</h2>{preview}
<form method=post action='/admin/devices/{e(install_id)}/launcher' class=edit>
<input type=hidden name=csrf value={csrf}>
<h2>1 · What the TV opens to</h2><div class=modes>{modes}</div>
<h2>2 · Who's watching</h2><select name=person_id>{choices}</select>
<div class=dim>Counts only while Thomas Creek is the home screen. To open the app as someone on any TV, use
"Open as" on the Status tab.</div>
<h2>3 · Apps on the home row</h2><div class=dim>Ticked apps become the tiles, in this order. None ticked shows every app
(not allowed with "only the picked apps").</div>
<div class=apps>{tiles}</div>
<input name=other placeholder="Another app by package name, e.g. com.netflix.ninja">
<div><button>Send to TV</button></div></form>"""


def _provision_html(h: Hub, claims: dict[str, Any], request: Request, ssid: str | None, password: str | None) -> str:
    rows = builds(h.tv_app)
    origin = str(request.base_url).rstrip("/")
    payload = ""
    qr = ""
    if rows:
        digest = base64.urlsafe_b64encode(bytes.fromhex(rows[0]["sha256"])).decode()
        body = {
            "android.app.extra.PROVISIONING_DEVICE_ADMIN_COMPONENT_NAME":
                "me.dlewis.thomascreek.tv/me.dlewis.thomascreek.tv.DeviceAdminReceiver",
            "android.app.extra.PROVISIONING_DEVICE_ADMIN_PACKAGE_DOWNLOAD_LOCATION": f"{origin}/tv",
            "android.app.extra.PROVISIONING_DEVICE_ADMIN_PACKAGE_CHECKSUM": digest,
            "android.app.extra.PROVISIONING_SKIP_ENCRYPTION": True,
            "android.app.extra.PROVISIONING_LEAVE_ALL_SYSTEM_APPS_ENABLED": True,
        }
        if ssid and password is not None:
            body["android.app.extra.PROVISIONING_WIFI_SSID"] = ssid
            body["android.app.extra.PROVISIONING_WIFI_PASSWORD"] = password
            body["android.app.extra.PROVISIONING_WIFI_SECURITY_TYPE"] = "WPA"
        encoded = json.dumps(body, separators=(",", ":"))
        qr = f"<div class=qr>{segno.make(encoded).svg_inline(scale=4)}</div>"
        if not password:
            payload = f"<pre><code>{html.escape(json.dumps(body, indent=2))}</code></pre>"
    if password:
        payload += "<p class=dim>The Wi-Fi is in the QR only.</p>"
    csrf = _csrf(claims)
    script = "#!/bin/sh\nadb install -r ThomasCreekTV.apk\n" + OWNER
    return _page("Set up a box", f"""
{_nav("/admin/devices", h)}
<h1>Set up a box</h1>
<ol>
<li>Factory reset the box and skip the Google account.</li>
<li>Install the app from the same /tv link as Downloads.</li>
<li>Run this one command.</li>
</ol>
<pre><code>{html.escape(OWNER)}</code></pre>
<pre><code>{html.escape(script)}</code></pre>
<p>Certified Google TV often has no QR screen and rejects that command once the setup wizard has finished. If debugging cannot be turned on, the box stays a normal app.</p>
{qr}{payload}
<form method=post action=/admin/devices/provision class=edit>
<input type=hidden name=csrf value={csrf}>
<input name=ssid placeholder="Wi-Fi name">
<input type=password name=password placeholder="Wi-Fi password" autocomplete=off>
<button class=ghost>Put Wi-Fi in the QR</button>
</form>
<p class=dim>The password is not saved.</p>
<p><a href=/admin/devices>All TVs</a></p>
""")
