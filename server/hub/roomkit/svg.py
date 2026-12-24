"""Quick 2D drawings of a room plan or a house plan, for checking a conversion at a glance."""
from __future__ import annotations

import html
import math
from typing import Callable, Dict, List, Sequence, Tuple

from . import geometry as g
from .geometry import Pt

AREA_FILLS = ["#efe3cf", "#e3ecdf", "#e6e1ef", "#f1e2dc", "#dfe9ef", "#efe9d6"]
FONT = 'font-family="-apple-system,Helvetica,sans-serif"'

Place = Callable[[Pt], Pt]
Screen = Callable[[Pt], Tuple[float, float]]


def _tf(scale: float, x0: float, z0: float, pad: float, dx: float = 0.0, dy: float = 0.0) -> Screen:
    return lambda p: (round((p[0] - x0) * scale + pad + dx, 1), round((p[1] - z0) * scale + pad + dy, 1))


def _poly(points: Sequence[Tuple[float, float]], fill: str, stroke: str = "none", width: float = 0.0,
          opacity: float = 1.0) -> str:
    pts = " ".join(f"{x},{y}" for x, y in points)
    return f'<polygon points="{pts}" fill="{fill}" stroke="{stroke}" stroke-width="{width}" fill-opacity="{opacity}"/>'


def _line(a: Tuple[float, float], b: Tuple[float, float], stroke: str, width: float, extra: str = "") -> str:
    return f'<line x1="{a[0]}" y1="{a[1]}" x2="{b[0]}" y2="{b[1]}" stroke="{stroke}" stroke-width="{width}"{extra}/>'


def _text(at: Tuple[float, float], text: str, size: int, fill: str, dy: float = 0.0) -> str:
    return (f'<text x="{at[0]}" y="{round(at[1] + dy, 1)}" {FONT} font-size="{size}" text-anchor="middle" '
            f'fill="{fill}">{html.escape(text)}</text>')


def _stairs_parts(ob: Dict, place: Place, T: Screen) -> List[str]:
    """A flight as its outline, one line per tread and an arrow pointing up the run."""
    x, _, z = ob["position"]
    w, _, d = ob["size"]
    yaw = ob.get("yaw2d", 0.0)
    corners = [(-w / 2, -d / 2), (w / 2, -d / 2), (w / 2, d / 2), (-w / 2, d / 2)]
    pts = [T(place((x + r[0], z + r[1]))) for r in (g.rot2(c, yaw) for c in corners)]
    parts = [_poly(pts, "#e8dccb", "#6b5a49", 1.2)]
    along_x = w >= d
    run, across = (w, d) if along_x else (d, w)
    steps = int(ob.get("steps") or max(2, round(ob["size"][1] / 0.19)))
    for k in range(1, steps):
        t = -run / 2 + run * k / steps
        a, b = ((t, -across / 2), (t, across / 2)) if along_x else ((-across / 2, t), (across / 2, t))
        ra, rb = g.rot2(a, yaw), g.rot2(b, yaw)
        parts.append(_line(T(place((x + ra[0], z + ra[1]))), T(place((x + rb[0], z + rb[1]))), "#6b5a49", 0.8))
    up = ob.get("up")
    if up:
        ux, uz = up[0], up[1]
    else:
        ax = yaw if along_x else yaw + math.pi / 2
        ux, uz = math.cos(ax), math.sin(ax)
    tail = (x - ux * run * 0.4, z - uz * run * 0.4)
    head = (x + ux * run * 0.4, z + uz * run * 0.4)
    side = (-uz * across * 0.2, ux * across * 0.2)
    back = (head[0] - ux * min(0.3, run * 0.2), head[1] - uz * min(0.3, run * 0.2))
    H, Tl = T(place(head)), T(place(tail))
    parts.append(_line(Tl, H, "#a0784f", 1.6))
    parts.append(_poly([H, T(place((back[0] + side[0], back[1] + side[1]))),
                        T(place((back[0] - side[0], back[1] - side[1])))], "#a0784f"))
    label = "UP" if ob.get("up_known", True) else "UP?"
    parts.append(_text(T(place(tail)), label, 8, "#6b5a49", 9))
    return parts


def _item_parts(item: Dict, place: Place, T: Screen, labels: List[str]) -> List[str]:
    """Something a person drew in: a sofa, a counter, a platform. Its name goes on top with the other labels."""
    pts = [T(place((p[0], p[1]))) for p in item["outline"]]
    if item.get("name"):
        c = T(place(g.centroid([(p[0], p[1]) for p in item["outline"]])))
        if item.get("under"):  # by its top edge, clear of what stands on it
            c = (c[0], min(p[1] for p in pts) + 10)
        labels.append(_text(c, item["name"], 9, "#5b4a3a", 3))
    return [_poly(pts, "#ddd0bd" if item.get("under") else "#c9b79c",
                  "#6b5a49", 1, 0.85)]


