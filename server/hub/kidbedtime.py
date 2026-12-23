"""Bedtime for the kids' screens: one rule, read by every screen.

The time is each child's own bedtime (household.bedtime: the time a parent set on the iPhone, else
`smart.bedtimes`, else `child_policy.bedtime`), so the kids' TVs, the kids' phones and house mode never disagree.

Three phases per child:
- `day`: nothing changes.
- `wind_down`: the WIND_DOWN_MIN minutes before bedtime. The kids' TV Home keeps only what ends in time
  (`fit`), and the child's phone counts down.
- `bedtime`: from bedtime until wake-up. The TVs show the sleep screen and the phone its night screen.

A screen with no child named (a kids' TV nobody picked on) follows the strictest child: the one whose bedtime
comes first. A parent's "more time" (household.extend_bedtime) moves that child's bedtime to the end of it.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from .smart import clock, hm

WIND_DOWN_MIN = 30
# A series card rarely says how long its episodes are. Kids' episodes run 7 to 24 minutes; this is the guess.
EPISODE_GUESS_S = 15 * 60
_ORDER = {"day": 0, "wind_down": 1, "bedtime": 2}


def phase(h: Any, person: dict[str, Any] | None, now: datetime | None = None) -> dict[str, Any] | None:
    """One child's phase, or the strictest child's when `person` is None. None when no child has a bedtime."""
    now = now or h.policy.now()
    if person is None:
        return strictest(h, now)
    if person.get("role") != "child":
        return None
    info = h.household.bedtime(person, now)
    if not info or info.get("enabled") is False or not info.get("time"):
        return None
    m = now.hour * 60 + now.minute
    bt = hm(info["time"], 1230)
    wake = hm(info.get("wake"), 420)
    extended = info.get("extended_until")
    out: dict[str, Any] = {
        "person_id": person["id"],
        "name": str(person.get("name") or "").split()[0] if person.get("name") else None,
        "bedtime": info["time"],
        "wake": info.get("wake"),
        "label": info.get("label") or clock(bt),
        "wake_label": info.get("wake_label") or clock(wake),
        "phase": "day",
        "minutes_left": None,
    }
    if extended:
        until = _ts(extended)
        left = math.ceil((until - now.timestamp()) / 60) if until else None
        if left is not None and left > 0:
            out["extended_until"] = extended
            if left <= WIND_DOWN_MIN:
                out["phase"], out["minutes_left"] = "wind_down", left
            return out
    if info.get("active"):
        out["phase"] = "bedtime"
        return out
    before = bt - m
    if 0 < before <= WIND_DOWN_MIN:
        out["phase"], out["minutes_left"] = "wind_down", before
    return out


def kids(h: Any, now: datetime | None = None) -> list[dict[str, Any]]:
    """Every child's phase, children without a bedtime left out."""
    now = now or h.policy.now()
    out = []
    for p in h.db.people_with_role("child"):
        row = phase(h, p, now)
        if row is not None:
            out.append(row)
    return out


def strictest(h: Any, now: datetime | None = None) -> dict[str, Any] | None:
    """The child the house's shared kids' screens follow: furthest into the night, then soonest to bed."""
    rows = kids(h, now)
    if not rows:
        return None
    return max(rows, key=lambda r: (_ORDER[r["phase"]], -(r["minutes_left"] or 0), -hm(r["bedtime"], 1230)))


def house(h: Any, now: datetime | None = None) -> dict[str, Any] | None:
    """For house mode: the strictest child's phase (`bedtime`, `person_id`, `phase`), with every child under
    `kids`. None when no child has a bedtime."""
    rows = kids(h, now)
    if not rows:
        return None
    first = max(rows, key=lambda r: (_ORDER[r["phase"]], -(r["minutes_left"] or 0), -hm(r["bedtime"], 1230)))
    return {**first, "kids": rows}


def for_tv(h: Any, tv_id: str | None, person_id: str | None = None,
           now: datetime | None = None) -> dict[str, Any] | None:
    """The phase a kids' TV follows: the child it names (`person_id`, else the child last picked on it), else
    the strictest child. Only children count: a grown-up named on a kids' TV changes nothing."""
    tv = h.tv_app.tvs().get(tv_id or "") or {} if tv_id else {}
    wanted = person_id or tv.get("picked") or tv.get("watcher")
    person = None
    if wanted:
        person = next((p for p in h.db.people_with_role("child") if p["id"] == wanted), None)
    return phase(h, person, now)


