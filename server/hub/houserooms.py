"""The house's own rooms for the dollhouse in the iPhone app, kept on this hub alone.

The app carries a few rooms of its own (ios/Rooms). The rest are drawn after a real house, and a real house's shape
does not go in a public repository, so they are sent here (`PUT /v1/agent/house-rooms/{id}`, made by
models/dollhouse/rooms) and every phone of the family fetches them once and keeps them. A room is what a folder of
ios/Rooms is: its row of catalog.json, the model, and what ties its lamps to the house.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import shutil
import threading
from pathlib import Path
from typing import Any

from .scans import root

log = logging.getLogger("hub.houserooms")

ROOM = re.compile(r"[a-z][a-z0-9_]{0,40}")
FILE = re.compile(r"[a-z][a-z0-9_]{0,40}\.usdz|(devices|hub-mapping|appearance|life)\.json|"
                  r"textures/[A-Za-z0-9_]{1,40}\.png")
MOST = 16 << 20         # bytes in one room
MOST_ROOMS = 60
ROW = "room.json"
NEEDED = ("devices", "mapping", "appearance")
SHOTS = ("dollhouse", "close", "top")


class RoomError(ValueError):
    """What was sent is not a room the app could open."""


def _shot(v: Any) -> dict[str, Any]:
    at, to = [float(x) for x in v["position"]], [float(x) for x in v["target"]]
    if len(at) != 3 or len(to) != 3:
        raise ValueError("a camera needs three numbers")
    return {"position": at, "target": to, "fov": float(v["fov"])}


def checked(rid: str, doc: Any) -> tuple[dict[str, Any], dict[str, bytes]]:
    """(the room's row, its files). What the app will read is opened here first, so a bad room never reaches it."""
    if not ROOM.fullmatch(rid):
        raise RoomError("a room's name is small letters, numbers and _")
    try:
        row, files = doc["room"], {str(k): base64.b64decode(v, validate=True) for k, v in doc["files"].items()}
        out: dict[str, Any] = {"id": rid, "title": str(row["title"])[:60], "symbol": str(row["symbol"])[:60],
                               "order": int(row.get("order", 0)), "views": {k: _shot(row["views"][k]) for k in SHOTS}}
        for key in ("model", *NEEDED, "life"):
            if row.get(key) is not None or key != "life":
                name = str(row[key])
                if name.split("/", 1)[0] != rid or name.split("/", 1)[1] not in files:
                    raise RoomError(f"its {key} is not among its files")
                out[key] = name
        if bad := next((n for n in files if not FILE.fullmatch(n)), None):
            raise RoomError(f"{bad[:60]} is not a file a room has")
        if sum(map(len, files.values())) > MOST:
            raise RoomError("too large")
        if files[out["model"].split("/", 1)[1]][:4] != b"PK\x03\x04":
            raise RoomError("its model is not a USDZ")
        docs = {k: json.loads(files[out[k].split("/", 1)[1]]) for k in NEEDED}
        names = {str(d["name"]) for d in docs["devices"]["devices"]}
        if not names >= set(docs["mapping"]["devices"]) or not isinstance(docs["devices"]["presets"], dict):
            raise RoomError("a light is tied to the house that the model doesn't have")
        if not {"nodes", "lights"} <= set(docs["appearance"]) or not docs["mapping"]["room_id"]:
            raise RoomError("its description is cut short")
        return out, files
    except RoomError:
        raise
    except (KeyError, TypeError, ValueError, IndexError, AttributeError) as exc:
        raise RoomError(f"not a room ({type(exc).__name__})") from exc


class HouseRooms:
    def __init__(self, hub: Any):
        self.hub = hub
        self._lock = threading.Lock()
        self._rows: dict[str, dict[str, Any]] | None = None
        self._files: dict[str, Path] = {}
        self._of: dict[str, str] = {}

    @property
    def folder(self) -> Path:
        return root(self.hub).with_name("house_rooms")

    def _load(self) -> dict[str, dict[str, Any]]:
        if self._rows is None:
            rows, files, of = {}, {}, {}
            for path in sorted(self.folder.glob(f"*/{ROW}")):
                try:
                    row = json.loads(path.read_text())
                    for f in row["files"]:
                        files[f["sha"]] = path.parent / f["path"].split("/", 1)[1]
                    rows[row["id"]] = row
                    ties = json.loads((path.parent / row["mapping"].split("/", 1)[1]).read_text())
                    of[row["id"]] = str(ties["room_id"])
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    log.warning("house room %s can't be read: %s", path.parent.name, type(exc).__name__)
            self._rows, self._files, self._of = rows, files, of
        return self._rows

    def listing(self) -> dict[str, Any]:
        with self._lock:
            rows = sorted(self._load().values(), key=lambda r: (r["order"], r["title"]))
        version = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:16]
        return {"version": version, "rooms": rows}

    def of(self) -> dict[str, str]:
        """Which room of the house each one is: a Home Assistant room, or `scan:<name>` for a closet or a hall."""
        with self._lock:
            self._load()
            return dict(self._of)

    def file(self, sha: str) -> tuple[Path, str] | None:
        with self._lock:
            self._load()
            path = self._files.get(sha)
        return (path, path.suffix) if path and path.is_file() else None

    def keep(self, rid: str, doc: Any) -> dict[str, Any]:
        row, files = checked(rid, doc)
        row["files"] = [{"path": f"{rid}/{n}", "sha": hashlib.sha256(b).hexdigest(), "bytes": len(b)}
                        for n, b in sorted(files.items())]
        with self._lock:
            if rid not in self._load() and len(self._load()) >= MOST_ROOMS:
                raise RoomError("the hub has as many rooms as it keeps")
            part, to = self.folder / f".{rid}.part", self.folder / rid
            shutil.rmtree(part, ignore_errors=True)
            for name, body in files.items():
                (part / name).parent.mkdir(parents=True, exist_ok=True)
                (part / name).write_bytes(body)
            (part / ROW).write_text(json.dumps(row))
            shutil.rmtree(to, ignore_errors=True)
            part.replace(to)
            self._rows = None
        return row

    def drop(self, rid: str) -> bool:
        with self._lock:
            if rid not in self._load():
                return False
            shutil.rmtree(self.folder / rid, ignore_errors=True)
            self._rows = None
            return True
