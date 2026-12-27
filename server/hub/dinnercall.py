"""Dinner's ready: one tap by a grown-up calls the family to the table, and a second tap puts things back.

The call
  1. pauses every Thomas Creek TV that is playing (a remote "pause" press, the same one the iPhone remote sends)
     and every other TV player Home Assistant shows as playing (media_player.media_pause),
  2. says the words on the house speakers (tts.speak, which Home Assistant plays as an announcement: a Sonos
     lowers what it was playing, speaks, and carries on by itself),
  3. flashes the lights that are already on in the shared rooms (light.turn_on with flash: long, which leaves
     each light as it was; bedrooms and lights that are off are left alone), and
  4. sends a push to everyone else at home, so a kid with headphones on an iPad hears it too.

"Dinner's over" resumes only the TVs and players this call paused, and only those still paused, so a show
somebody switched off at the table isn't started again. The call is remembered for `HOLD_S`; after that the
resume offer is gone and nothing is touched.

Options (Home Assistant `extra` in the hub config, all optional):
  dinner_lights   entity ids to flash instead of "lights that are on in shared rooms"
  dinner_rooms    area ids whose speakers say it (default: every speaker)

Like every write, the call is a dry run unless the hub is live or `dinner.call` is in live_actions: the answer
then says what would have happened and nothing in the house moves.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from .home import iso, kind_for
from .policy import Subject, Target
from .tvonnow import on_now

if TYPE_CHECKING:
    from .state import Hub

log = logging.getLogger("hub.dinnercall")

ACTION = "dinner.call"
KV = "dinner.call"
HOLD_S = 3 * 3600
DEFAULT_TEXT = "Dinner's ready! Please come to the table."
PHRASES = [
    {"id": "dinner", "emoji": "🍽️", "text": DEFAULT_TEXT},
    {"id": "breakfast", "emoji": "🥞", "text": "Breakfast is ready! Come and eat."},
    {"id": "lunch", "emoji": "🥪", "text": "Lunch is ready! Come to the table."},
    {"id": "five", "emoji": "⏰", "text": "Dinner in five minutes. Time to wash your hands."},
]
_ASLEEP = ("off", "standby", "unavailable", "unknown")


class DinnerError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# -- what a call would touch --------------------------------------------------------------------------------------

def _tvs_playing(h: "Hub", now: float) -> list[dict[str, Any]]:
    """Approved Thomas Creek TVs that are online, showing the app and playing something."""
    from . import tvs

    out = []
    for install_id, tv in h.tv_app.tvs().items():
        if tv.get("status") != "approved" or on_now(h, tv, now) is None:
            continue
        seen = tvs._seen(h, install_id, tv)
        if not seen or now - seen >= tvs.ONLINE_S or not tv.get("foreground", True):
            continue
        playing = tv["playing"]
        out.append({"id": install_id, "name": tv.get("name") or "TV", "room": tv.get("room"),
                    "title": playing.get("title") or playing.get("name")})
    return out


def _players_playing(h: "Hub") -> list[dict[str, Any]]:
    """Home Assistant TV players that are playing, leaving out the ones a Thomas Creek TV already covers (one
    pause each, never two: a second press can toggle playback back on) and speakers (the announcement handles
    those)."""
    covered = {tv.get("media_entity") for tv in h.tv_app.tvs().values() if tv.get("media_entity")}
    out = []
    for eid, st in h.home.states.items():
        if not eid.startswith("media_player.") or eid in covered or kind_for(st) != "media":
            continue
        if st.get("state") != "playing":
            continue
        out.append({"id": eid, "name": (st.get("attributes") or {}).get("friendly_name") or eid,
                    "room": h.home.entity_area.get(eid)})
    return out


def _extra(h: "Hub") -> dict[str, Any]:
    return h.config.home_assistant.extra or {}


def _speakers(h: "Hub") -> list[str]:
    rooms = set(_extra(h).get("dinner_rooms") or [])
    return sorted(eid for eid, st in h.home.states.items()
                  if kind_for(st) == "speaker" and st.get("state") != "unavailable"
                  and (not rooms or h.home.entity_area.get(eid) in rooms))


def _lights(h: "Hub") -> list[str]:
    chosen = _extra(h).get("dinner_lights")
    states = h.home.states
    if chosen:
        ids = [str(e) for e in chosen if str(e).startswith("light.")]
        return [e for e in ids if (states.get(e) or {}).get("state") == "on"]
    shared = {aid for aid, a in h.home.areas.items() if a.get("shared")}
    return sorted(eid for eid, st in states.items()
                  if eid.startswith("light.") and st.get("state") == "on" and h.home.entity_area.get(eid) in shared)


def _room_names(h: "Hub", speakers: list[str]) -> list[str]:
    names = []
    for eid in speakers:
        area = h.home.entity_area.get(eid)
        name = (h.home.areas.get(area or "") or {}).get("name") or area
        if name and name not in names:
            names.append(name)
    return names


def _light_names(h: "Hub", lights: list[str]) -> list[str]:
    return [(h.home.states.get(e, {}).get("attributes") or {}).get("friendly_name") or e for e in lights]


def _at_home(h: "Hub", skip: str | None) -> list[str]:
    """Family members to push to: at home, or where the hub can't tell (a push too many beats a kid left out)."""
    out = []
    for p in h.db.people_with_role("admin", "adult", "child"):
        if p["id"] == skip:
            continue
        if h.household.presence(p).get("home") is False:
            continue
        out.append(p["id"])
    return out