def for_screen(h: Any, subject: Any, person_id: str | None = None,
               now: datetime | None = None) -> dict[str, Any] | None:
    """The phase a kids' screen follows: a TV by `for_tv`; a phone by the child it watches as (its own child, or
    the child a grown-up picked), else the strictest child."""
    if getattr(subject, "tv", False):
        return for_tv(h, getattr(subject, "tv_id", None), person_id, now)
    wanted = person_id or (getattr(subject, "person_id", None) if getattr(subject, "role", None) == "child" else None)
    person = next((p for p in h.db.people_with_role("child") if p["id"] == wanted), None) if wanted else None
    return phase(h, person, now)


def line(row: dict[str, Any] | None) -> str | None:
    """The one sentence a screen shows. The hub writes it so every screen says the same."""
    if not row:
        return None
    if row["phase"] == "bedtime":
        return f"Bedtime. See you at {row['wake_label']}" if row.get("wake_label") else "Bedtime"
    if row["phase"] == "wind_down":
        left = row.get("minutes_left") or 0
        mins = "1 minute" if left == 1 else f"{left} minutes"
        return f"Bedtime in {mins} · only shows that finish in time"
    return None


def fits(card: dict[str, Any], minutes_left: int) -> bool:
    """A title that ends before bedtime. A film of unknown length does not (films for kids run 70 to 100
    minutes); a series fits when one episode does. Live channels never end, so they wait for tomorrow."""
    kind = card.get("kind")
    limit = minutes_left * 60
    known = card.get("duration_s") or card.get("episode_s")
    try:
        length = int(known) if known else None
    except (TypeError, ValueError):
        length = None
    if kind == "movie":
        return length is not None and length <= limit
    if kind in ("series", "show", "episode"):
        return (length or EPISODE_GUESS_S) <= limit
    if kind in ("live", "channel"):
        return False
    return length is not None and length <= limit


def fit(body: Any, row: dict[str, Any] | None) -> Any:
    """A kids' Home (the /v1/tv/explore body) for this phase: in wind-down only titles that end in time, an
    empty row dropped, the hero swapped for one that fits, and `bedtime` added (an optional field: older apps
    ignore it). Outside wind-down only `bedtime` is added, and only when a child has one."""
    if not isinstance(body, dict) or not row:
        return body
    body["bedtime"] = {k: row.get(k) for k in ("phase", "bedtime", "wake", "label", "wake_label", "minutes_left",
                                               "person_id", "name")}
    body["bedtime"]["line"] = line(row)
    if row["phase"] != "wind_down" or not row.get("minutes_left"):
        return body
    left = int(row["minutes_left"])
    before = {r.get("id") for r in body.get("rows") or [] if isinstance(r, dict)}
    rows = []
    for r in body.get("rows") or []:
        if not isinstance(r, dict):
            continue
        items = [c for c in r.get("items") or [] if isinstance(c, dict) and fits(c, left)]
        if items:
            rows.append({**r, "items": items})
    body["rows"] = rows
    if not rows:
        mins = "1 minute" if left == 1 else f"{left} minutes"
        body["bedtime"]["line"] = f"Bedtime in {mins} · no time for another show"
    first = next((c for r in rows for c in r["items"]), None)
    if isinstance(body.get("heroes"), list):
        body["heroes"] = [c for c in body["heroes"] if isinstance(c, dict) and fits(c, left)]
    hero = body.get("hero")
    if not (isinstance(hero, dict) and fits(hero, left)):
        body["hero"] = (body.get("heroes") or [None])[0] or first
    if isinstance(body.get("layout"), list):
        # Only rows that emptied leave the page order; the TV's own blocks (Continue watching, Live TV) stay.
        gone = before - {r.get("id") for r in rows}
        body["layout"] = [x for x in body["layout"] if _layout_id(x) not in gone]
    return body


def _layout_id(entry: Any) -> Any:
    return entry.get("id") if isinstance(entry, dict) else entry


def _ts(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return None
