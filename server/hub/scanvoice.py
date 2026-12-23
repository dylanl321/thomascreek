"""Spoken notes from a Room Scanner walk, turned into door links, room names and door notes (Dylan, Dec 23 2026).

While scanning, Dylan can say "this door leads to the basement stairs", "this is the entryway" or "these are two
glass doors". The phone transcribes each note and keeps where the camera stood and looked (voicenotes.json,
scanner/docs/upload-contract.md). The hub reads them here:

  - a door phrase ("this door leads to X", "door to X", "goes to X") becomes a door link with source "voice", on the
    door or opening the note points at: the one nearest the note's target point when the phone saw one, else the one
    nearest the camera's line of sight (within about 3 m and 35 degrees);
  - "this is (the) X" becomes a name at the camera's position (the converter uses it like a named area marker);
  - a description of a door ("these are two glass doors") is kept as a note on that door.

That reading is plain pattern matching and always works. Notes it can't read go to the model when the hub has a
Claude key and the AI page allows "Room scan notes": the model gets the note's words and the nearby doors (ids,
distances, angles) and answers in JSON. A failed or refused model call only means those notes stay unread; the
conversion never fails because of it.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from typing import Any

from . import aiusage

log = logging.getLogger("hub.scanvoice")

FEATURE = aiusage.register("room_scan_voice", "Room scan notes",
                           "Reads spoken notes from a room scan that the plain patterns didn't understand.",
                           area="house")

RAY_MAX_M = 3.0
RAY_MAX_DEG = 35.0
TARGET_MAX_M = 2.0
NEAR_LIST_M = 6.0
NEAR_LIST_N = 6
AI_MAX_NOTES = 12       # notes in the one model call a conversion may make
AI_MAX_CALLS = 3        # model calls one scan may ever make (a re-conversion reuses earlier answers)
AI_TIMEOUT_S = 25.0
MAX_TEXT = 300

Vec = tuple[float, float, float]


@dataclass
class Door:
    id: str
    room_index: int
    kind: str           # door, opening or window (a window only ever takes a note)
    center: Vec


@dataclass
class Reading:
    links: list[dict[str, Any]]
    names: list[dict[str, Any]]
    notes: list[dict[str, Any]]           # [{room_index, door_id, note}]
    unread: list[dict[str, Any]]          # notes the patterns didn't understand, as they came


# -- package ----------------------------------------------------------------------------------------------------------
def doors_of(package: Any) -> list[Door]:
    """Every door, opening and window in a loaded package (hub.roomkit.scan.ScanPackage)."""
    out: list[Door] = []
    for room in getattr(package, "rooms", []) or []:
        for kind, items in (("door", room.doors), ("opening", room.openings), ("window", room.windows)):
            for e in items:
                if e.id:
                    out.append(Door(id=str(e.id), room_index=int(room.index), kind=kind,
                                    center=(float(e.center[0]), float(e.center[1]), float(e.center[2]))))
    return out


def notes_of(raw: Any) -> list[dict[str, Any]]:
    """The notes of a voicenotes.json body, cleaned: text, room index, position, forward, target point."""
    items = raw.get("notes") if isinstance(raw, dict) else None
    out: list[dict[str, Any]] = []
    for i, n in enumerate(items if isinstance(items, list) else []):
        if not isinstance(n, dict):
            continue
        text = " ".join(str(n.get("text") or "").split())[:MAX_TEXT]
        if not text:
            continue
        raw_target = n.get("target")
        target: dict[str, Any] = raw_target if isinstance(raw_target, dict) else {}
        point = _vec(target.get("point")) or _vec(target.get("center"))
        if str(target.get("kind") or "none") == "none":
            point = None
        out.append({"id": str(n.get("id") or f"n{i}"), "text": text, "room_index": _int(n.get("roomIndex")),
                    "position": _vec(n.get("position")), "forward": _unit(_vec(n.get("forward"))),
                    "target_point": point, "target_kind": str(target.get("kind") or "none")})
    return out


def _int(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _vec(v: Any) -> Vec | None:
    if not isinstance(v, (list, tuple)) or len(v) < 3:
        return None
    try:
        x, y, z = (float(v[0]), float(v[1]), float(v[2]))
    except (TypeError, ValueError):
        return None
    return (x, y, z) if all(math.isfinite(c) for c in (x, y, z)) else None


def _unit(v: Vec | None) -> Vec | None:
    if v is None:
        return None
    n = math.sqrt(sum(c * c for c in v))
    return (v[0] / n, v[1] / n, v[2] / n) if n > 1e-6 else None


# -- geometry ---------------------------------------------------------------------------------------------------------
def _sub(a: Vec, b: Vec) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _len(v: Vec) -> float:
    return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


def sight(note: dict[str, Any], door: Door) -> tuple[float, float] | None:
    """(distance in metres, angle off the camera's line of sight in degrees), or None without a camera pose."""
    pos, fwd = note.get("position"), note.get("forward")
    if pos is None or fwd is None:
        return None
    v = _sub(door.center, pos)
    d = _len(v)
    if d < 1e-6:
        return 0.0, 0.0
    cos = max(-1.0, min(1.0, (v[0] * fwd[0] + v[1] * fwd[1] + v[2] * fwd[2]) / d))
    return d, math.degrees(math.acos(cos))


LINKABLE = ("door", "opening")


def pick_door(note: dict[str, Any], doors: list[Door], kinds: tuple[str, ...] = LINKABLE) -> Door | None:
    """The door a note is about: nearest to the phone's target point (within 2 m) when there is one, else the one
    closest to the camera's line of sight within 3 m and 35 degrees. Windows count only for a note."""
    doors = [d for d in doors if d.kind in kinds]
    point = note.get("target_point")
    if point is not None and doors:
        best = min(doors, key=lambda d: _len(_sub(d.center, point)))
        if _len(_sub(best.center, point)) <= TARGET_MAX_M:
            return best
    scored: list[tuple[float, Door]] = []
    for d in doors:
        s = sight(note, d)
        if s is None:
            continue
        dist, ang = s
        if dist <= RAY_MAX_M and ang <= RAY_MAX_DEG:
            scored.append((ang / RAY_MAX_DEG + dist / RAY_MAX_M, d))
    if not scored:
        return None
    return min(scored, key=lambda x: x[0])[1]


def nearby(note: dict[str, Any], doors: list[Door]) -> list[dict[str, Any]]:
    """The doors near a note, for the model: id, kind, distance and angle, nearest first."""
    rows: list[dict[str, Any]] = []
    for d in doors:
        s = sight(note, d)
        if s is None:
            point = note.get("target_point")
            if point is None:
                continue
            s = (_len(_sub(d.center, point)), 0.0)
        if s[0] <= NEAR_LIST_M:
            rows.append({"id": d.id, "kind": d.kind, "room_index": d.room_index,
                         "distance_m": round(s[0], 2), "angle_deg": round(s[1])})
    rows.sort(key=lambda r: (r["angle_deg"] / RAY_MAX_DEG + r["distance_m"] / RAY_MAX_M))
    return rows[:NEAR_LIST_N]


# -- words ------------------------------------------------------------------------------------------------------------
# Tuned against the phone's on-device transcripts (Dec 23 2026): sentence case, a full stop at the end, fillers kept
# ("Um, this is the mud room."), and two thoughts in one note when there was no pause ("This is the entryway, and
# these are two glass doors.").
_FILLER = r"(?:(?:ok(?:ay)?|so|and|now|um+|uh+|alright|all right|well|right|hey)[,\s]+)*"
_DOORISH = r"(?:door|doors|doorway|opening|archway|entrance|exit|gate|hallway|hall)"
_FEATURE = r"(?:doors?|doorways?|openings?|archways?|gates?|windows?)"
_GO = r"(?:leads?|goes|go|opens|heads?|takes\s+you)"
_LEADS = [
    re.compile(rf"\b{_DOORISH}\s+(?:that\s+|which\s+)?{_GO}\s+(?:in|out|up|down|back)?\s*"
               r"(?:to|into|onto)\s+(?P<x>.+)", re.I),
    re.compile(rf"\b{_DOORISH}\s+(?:is\s+|goes\s+)?(?:to|into)\s+(?P<x>.+)", re.I),
    re.compile(rf"\b{_GO}\s+(?:in|out|up|down|back)?\s*(?:to|into|onto)\s+(?P<x>.+)", re.I),
    # "Through this door is the laundry room", "Behind here is the pantry", "Through here's the kitchen"
    re.compile(rf"^{_FILLER}(?:through|behind|past|beyond)\s+(?:this|that|the|here|there)(?:\s+{_DOORISH})?"
               r"(?:\s+here|\s+there)?\s*(?:is|are|'s|you\s+get\s+to|goes\s+to)\s+(?P<x>.+)", re.I),
]
# "The laundry room is through here", "Kitchen's through this door"
_IS_THROUGH = re.compile(rf"^{_FILLER}(?P<x>.+?)\s*(?:is|are|'s)\s+(?:through|behind|past|beyond)\s+"
                         rf"(?:this|that|the|here|there)(?:\s+{_DOORISH})?(?:\s+here|\s+there)?$", re.I)
_OUTSIDE = re.compile(rf"\b{_GO}\s+(?:out(?:side|doors)?|to\s+the\s+outside)(?:\s+(?:to|onto|into)\s+(?P<x>.+))?", re.I)
_THIS_IS = re.compile(rf"^{_FILLER}(?:this|here|that)\s*(?:is|'s)\s+(?P<x>.+)", re.I)
_IN_ROOM = re.compile(rf"^{_FILLER}(?:(?:we're|we\s+are|i'm|i\s+am|now)\s+in|this\s+room\s+is|"
                      r"this\s+(?:space|area|part)\s+is|welcome\s+to)\s+(?P<x>.+)", re.I)
_THESE_ARE = re.compile(rf"^{_FILLER}(?:these|those|this|that)\s*(?:are|is|'s|'re)\s+(?P<x>.+)", re.I)
# "This door is the basement door", "That window is the one that sticks"
_DOOR_IS = re.compile(rf"^{_FILLER}(?:this|that|the)\s+{_FEATURE}\s+(?:is|are)\s+(?P<x>.+)", re.I)
_DESCRIBES_DOOR = re.compile(rf"\b{_FEATURE}\b|\b(?:french|sliding|pocket|barn|double)\b", re.I)
# Things that are in a room, not the room's name: those notes go to the model rather than naming the room "Fireplace".
_NOT_A_NAME = re.compile(rf"\b{_FEATURE}\b|\b(?:stairs|stairway|staircase|steps|fireplace|island|counters?|couch|"
                         r"sofa|tv|television|table|bed|desk|cabinets?|shelf|shelves|wall|ceiling|sink|toilet|tub|"
                         r"shower|fridge|oven|stove|light|lamp)\b", re.I)
_LEAD_WORDS = re.compile(r"^(?:the|a|an|our|my|your)\s+", re.I)
_TRAIL = re.compile(r"[\s.,!?;:]+$")
# Two thoughts said without a pause: split at sentence ends and at ", and this/these ...".
_CLAUSES = re.compile(r"(?<=[.!?;])\s+|,?\s+(?:and|then|also)\s+(?=(?:this|these|that|those|here|it|through|behind)\b)",
                      re.I)
OUTSIDE = "Outside"
# "These stairs go down to the basement": stairs aren't a door, so leave it to the stair markers and the model.
_STAIRS_SUBJECT = re.compile(rf"^{_FILLER}(?:these|those|the|this|our)?\s*(?:stairs|stairway|staircase|steps)\b", re.I)


def clean_name(x: str) -> str:
    """"the basement stairs." -> "Basement stairs"."""
    x = _TRAIL.sub("", " ".join(x.split()))
    for _ in range(2):
        x = _LEAD_WORDS.sub("", x)
    x = re.split(r"\s*(?:,|\bplease\b|\bi think\b)\s*", x, maxsplit=1)[0]
    x = x[:60].strip()
    return x[:1].upper() + x[1:] if x else ""


def _note_text(x: str) -> str:
    note = _TRAIL.sub("", " ".join(x.split()))
    note = re.sub(r"^the\s+", "", note, flags=re.I)[:120]
    return note[:1].upper() + note[1:]


def classify(text: str) -> tuple[str, str] | None:
    """One thought: ("link", place) | ("name", name) | ("note", description) | None for words the patterns don't
    know. A link to outside is ("link", "Outside") or, with a place ("goes out to the deck"), ("link", "Deck")."""
    t = _TRAIL.sub("", text.strip())
    if _STAIRS_SUBJECT.match(t):
        return None
    m = _OUTSIDE.search(t)
    if m:
        return "link", (clean_name(m.group("x")) if m.group("x") else "") or OUTSIDE
    for rx in _LEADS:
        m = rx.search(t)
        if m:
            place = clean_name(m.group("x"))
            if place:
                return "link", place
    m = _IS_THROUGH.match(t)
    if m:
        place = clean_name(m.group("x"))
        if place and not _NOT_A_NAME.search(place):
            return "link", place
    m = _DOOR_IS.match(t)
    if m:
        note = _note_text(m.group("x"))
        return ("note", note) if note else None
    m = _THESE_ARE.match(t)
    if m and _DESCRIBES_DOOR.search(m.group("x")):
        note = _note_text(m.group("x"))
        return ("note", note) if note else None
    m = _IN_ROOM.match(t) or _THIS_IS.match(t)
    if m and not _NOT_A_NAME.search(m.group("x")):
        name = clean_name(m.group("x"))
        if name:
            return "name", name
    return None


def classify_all(text: str) -> list[tuple[str, str]]:
    """Every thought in a note, in order. Empty when none was understood."""
    parts = [p for p in _CLAUSES.split(text.strip()) if p and p.strip()]
    found = [c for c in (classify(p) for p in parts) if c is not None]
    if not found:
        whole = classify(text)
        return [whole] if whole else []
    return found


def read(notes: list[dict[str, Any]], doors: list[Door]) -> Reading:
    """The plain reading of every note. A note with two thoughts ("this is the entryway, and these are two glass
    doors") gives both. Notes whose words match but have no door in sight are unread too, so the model may still
    place them (it sees the same doors)."""
    out = Reading(links=[], names=[], notes=[], unread=[])
    for n in notes:
        thoughts = classify_all(n["text"])
        placed = 0
        for kind, value in thoughts:
            if kind == "name":
                if n.get("position") is None:
                    continue
                out.names.append({"room_index": n["room_index"], "position": list(n["position"]), "name": value})
                placed += 1
                continue
            door = pick_door(n, doors, LINKABLE if kind == "link" else ("door", "opening", "window"))
            if door is None:
                continue
            if kind == "link":
                out.links.append(_link(door, value))
            else:
                out.notes.append({"room_index": door.room_index, "door_id": door.id, "note": value})
            placed += 1
        if placed < len(thoughts) or not thoughts:
            out.unread.append(n)
    return out


def _link(door: Door, place: str) -> dict[str, Any]:
    link: dict[str, Any] = {"room_index": door.room_index, "door_id": door.id, "leads_to": place, "source": "voice"}
    if place.lower() in ("outside", "outdoors", "the outside"):
        link["outside"] = True
    return link


# -- the model --------------------------------------------------------------------------------------------------------
SYSTEM = (
    "You read short notes a person spoke while scanning their house with a phone. For each note decide what it says: "
    "'door_link' (a door or opening leads to a place: give door_id from that note's doors and the place as name), "
    "'name' (the room or area the person is standing in: give the name), 'door_note' (a description of a door, like "
    "'two glass doors', or of a window: give door_id and a short note), or 'none'. Use only door ids listed with "
    "the note; the first listed is the one the camera faced most directly. Names are short, sentence case, "
    "without 'the'. Answer JSON."
)
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"notes": {"type": "array", "items": {
        "type": "object",
        "properties": {"i": {"type": "integer"},
                       "kind": {"type": "string", "enum": ["door_link", "name", "door_note", "none"]},
                       "door_id": {"type": ["string", "null"]}, "name": {"type": ["string", "null"]},
                       "note": {"type": ["string", "null"]}},
        "required": ["i", "kind", "door_id", "name", "note"], "additionalProperties": False}}},
    "required": ["notes"], "additionalProperties": False,
}