def _space_parts(plan: Dict, place: Place, T: Screen) -> List[str]:
    """Places nobody scanned, dashed so they don't pass for measured rooms."""
    parts: List[str] = []
    for sp in plan.get("spaces") or []:
        pts = [T(place((p[0], p[1]))) for p in sp["outline"]]
        parts.append(_poly(pts, "#f3eee5"))
        parts += [_line(pts[i], pts[(i + 1) % len(pts)], "#b9ab95", 1.5, ' stroke-dasharray="6 4"')
                  for i in range(len(pts))]
        c = T(place(g.centroid([(p[0], p[1]) for p in sp["outline"]])))
        parts.append(_text(c, sp["name"], 12, "#6b5a49"))
        if g.area([(p[0], p[1]) for p in sp["outline"]]) > 4:
            parts.append(_text(c, "not scanned", 9, "#8a7763", 13))
    return parts


def _room_parts(plan: Dict, place: Place, T: Screen, labels: List[str]) -> List[str]:
    """The room's drawing. Its words go in `labels`, to be drawn over every room."""
    parts: List[str] = []
    outline = [T(place((p[0], p[1]))) for p in plan["outline"]]
    parts.append(_poly(outline, "#f6f1e8"))
    for i, ar in enumerate(plan.get("areas") or []):
        if len(plan.get("areas") or []) > 1:
            parts.append(_poly([T(place((p[0], p[1]))) for p in ar["outline"]], AREA_FILLS[i % len(AREA_FILLS)],
                               opacity=0.9))
            ac = T(place(g.centroid([(p[0], p[1]) for p in ar["outline"]])))
            parts.append(_text(ac, ar["name"], 11, "#8a7763", 16))
    walls = {w["id"]: w for w in plan["walls"]}
    walls.update({p["id"]: p for p in plan.get("partitions") or []})
    for w in plan["walls"]:
        a, b = T(place((w["a"][0], w["a"][1]))), T(place((w["b"][0], w["b"][1])))
        if w.get("open"):
            parts.append(_line(a, b, "#b9ab95", 1.5, ' stroke-dasharray="5 4"'))
        else:
            color = "#4b3a2c" if w.get("side") == "back" else "#8d7b69"
            parts.append(_line(a, b, color, 5, ' stroke-linecap="square"'))
    for p in plan.get("partitions") or []:
        parts.append(_line(T(place((p["a"][0], p["a"][1]))), T(place((p["b"][0], p["b"][1]))), "#6b5a49", 3))
    for o in plan.get("openings") or []:
        w = walls.get(o["wall"])
        if not w:
            continue
        a, b = (w["a"][0], w["a"][1]), (w["b"][0], w["b"][1])
        L = g.dist(a, b) or 1.0
        p0 = (a[0] + (b[0] - a[0]) * o["offset"] / L, a[1] + (b[1] - a[1]) * o["offset"] / L)
        e = o["offset"] + o["width"]
        p1 = (a[0] + (b[0] - a[0]) * e / L, a[1] + (b[1] - a[1]) * e / L)
        A, B = T(place(p0)), T(place(p1))
        color = {"window": "#7fb6d9", "door": "#f6f1e8", "opening": "#f6f1e8"}.get(o["kind"], "#fff")
        parts.append(_line(A, B, color, 6))
        if o["kind"] == "door":
            parts.append(_line(A, B, "#a0784f", 1.5))
            if o.get("double"):  # a pair of leaves meets in the middle
                m0, m1 = (0.48 * A[0] + 0.52 * B[0], 0.48 * A[1] + 0.52 * B[1]), \
                    (0.52 * A[0] + 0.48 * B[0], 0.52 * A[1] + 0.48 * B[1])
                parts.append(_line(m0, m1, "#f6f1e8", 6))
        if o.get("leads_to") and not o.get("shared_with"):
            # a small label just inside the room, by the door
            n = w.get("normal") or g.outward_normal(a, b)
            mid = ((p0[0] + p1[0]) / 2 - n[0] * 0.35, (p0[1] + p1[1]) / 2 - n[1] * 0.35)
            labels.append(_text(T(place(mid)), f"→ {o['leads_to']}", 9, "#7a5a3a", 3))
    items = plan.get("items") or []
    parts += [p for it in items if it.get("under") for p in _item_parts(it, place, T, labels)]
    for ob in plan.get("objects") or []:
        if ob.get("category") == "stairs":
            parts += _stairs_parts(ob, place, T)
            continue
        x, _, z = ob["position"]
        w, _, d = ob["size"]
        yaw = ob.get("yaw2d", 0.0)
        corners = [(-w / 2, -d / 2), (w / 2, -d / 2), (w / 2, d / 2), (-w / 2, d / 2)]
        pts = [T(place((x + r[0], z + r[1]))) for r in (g.rot2(c, yaw) for c in corners)]
        parts.append(_poly(pts, ob.get("color") or "#c9b79c", "#6b5a49", 1, 0.85))
    parts += [p for it in items if not it.get("under") for p in _item_parts(it, place, T, labels)]
    at = plan.get("label_at") or g.centroid([(p[0], p[1]) for p in plan["outline"]])
    c = T(place((at[0], at[1])))
    title = plan["title"] if plan.get("title") is not None else plan["name"]
    if title:
        labels.append(_text(c, title, 13, "#3b2f25"))
    return parts


