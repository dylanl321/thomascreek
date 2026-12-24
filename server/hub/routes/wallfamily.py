"""Notes on the wall tablets (hub/wallnotes.py). The family's pages come through `GET /v1/wall/page`, timers through
`POST /v1/actions` (`timer.start`, `timer.more`, `timer.pause`, `timer.stop`).

GET    /v1/wall/notes        what is up, who may sign here, the colors
POST   /v1/wall/notes        {text?, ink?, color?, person?, until?}
POST   /v1/wall/notes/{id}   {up: false} takes it down, {up: true} puts it back within a day
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..state import Hub
from ..wallnotes import NoteError
from .deps import Caller, caller, error, hub

router = APIRouter(prefix="/v1/wall/notes", tags=["wall tablets"])


def _fail(exc: NoteError):
    return error(exc.status, exc.code, exc.message)


class Note(BaseModel):
    text: str | None = Field(default=None, max_length=280)
    ink: list[list[int]] | None = Field(default=None, max_length=300)
    color: str | None = Field(default=None, max_length=20)
    person: str | None = Field(default=None, max_length=60)
    until: Literal["tonight", "week", "stay"] | None = None


@router.get("")
async def notes(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    if not h.wall_notes.may(c.subject):
        raise error(403, "forbidden", "The family's notes are for the household's own devices")
    return h.wall_family.notes(c.subject)["family"]["notes"]


@router.post("")
async def leave(body: Note, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    try:
        note = h.wall_notes.add(c.subject, body.text, body.ink, body.color, body.person, body.until)
    except NoteError as exc:
        raise _fail(exc) from None
    # That a note was left, not what it says: the activity log is read by more than the family.
    h.db.log("wall.note", "ok", person_id=c.subject.person_id, device_id=c.device["id"], target=note["id"])
    return {"ok": True, "message": "It's on the wall", "note": note}


class Up(BaseModel):
    up: bool


@router.post("/{note_id}")
async def up(note_id: str, body: Up, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    try:
        h.wall_notes.set_up(c.subject, note_id, body.up)
    except NoteError as exc:
        raise _fail(exc) from None
    return {"ok": True, "message": "Back on the wall" if body.up else "Taken down"}
