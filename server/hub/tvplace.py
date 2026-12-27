"""Where a TV stands and who it is for: its profile, the person it opens as, its room and the screen it plays on.

A Shield or an onn box doesn't know which TV it is plugged into, and Home Assistant can't tell, so a grown-up says it
once, on the iPhone (TV page) or the hub web page. The screen is a TV Home Assistant knows, or just a name when Home
Assistant doesn't have it ("the LG"); then HDMI-CEC stays the only way to switch it. The choice is kept on the TV
record (`screen`). When the box itself is in Home Assistant it is also written to `hookups.py`, which the remote and
"All off" already use, so there is one answer to "what is this box plugged into".

`opens_as` is who the app opens as without asking "Who's watching?". A kids' TV can only open as a child.
"""

from __future__ import annotations

import re
from typing import Any

from .tvapp import TvAppError
from .tvapp_common import _household

# Home Assistant integrations that are a TV or a receiver a box can be plugged into. Speakers, casts, Plex sessions
# and the boxes themselves are left out: the house has over a hundred media players.
SCREENS = frozenset({"samsungtv", "webostv", "vizio", "braviatv", "bravia", "philips_js", "panasonic_viera", "sharp",
                     "smartthings", "roku", "hisense_tv", "denonavr", "yamaha_musiccast", "onkyo"})
# A Google TV set is a screen too, but the same integration also covers the boxes, which only their name tells apart.
MAYBE_SCREENS = frozenset({"androidtv_remote", "androidtv"})
_BOX = re.compile(r"shield|\bonn\b|chromecast|googletv\d+|^sdk_|streaming box|formuler|fire ?tv stick", re.I)

# A TV Home Assistant only knows as a speaker or a cast target ("[LG] webOS TV", 55" OLED). It can't be switched from
# there, so it is offered by its name and kept as a name.
_SET = re.compile(r"\btv\b|television|\b[oq]led\b|webos|bravia|\bthe frame\b", re.I)
_TWIN = re.compile(r"\+?\s*\(airplay\)$|\+$|\s+smarttv 4k television$", re.I)


def _key(name: str) -> str:
    """One name for the several players a single TV has in Home Assistant."""
    return " ".join(_TWIN.sub("", name.strip()).split()).casefold()


def _name(h: Any, eid: str) -> str:
    st = h.home.states.get(eid) or {}
    return str((st.get("attributes") or {}).get("friendly_name") or "").strip()


def screens(h: Any, install_id: str) -> list[dict[str, Any]]:
    """The TVs this box can be plugged into, by name, each with its inputs."""
    from .tvremote import is_input

    own = {str(tv.get("media_entity")) for tv in h.tv_app.tvs().values() if tv.get("media_entity")}
    chosen = (view(h, install_id) or {}).get("entity_id")
    out = []
    for eid, st in h.home.states.items():
        if not eid.startswith("media_player."):
            continue
        name = _name(h, eid)
        platform = (h.home.media_links.get(eid) or {}).get("platform")
        fits = platform in SCREENS or (platform in MAYBE_SCREENS and eid not in own and not _BOX.search(name))
        if eid != chosen and (not name or not fits or h.hookups.get(eid)):
            continue
        sources = [str(x) for x in (st.get("attributes") or {}).get("source_list") or []]
        out.append({"entity_id": eid, "name": name or eid, "inputs": [x for x in sources if is_input(x)]})
    return sorted(out + _named(h, out), key=lambda s: s["name"].casefold())


def _named(h: Any, listed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The TVs Home Assistant has but can't switch, once each. The TVs running the app are left out."""
    seen = {_key(s["name"]) for s in listed} | {_key(str(tv.get("name") or "")) for tv in h.tv_app.tvs().values()}
    seen |= {_key(_name(h, box)) for box in h.hookups.all()}
    out = []
    for eid in sorted(e for e in h.home.states if e.startswith("media_player.")):
        name = _name(h, eid)
        if not _SET.search(name) or _BOX.search(name) or name.startswith("Plex (") or _key(name) in seen:
            continue
        seen.add(_key(name))
        out.append({"entity_id": eid, "name": _TWIN.sub("", name).strip(), "inputs": [], "by_name": True})
    return out


def view(h: Any, install_id: str) -> dict[str, Any] | None:
    """The screen this box plays on: {entity_id, name, input}, or None. What the remote's own page saved wins."""
    tv = h.tv_app.tvs().get(install_id) or {}
    own = tv.get("media_entity")
    linked = h.hookups.summary(own) if own else None
    if linked:
        return dict(linked)
    raw = tv.get("screen")
    if not isinstance(raw, dict):
        return None
    eid = raw.get("entity_id")
    if own and eid:
        return None  # unplugged on the remote's page after it was set here
    name = (_name(h, eid) if eid else "") or raw.get("name")
    return {"entity_id": eid, "name": name or eid, "input": raw.get("input")}


def clean_screen(h: Any, install_id: str, value: Any) -> dict[str, Any] | None:
    """None unplugs it. {entity_id, input?} is a TV from the list; {name} is one Home Assistant doesn't have."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise TvAppError(400, "bad_screen", "Pick a TV, or type its name.")
    eid = value.get("entity_id")
    if eid:
        row = next((s for s in screens(h, install_id) if s["entity_id"] == eid), None)
        if row is None:
            raise TvAppError(400, "bad_screen", "Pick a TV from the list.")
        if row.get("by_name"):
            return {"entity_id": None, "name": row["name"], "input": None}
        wanted = value.get("input") or None
        if wanted and row["inputs"] and wanted not in row["inputs"]:
            raise TvAppError(400, "bad_screen", "That TV has no input with that name.")
        return {"entity_id": str(eid), "name": row["name"], "input": str(wanted)[:100] if wanted else None}
    name = " ".join(str(value.get("name") or "").split())[:80]
    if not name:
        raise TvAppError(400, "bad_screen", "Pick a TV, or type its name.")
    return {"entity_id": None, "name": name, "input": None}


def set_screen(h: Any, install_id: str, value: Any) -> None:
    clean = clean_screen(h, install_id, value)
    tvs = h.tv_app.tvs()
    tv = tvs[install_id]
    if clean is None:
        tv.pop("screen", None)
    else:
        tv["screen"] = clean
    h.tv_app._save_tvs(tvs)
    own = tv.get("media_entity")
    if own:
        h.hookups.set(own, (clean or {}).get("entity_id"), (clean or {}).get("input"))


def link(h: Any, install_id: str) -> None:
    """The box just got its Home Assistant player: what was set before goes where the remote looks."""
    tv = h.tv_app.tvs().get(install_id) or {}
    own, raw = tv.get("media_entity"), tv.get("screen")
    if own and isinstance(raw, dict) and raw.get("entity_id") and raw["entity_id"] != own and not h.hookups.get(own):
        h.hookups.set(own, raw["entity_id"], raw.get("input"))


def people(h: Any) -> list[dict[str, Any]]:
    """Who a TV can open as. A kids' TV takes the children only."""
    return [{"id": p["id"], "name": p["name"], "child": p["role"] == "child"} for p in _household(h.db)]


def choices(h: Any, install_id: str) -> dict[str, Any]:
    """What a grown-up can pick for this TV, for the iPhone and the web page to draw as it comes."""
    areas = getattr(h.home, "areas", {}) or {}
    rooms = sorted(({"id": aid, "name": str((a or {}).get("name") or aid)} for aid, a in areas.items()),
                   key=lambda r: r["name"].casefold())
    return {"rooms": rooms, "people": people(h),
            "screens": [{k: s[k] for k in ("entity_id", "name", "inputs")} for s in screens(h, install_id)]}
