"""Spoken words into text, inside the house (Dylan, Dec 23 2026: "Enable the microphone to speak to the house ai").

A wall tablet has no speech recognizer of its own, so it records one question after a tap and sends the sound here
(`POST /v1/assistant/listen`). The hub passes it to a Wyoming speech service on the NAS (`speech` in
server/compose.yaml, the protocol Home Assistant uses too) and gives the words back; the tablet then asks them like
typed ones. The sound never leaves the house, is never written to disk, and neither it nor the words are logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

log = logging.getLogger("hub.speech")

RATE = 16000            # what the tablets send: 16 kHz, 16-bit little-endian, one channel, no header
BYTES_PER_S = RATE * 2
MAX_S = 30
MIN_S = 0.3
MAX_BYTES = MAX_S * BYTES_PER_S
CHUNK = BYTES_PER_S // 4
UP_TTL_S = 60.0         # how long "it answers" and "it doesn't" are believed
DOWN_TTL_S = 15.0
AT_ONCE = 2             # the NAS has other work; a third question waits its turn


class SpeechError(Exception):
    def __init__(self, status: int, error: str, message: str):
        super().__init__(message)
        self.status, self.error, self.message = status, error, message


def _event(kind: str, data: dict[str, Any] | None = None, payload: bytes = b"") -> bytes:
    """One Wyoming event: a JSON line, then the payload it announces."""
    head: dict[str, Any] = {"type": kind, "data": data or {}}
    if payload:
        head["payload_length"] = len(payload)
    return json.dumps(head).encode() + b"\n" + payload


async def _read(r: asyncio.StreamReader) -> tuple[str, dict[str, Any]] | None:
    line = await r.readline()
    if not line:
        return None
    head = json.loads(line)
    data = dict(head.get("data") or {})
    if head.get("data_length"):  # newer services send the data after the line instead of in it
        data.update(json.loads(await r.readexactly(int(head["data_length"]))))
    if head.get("payload_length"):
        await r.readexactly(int(head["payload_length"]))
    return str(head.get("type")), data


class Speech:
    def __init__(self, hub: Any):
        self.hub = hub
        self._up: tuple[float, bool] | None = None
        self._slots = asyncio.Semaphore(AT_ONCE)

    @property
    def cfg(self) -> Any:
        return self.hub.config.speech

    async def ready(self) -> bool:
        """Whether a microphone button is worth showing: the speech service takes calls."""
        if not self.cfg.enabled:
            return False
        now = time.monotonic()
        if self._up and now - self._up[0] < (UP_TTL_S if self._up[1] else DOWN_TTL_S):
            return self._up[1]
        try:
            _, w = await asyncio.wait_for(asyncio.open_connection(self.cfg.host, self.cfg.port), 2)
            w.close()
            up = True
        except (OSError, TimeoutError):
            up = False
        if self._up and self._up[1] and not up:
            log.warning("the speech service stopped answering; the microphone buttons go away until it does")
        self._up = (now, up)
        return up

    async def text(self, pcm: bytes) -> str:
        """What was said, or "" when there were no words in it."""
        if not self.cfg.enabled:
            raise SpeechError(503, "speech_off", "Speaking is switched off on the hub. Type it instead.")
        if len(pcm) > MAX_BYTES:
            raise SpeechError(413, "too_long", f"That was longer than {MAX_S} seconds. Say it in fewer words.")
        if len(pcm) % 2 or len(pcm) < MIN_S * BYTES_PER_S:
            raise SpeechError(400, "too_short", "That was too short to hear. Tap and say it again.")
        started = time.monotonic()
        try:
            async with asyncio.timeout(self.cfg.timeout_s):
                async with self._slots:
                    said = await self._transcribe(pcm)
        except TimeoutError:
            raise SpeechError(504, "speech_slow", "Understanding that took too long. Try again, or type it.") from None
        except (OSError, ValueError, asyncio.IncompleteReadError) as exc:
            log.warning("speech service failed: %s", type(exc).__name__)
            self._up = (time.monotonic(), False)
            raise SpeechError(503, "speech_down",
                              "The hub's speech service isn't answering. Type it instead.") from None
        self._up = (time.monotonic(), True)
        log.info("heard %.1f s of sound in %.1f s", len(pcm) / BYTES_PER_S, time.monotonic() - started)
        return " ".join(said.split())[:2000]

    async def _transcribe(self, pcm: bytes) -> str:
        r, w = await asyncio.open_connection(self.cfg.host, self.cfg.port)
        try:
            fmt = {"rate": RATE, "width": 2, "channels": 1}
            w.write(_event("transcribe", {"language": self.cfg.language}))
            w.write(_event("audio-start", fmt))
            for i in range(0, len(pcm), CHUNK):
                w.write(_event("audio-chunk", fmt, pcm[i:i + CHUNK]))
                await w.drain()
            w.write(_event("audio-stop"))
            await w.drain()
            while (ev := await _read(r)) is not None:
                if ev[0] == "transcript":
                    return str(ev[1].get("text") or "")
                if ev[0] == "error":
                    raise ValueError("the service answered with an error")
            raise ConnectionError("closed without an answer")
        finally:
            w.close()
