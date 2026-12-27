"""Room Scanner uploads: a scan goes from the iPhone straight to the hub, no AirDrop (Dylan, Dec 23 2026).

The Room Scanner app sends its package zip to `POST /v1/scans` (routes/scans.py, scanner/docs/upload-contract.md).
The hub stores it under its data folder, checks it, and converts it in the background into dollhouse room plans
(`hub.roomkit.pipeline.convert`): one plan per separated room, the house file and a 2D floor plan (plan.svg). The
app and the Mac tools read the result back.

On disk, beside hub.db:
  scans/<id>/upload.zip      the package as sent (a retry with the same X-Scan-Id from the same person replaces it)
  scans/<id>/result/         what the converter wrote (plan.svg, house.json, <room>/plan.json)

  scans/house/               every ready scan joined into one house (house.json, plan.svg), rebuilt after each change

In hub_kv `scans.index`: one record per scan, newest first. Besides the public Scan body it keeps who sent it, the
person's door links from the app (`PUT /v1/scans/{id}/doors`), the links and names read from spoken notes, and the
model's answers for notes (so a re-conversion never asks again).

Door links reach the converter merged, one per door: the person's own edits first, then the links the app wrote
into the package (doorlinks.json, source user or marked), then the ones read from spoken notes (hub/scanvoice.py).
Links without a door id (a position only) pass through; the converter finds the nearest door.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import math
import os
import secrets
import shutil
import time
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import scanvoice

log = logging.getLogger("hub.scans")

KV_INDEX = "scans.index"
# Bump when hub.roomkit's output for the same upload changes: ready scans made by an older converter are converted
# again the next time the list is read (2: wall photos that look at the wall are kept, Dec 23 2026).
CONVERTER = 2
KV_HOUSE = "scans.house"
KV_LAYOUT = "scans.layout"
KV_FIXES = "scans.fixes"
GUESSED = ("section", "contents", "number")  # how a room got its name when no person gave it (roomkit/separate.py)
MAX_UPLOAD = 600 * 1024 * 1024
MAX_UNPACKED = 2 * 1024 * 1024 * 1024
MAX_MEMBERS = 5000
MAX_MANIFEST = 4 * 1024 * 1024
MAX_SIDE_FILE = 32 * 1024 * 1024
MAX_SCANS = 200
CHUNK = 1024 * 1024
LINK_KEYS = ("room_index", "door_id", "leads_to", "leads_to_room_index", "outside", "position", "timestamp", "source")


class ScanError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# -- where things live ------------------------------------------------------------------------------------------------
def root(h: Any) -> Path:
    base = Path(h.db._path).parent if h.db._path != ":memory:" else Path("/tmp")
    return base / "scans"


def scan_dir(h: Any, sid: str) -> Path:
    return root(h) / sid


def upload_path(h: Any, sid: str) -> Path:
    return scan_dir(h, sid) / "upload.zip"


def result_dir(h: Any, sid: str) -> Path:
    return scan_dir(h, sid) / "result"


def plan_path(h: Any, sid: str) -> Path | None:
    rec = get(h, sid)
    if rec is None or rec.get("status") != "ready":
        return None
    p = result_dir(h, sid) / str(rec.get("svg") or "plan.svg")
    return p if p.is_file() else None


def valid_id(sid: str) -> bool:
    return sid.startswith("scan_") and len(sid) <= 40 and sid[5:].isalnum()


# -- the index --------------------------------------------------------------------------------------------------------
def records(h: Any) -> list[dict[str, Any]]:
    raw = h.db.kv_get(KV_INDEX)
    return [r for r in raw if isinstance(r, dict) and r.get("id")] if isinstance(raw, list) else []


def get(h: Any, sid: str) -> dict[str, Any] | None:
    return next((r for r in records(h) if r.get("id") == sid), None)


def _put(h: Any, rec: dict[str, Any]) -> None:
    rows = [r for r in records(h) if r.get("id") != rec["id"]]
    rows.append(rec)
    rows.sort(key=lambda r: -float(r.get("received_at") or 0))
    h.db.kv_set(KV_INDEX, rows[:MAX_SCANS])


def _update(h: Any, sid: str, **fields: Any) -> dict[str, Any] | None:
    rec = get(h, sid)
    if rec is None:
        return None
    rec.update(fields)
    _put(h, rec)
    return rec


def _iso(ts: Any) -> str | None:
    try:
        return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OSError):
        return None


def public(rec: dict[str, Any]) -> dict[str, Any]:
    """The Scan body of the contract."""
    sid = str(rec["id"])
    return {"id": sid, "client_id": rec.get("client_id"), "name": rec.get("name"), "by": rec.get("by"),
            "received_at": _iso(rec.get("received_at")), "bytes": int(rec.get("bytes") or 0),
            "status": rec.get("status") or "converting", "message": rec.get("message"),
            "photos": int(rec.get("photos") or 0), "object_photos": int(rec.get("object_photos") or 0),
            "voice_notes": int(rec.get("voice_notes") or 0), "rooms": list(rec.get("rooms") or []),
            "areas": list(rec.get("user_areas") or []),
            "plan_url": f"/v1/scans/{sid}/plan.svg" if rec.get("status") == "ready" else None}


# -- receiving --------------------------------------------------------------------------------------------------------
def incoming_path(h: Any) -> Path:
    d = root(h) / ".incoming"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{secrets.token_hex(8)}.zip"


def _bad_name(name: str) -> bool:
    n = name.replace("\\", "/")
    return (n.startswith("/") or (len(n) > 1 and n[1] == ":") or ".." in n.split("/") or "\x00" in n)


def _count(data: Any, key: str) -> int:
    items = data.get(key) if isinstance(data, dict) else None
    return len(items) if isinstance(items, list) else 0


def check_zip(path: Path) -> dict[str, Any]:
    """Check a package before it is kept. Returns {manifest, prefix, photos, object_photos, voice_notes}.
    Raises ScanError(400) with a sentence the app can show."""
    def bad(msg: str) -> ScanError:
        return ScanError(400, "bad_package", msg)

    if not zipfile.is_zipfile(path):
        raise bad("That isn't a zip file. Upload the scan again from Room Scanner.")
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
            if len(infos) > MAX_MEMBERS:
                raise bad(f"The scan has more than {MAX_MEMBERS} files. Split it into smaller scans.")
            total = 0
            for info in infos:
                if _bad_name(info.filename):
                    raise bad("The scan has a file with an unsafe path. Upload it again from Room Scanner.")
                total += max(0, int(info.file_size))
            if total > MAX_UNPACKED:
                raise bad("The scan unpacks to more than 2 GB. Split it into smaller scans.")
            names = {i.filename for i in infos}
            if "manifest.json" in names:
                prefix = ""
            else:
                tops = {n.split("/", 1)[0] for n in names if n and not n.startswith("__MACOSX")}
                top = next(iter(tops)) if len(tops) == 1 else ""
                if not top or f"{top}/manifest.json" not in names:
                    raise bad("The scan has no manifest.json. Upload it again from Room Scanner.")
                prefix = top + "/"
            if z.getinfo(prefix + "manifest.json").file_size > MAX_MANIFEST:
                raise bad("The scan's manifest is too big.")
            try:
                manifest = json.loads(z.read(prefix + "manifest.json"))
            except (ValueError, UnicodeDecodeError):
                raise bad("The scan's manifest.json can't be read.") from None
            if not isinstance(manifest, dict):
                raise bad("The scan's manifest.json can't be read.")
            version = manifest.get("schemaVersion")
            if not isinstance(version, int) or isinstance(version, bool):
                raise bad("The scan's manifest has no schema version. Update Room Scanner and scan again.")

            def side(field: str, default: str) -> Any:
                name = str(manifest.get(field) or default)
                if _bad_name(name):
                    return None
                try:
                    info = z.getinfo(prefix + name)
                except KeyError:
                    return None
                if info.file_size > MAX_SIDE_FILE:
                    return None
                try:
                    return json.loads(z.read(info))
                except (ValueError, UnicodeDecodeError):
                    return None

            photos = manifest.get("photoCount")
            if not isinstance(photos, int) or isinstance(photos, bool):
                photos = _count(side("photosFile", "photos.json"), "photos")
            return {"manifest": manifest, "prefix": prefix, "photos": int(photos),
                    "object_photos": _count(side("objectPhotosFile", "objectphotos.json"), "photos"),
                    "voice_notes": _count(side("voiceNotesFile", "voicenotes.json"), "notes")}
    except zipfile.BadZipFile:
        raise bad("The zip file is damaged. Upload the scan again from Room Scanner.") from None


def clean_client_id(raw: str | None) -> str:
    v = "".join(ch for ch in str(raw or "") if ch.isalnum() or ch in "-_.:")
    return v[:120]


def accept(h: Any, tmp: Path, size: int, checked: dict[str, Any], *, client_id: str, name: str | None,
           person_id: str | None, by: str | None) -> dict[str, Any]:
    """Keep a checked upload: replace this person's earlier upload with the same client id, else a new scan.
    Renames the file into place and writes the index row."""
    manifest = checked["manifest"]
    client_id = client_id or clean_client_id(str(manifest.get("id") or ""))
    earlier = next((r for r in records(h) if client_id and r.get("client_id") == client_id
                    and r.get("person_id") == person_id), None)
    sid = str(earlier["id"]) if earlier else "scan_" + secrets.token_hex(8)
    d = scan_dir(h, sid)
    d.mkdir(parents=True, exist_ok=True)
    os.replace(tmp, d / "upload.zip")
    title = " ".join(str(name or manifest.get("roomName") or "").split())[:80] or "Room scan"
    rec: dict[str, Any] = dict(earlier or {})
    rec.update({"id": sid, "client_id": client_id, "name": title, "by": by, "person_id": person_id,
                "received_at": time.time(), "bytes": size, "status": "converting", "message": None,
                "photos": checked["photos"], "object_photos": checked["object_photos"],
                "voice_notes": checked["voice_notes"], "schema": manifest.get("schemaVersion"),
                "gen": int(rec.get("gen") or 0) + 1, "rooms": rec.get("rooms") or []})
    if earlier:
        # A new package: the voice readings and the model's answers belong to the old one.
        rec.pop("voice", None)
        rec.pop("voice_ai", None)
        rec.pop("user_areas", None)  # drawn on the old scan's own metres
        rec.pop("told_links", None)
    _put(h, rec)
    return rec


def remove(h: Any, sid: str) -> bool:
    """Forget a scan; the caller removes its folder (off the loop)."""
    rows = records(h)
    kept = [r for r in rows if r.get("id") != sid]
    if len(kept) == len(rows):
        return False
    h.db.kv_set(KV_INDEX, kept)
    return True


# -- door links -------------------------------------------------------------------------------------------------------
def _link(raw: dict[str, Any], source: str) -> dict[str, Any] | None:
    """One link in the converter's shape (snake_case), from the package's camelCase or the app's snake_case."""
    def pick(*keys: str) -> Any:
        return next((raw[k] for k in keys if k in raw and raw[k] is not None), None)

    door = pick("door_id", "doorId")
    pos = pick("position")
    if not door and not (isinstance(pos, list) and len(pos) >= 3):
        return None
    try:
        room = int(pick("room_index", "roomIndex") or 0)
    except (TypeError, ValueError):
        room = 0
    leads = pick("leads_to", "leadsTo")
    out: dict[str, Any] = {"room_index": room, "door_id": str(door) if door else None,
                           "leads_to": " ".join(str(leads).split())[:80] if leads else None,
                           "source": str(pick("source") or source)}
    to_room = pick("leads_to_room_index", "leadsToRoomIndex")
    if isinstance(to_room, int) and not isinstance(to_room, bool):
        out["leads_to_room_index"] = to_room
    outside = pick("outside")
    if isinstance(outside, bool):
        out["outside"] = outside
    if isinstance(pos, list) and len(pos) >= 3:
        try:
            out["position"] = [float(pos[0]), float(pos[1]), float(pos[2])]
        except (TypeError, ValueError):
            pass
    # A Door marker's AR frame time (same clock as photos.json): the converter tells which side the walker came from.
    ts = pick("timestamp")
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        out["timestamp"] = float(ts)
    return out


