"""Move what's playing from one TV to another.

The phone asks once. The hub reads where the show is, tells the other TV to
start there, and once it plays tells the first TV to stop. When both need the
one free provider login, the first TV stops as soon as the other has taken the
title. Rooms and TVs are the ones already enrolled. Nothing here needs a setting.
"""

from __future__ import annotations

from . import playback

import asyncio
import time
from typing import Any

from .actions import ActionError
from .policy import Subject, Target
from .state import Hub
from .tvapp import TvAppError
from .tvapp_common import COMMAND_TTL_S
from .tvcontrol import with_artwork
from .tvonnow import on_now
from . import iptvplay, tvwho

KV_RANK = "tv.handoff.rank"
ONLINE_S = 120
STALE_S = 14 * 86400  # the same two weeks as a phone's send list (`tvs.SEND_SEEN_S`)
_IDENTITY = ("channel_key", "movie_id", "episode_id")


def devices(h: Hub, subject: Subject, now: float | None = None) -> list[dict[str, Any]]:
    """TVs this person can stop, in the order they're likely to want next."""
    now = time.time() if now is None else now
    rows = []
    marks: dict[str, tuple[float, str, str]] = {}
    household = tvwho.people(h)  # once for the list, not once per TV
    for install_id, tv in h.tv_app.tvs().items():
        if tv.get("status") != "approved":
            continue
        target = Target(entity_id=tv.get("media_entity") or install_id, area=tv.get("room"), kind="tv")
        if not h.policy.decide(subject, "tv.stop", target, {}).allowed:
            continue
        seen = max(float(tv.get("state_at") or 0), float(tv.get("last_seen_at") or 0))
        row: dict[str, Any] = {
            "id": install_id,
            "name": tv.get("name"),
            "room": tv.get("room"),
            "online": bool(seen and now - seen < ONLINE_S),
            "playback_command": playback.snapshot(h.tv_app, install_id),
            "playing": with_artwork(h, on_now(h, tv, now)),
        }
        if tv.get("media_entity"):
            row["media_entity"] = tv["media_entity"]
        # Who the hub thinks is watching (hub/tvwho.py), for the phone's Now playing card.
        row["watching"] = tvwho.current(h, install_id, now, household)
        rows.append(row)
        marks[install_id] = (seen, str(tv.get("name") or "").casefold(), str(tv.get("model") or ""))
    return _order(h, subject.person_id, _current(rows, marks, subject.tv_id, now))


def _current(rows: list[dict[str, Any]], marks: dict[str, tuple[float, str, str]], own: str | None,
             now: float) -> list[dict[str, Any]]:
    """Without the records a TV left behind: "Move to" listed the same TV twice and TVs long gone (Nov 21 2026).

    The rule a phone's send list already keeps (`tvs._sendable`): a TV not seen for two weeks is left out, and of
    the records with one name and model (a TV paired again) only the one seen last stays, with any other seen in
    the last day (two real TVs that share a name). The caller's own TV always stays, and so does a second record or
    a test TV that is playing now: it is what "Move to" moves."""
    def stays(row: dict[str, Any]) -> bool:
        return bool(row.get("playing")) or row["id"] == own

    def test_tv(row: dict[str, Any]) -> bool:  # an Android emulator or an Apple simulator, as in `tvs._emulator`
        model = (marks[row["id"]][2] or str(row.get("name") or "")).lower()
        return model.startswith("sdk_") or model in ("arm64", "x86_64", "i386")

    fresh = [row for row in rows
             if row["id"] == own or (0 < now - marks[row["id"]][0] < STALE_S and (stays(row) or not test_tv(row)))]
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in fresh:
        groups.setdefault(marks[row["id"]][1:], []).append(row)
    keep: set[str] = set()
    for group in groups.values():
        group.sort(key=lambda row: marks[row["id"]][0], reverse=True)
        keep.add(group[0]["id"])
        keep.update(row["id"] for row in group[1:] if stays(row) or now - marks[row["id"]][0] < 86400)
    return [row for row in fresh if row["id"] in keep]


def source_playing(h: Hub, install_id: str) -> dict[str, Any] | None:
    """Only offer moves with a playback identity reported by the source."""
    tv = h.tv_app.tvs().get(install_id) or {}
    playing = on_now(h, tv)
    if playing is None:
        return None
    # A title can refer to several releases. Never borrow a queued item's ID for an unrelated picture.
    return dict(playing) if any(playing.get(key) for key in _IDENTITY) else None


def play_params(playing: dict[str, Any]) -> dict[str, Any]:
    params: dict[str, Any] = {}
    for key in ("kind", "channel_key", "movie_id", "series_id", "episode_id", "title", "start"):
        if playing.get(key) not in (None, ""):
            params[key] = playing[key]
    position = playing.get("position_s")
    if isinstance(position, (int, float)) and not isinstance(position, bool):
        params["resume"] = int(position)
    return params


