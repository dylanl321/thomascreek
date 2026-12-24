"""Notes the family leaves each other on the wall (Dec 2026): typed, or written and drawn with a finger.

A note is for whoever walks past, so it is never sent to a phone, never read by a model, and a guest's device doesn't
get it. A shared tablet belongs to nobody, so there the writer picks their name; a person's own phone or a child's own
tablet signs with its own. Taking a note down keeps it for KEEP_S, so one swipe of a small hand can be undone.

Ink is a list of strokes, each `[x, y, x, y, ...]` in thousandths of the note's width, on a note 4 wide and 3 high.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from typing import Any

from .db import new_id
from .home import iso
from .policy import Subject

COLORS = {"sun": "#F6D66B", "rose": "#F2A7B5", "sky": "#9CCBEF", "mint": "#A5DDB9", "lilac": "#C9B6EE",
          "paper": "#F3EEE2"}
MAX_UP = 24
MAX_TEXT = 280
MAX_STROKES, MAX_NUMBERS = 300, 12_000
WIDE, HIGH = 1000, 750
KEEP_S = 24 * 3600
UNTIL = {"tonight": "Until tonight", "week": "For a week", "stay": "Until it is taken down"}
READERS = ("admin", "adult", "child", "tablet")


class NoteError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def clean_ink(raw: Any) -> list[list[int]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_STROKES:
        raise NoteError(400, "too_much", "That drawing is too big for a note")
    out, count = [], 0
    for stroke in raw:
        if not isinstance(stroke, list) or len(stroke) < 2 or len(stroke) % 2:
            raise NoteError(400, "bad_ink", "That drawing didn't arrive in one piece. Try again.")
        count += len(stroke)
        if count > MAX_NUMBERS:
            raise NoteError(400, "too_much", "That drawing is too big for a note")
        if any(isinstance(v, bool) or not isinstance(v, int) for v in stroke):
            raise NoteError(400, "bad_ink", "That drawing didn't arrive in one piece. Try again.")
        out.append([min(max(v, 0), HIGH if i % 2 else WIDE) for i, v in enumerate(stroke)])
    return out


class WallNotes:
    def __init__(self, hub: Any):
        self.hub = hub

    def may(self, s: Subject) -> bool:
        return not s.tv and s.role in READERS

    def _need(self, s: Subject) -> None:
        if not self.may(s):
            raise NoteError(403, "forbidden", "The family's notes are for the household's own devices")

    def _up(self) -> list[dict[str, Any]]:
        now = time.time()
        return self.hub.db.all("SELECT * FROM wall_notes WHERE down_at IS NULL AND (until IS NULL OR until > ?) "  # type: ignore[no-any-return]
                               "ORDER BY created_at DESC", [now])

    def _changed(self) -> None:
        for kind, data in (("wall_data", {}), ("wall_page", {"ref": "notes:"})):
            self.hub.bus.publish({"type": kind, "data": data})

    def writers(self, s: Subject) -> list[dict[str, Any]]:
        """Who may sign here: the family by first name on a shared tablet, only yourself on your own device."""
        people = [p for p in self.hub.db.people() if p["role"] in ("admin", "adult", "child")]
        if s.role != "tablet":
            people = [p for p in people if p["id"] == s.person_id]
        return [{"id": p["id"], "name": str(p["name"]).split()[0]} for p in people]

    def _may_take_down(self, s: Subject, note: dict[str, Any]) -> bool:
        return s.role != "child" or bool(s.person_id) and note.get("person_id") == s.person_id

    def view(self, s: Subject) -> list[dict[str, Any]]:
        if not self.may(s):
            return []
        names = {p["id"]: str(p["name"]).split()[0] for p in self.hub.db.people()}
        return [{"id": n["id"], "text": n["text"] or None, "ink": json.loads(n["ink"]) if n["ink"] else [],
                 "color": COLORS.get(n["color"], COLORS["sun"]), "by": names.get(n["person_id"] or ""),
                 "at": iso(n["created_at"]), "when": self._when(n["created_at"]),
                 "can_take_down": self._may_take_down(s, n)} for n in self._up()]

    def _when(self, ts: float) -> str:
        from .smart import clock

        now = self.hub.policy.now()
        at = datetime.fromtimestamp(ts, self.hub.policy.tz)
        days = (now.date() - at.date()).days
        if days <= 0:
            return clock(at.hour * 60 + at.minute)
        return "Yesterday" if days == 1 else at.strftime("%A") if days < 7 else f"{at.strftime('%b')} {at.day}"

    def add(self, s: Subject, text: str | None, ink: Any, color: str | None, person: str | None,
            until: str | None) -> dict[str, Any]:
        self._need(s)
        words = (text or "").strip()[:MAX_TEXT]
        strokes = clean_ink(ink)
        if not words and not strokes:
            raise NoteError(400, "empty", "Write or draw something first")
        if color is not None and color not in COLORS or until is not None and until not in UNTIL:
            raise NoteError(400, "bad_params", "Unknown color or time")
        if len(self._up()) >= MAX_UP:
            raise NoteError(409, "full", "The board is full. Take a note down first.")
        writers = self.writers(s)
        if s.role != "tablet":
            person = writers[0]["id"] if writers else None
        elif person is not None and person not in {w["id"] for w in writers}:
            raise NoteError(404, "not_found", "No one by that name lives here")
        now = self.hub.policy.now()
        end = None
        if until == "tonight":
            end = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        elif until == "week":
            end = now + timedelta(days=7)
        nid = new_id("wnt")
        self.hub.db.insert("wall_notes", {
            "id": nid, "text": words, "ink": json.dumps(strokes, separators=(",", ":")) if strokes else "",
            "color": color or "sun", "person_id": person, "device_id": s.device_id, "created_at": now.timestamp(),
            "until": end.timestamp() if end else None, "down_at": None})
        self._sweep()
        self._changed()
        return next(n for n in self.view(s) if n["id"] == nid)

    def set_up(self, s: Subject, nid: str, up: bool) -> None:
        """Take a note down, or put back one that was just taken down."""
        self._need(s)
        n = self.hub.db.one("SELECT * FROM wall_notes WHERE id=?", [nid])
        if n is None:
            raise NoteError(404, "not_found", "That note is gone")
        if not self._may_take_down(s, n):
            raise NoteError(403, "forbidden", "Whoever wrote it takes it down, or a grown-up")
        if up and n["down_at"] is not None and len(self._up()) >= MAX_UP:
            raise NoteError(409, "full", "The board is full. Take a note down first.")
        self.hub.db.update("wall_notes", "id", nid, {"down_at": None if up else time.time()})
        self._changed()

    def _sweep(self) -> None:
        old = time.time() - KEEP_S
        self.hub.db.execute("DELETE FROM wall_notes WHERE down_at < ? OR until < ?", [old, old])

    # ------------------------------------------------------------ as a card

    def card(self, s: Subject) -> dict[str, Any]:
        rows = [{"icon": "📝" if n["text"] else "✏️", "name": n["text"] or "A drawing",
                 "sub": " · ".join(x for x in (n["by"], n["when"]) if x)} for n in self.view(s)[:12]]
        return {"line": None if rows else "No notes. Tap to leave one.", "card": {"rows": rows}}
