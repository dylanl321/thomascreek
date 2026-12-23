"""Ask Thomas Creek: chat and voice (see hub/assistant.py)."""

from __future__ import annotations

import importlib
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from ..assistant import AssistantError

from ..speech import MAX_BYTES, MAX_S, SpeechError
from ..state import Hub
from .deps import Caller, caller, error, hub

aiusage: Any
try:  # the AI page's limits (hub/aiusage.py), when that is on this hub
    aiusage = importlib.import_module("hub.aiusage")
except ImportError:  # pragma: no cover
    aiusage = None

router = APIRouter(prefix="/v1/assistant", tags=["assistant"])


class Confirmed(BaseModel):
    id: str = Field(max_length=40)
    ok: bool
    message: str | None = Field(default=None, max_length=300)


class AskBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = Field(default=None, max_length=40)
    screen: str | None = Field(default=None, max_length=200)
    # Where the app is, as `tab/kind:id` (house/room:living_room): the hub names the thing on screen.
    place: str | None = Field(default=None, max_length=200)
    # The words came from a microphone (POST /v1/assistant/listen), so a name may be misheard.
    spoken: bool = False
    confirmed: list[Confirmed] = Field(default_factory=list, max_length=10)


@router.get("")
async def status(c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Whether the assistant is set up, for showing the mic button."""
    return {"ready": h.assistant.ready() and c.subject.role != "pending"}


@router.get("/suggest")
async def suggest(place: str = Query("", max_length=200), c: Caller = Depends(caller),
                  h: Hub = Depends(hub)) -> dict[str, Any]:
    """What to ask or do on the screen the person is on. Plain rules, no model call, so it works with the
    AI off: then only `do` and `open` chips are worth showing, and `ready` says so."""
    if c.subject.role == "pending":
        return {"ready": False, "about": None, "chips": []}
    ready = h.assistant.ready()
    if ready and aiusage is not None:
        try:  # the month's AI limit, or an admin switched Ask off on the AI page
            ready = not aiusage.blocked(h, "assistant")
        except Exception:  # noqa: BLE001
            pass
    chips = h.assistant.screens.chips(c.subject, place)
    if not ready:
        chips = [x for x in chips if x["kind"] != "ask"]
    return {"ready": ready, "about": h.assistant.screens.describe(c.subject, place), "chips": chips}


@router.post("")
async def ask(body: AskBody, request: Request, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """Ask the house something in plain words. It runs as you, with your limits."""
    if c.subject.role == "pending":
        raise error(403, "forbidden", "This phone isn't assigned to anyone yet")
    try:
        return await h.assistant.ask(
            app=request.app, subject=c.subject, device_id=c.device["id"],
            auth=request.headers.get("authorization", ""), ip=c.ip, text=body.text,
            conversation_id=body.conversation_id, screen=body.screen,
            confirmed=[x.model_dump() for x in body.confirmed], place=body.place, spoken=body.spoken)
    except AssistantError as exc:
        raise error(exc.status, exc.error, exc.message) from None


@router.post("/listen")
async def listen(request: Request, c: Caller = Depends(caller), h: Hub = Depends(hub)) -> dict[str, Any]:
    """One spoken question as text: raw 16 kHz, 16-bit, one-channel sound in, `{"text"}` out ("" when no words were
    heard). It asks nothing yet; send the words to POST /v1/assistant with `spoken: true`. Nothing is kept."""
    if c.subject.role == "pending":
        raise error(403, "forbidden", "This device isn't assigned to anyone yet")
    pcm = bytearray()
    async for chunk in request.stream():
        pcm += chunk
        if len(pcm) > MAX_BYTES:
            raise error(413, "too_long", f"That was longer than {MAX_S} seconds. Say it in fewer words.")
    try:
        return {"text": await h.speech.text(bytes(pcm))}
    except SpeechError as exc:
        raise error(exc.status, exc.error, exc.message) from None