def ai_ready(h: Any) -> bool:
    """The model may be asked: a Claude key, the brain on and not paused, the feature on, the month not capped."""
    if aiusage.blocked(h, FEATURE.id):
        return False
    brain = getattr(h, "brain", None)
    try:
        return bool(brain is not None and brain.cfg.enabled and brain.has_key() and not brain.paused)
    except Exception:  # noqa: BLE001
        return False


def apply_answers(answers: dict[str, dict[str, Any]], notes: list[dict[str, Any]], doors: list[Door],
                  out: Reading) -> None:
    """Add the model's answers (kept by note id) to a reading; notes they explain leave `unread`. Door ids the
    model wasn't offered for that note are ignored."""
    by_id = {d.id: d for d in doors}
    used: set[str] = set()
    for n in notes:
        a = answers.get(n["id"])
        if not isinstance(a, dict):
            continue
        kind = a.get("kind")
        door = by_id.get(str(a.get("door_id") or ""))
        allowed = {r["id"] for r in nearby(n, doors)}
        name = clean_name(str(a.get("name") or ""))
        note = " ".join(str(a.get("note") or "").split())[:120]
        if kind == "door_link" and door is not None and door.kind in LINKABLE and door.id in allowed and name:
            out.links.append(_link(door, name))
        elif kind == "name" and name and n.get("position") is not None:
            out.names.append({"room_index": n["room_index"], "position": list(n["position"]), "name": name})
        elif kind == "door_note" and door is not None and door.id in allowed and note:
            out.notes.append({"room_index": door.room_index, "door_id": door.id, "note": note})
        else:
            continue
        used.add(n["id"])
    out.unread = [n for n in out.unread if n["id"] not in used]