def _svg(parts: List[str], w: float, h: float) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.0f}" height="{h:.0f}" viewBox="0 0 {w:.0f} {h:.0f}">'
            f'<rect width="100%" height="100%" fill="#efe9df"/>' + "".join(parts) + "</svg>")


def room_svg(plan: Dict, scale: float = 60.0, pad: float = 30.0) -> str:
    pts = [(p[0], p[1]) for p in plan["outline"]]
    pts += [(o["position"][0], o["position"][2]) for o in plan.get("objects", [])]
    x0, z0, x1, z1 = g.bbox(pts)
    T = _tf(scale, x0, z0, pad)
    labels: List[str] = []
    parts = _room_parts(plan, lambda p: p, T, labels)
    return _svg(parts + labels, (x1 - x0) * scale + 2 * pad, (z1 - z0) * scale + 2 * pad)


def _placer(pl: Dict) -> Place:
    q = pl["quarter_turns"]

    def place(p: Pt) -> Pt:
        rr = g.rot2(p, q * math.pi / 2)
        return (rr[0] + pl["x"], rr[1] + pl["z"])
    return place


def _story_parts(house: Dict, plans: Dict[str, Dict], story: int, T: Screen) -> List[str]:
    mine = [r for r in house["rooms"] if r["story"] == story and r["name"] in plans]
    parts = [p for r in mine for p in _space_parts(plans[r["name"]], _placer(r["placement"]), T)]
    labels: List[str] = []
    for r in mine:
        parts += _room_parts(plans[r["name"]], _placer(r["placement"]), T, labels)
    return parts + labels


def _extent(rooms: List[Dict], plans: Dict[str, Dict]) -> Tuple[float, float, float, float]:
    """The box round the rooms and the unscanned places drawn beside them."""
    pts = [(p[0], p[1]) for r in rooms for p in r["outline"]]
    for r in rooms:
        place = _placer(r["placement"])
        pts += [place((p[0], p[1])) for sp in plans.get(r["name"], {}).get("spaces") or [] for p in sp["outline"]]
    return g.bbox(pts)


def house_svg(house: Dict, plans: Dict[str, Dict], story: int, scale: float = 45.0, pad: float = 30.0) -> str:
    rooms = [r for r in house["rooms"] if r["story"] == story]
    if not rooms:
        return _svg([], 100, 100)
    x0, z0, x1, z1 = _extent(rooms, plans)
    T = _tf(scale, x0, z0, pad)
    return _svg(_story_parts(house, plans, story, T), (x1 - x0) * scale + 2 * pad, (z1 - z0) * scale + 2 * pad)


def house_svg_all(house: Dict, plans: Dict[str, Dict], scale: float = 45.0, pad: float = 30.0) -> str:
    """Every story side by side, main floor first, each with its name above it. One story: no label."""
    levels = [s["level"] for s in house.get("stories", [])]
    if not levels:
        return _svg([], 100, 100)
    if len(levels) == 1:
        return house_svg(house, plans, levels[0], scale, pad)
    names = {s["level"]: s["name"] for s in house["stories"]}
    order = sorted(levels, key=lambda s: (abs(s), -s))
    parts: List[str] = []
    cursor = 0.0
    height = 0.0
    for s in order:
        rooms = [r for r in house["rooms"] if r["story"] == s]
        if not rooms:
            continue
        x0, z0, x1, z1 = _extent(rooms, plans)
        T = _tf(scale, x0, z0, pad, dx=cursor, dy=24)
        parts.append(f'<text x="{round(cursor + pad, 1)}" y="26" {FONT} font-size="15" font-weight="600" '
                     f'fill="#3b2f25">{html.escape(names.get(s, f"Level {s}"))}</text>')
        parts += _story_parts(house, plans, s, T)
        cursor += (x1 - x0) * scale + 2 * pad
        height = max(height, (z1 - z0) * scale + 2 * pad + 24)
    return _svg(parts, cursor, height)
