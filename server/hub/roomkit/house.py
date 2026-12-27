"""Put tidy room plans together into a whole-house floor plan.

Rooms scanned in the same session ("Next room") already share one world frame, so they are placed
from their scan transforms. Rooms from different sessions are placed by their shared doorways: a
door or opening in a placed room is matched with one of the same width in the new room, the new
room is turned so the two doors face each other through one wall, and the fit with the least
overlap (and the most other doors that also line up) wins. Placements are kept square (quarter
turns) and on the grid, and rooms are nudged so neighbouring walls meet at one wall thickness.
A config file can fix a room's story, placement, or which doors join, when the guess is wrong, and a
door whose plan says where it leads (`leads_to` naming another room, from the app or a voice note)
joins the two rooms the same way. Stories are stacked so their stairs line up: from the scan itself
when two stories come from one session, else by matching the flights' footprints.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

from . import geometry as g
from .geometry import Pt

# A join: (placed room, its door or None for any, pending room, its door or None for any).
Forced = Tuple[str, Optional[str], str, Optional[str]]

FORMAT = "tc-house-plan/1"
WALL = 0.15          # gap between two rooms' interior faces where they share a wall
QUARTER = math.pi / 2


class Placement:
    """Room plan -> house plan: rotate by quarter turns (plain 2D, CCW in x/z), then translate."""

    def __init__(self, q: int = 0, x: float = 0.0, z: float = 0.0, y: float = 0.0):
        self.q, self.x, self.z, self.y = q % 4, x, z, y

    def pt(self, p: Pt) -> Pt:
        r = g.rot2(p, self.q * QUARTER)
        return (round(r[0] + self.x, 4), round(r[1] + self.z, 4))

    def vec(self, v: Pt) -> Pt:
        r = g.rot2(v, self.q * QUARTER)
        return (round(r[0], 6), round(r[1], 6))

    def matrix(self) -> List[List[float]]:
        # rot2(a) == three.js rotation.y = -a
        return g.mat_yaw_translate(-self.q * QUARTER, self.x, self.y, self.z)

    def to_dict(self) -> Dict:
        return {"quarter_turns": self.q, "rotation_y": round(-self.q * QUARTER, 6), "x": round(self.x, 3),
                "y": round(self.y, 3), "z": round(self.z, 3),
                "matrix": [round(v, 6) for v in g.mat_to_list(self.matrix())]}

    @staticmethod
    def from_matrix(m: List[List[float]], grid: float) -> "Placement":
        angle = math.atan2(m[2][0], m[0][0])          # where local +x lands, as a plain 2D angle
        q = int(round(angle / QUARTER)) % 4
        return Placement(q, g.snap(m[0][3], grid), g.snap(m[2][3], grid), m[1][3])


def _outline(plan: Dict) -> List[Pt]:
    return [tuple(p) for p in plan["outline"]]


def _doorways(plan: Dict) -> List[Dict]:
    """Doors and openings of a plan with their centre and outward wall normal (room frame)."""
    walls = {w["id"]: w for w in plan["walls"]}
    out = []
    for o in plan.get("openings", []):
        if o["kind"] not in ("door", "opening"):
            continue
        w = walls.get(o["wall"])
        if not w:
            continue
        a, b = tuple(w["a"]), tuple(w["b"])
        L = g.dist(a, b) or 1.0
        t = (o["offset"] + o["width"] / 2) / L
        c = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
        out.append({"id": o["id"], "source_id": o.get("source_id"), "kind": o["kind"], "width": o["width"],
                    "center": c, "normal": tuple(w.get("normal") or g.outward_normal(a, b))})
    for w in plan["walls"]:
        if w.get("open"):
            a, b = tuple(w["a"]), tuple(w["b"])
            out.append({"id": w["id"], "kind": "open-side", "width": g.dist(a, b),
                        "center": ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), "normal": tuple(w["normal"])})
    return out


def _story_of(plan: Dict, config: Dict) -> int:
    rc = config.get("rooms", {}).get(plan["name"]) or config.get("rooms", {}).get(plan["slug"]) or {}
    if "story" in rc:
        return int(rc["story"])
    if "story" in plan:
        return int(plan["story"])
    text = f"{plan['name']} {plan.get('description', '')} {plan.get('split_from', '')}".lower()
    if "basement" in text or "movie room" in text:
        return -1
    if "upstairs" in text or "second floor" in text:
        return 1
    return 0


def _placed_outline(plan: Dict, pl: Placement) -> List[Pt]:
    return [pl.pt(p) for p in _outline(plan)]


def _overlap_total(poly: Sequence[Pt], others: List[List[Pt]]) -> float:
    return sum(g.polygon_overlap(poly, o, 0.1) for o in others)


def _id_match(door: Dict, wanted: Optional[str]) -> bool:
    return wanted is None or door["id"] == wanted or (door.get("source_id") is not None and door["source_id"] == wanted)


def _door_fits(placed: Dict[str, Tuple[Dict, Placement]], plan: Dict, grid: float,
               forced: Optional[Forced] = None) -> List[Tuple[str, Dict, Dict, Placement]]:
    """Every way to join `plan` to a placed room through a doorway."""
    fits: List[Tuple[str, Dict, Dict, Placement]] = []
    mine = _doorways(plan)
    for name, (other, pl) in placed.items():
        theirs = [dict(d, center=pl.pt(d["center"]), normal=pl.vec(d["normal"])) for d in _doorways(other)]
        for da in theirs:
            for db in mine:
                if forced and (name != forced[0] or not _id_match(da, forced[1]) or not _id_match(db, forced[3])):
                    continue
                if not forced and abs(da["width"] - db["width"]) > 0.25:
                    continue
                # turn so B's wall normal points back at A: rot(nb) == -na
                want = math.atan2(-da["normal"][1], -da["normal"][0])
                have = math.atan2(db["normal"][1], db["normal"][0])
                q = int(round((want - have) / QUARTER)) % 4
                trial = Placement(q)
                cb = trial.pt(db["center"])
                sep = 0.0 if (da["kind"] == "open-side" or db["kind"] == "open-side") else WALL
                tx = da["center"][0] + da["normal"][0] * sep - cb[0]
                tz = da["center"][1] + da["normal"][1] * sep - cb[1]
                cand = Placement(q, g.snap(tx, grid / 5), g.snap(tz, grid / 5))
                fits.append((name, da, db, cand))
    return fits


def _score(plan: Dict, cand: Placement, placed_polys: List[List[Pt]], placed: Dict, da: Dict,
           db: Dict) -> Tuple[float, float]:
    poly = _placed_outline(plan, cand)
    overlap = _overlap_total(poly, placed_polys)
    agree = 0
    mine = [dict(d, center=cand.pt(d["center"])) for d in _doorways(plan)]
    for other, pl in placed.values():
        for d in _doorways(other):
            c = pl.pt(d["center"])
            for m in mine:
                if m["id"] == db["id"]:
                    continue
                if g.dist(c, m["center"]) < 0.4 and abs(d["width"] - m["width"]) < 0.25:
                    agree += 1
    score = -10.0 * overlap + agree - abs(da["width"] - db["width"])
    return score, overlap


def _settle(plan: Dict, pl: Placement, others: List[List[Pt]], grid: float) -> Placement:
    """Nudge a room so it neither overlaps nor leaves a sliver gap next to a neighbour: facing walls
    closer than 45 cm end up exactly one wall thickness apart."""
    for _ in range(4):
        moved = False
        x0, z0, x1, z1 = g.bbox(_placed_outline(plan, pl))
        for o in others:
            a0, b0, a1, b1 = g.bbox(o)
            overlap_z = min(z1, b1) - max(z0, b0)
            overlap_x = min(x1, a1) - max(x0, a0)
            if overlap_z > 0.3:
                for gap, sign in (((x0 - a1), 1), ((a0 - x1), -1)):
                    if -0.45 < gap < 0.45 and abs(gap - WALL) > 0.01 and overlap_x < 0.45:
                        pl = Placement(pl.q, pl.x + sign * (WALL - gap), pl.z, pl.y)
                        moved = True
                        break
            if not moved and overlap_x > 0.3:
                for gap, sign in (((z0 - b1), 1), ((b0 - z1), -1)):
                    if -0.45 < gap < 0.45 and abs(gap - WALL) > 0.01 and overlap_z < 0.45:
                        pl = Placement(pl.q, pl.x, pl.z + sign * (WALL - gap), pl.y)
                        moved = True
                        break
            if moved:
                break
        if not moved:
            break
    return Placement(pl.q, g.snap(pl.x, 0.01), g.snap(pl.z, 0.01), pl.y)


FLOORS = {"over": 1, "under": -1}  # sides that put a room on the next floor up or down
SIDES = ("above", "below", "left", "right", *FLOORS)


def _turn_of(config: Dict, name: str) -> Optional[int]:
    """Quarter turns (clockwise as seen on the plan) a person gave this room, or None when they said nothing."""
    q = config.get("rooms", {}).get(name, {}).get("turn")
    return int(q) % 4 if q is not None else None


def _beside(plan: Dict, other: List[Pt], side: str, align: str, q: int = 0, gap: float = 0.0) -> Placement:
    """Where `plan` (after `q` quarter turns) goes against the outline `other`, as seen on the floor plan: above is
    -z, below +z, left -x, right +x. align: start (left or top edges line up), end (right or bottom) or center.
    `gap` leaves that many metres open between the two: a garage that stands apart from the house. Over and under put
    it on the next floor up or down, with those edges lined up both ways."""
    ox0, oz0, ox1, oz1 = g.bbox(other)
    px0, pz0, px1, pz1 = g.bbox(_placed_outline(plan, Placement(q)))

    def line_up(o0: float, o1: float, p0: float, p1: float) -> float:
        if align == "end":
            return o1 - p1
        if align == "center":
            return (o0 + o1) / 2 - (p0 + p1) / 2
        return o0 - p0

    away = WALL + gap
    if side in FLOORS:
        return Placement(q, line_up(ox0, ox1, px0, px1), line_up(oz0, oz1, pz0, pz1))
    if side == "above":
        return Placement(q, line_up(ox0, ox1, px0, px1), oz0 - away - pz1)
    if side == "left":
        return Placement(q, ox0 - away - px1, line_up(oz0, oz1, pz0, pz1))
    if side == "right":
        return Placement(q, ox1 + away - px0, line_up(oz0, oz1, pz0, pz1))
    return Placement(q, line_up(ox0, ox1, px0, px1), oz1 + away - pz0)


def _beside_of(config: Dict, name: str) -> Optional[Dict]:
    """The room a person put this one beside, over or under: {"room", "side", "align", "gap"}."""
    bs = config.get("rooms", {}).get(name, {}).get("beside")
    return bs if isinstance(bs, dict) else None


def _root(ps: List[Dict], config: Dict) -> Dict:
    """The room a floor is built out from: the biggest, though not one that waits for another room, nor one walked
    together with such a room. A room a person turned comes first, so a bigger room scanned later doesn't turn the
    floor round."""
    waits = {p["source"]["package"] for p in ps if _beside_of(config, p["name"])}
    free = [p for p in ps if not _beside_of(config, p["name"]) and p["source"]["package"] not in waits]
    free = free or [p for p in ps if not _beside_of(config, p["name"])] or ps
    turned = [p for p in free if _turn_of(config, p["name"]) is not None]
    return max(turned or free, key=lambda p: g.area(_outline(p)))


def _norm(name: str) -> str:
    s = name.strip().lower()
    for lead in ("the ", "a ", "an ", "our ", "my "):
        if s.startswith(lead):
            s = s[len(lead):]
            break
    return "".join(ch for ch in s if ch.isalnum())


def door_links_from_plans(plans: List[Dict]) -> List[List[Optional[str]]]:
    """Joins asked for by the plans themselves: a door whose `leads_to` names another room in the house.
    When that room has a door leading back (or the same RoomPlan door), the two doors are paired."""
    by_norm = {_norm(p["name"]): p for p in plans}
    out: List[List[Optional[str]]] = []
    seen = set()
    for p in plans:
        for o in p.get("openings", []):
            if o.get("kind") not in ("door", "opening") or not o.get("leads_to") or o.get("outside"):
                continue
            other = by_norm.get(_norm(str(o["leads_to"])))
            if other is None or other["name"] == p["name"]:
                continue
            back = next((q for q in other.get("openings", []) if q.get("source_id") and
                         q.get("source_id") == o.get("source_id")), None)
            if back is None:
                back = next((q for q in other.get("openings", []) if q.get("kind") in ("door", "opening") and
                             _norm(str(q.get("leads_to") or "")) == _norm(p["name"])), None)
            key = tuple(sorted([(p["name"], o["id"]), (other["name"], back["id"] if back else "")]))
            if key in seen:
                continue
            seen.add(key)
            out.append([p["name"], o["id"], other["name"], back["id"] if back else None])
    return out


def apply_config_door_links(plans: List[Dict], links: List[Dict]) -> List[str]:
    """house-config.json "door_links": [{"room", "door_id", "leads_to"}] written onto the plans' doors, so
    floorplan.py joins rooms the same way the hub does. door_id is the plan's id or the RoomPlan id."""
    notes = []
    by_norm = {_norm(p["name"]): p for p in plans}
    for lk in links:
        plan = by_norm.get(_norm(str(lk.get("room") or "")))
        door = None
        if plan is not None:
            door = next((o for o in plan.get("openings", []) if lk.get("door_id") in (o["id"], o.get("source_id"))),
                        None)
        if door is None:
            notes.append(f"door link {lk.get('room')} {lk.get('door_id')}: no such room or door")
            continue
        target = str(lk.get("leads_to") or "").strip()
        other = by_norm.get(_norm(target))
        door.update(leads_to=other["name"] if other else target, leads_to_room=other is not None,
                    leads_to_source="config")
    return notes