def file_links(raw: Any) -> list[dict[str, Any]]:
    items = raw.get("links") if isinstance(raw, dict) else None
    out = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict):
            link = _link(item, "user")
            if link is not None:
                out.append(link)
    return out


def merge_links(user: list[dict[str, Any]] | None, from_file: list[dict[str, Any]],
                voice: list[dict[str, Any]],
                told: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """One link per door: the person's edits win, then what an agent login wrote down for them (`told`), then the
    package's own links, then spoken notes. Once the person
    edited the doors in the app, the package's "user" links are replaced by the edits (marked and voice links stay
    unless the same door is given). An edit with no place clears that door."""
    pkg = [x for x in from_file if user is None or x.get("source") != "user"]
    chosen: dict[tuple[int, str], dict[str, Any]] = {}
    loose: list[dict[str, Any]] = []
    for group in (user or [], told or [], pkg, voice):
        for link in group:
            door = link.get("door_id")
            if not door:
                if link.get("leads_to"):
                    loose.append(link)
                continue
            key = (int(link.get("room_index") or 0), str(door))
            if key not in chosen:
                chosen[key] = link
    return [x for x in chosen.values() if x.get("leads_to")] + loose


# -- converting -------------------------------------------------------------------------------------------------------
def _locks(h: Any) -> dict[str, asyncio.Lock]:
    return h.__dict__.setdefault("_scan_locks", {})  # type: ignore[no-any-return]


def converting_now(h: Any) -> set[str]:
    return h.__dict__.setdefault("_scan_running", set())  # type: ignore[no-any-return]


def _read_inputs(path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[scanvoice.Door]]:
    """The package's door links, its spoken notes and its doors (sync)."""
    from .roomkit.scan import load_package

    pkg = load_package(str(path))
    m = pkg.manifest

    def side(field: str, default: str) -> Any:
        data = pkg.read_bytes(str(m.get(field) or default))
        if data is None or len(data) > MAX_SIDE_FILE:
            return None
        try:
            return json.loads(data)
        except (ValueError, UnicodeDecodeError):
            return None

    return (file_links(side("doorLinksFile", "doorlinks.json")),
            scanvoice.notes_of(side("voiceNotesFile", "voicenotes.json")), scanvoice.doors_of(pkg))


def _run_convert(package: Path, out: Path, links: list[dict[str, Any]], names: list[dict[str, Any]],
                 areas: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Convert into a fresh folder beside the result, then swap it in (sync, in a worker thread)."""
    import importlib

    # hub/roomkit/pipeline.py is written alongside this module; imported when first needed.
    pipeline = importlib.import_module("hub.roomkit.pipeline")

    tmp = out.with_name(out.name + ".new")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        drawn = {"areas": areas} if areas else {}
        summary = pipeline.convert(str(package), str(tmp), door_links=links, names=names, **drawn)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    old = out.with_name(out.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if out.exists():
        os.replace(out, old)
    os.replace(tmp, out)
    shutil.rmtree(old, ignore_errors=True)
    return summary if isinstance(summary, dict) else {}


def _one_line(exc: BaseException) -> str:
    text = " ".join(str(exc).split())[:160]
    return f"The plan couldn't be made ({type(exc).__name__}{': ' + text if text else ''}). " \
           "Edit the doors or upload the scan again to try once more."


def _rooms(summary: dict[str, Any], notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    said = {(int(n["room_index"]), str(n["door_id"])): n["note"] for n in notes}
    by_door = {str(n["door_id"]): n["note"] for n in notes}
    out = []
    for r in summary.get("rooms") or []:
        if not isinstance(r, dict):
            continue
        doors = []
        for d in r.get("doors") or []:
            if not isinstance(d, dict):
                continue
            door = {k: d.get(k) for k in ("id", "room_index", "kind", "leads_to", "source")}
            note = said.get((int(d.get("room_index") or 0), str(d.get("id")))) or by_door.get(str(d.get("id")))
            if note:
                door["note"] = note
            doors.append(door)
        out.append({"name": r.get("name"), "slug": r.get("slug"), "story": int(r.get("story") or 0),
                    "area_m2": round(float(r.get("area_m2") or 0.0), 2), "stairs": int(r.get("stairs") or 0),
                    "doors": doors})
    return out


async def _voice(h: Any, rec: dict[str, Any], notes: list[dict[str, Any]],
                 doors: list[scanvoice.Door]) -> scanvoice.Reading:
    """Spoken notes: the plain reading, then the model for the rest (answers kept on the record, a few calls per
    scan at most). Never raises."""
    reading = scanvoice.read(notes, doors)
    try:
        kept: dict[str, Any] = dict(rec.get("voice_ai") or {})
        ask = [n for n in reading.unread if n["id"] not in kept]
        calls = int(rec.get("ai_calls") or 0)
        if ask and calls < scanvoice.AI_MAX_CALLS and scanvoice.ai_ready(h):
            answers = await scanvoice.ask(h, ask, doors, str(rec["id"]))
            for n in ask[:scanvoice.AI_MAX_NOTES]:
                kept[n["id"]] = answers.get(n["id"]) or {"kind": "none"}
            _update(h, str(rec["id"]), voice_ai=kept, ai_calls=calls + 1)
        scanvoice.apply_answers(kept, reading.unread, doors, reading)
    except Exception as exc:  # noqa: BLE001  the plain reading stands
        log.info("scan voice notes: model step skipped: %s", type(exc).__name__)
    return reading


async def convert(h: Any, sid: str) -> dict[str, Any] | None:
    """Convert one scan (the upload's or the doors' background step). Any failure becomes status failed with one
    line; a newer upload or edit made during the run wins."""
    lock = _locks(h).setdefault(sid, asyncio.Lock())
    async with lock:
        rec = get(h, sid)
        if rec is None:
            return None
        gen = rec.get("gen")
        running = converting_now(h)
        running.add(sid)
        try:
            path = upload_path(h, sid)
            links_file, notes, doors = await asyncio.to_thread(_read_inputs, path)
            reading = await _voice(h, rec, notes, doors)
            rec = get(h, sid) or rec
            links = merge_links(rec.get("user_links"), links_file, reading.links, rec.get("told_links"))
            summary = await asyncio.to_thread(_run_convert, path, result_dir(h, sid), links, reading.names,
                                              rec.get("user_areas"))
            fields: dict[str, Any] = {
                "status": "ready", "message": None, "converted_at": time.time(), "converter": CONVERTER,
                "rooms": _rooms(summary, reading.notes), "svg": str(summary.get("svg") or "plan.svg"),
                "voice": {"links": reading.links, "names": reading.names, "notes": reading.notes,
                          "unread": [n["text"] for n in reading.unread][:20]}}
        except Exception as exc:  # noqa: BLE001  any converter or package problem: failed, with one line
            log.warning("scan %s conversion failed: %s", sid, type(exc).__name__)
            fields = {"status": "failed", "message": _one_line(exc), "converted_at": time.time()}
        finally:
            running.discard(sid)
        now = get(h, sid)
        if now is None or now.get("gen") != gen:
            return now  # replaced or removed while converting; the newer run writes its own result
        rec = _update(h, sid, **fields) or now
        h.db.log("scans.convert", "ok" if fields["status"] == "ready" else "error", person_id=rec.get("person_id"),
                 target=sid, params={"rooms": len(rec.get("rooms") or []), "status": fields["status"]})
        if fields["status"] == "ready":
            await rebuild_house(h)
        if fields["status"] == "ready" and not rec.get("told"):
            _update(h, sid, told=True)
            await _tell(h, rec)
        return get(h, sid)


async def _tell(h: Any, rec: dict[str, Any]) -> None:
    """One quiet notice for admins: a scan is ready. Informational, never a decision."""
    rooms = len(rec.get("rooms") or [])
    title = f"Room scan ready: {rec.get('name') or 'Room scan'}"
    body = (f"{rooms} room{'s' if rooms != 1 else ''} from {rec.get('by') or 'the scanner'}. "
            "The floor plan is on the hub's admin page.")
    try:
        await h.notify.send(title=title, body=body, cat="systems", level="fyi", roles=["admin"],
                            group_key=f"scan:{rec['id']}", ref="thomascreek://hubweb?next=/admin", sort=False)
    except Exception as exc:  # noqa: BLE001
        log.info("scan notice failed: %s", type(exc).__name__)


def set_user_links(h: Any, sid: str, links: list[dict[str, Any]]) -> dict[str, Any] | None:
    clean = [x for x in (_link({**raw, "source": "user"}, "user") for raw in links) if x is not None]
    rec = get(h, sid)
    if rec is None:
        return None
    return _update(h, sid, user_links=clean, status="converting", message=None, gen=int(rec.get("gen") or 0) + 1)


def add_told_links(h: Any, sid: str, links: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Where doors lead, as a person told an agent. Adds to what was told before, door by door (no place: forgotten).
    The person's own edits in the app are kept apart and win."""
    rec = get(h, sid)
    if rec is None:
        return None
    by_door = {(x["room_index"], x["door_id"]): x for x in rec.get("told_links") or []}
    for raw in links:
        link = _link({**raw, "source": "user"}, "user")
        if link is None or not link["door_id"]:
            raise ScanError(400, "bad_door", "Say which door by its id.")
        key = (link["room_index"], link["door_id"])
        by_door.pop(key, None)
        if link["leads_to"]:
            by_door[key] = link
    return _update(h, sid, told_links=list(by_door.values())[:500], status="converting", message=None,
                   gen=int(rec.get("gen") or 0) + 1)


def set_user_areas(h: Any, sid: str, areas: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The rooms of a scan drawn by hand ([{room_index, name, outline}], the scan's own metres). An empty list goes
    back to cutting at the scanned walls."""
    clean = []
    for a in areas:
        name = " ".join(str(a.get("name") or "").split())[:80]
        if not name:
            raise ScanError(400, "bad_areas", "Every area needs a name.")
        if any(not math.isfinite(v) or abs(v) > 500 for p in a["outline"] for v in p):
            raise ScanError(400, "bad_areas", f"The outline of {name} is off the plan. Use the scan's own metres.")
        clean.append({"room_index": int(a.get("room_index") or 0), "name": name,
                      "outline": [[round(float(x), 3), round(float(z), 3)] for x, z in a["outline"]]})
    rec = get(h, sid)
    if rec is None:
        return None
    return _update(h, sid, user_areas=clean, status="converting", message=None, gen=int(rec.get("gen") or 0) + 1)


def stuck(h: Any) -> list[str]:
    """Scans left converting by a restart (nothing converts them in this process)."""
    running = converting_now(h)
    locks = _locks(h)
    return [str(r["id"]) for r in records(h) if r.get("status") == "converting" and r["id"] not in running
            and not (r["id"] in locks and locks[r["id"]].locked())
            and time.time() - float(r.get("received_at") or 0) > 60]


def stale(h: Any) -> list[str]:
    """Ready scans an older converter made (converted again in the background, one at a time per scan)."""
    running = converting_now(h)
    return [str(r["id"]) for r in records(h) if r.get("status") == "ready"
            and int(r.get("converter") or 1) < CONVERTER and r["id"] not in running]


# -- the whole house --------------------------------------------------------------------------------------------------
# Each scan converts on its own (one room, or a walk split into rooms). Scans made on different days are joined here
# into one house: every ready scan's room plans go through hub.roomkit.house.assemble, which places rooms by their
# doors' "leads to" names ("Library" on a door of the entry joins the entry to the Library scan), then by matching
# doorways. A room scanned twice (same name) keeps the newest scan.
def house_dir(h: Any) -> Path:
    return root(h) / "house"


def house(h: Any) -> dict[str, Any]:
    raw = h.db.kv_get(KV_HOUSE)
    return raw if isinstance(raw, dict) else {"rooms": [], "stories": [], "notes": [], "scans": 0, "built_at": None}


def house_plan_path(h: Any) -> Path | None:
    p = house_dir(h) / "plan.svg"
    return p if house(h).get("rooms") and p.is_file() else None


def _room_key(name: str) -> str:
    return "".join(ch for ch in name.strip().lower() if ch.isalnum())


def unnamed(rec: dict[str, Any], known: Callable[[str], bool]) -> list[str]:
    """The rooms of a walk through several rooms that still carry the name the hub gave them ("Room 4", "Bathroom 2")
    and are no room of the house (`known`). None once somebody drew the scan's rooms, or when it is one room: that has
    the name it was scanned under."""
    names = [str(r.get("name") or "") for r in rec.get("rooms") or []]
    if len(names) < 2 or rec.get("user_areas"):
        return []
    separate = __import__("hub.roomkit.separate", fromlist=["made_up"])
    return [n for n in names if separate.made_up(n) and not known(n)]


def _own_names(plans: list[dict[str, Any]], scan: str, taken: set[str]) -> None:
    """A scan walked through several rooms names the ones nobody named by what stands in them: a garage with a fridge
    and old cabinets comes in as "Kitchen". Such a guess never stands in for a room somebody named (`taken`): it is
    called "Kitchen (Garage)" on the house plan until a person says what it is."""
    new = {str(p["name"]): f"{p['name']} ({scan})" for p in plans
           if p.get("named_by") in GUESSED and _room_key(str(p["name"])) in taken}
    for p in plans:
        p["name"] = new.get(str(p["name"]), p["name"])
        for o in p.get("openings") or []:
            if o.get("leads_to_source") == "scan" and o.get("leads_to") in new:  # the room next door, not the real one
                o["leads_to"] = new[o["leads_to"]]


def _gather_plans(h: Any, ready: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_scan: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    for rec in ready:  # newest first: a rescan of a room wins over the older scan of it
        found = []
        for pj in sorted(result_dir(h, str(rec["id"])).glob("*/plan.json")):
            try:
                plan = json.loads(pj.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(plan, dict) and plan.get("name") and plan.get("slug"):
                found.append(plan)
        by_scan.append((rec, found))
    given = [{_room_key(str(p["name"])) for p in found if p.get("named_by") not in GUESSED} for _, found in by_scan]
    plans: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, (rec, found) in enumerate(by_scan):
        _own_names(found, str(rec.get("name") or "new scan"), set().union(*given[:i], *given[i + 1:]))
        for plan in found:
            key = _room_key(str(plan["name"]))
            if not key or key in seen:
                continue
            seen.add(key)
            plan["scan_id"] = str(rec["id"])
            plan["slug"] = f"{rec['id']}-{plan['slug']}"
            plans.append(plan)
    return plans


def _settle_stories(plans: list[dict[str, Any]], house_mod: Any) -> None:
    """A one-room scan's floor is only guessed from its name ("Basement ..." is -1, else 0). A door that leads to
    another scan's room puts both on one floor: the room with a known floor (or a name guess other than the plain
    main-floor default) sets it for the other. Stairs are rooms of their own, so a stair link doesn't cross here."""
    by_norm = {house_mod._norm(str(p["name"])): p for p in plans}
    guess = {p["name"]: house_mod._story_of(p, {}) for p in plans}
    known = {p["name"] for p in plans if "story" in p or guess[p["name"]] != 0}
    for _ in range(len(plans)):
        changed = False
        for p in plans:
            for o in p.get("openings", []):
                if o.get("kind") not in ("door", "opening") or not o.get("leads_to") or o.get("outside"):
                    continue
                other = by_norm.get(house_mod._norm(str(o["leads_to"])))
                if other is None or other is p or guess[p["name"]] == guess[other["name"]]:
                    continue
                if p["name"] in known and other["name"] not in known:
                    src, dst = p, other
                elif other["name"] in known and p["name"] not in known:
                    src, dst = other, p
                else:
                    continue
                guess[dst["name"]] = guess[src["name"]]
                known.add(dst["name"])
                changed = True
        if not changed:
            break
    # A scan whose floors are all one height is on one floor: "Basement Office" puts its Library in the basement too.
    for sid in {p.get("scan_id") for p in plans}:
        mine = [p for p in plans if p.get("scan_id") == sid]
        floors = {guess[p["name"]] for p in mine if p["name"] in known}
        if len(floors) == 1 and not any("story" in p for p in mine):
            guess.update({p["name"]: next(iter(floors)) for p in mine})
    for p in plans:
        p["story"] = guess[p["name"]]


def layout(h: Any) -> dict[str, Any]:
    """Rooms placed by hand on the whole-house plan: {"rooms": {name: {"beside", "side", "align", "gap", "turn",
    "story"}}}."""
    raw = h.db.kv_get(KV_LAYOUT)
    return raw if isinstance(raw, dict) and isinstance(raw.get("rooms"), dict) else {"rooms": {}}


def set_layout(h: Any, rooms: dict[str, dict[str, Any] | None]) -> dict[str, Any]:
    """Merge hand placements in; a room given None goes back to being placed by its doors."""
    house_mod = __import__("hub.roomkit.house", fromlist=["SIDES"])
    now = layout(h)["rooms"]
    for name, spot in list(rooms.items())[:50]:
        name = " ".join(str(name).split())[:80]
        if not name:
            continue
        for old in [k for k in now if _room_key(k) == _room_key(name)]:
            now.pop(old)
        if spot is None:
            continue
        beside = " ".join(str(spot.get("beside") or "").split())[:80]
        side = str(spot.get("side") or "below").lower()
        align = str(spot.get("align") or "start").lower()
        turn = spot.get("turn")
        if turn is not None and turn not in (0, 90, 180, 270):
            raise ScanError(400, "bad_layout", "Turn the room by 0, 90, 180 or 270 degrees, clockwise on the plan.")
        story = spot.get("story")
        if story is not None and not (isinstance(story, int) and -3 <= story <= 5):
            raise ScanError(400, "bad_layout", "The floor is a number: -1 basement, 0 main floor, 1 upstairs.")
        extra = {k: v for k, v in (("turn", turn), ("story", story)) if v is not None}
        if not beside and extra:
            now[name] = extra  # stays where its doors put it, facing this way or on this floor
            continue
        if not beside or _room_key(beside) == _room_key(name):
            raise ScanError(400, "bad_layout", f"Say which room {name} sits beside.")
        if side not in house_mod.SIDES:
            raise ScanError(400, "bad_layout", "The side is above, below, left or right, as seen on the plan, or over "
                                               "or under for the next floor.")
        if align not in ("start", "end", "center"):
            raise ScanError(400, "bad_layout", "Line it up with the start, the end or the center of that room.")
        gap = spot.get("gap") or 0
        if not 0 <= gap <= 60:
            raise ScanError(400, "bad_layout", "The gap to the other room is 0 to 60 metres.")
        now[name] = {"beside": beside, "side": side, "align": align, **({"gap": gap} if gap else {}), **extra}
    rec = {"rooms": now, "updated_at": time.time()}
    h.db.kv_set(KV_LAYOUT, rec)
    return rec


def _house_config(plans: list[dict[str, Any]], spots: dict[str, Any]) -> dict[str, Any]:
    by_key = {_room_key(str(p["name"])): str(p["name"]) for p in plans}
    rooms: dict[str, Any] = {}
    for name, spot in spots.items():
        me, other = by_key.get(_room_key(name)), by_key.get(_room_key(str(spot.get("beside") or "")))
        if me and spot.get("turn") is not None:
            rooms[me] = {"turn": int(spot["turn"]) // 90}
        if me and other and me != other:
            rooms.setdefault(me, {})["beside"] = {"room": other, "side": spot.get("side"), "align": spot.get("align"),
                                                    "gap": spot.get("gap")}
    return {"rooms": rooms}


# -- corrections by hand ----------------------------------------------------------------------------------------------
# What a scan missed or got wrong on the whole-house plan (hub/roomkit/fixes.py), room by room. Kept in the room's own
# frame with the scan and outline they were made on: a new scan of the room, or its rooms drawn again, sets them aside.
def _built(h: Any) -> dict[str, dict[str, Any]]:
    """The rooms of the house plan as last drawn, by room key."""
    try:
        rooms = json.loads((house_dir(h) / "house.json").read_text())["rooms"]
    except (OSError, ValueError, KeyError):
        return {}
    return {_room_key(str(r["name"])): r for r in rooms}


def _saved_fixes(h: Any) -> dict[str, dict[str, Any]]:
    raw = h.db.kv_get(KV_FIXES)
    rooms = raw.get("rooms") if isinstance(raw, dict) else None
    return rooms if isinstance(rooms, dict) else {}


def _fits(plan: dict[str, Any], fix: dict[str, Any]) -> bool:
    return bool(plan["scan_id"] == fix.get("scan_id") and [list(p) for p in plan["outline"]] == fix.get("outline"))


def _ready(h: Any) -> list[dict[str, Any]]:
    return [r for r in records(h) if r.get("status") == "ready"]


def fixes(h: Any) -> dict[str, Any]:
    """The corrections made, and what the scans put in each room with the ids to hide (house plan metres; sync)."""
    fix_mod = __import__("hub.roomkit.fixes", fromlist=["contents"])
    built, saved = _built(h), _saved_fixes(h)
    made: dict[str, Any] = {}
    rooms: list[dict[str, Any]] = []
    for plan in _gather_plans(h, _ready(h)):
        key = _room_key(str(plan["name"]))
        if key not in built:
            continue
        move = fix_mod.to_house(built[key]["placement"])
        rooms.append(fix_mod.contents(plan, move))
        if key in saved and _fits(plan, saved[key]):
            made[str(plan["name"])] = fix_mod.moved(saved[key]["fix"], move)
    return {"fixes": made, "rooms": rooms}


def check_fixes(h: Any, rooms: dict[str, dict[str, Any] | None]) -> dict[str, dict[str, Any] | None]:
    """Corrections as sent (house plan metres) made ready to keep, by room key. Sync, reads the plans from disk."""
    fix_mod = __import__("hub.roomkit.fixes", fromlist=["apply"])
    built = _built(h)
    plans = {_room_key(str(p["name"])): p for p in _gather_plans(h, _ready(h))}
    names = {k: str(p["name"]) for k, p in plans.items()}
    out: dict[str, dict[str, Any] | None] = {}
    for name, fix in rooms.items():
        key = _room_key(name)
        if fix is None:
            out[key] = None
            continue
        if key not in plans or key not in built:
            raise ScanError(400, "bad_fixes", f"There's no room called {name[:80]} on the plan.")
        points = [p for k in ("walls", "openings", "stairs") for part in fix[k] for p in (part["a"], part["b"])]
        points += [p for k in ("items", "spaces") for part in fix[k] for p in part["outline"]]
        points += [fix["label"]] if fix.get("label") else []
        if any(not math.isfinite(v) or abs(v) > 500 for p in points for v in p):
            raise ScanError(400, "bad_fixes", f"A correction to {name[:80]} is off the plan. Use the plan's metres.")
        plan = plans[key]
        local = fix_mod.moved(fix, fix_mod.to_room(built[key]["placement"]))
        known = {str(x["id"]) for x in [*(plan.get("openings") or []), *(plan.get("objects") or [])]}
        lost = [i for i in local["hide"] if i not in known]
        if lost:
            raise ScanError(400, "bad_fixes", f"{names[key]} has nothing called {lost[0][:60]} to hide.")
        try:
            fix_mod.apply(plan, local, names)
        except fix_mod.FixError as exc:
            raise ScanError(400, "bad_fixes", str(exc)) from None
        out[key] = {"scan_id": plan["scan_id"], "outline": [list(p) for p in plan["outline"]], "fix": local}
    return out


def keep_fixes(h: Any, checked: dict[str, dict[str, Any] | None]) -> None:
    """Replace the corrections of the rooms given; None takes a room's corrections away."""
    now = {k: v for k, v in _saved_fixes(h).items() if k not in checked}
    now.update({k: v for k, v in checked.items() if v is not None})
    h.db.kv_set(KV_FIXES, {"rooms": now, "updated_at": time.time()})


def _corrected(plans: list[dict[str, Any]], saved: dict[str, dict[str, Any]],
               notes: list[str]) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """The plans to draw, by name, and which of them carry corrections."""
    fix_mod = __import__("hub.roomkit.fixes", fromlist=["apply"])
    names = {_room_key(str(p["name"])): str(p["name"]) for p in plans}
    drawn: dict[str, dict[str, Any]] = {}
    done: set[str] = set()
    for p in plans:
        name = str(p["name"])
        drawn[name] = p
        rec = saved.get(_room_key(name))
        if rec is None:
            continue
        if not _fits(p, rec):
            notes.append(f"{name}: scanned or drawn again, so its corrections were set aside; make them again")
            continue
        try:
            drawn[name] = fix_mod.apply(p, rec["fix"], names)
            done.add(name)
        except fix_mod.FixError as exc:
            notes.append(f"{name}: {exc}")
    fix_mod.unlabel(list(drawn.values()))
    return drawn, done


def _set_floors(plans: list[dict[str, Any]], spots: dict[str, Any]) -> None:
    """A floor given by hand for one room moves every room of that room's scan along: they were walked together."""
    floors = {_room_key(name): spot["story"] for name, spot in spots.items() if spot.get("story") is not None}
    moved: set[str] = set()
    for p in plans:
        floor = floors.get(_room_key(str(p["name"])))
        if floor is None or p["scan_id"] in moved:
            continue
        moved.add(p["scan_id"])
        shift = floor - p["story"]
        for q in plans:
            if q["scan_id"] == p["scan_id"]:
                q["story"] += shift


def joined(plans: list[dict[str, Any]], spots: dict[str, Any]) -> dict[str, Any]:
    """The room plans as one house (hub/roomkit/house.py), with the rooms placed by hand where they were put. Sync."""
    house_mod = __import__("hub.roomkit.house", fromlist=["assemble"])
    _settle_stories(plans, house_mod)
    _set_floors(plans, spots)
    config = _house_config(plans, spots)
    # a room placed by hand goes on the floor of the room it sits beside, or the next one up or down
    story = {p["name"]: p["story"] for p in plans}
    for p in plans:
        bs = config["rooms"].get(p["name"], {}).get("beside")
        if bs and bs["side"] in house_mod.FLOORS:
            floor = story[bs["room"]] + house_mod.FLOORS[bs["side"]]
            for q in plans:  # walked together, so they go along
                if q["scan_id"] == p["scan_id"] and q is not p:
                    q["story"] += floor - story[p["name"]]
            p["story"] = floor
        elif bs:
            p["story"] = story[bs["room"]]
    built: dict[str, Any] = house_mod.assemble(plans, config)
    return built


def _build_house(h: Any, ready: list[dict[str, Any]], spots: dict[str, Any] | None = None,
                 saved: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Assemble and write scans/house (sync, in a worker thread). Returns the summary kept in the kv."""
    import importlib

    svg_mod = importlib.import_module("hub.roomkit.svg")
    plans = _gather_plans(h, ready)
    out = house_dir(h)
    if not plans:
        shutil.rmtree(out, ignore_errors=True)
        return {"rooms": [], "stories": [], "notes": [], "scans": 0, "built_at": time.time()}
    built = joined(plans, spots or {})
    by_name, corrected = _corrected(plans, saved or {}, built["notes"])
    tmp = out.with_name(out.name + ".new")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    (tmp / "house.json").write_text(json.dumps(built, indent=2) + "\n")
    (tmp / "plan.svg").write_text(svg_mod.house_svg_all(built, by_name))
    shutil.rmtree(out, ignore_errors=True)
    os.replace(tmp, out)
    scan_of = {p["name"]: p["scan_id"] for p in plans}
    rooms = [{"name": r.get("name"), "scan_id": scan_of.get(r.get("name")), "story": int(r.get("story") or 0),
              "placed_by": r.get("method"), "joined_to": r.get("linked_to"),
              "corrected": r.get("name") in corrected} for r in built.get("rooms") or []]
    stories = [{"level": int(s.get("level") or 0), "name": s.get("name")} for s in built.get("stories") or []]
    return {"rooms": rooms, "stories": stories, "notes": [str(n) for n in built.get("notes") or []][:30],
            "scans": len({p["scan_id"] for p in plans}), "built_at": time.time()}


async def rebuild_house(h: Any) -> dict[str, Any]:
    """Join every ready scan into one house. Never raises: a failure keeps the last house and is logged."""
    lock = _locks(h).setdefault("__house__", asyncio.Lock())
    async with lock:
        ready = _ready(h)
        try:
            summary = await asyncio.to_thread(_build_house, h, ready, layout(h)["rooms"], _saved_fixes(h))
        except Exception as exc:  # noqa: BLE001  the per-scan plans still stand
            log.warning("whole-house plan failed: %s", type(exc).__name__)
            return house(h)
        h.db.kv_set(KV_HOUSE, summary)
        return summary


# -- result zip -------------------------------------------------------------------------------------------------------
def result_zip(h: Any, sid: str) -> bytes | None:
    """The result folder as one zip (sync)."""
    d = result_dir(h, sid)
    if not d.is_dir():
        return None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(d.rglob("*")):
            if p.is_file():
                z.write(p, p.relative_to(d).as_posix())
    return buf.getvalue()


# -- admin page -------------------------------------------------------------------------------------------------------
def admin_html(h: Any) -> str:
    """A small "Room scans" card for the admin page: name, by, when, status, rooms and the plan."""
    import html

    e = html.escape
    rows = []
    for r in records(h)[:12]:
        status = str(r.get("status") or "converting")
        plan = (f"<a class='btn light small' href=/admin/scans/{e(str(r['id']))}/plan.svg>Plan</a>"
                if status == "ready" else "")
        when = time.strftime("%b %d %H:%M", time.localtime(float(r.get("received_at") or 0)))
        why = f" · {e(str(r.get('message') or ''))}" if status == "failed" else ""
        rows.append(f"<div class=row><div><b>{e(str(r.get('name') or 'Room scan'))}</b> <span class=dim>"
                    f"{e(str(r.get('by') or ''))} · {e(when)} · {e(status)} · {len(r.get('rooms') or [])} rooms"
                    f"{why}</span></div>{plan}</div>")
    if not rows:
        return ""
    whole = house(h)
    if whole.get("rooms"):
        n = len(whole["rooms"])
        rows.insert(0, f"<div class=row><div><b>Whole house</b> <span class=dim>{n} room{'s' if n != 1 else ''} "
                       f"from {int(whole.get('scans') or 0)} scans</span></div>"
                       "<a class='btn light small' href=/admin/scans/house/plan.svg>Plan</a></div>")
    return f"<h2>Room scans</h2><div class=card>{''.join(rows)}</div>"