def _active(h: "Hub", now: float) -> dict[str, Any] | None:
    row = h.db.kv_get(KV)
    if not isinstance(row, dict) or now - float(row.get("at") or 0) > HOLD_S:
        return None
    return row


def _public(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return None
    return {"at": iso(row["at"]), "by": row.get("by_name"), "text": row.get("text"),
            "tvs": [t["name"] for t in row.get("tvs") or []],
            "players": [p["name"] for p in row.get("players") or []],
            "dry_run": bool(row.get("dry_run"))}


def _allowed(h: "Hub", s: Subject) -> None:
    if s.tv or s.role not in ("admin", "adult"):
        raise DinnerError(403, "forbidden", "Only a grown-up can call everyone to the table.")
    d = h.policy.decide(s, ACTION, Target(), {})
    if not d.allowed:
        raise DinnerError(403, "forbidden", "Calling everyone to the table isn't allowed for you.")


def preview(h: "Hub", s: Subject, now: float | None = None) -> dict[str, Any]:
    """What a tap would do right now, so the button can say it before it's pressed."""
    _allowed(h, s)
    now = time.time() if now is None else now
    speakers, lights = _speakers(h), _lights(h)
    tvs, players = _tvs_playing(h, now), _players_playing(h)
    return {
        "phrases": PHRASES,
        "tvs": [{"name": t["name"], "title": t.get("title")} for t in tvs],
        "players": [{"name": p["name"]} for p in players],
        "speakers": len(speakers),
        "rooms": _room_names(h, speakers),
        "lights": _light_names(h, lights),
        "summary": _summary(len(tvs) + len(players), len(speakers), len(lights)),
        "active": _public(_active(h, now)),
        "live": h.actions.is_live(ACTION),
    }


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _summary(screens: int, speakers: int, lights: int) -> str:
    parts = []
    if screens:
        parts.append(f"pauses {_plural(screens, 'TV', 'TVs')}")
    if speakers:
        parts.append(f"announces on {_plural(speakers, 'speaker', 'speakers')}")
    if lights:
        parts.append(f"flashes {_plural(lights, 'light', 'lights')}")
    if not parts:
        return "Sends a push to everyone at home. Nothing is playing, and no speakers or lights to use."
    words = ", ".join(parts[:-1]) + (" and " if len(parts) > 1 else "") + parts[-1]
    return words[0].upper() + words[1:] + ", and sends a push to everyone at home."


# -- the call -----------------------------------------------------------------------------------------------------

def _press(h: "Hub", install_id: str, command: str) -> str:
    from .db import new_id

    press_id = new_id("tvr")
    press = {"command": command, "id": press_id, "install_id": install_id, "at": iso(time.time())}
    h.bus.publish({"type": "tv_remote", "data": press}, device_id=f"tv:{install_id}")
    return press_id


async def _ha(h: "Hub", dom: str, svc: str, data: dict[str, Any], missed: list[str], what: str) -> bool:
    try:
        await h.actions._call(dom, svc, data)
        return True
    except Exception as exc:  # noqa: BLE001 - one device that fails doesn't stop the rest of the call
        log.info("dinner call: %s.%s failed: %s", dom, svc, type(exc).__name__)
        missed.append(what)
        return False


async def ring(h: "Hub", s: Subject, text: str | None = None, now: float | None = None) -> dict[str, Any]:
    _allowed(h, s)
    now = time.time() if now is None else now
    words = (text or "").strip()[:200] or DEFAULT_TEXT
    me = h.db.person(s.person_id) if s.person_id else None
    first = ((me or {}).get("name") or "").split(" ")[0] or None
    tvs, players = _tvs_playing(h, now), _players_playing(h)
    speakers, lights = _speakers(h), _lights(h)
    to = _at_home(h, s.person_id)
    live = h.actions.is_live(ACTION)
    missed: list[str] = []

    if live:
        for tv in tvs:
            _press(h, tv["id"], "pause")
        for p in players:
            if not await _ha(h, "media_player", "media_pause", {"entity_id": p["id"]}, missed, p["name"]):
                p["missed"] = True
        if speakers:
            tts = _extra(h).get("tts_entity", "tts.home_assistant_cloud")
            await _ha(h, "tts", "speak", {"entity_id": tts, "media_player_entity_id": speakers, "message": words},
                      missed, "the speakers")
        if lights:
            await _ha(h, "light", "turn_on", {"entity_id": lights, "flash": "long"}, missed, "the lights")
        if to:
            await h.notify.send(person_ids=to, title=f"🍽️ {words}", body=f"From {first}" if first else None,
                                cat="family_call", level="decision", interruption="time-sensitive",
                                group_key="dinner_call", sort=False)

    row = {"at": now, "by": s.person_id, "by_name": first, "text": words, "dry_run": not live,
           "tvs": [{"id": t["id"], "name": t["name"]} for t in tvs],
           "players": [{"id": p["id"], "name": p["name"]} for p in players if not p.get("missed")]}
    h.db.kv_set(KV, row)
    h.db.log(ACTION, "ok" if live else "dry_run", person_id=s.person_id, device_id=s.device_id,
             params={"tvs": len(tvs), "players": len(players), "speakers": len(speakers), "lights": len(lights),
                     "pushed": len(to)}, detail="; ".join(missed) or None, source="app")
    h.bus.publish({"type": "dinner_call", "data": _public(row)})
    message = _done_line(live, len(tvs) + len(players), len(speakers), len(lights), len(to))
    if missed:
        message += f" {', '.join(dict.fromkeys(missed)).capitalize()} didn't answer."
    return {"ok": True, "dry_run": not live, "message": message, "active": _public(row)}


def _done_line(live: bool, screens: int, speakers: int, lights: int, pushed: int) -> str:
    did = []
    if screens:
        did.append(f"paused {_plural(screens, 'TV', 'TVs')}")
    if speakers:
        did.append(f"announced on {_plural(speakers, 'speaker', 'speakers')}")
    if lights:
        did.append(f"flashed {_plural(lights, 'light', 'lights')}")
    if pushed:
        did.append(f"told {_plural(pushed, 'person', 'people')} on their phones")
    body = ", ".join(did[:-1]) + (" and " if len(did) > 1 else "") + did[-1] if did else "found nothing to call with"
    if not live:
        return f"Practice mode: nothing changed. A real call would have {body}."
    return f"Everyone's called: {body}."


async def over(h: "Hub", s: Subject, now: float | None = None) -> dict[str, Any]:
    """Put the TVs back: resume what the call paused that is still paused. Speakers and lights put themselves
    back, so there is nothing else to undo."""
    _allowed(h, s)
    now = time.time() if now is None else now
    row = _active(h, now)
    if row is None:
        raise DinnerError(409, "no_call", "There's no dinner call to finish. Nothing was changed.")
    live = h.actions.is_live(ACTION) and not row.get("dry_run")
    resumed: list[str] = []
    missed: list[str] = []
    current = h.tv_app.tvs()
    for tv in row.get("tvs") or []:
        rec = current.get(tv["id"]) or {}
        if rec.get("status") != "approved" or not rec.get("playing"):
            continue  # switched off or moved on at the table: leave it
        if live:
            _press(h, tv["id"], "play")
        resumed.append(tv["name"])
    for p in row.get("players") or []:
        if (h.home.states.get(p["id"]) or {}).get("state") != "paused":
            continue
        if not live or await _ha(h, "media_player", "media_play", {"entity_id": p["id"]}, missed, p["name"]):
            resumed.append(p["name"])
    h.db.kv_delete(KV)
    h.db.log(ACTION + ".over", "ok" if live else "dry_run", person_id=s.person_id, device_id=s.device_id,
             params={"resumed": len(resumed)}, detail="; ".join(missed) or None, source="app")
    h.bus.publish({"type": "dinner_call", "data": None})
    if not resumed:
        message = "Dinner's over. Nothing was left paused to start again."
    else:
        verb = "would start" if not live else "started"
        message = f"Dinner's over: {verb} {', '.join(resumed)} again."
        if not live:
            message = "Practice mode: nothing changed. " + message
    if missed:
        message += f" {', '.join(missed)} didn't answer."
    return {"ok": True, "dry_run": not live, "message": message, "resumed": resumed}
