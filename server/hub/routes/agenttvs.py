"""An agent login names a TV and says who it is for and which screen it plays on (scope `tv.setup`).

Dylan, Dec 28 2026, asked whether Claude may set up the Playroom TV: "Yes, any TV from now on". The login renames a
joined TV, makes it a kids' TV or everyone's, picks who it opens as and what it is plugged into, and nothing else: it
can't let a waiting TV in, move it to a room, remove it or change its other settings. Home network or home VPN only;
every use is in the activity log with the login's name.

GET   /v1/agent/tv-setup               the joined TVs as they are set
GET   /v1/agent/tv-setup/{id}          one of them, with who it can open as and the screens it can be plugged into
PATCH /v1/agent/tv-setup/{id}          any of {"name", "profile": "kids"|"adult", "opens_as": <person id>|null,
                                  "screen": {"entity_id", "input"?} | {"name"} | null}
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from .. import agentlogins, tvplace
from ..state import Hub
from ..tvapp import TvAppError
from .admin_web import _home_only
from .deps import error, hub

router = APIRouter(prefix="/v1/agent/tv-setup", tags=["agent"])
SCOPE = "tv.setup"


class Setup(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a room or any other setting is not this login's to change

    name: str | None = Field(default=None, max_length=200)
    profile: str | None = None
    opens_as: str | None = None
    screen: dict[str, Any] | None = None


def _agent(request: Request, h: Hub) -> dict[str, Any]:
    _home_only(request, h)
    row = agentlogins.check(h.db, agentlogins.bearer(request.headers), SCOPE)
    if row is None:
        h.db.log("agent.tv_setup", "refused", target=request.url.path, params={"scope": SCOPE}, source="agent")
        raise error(401, "unauthorized", "This agent login is unknown, turned off, expired or not allowed to do this")
    return row


def _tv(h: Hub, row: dict[str, Any], install_id: str) -> dict[str, Any]:
    """A TV that has joined. A waiting or removed one is "not found" here."""
    tv = h.tv_app.tvs().get(install_id)
    if tv is None or tv.get("status") != "approved":
        h.db.log("agent.tv_setup", "refused", target=install_id, params={"agent": row["name"]}, source="agent")
        raise error(404, "not_found", "No joined TV with that id. Read /v1/agent/tv-setup for them.")
    return tv


def _shown(h: Hub, install_id: str) -> dict[str, Any]:
    tv = h.tv_app.tvs()[install_id]
    return {"id": install_id, "name": tv.get("name"), "room": tv.get("room"), "profile": tv.get("profile") or "adult",
            "opens_as": tv.get("opens_as"), "screen": tvplace.view(h, install_id)}


def _log(h: Hub, row: dict[str, Any], action: str, target: str, **params: Any) -> None:
    h.db.log(action, "ok", target=target, params={"agent": row["name"], "agent_id": row["id"], **params},
             source="agent")


@router.get("")
async def joined(request: Request, h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _agent(request, h)
    _log(h, row, "agent.read", "/v1/agent/tv-setup")
    return {"tvs": [_shown(h, i) for i, tv in h.tv_app.tvs().items() if tv.get("status") == "approved"]}


@router.get("/{install_id}")
async def one(install_id: str, request: Request, h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _agent(request, h)
    _tv(h, row, install_id)
    _log(h, row, "agent.read", f"/v1/agent/tv-setup/{install_id}")
    found = tvplace.choices(h, install_id)
    return {**_shown(h, install_id), "people": found["people"], "screens": found["screens"]}


@router.patch("/{install_id}")
async def setup(install_id: str, body: Setup, request: Request, h: Hub = Depends(hub)) -> dict[str, Any]:
    row = _agent(request, h)
    _tv(h, row, install_id)
    sent = body.model_fields_set
    if not sent:
        raise error(400, "bad_request", "Send at least one of name, profile, opens_as and screen.")
    changes: dict[str, Any] = {}
    if "name" in sent:
        changes["name"] = " ".join((body.name or "").split())[:80]
        if not changes["name"]:
            raise error(400, "bad_name", "Type a name.")
    if "profile" in sent:
        if body.profile not in ("kids", "adult"):
            raise error(400, "bad_profile", "Profile is adult or kids")
        changes["profile"] = body.profile
    if "opens_as" in sent:
        changes["opens_as"] = body.opens_as
    before = _shown(h, install_id)
    try:
        if "screen" in sent:
            tvplace.clean_screen(h, install_id, body.screen)  # a wrong screen changes nothing else either
        if changes:
            h.tv_app.set_tv(install_id, **changes)
        if "screen" in sent:
            tvplace.set_screen(h, install_id, body.screen)
    except TvAppError as exc:
        raise error(exc.status, exc.code, exc.message) from None
    after = _shown(h, install_id)
    _log(h, row, "agent.tv_setup", install_id, before={k: before[k] for k in after if before[k] != after[k]},
         after={k: v for k, v in after.items() if before[k] != v})
    return after
