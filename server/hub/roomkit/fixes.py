"""Corrections a person made to the whole-house plan, for what a scan missed or got wrong.

A scan sees only what the phone saw: a door behind a curtain, the far half of a flight of stairs or a garage nobody
walked into stay off the plan. Corrections say what to leave out (`hide`, by id) and what to draw (`walls` where the
scan saw an open side, `openings`, `stairs`, `items`, and `spaces` nobody scanned), room by room. They come in and go
out in the house plan's metres, as drawn, and are kept in the room's own frame, so moving or turning the room on the
plan takes them along.
"""
from __future__ import annotations

import copy
import math
from typing import Any, Callable, Dict, List, Tuple

from . import geometry as g
from .geometry import Pt

TREAD = 0.27          # depth of one step, for drawing a flight
WALL_REACH = 0.45     # an opening is drawn on a wall this close to where it was put

Move = Callable[[Pt], Pt]


class FixError(ValueError):
    """A correction that can't be drawn; the message says what to change."""


def to_house(placement: Dict[str, Any]) -> Move:
    angle, x, z = placement["quarter_turns"] * math.pi / 2, placement["x"], placement["z"]

    def move(p: Pt) -> Pt:
        r = g.rot2((p[0], p[1]), angle)
        return (round(r[0] + x, 3), round(r[1] + z, 3))
    return move


def to_room(placement: Dict[str, Any]) -> Move:
    angle, x, z = placement["quarter_turns"] * math.pi / 2, placement["x"], placement["z"]

    def move(p: Pt) -> Pt:
        r = g.rot2((p[0] - x, p[1] - z), -angle)
        return (round(r[0], 3), round(r[1], 3))
    return move


def moved(fix: Dict[str, Any], move: Move) -> Dict[str, Any]:
    """The same corrections in another frame."""
    out = copy.deepcopy(fix)
    for key in ("walls", "openings", "stairs"):
        for part in out.get(key) or []:
            part["a"], part["b"] = list(move(tuple(part["a"]))), list(move(tuple(part["b"])))
    for key in ("items", "spaces"):
        for part in out.get(key) or []:
            part["outline"] = [list(move(tuple(p))) for p in part["outline"]]
    if out.get("label"):
        out["label"] = list(move(tuple(out["label"])))
    return out


def _along(p: Pt, a: Pt, b: Pt) -> float:
    """How far along the wall a-b the point p lies, in metres."""
    length = g.dist(a, b) or 1.0
    return ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / length


def _on_wall(plan: Dict[str, Any], part: Dict[str, Any], what: str = "") -> Tuple[str, float, float]:
    """The wall an opening sits on, its offset and its width: the wall both its ends are nearest to."""
    ends: List[Pt] = [tuple(part["a"]), tuple(part["b"])]
    what = what or part["kind"]
    best = None
    for w in plan["walls"]:
        a, b = tuple(w["a"]), tuple(w["b"])
        off = max(g.point_segment_distance(p, a, b)[0] for p in ends)
        if best is None or off < best[0]:
            best = (off, w["id"], a, b)
    if best is None or best[0] > WALL_REACH:
        raise FixError(f"A {what} of {plan['name']} isn't on any of its walls.")
    _, wall, a, b = best
    lo, hi = sorted(min(max(_along(p, a, b), 0.0), g.dist(a, b)) for p in ends)
    if hi - lo < 0.3:
        raise FixError(f"A {what} of {plan['name']} is under 30 cm wide.")
    return wall, round(lo, 3), round(hi - lo, 3)


def _flight(plan: Dict[str, Any], part: Dict[str, Any], n: int) -> Dict[str, Any]:
    """A flight of stairs climbing from a to b, as the drawing expects it."""
    a, b = part["a"], part["b"]
    run = g.dist(tuple(a), tuple(b))
    if run < 0.5 or run < part["width"]:
        raise FixError(f"The stairs of {plan['name']} are shorter than they are wide.")
    up = [(b[0] - a[0]) / run, (b[1] - a[1]) / run]
    return {"id": f"fixed_stairs_{n}", "category": "stairs", "size": [round(run, 3), 2.5, part["width"]],
            "position": [(a[0] + b[0]) / 2, 0.0, (a[1] + b[1]) / 2], "yaw2d": math.atan2(up[1], up[0]),
            "up": up, "up_known": True, "steps": max(2, round(run / TREAD))}