async def handoff(h: Hub, subject: Subject, from_device: str, to_device: str) -> dict[str, Any]:
    """Play `from_device`'s show on `to_device` from the same second, then stop the first TV."""
    try:
        src_id, src = h.tv_app.resolve(str(from_device))
        dst_id, dst = h.tv_app.resolve(str(to_device))
    except TvAppError as exc:
        raise ActionError(exc.status, exc.code, exc.message) from None
    if src.get("status") != "approved" or dst.get("status") != "approved":
        raise ActionError(403, "pending", "That TV isn't ready yet")
    src_target = Target(entity_id=src.get("media_entity") or src_id, area=src.get("room"), kind="tv")
    dst_target = Target(entity_id=dst.get("media_entity") or dst_id, area=dst.get("room"), kind="tv")
    if not h.policy.decide(subject, "tv.stop", src_target, {}).allowed or not h.policy.decide(subject, "tv.play", dst_target, {}).allowed:
        raise ActionError(403, "forbidden", "That room isn't one you can use", ask_parent=subject.is_child_like)
    if src_id == dst_id:
        return {"ok": False, "moved": False, "message": "It's already playing there", "from": src_id, "to": dst_id}

    playing = source_playing(h, src_id)
    if playing is None:
        name = src.get("name") or "That TV"
        return {"ok": False, "moved": False, "message": f"Nothing is playing on {name}", "from": src_id, "to": dst_id}

    params = play_params(playing)
    try:
        play = h.actions.plan(subject, "tv.play", dst_id, params)
        stop = h.actions.plan(subject, "tv.stop", src_id, {})
    except ActionError as exc:
        message = exc.message
        if dst.get("profile") == "kids" and "isn't for this TV" in message:
            message = f"{dst.get('name') or 'That room'} only plays kids' shows"
        raise ActionError(exc.status, exc.error, message, **exc.extra) from None
    if not play.decision.allowed or not stop.decision.allowed:
        raise ActionError(403, "forbidden", "That room isn't one you can use", ask_parent=subject.is_child_like)

    played = await h.actions.run(subject, play, source="app")
    title = params.get("title") or playing.get("name") or "It"
    where = dst.get("name") or "the other TV"
    cid = played.get("command_id")
    played_id = next((str(playing[key]) for key in _IDENTITY if playing.get(key)), "")
    # One login carries one stream. With no other free, the first TV has to let go before the second can start.
    early = await asyncio.to_thread(iptvplay.must_free, h, played_id, src_id, dst_id)
    if cid and not played.get("dry_run"):
        # Never replay a stop after a hub restart. Only the live transfer may finish it.
        h.tv_app.handoffs[dst_id] = {
            "id": cid, "source": src_id, "binding": playback.binding(src),
            "item": playback.identity(playing), "source_command": playback.current(h.tv_app, src_id).get("id"),
            "tv": subject.tv_id, "device": subject.device_id, "person": subject.person_id, "home": subject.at_home,
            "until": time.time() + COMMAND_TTL_S + playback.START_S, "early": early,
        }
    return {"ok": True, "moved": False, "pending": bool(cid), "command_id": cid,
            "message": f"Would move {title} to {where}" if played.get("dry_run") else
                       f"Moving {title} to {where}. The first TV stops when {where} takes over." if early else
                       f"Waiting for {where} to start {title}. The first TV stays on until then.",
            "from": src_id, "to": dst_id, "dry_run": bool(played.get("dry_run"))}


async def finish(h: Hub, dst: str) -> None:
    """Recheck both rooms and the initiating phone before stopping a still-matching source."""
    move = h.tv_app.handoffs.get(dst)
    if not move:
        return
    state = playback.current(h.tv_app, dst)
    due = ("received", "started") if move["early"] else ("started",)
    if (state.get("id") == move["id"] and state["phase"] in playback.ACTIVE and state["phase"] not in due
            and move["until"] > time.time()):
        return
    del h.tv_app.handoffs[dst]
    if state.get("id") != move["id"] or state["phase"] not in due or move["until"] <= time.time():
        return
    if move["tv"]:
        origin = h.tv_app.tvs().get(move["tv"]) or {}
        if move["tv"] != move["source"] or origin.get("status") != "approved":
            return
        try:
            subject = h.tv_app.subject_for(origin, move["tv"], move["person"])
        except TvAppError:
            return
    else:
        device = h.db.device(move["device"]) if move["device"] else None
        if not device or device["status"] != "active" or device["person_id"] != move["person"]:
            return
        subject = h.subject_for(device, move["home"])
    destination = h.tv_app.tvs().get(dst) or {}
    target = Target(entity_id=destination.get("media_entity") or dst, area=destination.get("room"), kind="tv")
    if not h.policy.decide(subject, "tv.play", target, {}).allowed:
        return
    src = move["source"]
    source = h.tv_app.tvs().get(src) or {}
    if (playback.binding(source) != move["binding"] or playback.identity(source.get("playing")) != move["item"]
            or playback.current(h.tv_app, src).get("id") != move["source_command"]
            or playback.identity(on_now(h, source)) != move["item"]):
        return
    try:
        stop = h.actions.plan(subject, "tv.stop", src, {})
        if stop.decision.allowed:
            await h.actions.run(subject, stop, source="app")
            _remember(h, subject.person_id, dst)
    except ActionError:
        return


def _remember(h: Hub, person_id: str | None, to_id: str) -> None:
    if not person_id:
        return
    raw = h.db.kv_get(KV_RANK) or {}
    if not isinstance(raw, dict):
        raw = {}
    person = dict(raw.get(person_id) or {})
    counts = dict(person.get("counts") or {})
    counts[to_id] = int(counts.get(to_id) or 0) + 1
    person["counts"] = counts
    person["last"] = to_id
    raw[person_id] = person
    h.db.kv_set(KV_RANK, raw)


def _order(h: Hub, person_id: str | None, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    raw = h.db.kv_get(KV_RANK) or {}
    person = raw.get(person_id) if isinstance(raw, dict) and person_id else {}
    if not isinstance(person, dict):
        person = {}
    counts = person.get("counts") if isinstance(person.get("counts"), dict) else {}
    last = person.get("last")

    def key(row: dict[str, Any]) -> tuple:
        return (row["id"] != last, 0 if row["online"] else 1, -int(counts.get(row["id"]) or 0),
                str(row.get("name") or "").casefold())

    ordered = sorted(rows, key=key)
    if last and any(row["id"] == last for row in ordered):
        for row in ordered:
            if row["id"] == last:
                row["usual"] = True
                break
    return ordered