def _stairs_in(plan: Dict, pl: Placement) -> List[Dict]:
    out = []
    for o in plan.get("objects", []):
        if o.get("category") != "stairs":
            continue
        w, _, d = o["size"]
        c = pl.pt((o["position"][0], o["position"][2]))
        up = o.get("up")
        out.append({"center": c, "run": max(w, d), "width": min(w, d),
                    "up": pl.vec((up[0], up[1])) if up else None, "known": bool(o.get("up_known"))})
    return out


def _compose(story_pl: Placement, pl: Placement) -> Placement:
    c = story_pl.pt((pl.x, pl.z))
    return Placement(story_pl.q + pl.q, c[0], c[1], pl.y)


def _align_story(story: int, placed_story: Dict[str, Tuple[Dict, Placement]],
                 done: Dict[int, Dict[str, Tuple[Dict, Placement]]], grid: float) -> Tuple[Placement, Optional[str]]:
    """Where a story goes relative to the stories already placed: one rigid move for all its rooms."""
    neighbours = [s for s in (story - 1, story + 1) if s in done]
    # 1. a room from the same scan session as a room on a placed story: the scan says where
    for s in neighbours:
        for p, pl in placed_story.values():
            mate = next(((o, opl) for o, opl in done[s].values() if o["source"]["package"] == p["source"]["package"]),
                        None)
            if mate is None:
                continue
            o, opl = mate
            m = g.mat_mul(g.mat_mul(opl.matrix(), g.mat_inverse_rigid(g.mat_from_list(o["to_session"]))),
                          g.mat_from_list(p["to_session"]))
            want = Placement.from_matrix(m, grid)
            q = (want.q - pl.q) % 4
            turned = Placement(q).pt((pl.x, pl.z))
            return Placement(q, g.snap(want.x - turned[0], 0.01), g.snap(want.z - turned[1], 0.01)), "same scan"
    # 2. stairs on both stories with the same size: put one flight over the other
    mine = [st for p, pl in placed_story.values() for st in _stairs_in(p, pl)]
    for s in neighbours:
        theirs = [st for p, pl in done[s].values() for st in _stairs_in(p, pl)]
        best: Optional[Tuple[float, Placement]] = None
        for a in theirs:
            for b in mine:
                if abs(a["run"] - b["run"]) > 0.5 or abs(a["width"] - b["width"]) > 0.4:
                    continue
                for q in range(4):
                    rot = Placement(q)
                    if a["up"] is None or b["up"] is None:
                        continue
                    up_b = rot.vec(b["up"])
                    dot = up_b[0] * a["up"][0] + up_b[1] * a["up"][1]
                    if abs(dot) < 0.7 or (a["known"] and b["known"] and dot < 0.7):
                        continue
                    cb = rot.pt(b["center"])
                    cand = Placement(q, g.snap(a["center"][0] - cb[0], 0.01), g.snap(a["center"][1] - cb[1], 0.01))
                    score = abs(a["run"] - b["run"]) + abs(a["width"] - b["width"]) + (0 if dot > 0 else 1) + 0.01 * q
                    if best is None or score < best[0]:
                        best = (score, cand)
        if best is not None:
            return best[1], "stairs"
    return Placement(), None


