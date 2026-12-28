"""The last playback request per installation. Delivery and observation are separate."""
from __future__ import annotations

import time
from typing import Any

from .home import iso
from .tvapp_common import COMMAND_TTL_S

ACTIVE = ("sent", "received")
START_S = 35    # from taking a title to its picture, the same wait as the wall's (hub/wallmedia.py)
PRESS_S = 10    # a button, or a stop
WORDS = {"sent": "Waiting for the player", "received": "Player received the request",
         "failed": "Player couldn't do that. Try again.", "timed_out": "No confirmation. Check the player.",
         "started": "Playing", "paused": "Paused", "resumed": "Resumed", "stopped": "Stopped",
         "seeked": "Position updated", "superseded": "Replaced by a newer request"}


def identity(item: Any) -> list[Any]:
    for key in ("episode_id", "movie_id", "channel_key"):
        if item and item.get(key):
            return [key, item[key], item.get("start") if key == "channel_key" else None]
    return []


def binding(tv: dict[str, Any]) -> list[Any]:
    return [tv.get(k) for k in ("status", "room", "profile", "media_entity", "approved_at", "opens_as")]


def current(app: Any, target: str) -> dict[str, Any]:
    row: dict[str, Any] = app.db.kv_get("playback.v1." + target) or {}
    if not row or row["binding"] != binding(app.tvs().get(target) or {}):
        return {}
    if row["phase"] in ACTIVE and time.time() >= row["deadline"]:
        row["phase"] = "timed_out"
        app.db.kv_set("playback.v1." + target, row)
    return row


def begin(app: Any, target: str, command: dict[str, Any]) -> None:
    button = str(command.get("command") or "")
    action = command.get("action") or {"play": "resume", "tune": "play"}.get(button, button)
    if action not in ("play", "pause", "resume", "stop", "seek"):
        return
    old = current(app, target)
    tv = app.tvs().get(target) or {}
    on = tv.get("playing") or {}
    now = time.time()
    row = {"id": command["id"], "action": action, "phase": "sent", "binding": binding(tv),
           "expected": identity(command if action == "play" else on),
           "repeat": bool(old.get("phase") in ACTIVE or identity(command) in (identity(on), old.get("expected"))),
           "remote": bool(button),
           "position": command.get("position_s"), "paused": on.get("paused"),
           # A TV that is asleep takes its title as long as the queue offers it. The wait for a picture starts then.
           "deadline": now + (COMMAND_TTL_S if action == "play" else PRESS_S)}
    if old:
        # Also one that ran out or finished a moment ago: the phone that follows it stops, and says nothing about it.
        row["superseded"] = old["id"]
    app.db.kv_set("playback.v1." + target, row)


def transition(app: Any, target: str, cid: str, phase: str) -> None:
    row = current(app, target)
    if row.get("id") == cid and row["phase"] in ACTIVE and row["phase"] != phase:
        row["phase"] = phase
        if phase == "received":
            row["deadline"] = time.time() + (START_S if row["action"] == "play" else PRESS_S)
        app.db.kv_set("playback.v1." + target, row)


def older(report: dict[str, Any]) -> bool:
    """From a TV app that can't tell delivery from a picture. It repeats its last command's result in every heartbeat
    and never says `command_observed`; a newer app says false with a delivery and true with the picture."""
    return bool(report.get("command_id")) and report.get("command_observed") is None


def observe(app: Any, target: str, on: Any, report: dict[str, Any]) -> None:
    row = current(app, target)
    if row.get("phase") not in ACTIVE:
        return
    cid = row["id"]
    seen = report.get("command_id") == cid and report.get("command_observed") is True
    if older(report):
        if report["command_id"] == cid:
            if not report.get("command_ok"):
                transition(app, target, cid, "failed")
                return
            # Its first word may still carry the picture from before the command; the ones after it don't.
            seen = bool(row.get("told"))
            transition(app, target, cid, "received")
            row = current(app, target)
            if not seen:
                app.db.kv_set("playback.v1." + target, dict(row, told=True))
    elif report.get("command_id"):
        # Some clients send the previous picture with their delivery result.
        if report["command_id"] != cid:
            return
        if not report.get("command_ok"):
            transition(app, target, cid, "failed")
            return
        if row["phase"] == "sent":
            transition(app, target, cid, "received")
        if not report.get("command_observed"):
            return
    action = row["action"]
    if action == "stop":
        idle = report.get("playing") is None and ("playing" in report or (seen and older(report)))
        if (seen or row["phase"] == "received") and idle:
            transition(app, target, cid, "stopped")
        return
    if not on or not report.get("foreground", True) or not row["expected"] or row["expected"] != identity(on):
        return
    if action == "play":
        if not on.get("paused") and (seen or (not row["repeat"] and
                                                (row["phase"] == "received" or row["remote"]))):
            transition(app, target, cid, "started")
    elif action == "seek":
        if (on.get("position_s") is not None and row["position"] is not None
                and abs(on["position_s"] - row["position"]) <= 3):
            transition(app, target, cid, "seeked")
    elif on.get("paused") is (action == "pause") and row["paused"] != on["paused"]:
        transition(app, target, cid, "paused" if action == "pause" else "resumed")


def snapshot(app: Any, target: str) -> dict[str, Any] | None:
    row = current(app, target)
    if not row or time.time() >= row["deadline"] + 30:
        return None
    out: dict[str, Any] = {k: row[k] for k in ("id", "action", "phase", "superseded") if k in row}
    return dict(out, version=1, message=WORDS[row["phase"]], expires_at=iso(row["deadline"] + 30))