def apply(plan: Dict[str, Any], fix: Dict[str, Any], rooms: Dict[str, str]) -> Dict[str, Any]:
    """The room plan with its corrections (in the room's frame) drawn in. `rooms`: normalised name -> name of every
    room in the house, so a door into one of them needs no label."""
    out = copy.deepcopy(plan)
    hide = set(fix.get("hide") or [])
    out["openings"] = [o for o in out.get("openings") or [] if o["id"] not in hide]
    out["objects"] = [o for o in out.get("objects") or [] if o["id"] not in hide]
    closed = {_on_wall(plan, part, "wall")[0] for part in fix.get("walls") or []}
    for w in out["walls"]:
        if w["id"] in closed:
            w["open"] = False
    for i, part in enumerate(fix.get("openings") or []):
        wall, offset, width = _on_wall(plan, part)
        o = {"id": f"fixed_{part['kind']}_{i + 1}", "kind": part["kind"], "wall": wall, "offset": offset,
             "width": width, "double": bool(part.get("double"))}
        if part.get("leads_to"):
            other = rooms.get("".join(ch for ch in part["leads_to"].lower() if ch.isalnum()))
            o.update({"leads_to": other or part["leads_to"], "leads_to_source": "user"},
                     **({"shared_with": other} if other else {}))
        out["openings"].append(o)
    out["objects"] += [_flight(plan, part, i + 1) for i, part in enumerate(fix.get("stairs") or [])]
    out["items"] = copy.deepcopy(fix.get("items") or [])
    out["spaces"] = copy.deepcopy(fix.get("spaces") or [])
    if fix.get("label"):
        out["label_at"] = list(fix["label"])
    if fix.get("title") is not None:
        out["title"] = fix["title"]
    return out


def unlabel(plans: List[Dict[str, Any]]) -> None:
    """A door into an unscanned space that is drawn, with its name on it, needs no label of its own."""
    def key(name: str) -> str:
        return "".join(ch for ch in name.lower() if ch.isalnum())
    drawn = {key(sp["name"]): sp["name"] for p in plans for sp in p.get("spaces") or []}
    for p in plans:
        for o in p.get("openings") or []:
            if key(str(o.get("leads_to") or "")) in drawn:
                o.setdefault("shared_with", drawn[key(str(o["leads_to"]))])


def contents(plan: Dict[str, Any], move: Move) -> Dict[str, Any]:
    """What the scan put in a room, in the house plan's metres, with the ids `hide` takes."""
    walls = {w["id"]: w for w in plan["walls"]}
    openings = []
    for o in plan.get("openings") or []:
        w = walls.get(o["wall"])
        if not w:
            continue
        a, b = w["a"], w["b"]
        length = g.dist(tuple(a), tuple(b)) or 1.0
        ends = [move((a[0] + (b[0] - a[0]) * t / length, a[1] + (b[1] - a[1]) * t / length))
                for t in (o["offset"], o["offset"] + o["width"])]
        openings.append({"id": o["id"], "kind": o["kind"], "a": list(ends[0]), "b": list(ends[1]),
                         "leads_to": o.get("leads_to")})
    objects = []
    for ob in plan.get("objects") or []:
        x, _, z = ob["position"]
        w, _, d = ob["size"]
        corners = [g.rot2(c, ob.get("yaw2d", 0.0)) for c in
                   ((-w / 2, -d / 2), (w / 2, -d / 2), (w / 2, d / 2), (-w / 2, d / 2))]
        objects.append({"id": ob["id"], "category": ob.get("category"),
                        "outline": [list(move((x + c[0], z + c[1]))) for c in corners]})
    return {"name": plan["name"], "outline": [list(move((p[0], p[1]))) for p in plan["outline"]],
            "openings": openings, "objects": objects}