def assemble(plans: List[Dict], config: Optional[Dict] = None, grid: float = 0.05) -> Dict:
    config = config or {}
    notes: List[str] = []
    by_story: Dict[int, List[Dict]] = {}
    for p in plans:
        by_story.setdefault(_story_of(p, config), []).append(p)
    rooms_out: List[Dict] = []
    story_heights: Dict[int, float] = {s: max(p.get("height", 2.5) for p in ps) for s, ps in by_story.items()}
    config_links = [lk for lk in config.get("links", []) if len(lk) == 4]
    plan_links = door_links_from_plans(plans)
    # config links win over the plans' own door links (later entries win below)
    links: List[Tuple[List, str]] = [(lk, "door link") for lk in plan_links]
    links += [(lk, "config link") for lk in config_links]
    done: Dict[int, Dict[str, Tuple[Dict, Placement]]] = {}
    aligned: Dict[int, Optional[str]] = {}
    order = sorted(by_story, key=lambda s: (abs(s), -s))

    for story in order:
        ps = by_story[story]
        placed: Dict[str, Tuple[Dict, Placement]] = {}
        method: Dict[str, str] = {}
        linked: Dict[str, Optional[str]] = {}
        root_cfg = config.get("root")
        root_name = root_cfg.get(str(story)) if isinstance(root_cfg, dict) else root_cfg
        # rooms put over or under a room of a floor already placed: they also say where this whole floor goes
        for p in ps:
            bs = _beside_of(config, p["name"])
            if not bs or bs.get("side") not in FLOORS:
                continue
            under = next((rooms[bs["room"]] for rooms in done.values() if bs["room"] in rooms), None)
            if under is None:
                continue
            placed[p["name"]] = (p, _beside(p, _placed_outline(*under), bs["side"], str(bs.get("align") or "start"),
                                            _turn_of(config, p["name"]) or 0))
            method[p["name"]] = "placed by hand"
            linked[p["name"]] = f"{bs['room']} ({bs['side']})"
        held = bool(placed)
        if not held:
            root = next((p for p in ps if p["name"] == root_name), None) or _root(ps, config)
            placed[root["name"]] = (root, Placement(_turn_of(config, root["name"]) or 0))
            method[root["name"]] = "root"
        # fixed placements from the config
        for p in ps:
            rc = config.get("rooms", {}).get(p["name"], {})
            if p["name"] not in placed and "place" in rc:
                pr = rc["place"]
                fixed = Placement(int(pr.get("quarter_turns", 0)), float(pr.get("x", 0)), float(pr.get("z", 0)))
                placed[p["name"]] = (p, fixed)
                method[p["name"]] = "config"
        pending = [p for p in ps if p["name"] not in placed]
        while pending:
            progress = False
            # 1. same scan session as a placed room: use the scan transforms
            for p in list(pending):
                pkg_id = p["source"]["package"]
                mate = next(((o, pl) for o, pl in placed.values() if o["source"]["package"] == pkg_id), None)
                if not mate:
                    continue
                o, pl = mate
                m = g.mat_mul(g.mat_mul(pl.matrix(), g.mat_inverse_rigid(g.mat_from_list(o["to_session"]))),
                              g.mat_from_list(p["to_session"]))
                cand = Placement.from_matrix(m, grid)
                others = [_placed_outline(x, xp) for x, xp in placed.values()]
                cand = Placement(cand.q, cand.x, cand.z)
                # rooms drawn by hand on one scan already meet where they were drawn; nudging them by their
                # bounding boxes pulls an L-shaped room away from the ones around it
                if not (p.get("drawn") and o.get("drawn")):
                    cand = _settle(p, cand, others, grid)
                placed[p["name"]] = (p, cand)
                method[p["name"]] = "same scan"
                linked[p["name"]] = o["name"]
                pending.remove(p)
                progress = True
            if not pending:
                break
            # 1b. "beside" from the config: put a room against a placed one, as the person drew it
            for p in list(pending):
                bs = _beside_of(config, p["name"])
                if not bs or bs.get("room") not in placed:
                    continue
                o, opl = placed[bs["room"]]
                cand = _beside(p, _placed_outline(o, opl), str(bs.get("side") or "below"),
                               str(bs.get("align") or "start"), _turn_of(config, p["name"]) or 0,
                               float(bs.get("gap") or 0.0))
                others = [_placed_outline(x, xp) for x, xp in placed.values()]
                placed[p["name"]] = (p, _settle(p, cand, others, grid))
                method[p["name"]] = "placed by hand"
                linked[p["name"]] = f"{bs['room']} ({bs.get('side') or 'below'})"
                pending.remove(p)
                progress = True
            if not pending:
                break
            # 2. explicit links from the config, then 3. the best doorway fit
            best = None
            by_hand = {p["name"] for p in pending
                       if any(q["name"] == (_beside_of(config, p["name"]) or {}).get("room") for q in ps)}
            for p in pending:
                if p["name"] in by_hand:
                    continue  # waits for the room it was put beside
                forced: Optional[Forced] = None
                forced_by = ""
                for lk, kind in links:
                    if lk[2] == p["name"] and lk[0] in placed:
                        forced, forced_by = (lk[0], lk[1], p["name"], lk[3]), kind
                    elif lk[0] == p["name"] and lk[2] in placed:
                        forced, forced_by = (lk[2], lk[3], p["name"], lk[1]), kind
                polys = [_placed_outline(x, xp) for x, xp in placed.values()]
                turn = _turn_of(config, p["name"])
                for name, da, db, cand in _door_fits(placed, p, grid, forced):
                    if turn is not None and cand.q != turn:
                        continue
                    score, overlap = _score(p, cand, polys, placed, da, db)
                    if forced:
                        score += 100
                    elif overlap > 0.5:
                        continue
                    if best is None or score > best[0]:
                        best = (score, p, cand, name, da, db, forced_by if forced else "")
            if best:
                _, p, cand, name, da, db, how = best
                placed[p["name"]] = (p, cand)
                method[p["name"]] = how or "shared doorway"
                linked[p["name"]] = f"{name} ({da['id']} = {db['id']})"
                pending.remove(p)
                progress = True
            if not progress:
                # nothing fits: park the rest beside the plan so they still show up
                x0, z0, x1, z1 = g.bbox([q for x, xp in placed.values() for q in _placed_outline(x, xp)])
                cursor = x1 + 1.5
                for p in pending:
                    q = _turn_of(config, p["name"]) or 0
                    px0, pz0, px1, pz1 = g.bbox(_placed_outline(p, Placement(q)))
                    placed[p["name"]] = (p, Placement(q, cursor - px0, z0 - pz0))
                    method[p["name"]] = "unplaced"
                    cursor += (px1 - px0) + 1.0
                    notes.append(f"{p['name']}: no shared doorway found; set a link or a placement in the config")
                pending = []
        if held:
            aligned[story] = "placed by hand"
        elif story != order[0]:
            move, story_how = _align_story(story, placed, done, grid)
            aligned[story] = story_how
            if story_how:
                placed = {n: (p, _compose(move, pl)) for n, (p, pl) in placed.items()}
            else:
                notes.append(f"story {story}: no stairs or shared scan to line it up with the next story")
        done[story] = placed
        y = 0.0
        if story < 0:
            y = -sum(story_heights.get(s, 2.5) + 0.3 for s in range(story, 0))
        elif story > 0:
            y = sum(story_heights.get(s, 2.5) + 0.3 for s in range(0, story))
        for name, (p, pl) in placed.items():
            pl.y = round(y, 3)
            rooms_out.append({"name": name, "slug": p["slug"], "plan": f"{p['slug']}/plan.json", "story": story,
                              "placement": pl.to_dict(), "method": method.get(name, "?"), "linked_to": linked.get(name),
                              "outline": [list(q) for q in _placed_outline(p, pl)], "height": p.get("height", 2.5)})
    names = {-1: "Basement", 0: "Main floor", 1: "Upstairs"}
    rooms_out.sort(key=lambda r: (r["story"], [p["name"] for p in plans].index(r["name"])))
    stories = [{"level": s, "name": names.get(s, f"Level {s}"), "height": story_heights[s],
                "aligned_by": aligned.get(s)} for s in sorted(by_story)]
    return {"format": FORMAT, "units": "meters", "up": "+Y", "stories": stories,
            "wall_thickness": WALL, "rooms": rooms_out, "notes": notes}