async def ask(h: Any, notes: list[dict[str, Any]], doors: list[Door], scan_id: str) -> dict[str, dict[str, Any]]:
    """One model call for these notes. Returns {note id: answer}; {} when it can't or didn't answer."""
    import asyncio

    notes = notes[:AI_MAX_NOTES]
    if not notes or not ai_ready(h):
        return {}
    payload = {"notes": [{"i": i, "text": n["text"], "doors": nearby(n, doors)} for i, n in enumerate(notes)]}
    try:
        t = await asyncio.wait_for(h.brain.router.think(
            system=SYSTEM, payload=payload, schema=SCHEMA, tier="cheap", escalate=False, max_tokens=900,
            feature=FEATURE.id, trigger=f"scan:{scan_id}"), AI_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001  timeouts and anything else: the notes stay unread
        log.info("scan voice notes: model call failed: %s", type(exc).__name__)
        return {}
    data = t.data if isinstance(t.data, dict) else {}
    out: dict[str, dict[str, Any]] = {}
    for a in data.get("notes") or []:
        if isinstance(a, dict) and isinstance(a.get("i"), int) and 0 <= a["i"] < len(notes):
            out[notes[a["i"]]["id"]] = {k: a.get(k) for k in ("kind", "door_id", "name", "note")}
    return out
