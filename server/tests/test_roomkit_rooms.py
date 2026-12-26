"""Room separation, stories and stairs, door links, object photos and pipeline.convert."""
import math
import json
import os
import tempfile
import unittest

from hub.roomkit import geometry as g
from hub.roomkit.house import assemble
from hub.roomkit.pipeline import build_plans, convert, voice_names
from hub.roomkit.scan import load_package
from hub.roomkit.separate import norm_name, separate_package, unique_names
from tests.roomkit_fixtures import World, capture_json, room_json, write_package

BOX = [((0, 0), (10, 0)), ((10, 0), (10, 4)), ((10, 4), (0, 4)), ((0, 4), (0, 0))]
ROW3 = [[(0, 0), (10, 0), (10, 4), (0, 4)]]
TWO = [[(0, 0), (8, 0), (8, 4), (0, 4)]]
TWO_WALLS = [((0, 0), (8, 0)), ((8, 0), (8, 4)), ((8, 4), (0, 4)), ((0, 4), (0, 0)), ((4, 0), (4, 4))]


def three_room_walk(w):
    """One pass through a living room, a bedroom and a bathroom in a row, doors between, no markers,
    and a back door out of the bathroom."""
    walls = BOX + [((4, 0), (4, 4)), ((7, 0), (7, 4))]
    return capture_json(w, ROW3, walls, doors=[(4, 0.5, 0.9, "door"), (5, 0.3, 0.85, "door"), (0, 0.85, 0.9, "door")],
                        objects=[("sofa", (2, 1), (2, 0.8, 0.9)), ("bed", (5.5, 2), (1.6, 0.6, 2.0)),
                                 ("toilet", (9, 3.4), (0.4, 0.8, 0.7))])


class SeparationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def pkg(self, rooms, name="pkg", **kw):
        return load_package(write_package(os.path.join(self.tmp, name), rooms, package_id=name, **kw))

    def test_one_capture_two_rooms_and_a_door_becomes_two_rooms_sharing_the_door(self):
        w = World(angle_deg=23, noise=0.01)
        cap = capture_json(w, TWO, TWO_WALLS, doors=[(4, 0.5, 0.9, "door")],
                           objects=[("bed", (2, 2), (1.6, 0.6, 2.0)), ("stove", (7, 0.5), (0.8, 0.9, 0.7))])
        pkg = self.pkg([("Downstairs", "", cap)])
        plans, _ = build_plans(pkg)
        self.assertEqual(sorted(p["name"] for p in plans), ["Bedroom", "Kitchen"])
        for p in plans:
            self.assertEqual(p["split_from"], "Downstairs")
            self.assertEqual(len(p["objects"]), 1)
            self.assertAlmostEqual(g.area([tuple(q) for q in p["outline"]]), 4 * 3.9, delta=0.5)
        doors = {p["name"]: [o for o in p["openings"] if o["kind"] == "door"] for p in plans}
        self.assertEqual(len(doors["Bedroom"]), 1)
        self.assertEqual(len(doors["Kitchen"]), 1)
        self.assertEqual(doors["Bedroom"][0]["source_id"], doors["Kitchen"][0]["source_id"])
        self.assertEqual(doors["Bedroom"][0]["leads_to"], "Kitchen")
        self.assertEqual(doors["Kitchen"][0]["leads_to"], "Bedroom")
        # same frame: the house keeps them where they were scanned, one wall apart, doors lined up
        house = assemble(plans)
        rooms = {r["name"]: r for r in house["rooms"]}
        self.assertEqual(rooms["Kitchen"]["method"] if rooms["Bedroom"]["method"] == "root" else
                         rooms["Bedroom"]["method"], "same scan")
        a = g.bbox([tuple(q) for q in rooms["Bedroom"]["outline"]])
        b = g.bbox([tuple(q) for q in rooms["Kitchen"]["outline"]])
        gaps = [abs(b[0] - a[2]), abs(a[0] - b[2]), abs(b[1] - a[3]), abs(a[1] - b[3])]
        self.assertAlmostEqual(min(gaps), 0.15, delta=0.03)

    def test_single_walkthrough_with_no_markers_splits_into_three_named_rooms(self):
        w = World(angle_deg=-17, noise=0.01)
        pkg = self.pkg([("Walk", "", three_room_walk(w))], extra={"scanMode": "walkthrough"})
        pieces = separate_package(pkg)
        self.assertEqual([p.room.name for p in pieces], ["Living room", "Bedroom", "Bathroom"])
        self.assertTrue(all(p.named_by == "contents" for p in pieces))
        self.assertEqual([len(p.room.doors) for p in pieces], [1, 2, 2])

    def test_areas_drawn_by_hand_split_an_open_plan(self):
        """An office open to a movie room, and a library behind a real wall: RoomPlan alone makes two rooms, the drawn
        areas make three, open where no wall stands, in the frame they were scanned in."""
        w = World(angle_deg=23, noise=0.0)
        floors = [[(0, 0), (12, 0), (12, 4), (0, 4)]]
        walls = [((0, 0), (12, 0)), ((12, 0), (12, 4)), ((12, 4), (0, 4)), ((0, 4), (0, 0)), ((8, 0), (8, 4))]
        cap = capture_json(w, floors, walls, doors=[(4, 0.5, 0.9, "door")],
                           objects=[("sofa", (6, 2), (2, 0.8, 0.9)), ("table", (1, 2), (1, 0.7, 0.6))])
        pkg = self.pkg([("Basement", "", cap)])
        self.assertEqual(len(separate_package(pkg)), 2)

        def box(name, x0, z0, x1, z1):
            corners = ((x0, z0), (x1, z0), (x1, z1), (x0, z1))
            return {"room_index": 0, "name": name, "outline": [w.pt(p) for p in corners]}

        areas = [box("Office", -1, -1, 3, 5), box("Movie Room", 3, -1, 8.1, 5), box("Library", 8.1, -1, 13, 5)]
        plans, _ = build_plans(pkg, areas=areas)
        by = {p["name"]: p for p in plans}
        self.assertEqual(list(by), ["Office", "Movie Room", "Library"])
        self.assertEqual([len(by[n]["objects"]) for n in by], [1, 1, 0])
        for n, m2 in (("Office", 12), ("Movie Room", 19.7), ("Library", 15.7)):
            self.assertAlmostEqual(g.area([tuple(q) for q in by[n]["outline"]]), m2, delta=0.6)
        self.assertEqual([sum(x["open"] for x in by[n]["walls"]) for n in by], [1, 1, 0])
        self.assertEqual({p["named_by"] for p in plans}, {"hand"})
        door = next(o for o in by["Movie Room"]["openings"] if o["kind"] == "door")
        self.assertEqual(door["leads_to"], "Library")
        house = assemble(plans)
        self.assertEqual(sorted(r["method"] for r in house["rooms"]), ["root", "same scan", "same scan"])
        # floor outside every area is left out, and an area off the floor is dropped
        plans, _ = build_plans(pkg, areas=[areas[2], box("Nowhere", 40, 40, 42, 42)])
        self.assertEqual([p["name"] for p in plans], ["Library"])

    def test_a_drawn_room_keeps_its_nook_and_walls_end_where_they_were_scanned(self):
        """A bedroom with an empty entry nook, above a hall and beside a library. The nook stays, and the wall ends
        that stop at the hall don't bite into it (which bent its outline and made a false open side)."""
        w = World(angle_deg=23, noise=0.0)
        floors = [[(0.6, 0), (9, 0), (9, 4.6), (0.6, 4.6)]]
        walls = [((0.6, 0), (9, 0)), ((9, 0), (9, 4.6)), ((9, 4.6), (0.6, 4.6)), ((0.6, 4.6), (0.6, 0)),
                 ((0.6, 4), (9, 4)), ((5, 0), (5, 4)), ((1, 0), (1, 3.2)), ((0.6, 3.2), (1, 3.2))]
        cap = capture_json(w, floors, walls, doors=[(4, 0.048, 0.8, "door")],
                           objects=[("bed", (3, 1.5), (1.6, 0.6, 2.0))])

        def area(name, pts):
            return {"room_index": 0, "name": name, "outline": [w.pt(p) for p in pts]}

        areas = [area("Bedroom", [(1, 0), (5, 0), (5, 4), (0.6, 4), (0.6, 3.2), (1, 3.2)]),
                 area("Library", [(5, 0), (9, 0), (9, 4), (5, 4)]),
                 area("Hall", [(0.6, 4), (9, 4), (9, 4.6), (0.6, 4.6)])]
        pkg = self.pkg([("Basement", "", cap)])
        raw = {p.room.name: p.room.outline for p in separate_package(pkg, areas=areas)}
        self.assertLessEqual(len(raw["Hall"]), 6)   # no wall end sticking into it (10 corners when they did)
        plans, _ = build_plans(pkg, areas=areas)
        by = {p["name"]: p for p in plans}
        self.assertEqual([len(by[n]["outline"]) for n in ("Bedroom", "Library", "Hall")], [6, 4, 4])
        self.assertEqual([o["kind"] for o in by["Bedroom"]["openings"]], ["door"])
        self.assertFalse(any(x["open"] for p in plans for x in p["walls"]))

    def test_drawn_rooms_stay_where_they_were_drawn(self):
        """An L-shaped hall round a closet: its bounding box covers the closet, and nudging by boxes pushed the rooms
        round it apart on the whole-house plan."""
        w = World(angle_deg=8, noise=0.0)
        floors = [[(0, 0), (8, 0), (8, 8), (0, 8)]]
        walls = [((0, 0), (8, 0)), ((8, 0), (8, 8)), ((8, 8), (0, 8)), ((0, 8), (0, 0)), ((3, 1.5), (3, 8)),
                 ((3, 1.5), (3.6, 1.5)), ((3.6, 1.5), (3.6, 8)), ((4.7, 0), (4.7, 8)), ((3, 2.6), (3.6, 2.6))]
        cap = capture_json(w, floors, walls)

        def area(name, pts):
            return {"room_index": 0, "name": name, "outline": [w.pt(p) for p in pts]}

        def box(name, x0, z0, x1, z1):
            return area(name, [(x0, z0), (x1, z0), (x1, z1), (x0, z1)])

        k = 0.075
        drawn = [box("Kitchen", k, k, 3 - k, 8 - k), box("Closet", 3 + k, 2.6 + k, 3.6 - k, 8 - k),
                 area("Hall", [(3 + k, k), (4.7 - k, k), (4.7 - k, 8 - k), (3.6 + k, 8 - k), (3.6 + k, 1.5 - k),
                               (3 + k, 1.5 - k)]),
                 box("Living Room", 4.7 + k, k, 8 - k, 8 - k)]
        plans, _ = build_plans(self.pkg([("Main floor", "", cap)]), areas=drawn)
        rooms = {r["name"]: r["outline"] for r in assemble(plans)["rooms"]}
        self.assertEqual(len(rooms), 4)

        def span(name):
            return [sorted(p[i] for p in rooms[name])[j] for i in (0, 1) for j in (0, -1)]

        # the plan may be turned, so compare distances between middles with the ones drawn
        def middle(name):
            x0, x1, z0, z1 = span(name)
            return ((x0 + x1) / 2, (z0 + z1) / 2)

        want = {"Kitchen": (1.5, 4), "Closet": (3.3, 5.3), "Hall": (3.85, 4), "Living Room": (6.35, 4)}
        for a in want:
            for b in want:
                self.assertAlmostEqual(math.dist(middle(a), middle(b)), math.dist(want[a], want[b]), delta=0.08)

    def test_section_labels_name_the_rooms(self):
        w = World(angle_deg=40)
        cap = capture_json(w, TWO, TWO_WALLS, doors=[(4, 0.5, 0.9, "door")],
                           sections=[("bedroom", (2, 2)), ("bathroom", (6, 2))])
        pieces = separate_package(self.pkg([("Pass", "", cap)]))
        self.assertEqual([p.room.name for p in pieces], ["Bedroom", "Bathroom"])
        cap = capture_json(w, TWO, TWO_WALLS, doors=[(4, 0.5, 0.9, "door")],
                           sections=[("livingRoom", (2, 2)), ("diningRoom", (6, 2))])
        pieces = separate_package(self.pkg([("Pass", "", cap)], name="p2"))
        self.assertEqual([p.room.name for p in pieces], ["Living room", "Dining room"])

    def test_a_voice_name_overrides_the_section(self):
        w = World(angle_deg=0)
        cap = capture_json(w, TWO, TWO_WALLS, doors=[(4, 0.5, 0.9, "door")],
                           sections=[("livingRoom", (2, 2)), ("kitchen", (6, 2))])
        pkg = self.pkg([("Pass", "", cap)])
        names = [{"room_index": 0, "position": w.world3((1.5, 1.5), 1.4), "name": "entryway"}]
        pieces = separate_package(pkg, names)
        self.assertEqual([p.room.name for p in pieces], ["Entryway", "Kitchen"])
        self.assertEqual(pieces[0].named_by, "voice")

    def test_voice_notes_give_names_but_not_door_notes(self):
        notes = [{"text": "This is the entryway", "roomIndex": 0, "position": [1, 0, 2]},
                 {"text": "this is two glass doors", "roomIndex": 0, "position": [1, 0, 2]},
                 {"text": "this door leads to the basement stairs", "roomIndex": 0, "position": [1, 0, 2]}]
        self.assertEqual([n["name"] for n in voice_names(notes)], ["Entryway"])

    def test_open_plans_stay_one_room(self):
        w = World(angle_deg=10)
        # a 2 m archway in the dividing wall
        wide = capture_json(w, TWO, TWO_WALLS, doors=[(4, 0.5, 2.0, "opening")],
                            sections=[("kitchen", (2, 2)), ("livingRoom", (6, 2))])
        pieces = separate_package(self.pkg([("Great Room", "", wide)]))
        self.assertEqual([p.room.name for p in pieces], ["Great Room"])
        # a half wall that stops 1.5 m short of the far wall
        stub = capture_json(w, TWO, TWO_WALLS[:4] + [((4, 0), (4, 2.5))])
        pieces = separate_package(self.pkg([("Great Room", "", stub)], name="p2"))
        self.assertEqual(len(pieces), 1)
        # areas still come out of the open plan
        plans, _ = build_plans(self.pkg([("Great Room", "", wide)], name="p3"))
        self.assertEqual(sorted(a["name"] for a in plans[0]["areas"]), ["Kitchen", "Living Room"])

    def test_the_floor_picked_before_the_scan_is_where_it_starts(self):
        cap = capture_json(World(angle_deg=5), TWO, TWO_WALLS)
        plans, _ = build_plans(self.pkg([("Guest Room", "", cap)], name="up", extra={"startFloor": 1}))
        self.assertEqual({p["story"] for p in plans}, {1})
        plans, _ = build_plans(self.pkg([("Guest Room", "", cap)], name="odd", extra={"startFloor": "up"}))
        self.assertFalse(any("story" in p for p in plans))

    def test_no_split_rooms_keeps_the_capture_whole(self):
        w = World(angle_deg=5)
        plans, _ = build_plans(self.pkg([("Walk", "", three_room_walk(w))]), split_rooms=False)
        self.assertEqual([p["name"] for p in plans], ["Walk"])

    def test_names_are_never_repeated(self):
        self.assertEqual(unique_names(["Bedroom", "bedroom", "Kitchen", "Bedroom"]),
                         ["Bedroom", "bedroom 2", "Kitchen", "Bedroom 3"])
        self.assertEqual(norm_name("the Living Room"), norm_name("living room"))


class StoriesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def two_story_pkg(self, name="house", markers=None):
        w = World(angle_deg=30, noise=0.005)
        main = [(0, 0), (6, 0), (6, 5), (0, 5)]
        # upstairs has no floor over the stairwell (x < 3.5, z < 1.4)
        upper = [(3.5, 0), (6, 0), (6, 5), (0, 5), (0, 1.4), (3.5, 1.4)]
        ground = room_json(w, main, objects=[("stairs", (4.0, 0.8), (3.0, 2.8, 1.0)),
                                             ("sofa", (3, 4.3), (2, 0.8, 0.9))])
        w.floor_y += 2.8
        up = room_json(w, upper, objects=[("bed", (3, 3.5), (1.6, 0.6, 2.0))])
        w.floor_y -= 2.8
        extra = {"stairs": markers} if markers else None
        return w, load_package(write_package(os.path.join(self.tmp, name),
                                             [("Main floor", "", ground), ("Upstairs", "", up)],
                                             package_id=name, extra=extra))

    def test_stairs_are_kept_and_two_stories_are_found(self):
        _, pkg = self.two_story_pkg()
        plans, _ = build_plans(pkg)
        by = {p["name"]: p for p in plans}
        self.assertEqual(by["Main floor"]["story"], 0)
        self.assertEqual(by["Upstairs"]["story"], 1)
        stairs = [o for o in by["Main floor"]["objects"] if o["category"] == "stairs"]
        self.assertEqual(len(stairs), 1)
        st = stairs[0]
        self.assertEqual(st["kind"], "stairs")
        self.assertAlmostEqual(st["run"], 3.0, delta=0.05)
        self.assertGreaterEqual(st["steps"], 14)
        self.assertTrue(st["up_known"])
        self.assertEqual((st["story"], st["to_story"], st["to_scanned"]), (0, 1, True))
        # up points along the long side, toward the end that lands upstairs (+x in the scan's own frame)
        m = g.mat_from_list(by["Main floor"]["to_session"])
        a = g.mat_apply(m, (st["position"][0], 0, st["position"][2]))
        b = g.mat_apply(m, (st["position"][0] + st["up"][0], 0, st["position"][2] + st["up"][1]))
        ux, uz = b[0] - a[0], b[2] - a[2]
        wx, wz = World(angle_deg=30).dir(0.0)
        self.assertGreater(ux * wx + uz * wz, 0.95)
        house = assemble(plans)
        self.assertEqual([s["level"] for s in house["stories"]], [0, 1])
        self.assertEqual(house["stories"][1]["aligned_by"], "same scan")
        rooms = {r["name"]: r for r in house["rooms"]}
        self.assertGreater(rooms["Upstairs"]["placement"]["y"], 2.5)
        # upstairs sits right over the main floor: same footprint box
        a_box = g.bbox([tuple(q) for q in rooms["Main floor"]["outline"]])
        b_box = g.bbox([tuple(q) for q in rooms["Upstairs"]["outline"]])
        for x, y in zip(a_box, b_box, strict=True):
            self.assertAlmostEqual(x, y, delta=0.11)

    def test_a_top_marker_says_which_end_is_up(self):
        w = World(angle_deg=30, noise=0.005)
        main = [(0, 0), (6, 0), (6, 5), (0, 5)]
        ground = room_json(w, main, objects=[("stairs", (4.0, 0.8), (3.0, 2.8, 1.0))])
        markers = [{"position": w.world3((2.4, 0.8)), "roomIndex": 0, "end": "top", "source": "user"}]
        pkg = load_package(write_package(os.path.join(self.tmp, "m"), [("Hall", "", ground)], package_id="m",
                                         extra={"stairs": markers}))
        self.assertEqual(pkg.stair_markers[0].end, "top")
        plans, _ = build_plans(pkg)
        st = next(o for o in plans[0]["objects"] if o["category"] == "stairs")
        self.assertTrue(st["up_known"])
        m = g.mat_from_list(plans[0]["to_session"])
        a = g.mat_apply(m, (st["position"][0], 0, st["position"][2]))
        b = g.mat_apply(m, (st["position"][0] + st["up"][0], 0, st["position"][2] + st["up"][1]))
        wx, wz = World(angle_deg=30).dir(0.0)
        self.assertLess((b[0] - a[0]) * wx + (b[2] - a[2]) * wz, -0.95)
        self.assertEqual(st["to_story"], 1)
        self.assertFalse(st["to_scanned"])

    def test_stories_from_different_days_line_up_by_their_stairs(self):
        w1 = World(angle_deg=0, offset=(0, 0), noise=0.0, seed=1)
        w2 = World(angle_deg=90, offset=(30, 12), noise=0.0, seed=2, floor_y=5.0)
        main = [(0, 0), (6, 0), (6, 5), (0, 5)]
        ground = room_json(w1, main, objects=[("stairs", (4.0, 0.8), (3.0, 2.8, 1.0))])
        # the basement, scanned another day: the same flight seen from below, in its own frame
        base = room_json(w2, [(2, -1), (8, -1), (8, 4), (2, 4)], objects=[("stairs", (4.0, 0.8), (3.0, 2.8, 1.0))])
        p1 = load_package(write_package(os.path.join(self.tmp, "d1"), [("Hall", "", ground)], package_id="d1"))
        p2 = load_package(write_package(os.path.join(self.tmp, "d2"), [("Basement", "", base)], package_id="d2"))
        plans = build_plans(p1)[0] + build_plans(p2)[0]
        house = assemble(plans)
        self.assertEqual(next(s for s in house["stories"] if s["level"] == -1)["aligned_by"], "stairs")

        def stair_xz(name):
            r = next(r for r in house["rooms"] if r["name"] == name)
            p = next(p for p in plans if p["name"] == name)
            o = next(o for o in p["objects"] if o["category"] == "stairs")
            q = r["placement"]["quarter_turns"]
            rx, rz = g.rot2((o["position"][0], o["position"][2]), q * 3.141592653589793 / 2)
            return (rx + r["placement"]["x"], rz + r["placement"]["z"])
        self.assertLess(g.dist(stair_xz("Hall"), stair_xz("Basement")), 0.1)


class DoorLinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_a_link_to_another_room_joins_them_and_an_unscanned_place_is_a_label(self):
        w1 = World(angle_deg=0, seed=5)
        w2 = World(angle_deg=90, offset=(20, 20), seed=6)
        A = [(0, 0), (4, 0), (4, 4), (0, 4)]
        B = [(4.15, 0.5), (7.15, 0.5), (7.15, 3.5), (4.15, 3.5)]
        kitchen = room_json(w1, A, doors=[(1, 0.5, 0.9, "door"), (2, 0.5, 0.9, "door"), (3, 0.3, 0.9, "door")])
        hall = room_json(w2, B, doors=[(3, 0.5, 0.9, "door")])
        p1 = load_package(write_package(os.path.join(self.tmp, "k"), [("Kitchen", "", kitchen)], package_id="k"))
        p2 = load_package(write_package(os.path.join(self.tmp, "h"), [("Hall", "", hall)], package_id="h"))
        k_doors = p1.rooms[0].doors
        stood = [k_doors[2].center[0] + 0.2, k_doors[2].center[1], k_doors[2].center[2] + 0.3]
        links = [{"room_index": 0, "door_id": k_doors[1].id, "leads_to": "the hall", "source": "voice"},
                 {"room_index": 0, "door_id": None, "position": stood, "leads_to": "basement stairs",
                  "source": "marked"}]
        k_plans, notes = build_plans(p1, door_links=links)
        self.assertEqual(notes, [])
        h_plans, _ = build_plans(p2)
        plans = k_plans + h_plans
        kit = k_plans[0]
        by_src = {o["source_id"]: o for o in kit["openings"]}
        # Hall is not in this package yet: the name stays a label until the house is put together
        self.assertEqual(by_src[k_doors[1].id]["leads_to"], "The hall")
        self.assertEqual(by_src[k_doors[2].id]["leads_to"], "Basement stairs")
        self.assertFalse(by_src[k_doors[2].id]["leads_to_room"])
        self.assertNotIn("leads_to", by_src[k_doors[0].id])
        house = assemble(plans)
        hall_room = next(r for r in house["rooms"] if r["name"] == "Hall")
        self.assertEqual(hall_room["method"], "door link")
        self.assertIn(by_src[k_doors[1].id]["id"], hall_room["linked_to"])
        # the door to the unscanned stairs is drawn with its label
        from hub.roomkit.svg import room_svg
        self.assertIn("Basement stairs", room_svg(kit))

    def test_a_link_within_one_package_names_the_room_by_name(self):
        w = World(angle_deg=0)
        cap = capture_json(w, TWO, TWO_WALLS, doors=[(4, 0.5, 0.9, "door"), (1, 0.5, 0.9, "door")])
        pkg = load_package(write_package(os.path.join(self.tmp, "p"), [("Pass", "", cap)], package_id="p"))
        door = pkg.rooms[0].doors[0]
        # standing in the west room, "this door leads to the den": the east room is the den
        links = [{"room_index": 0, "door_id": door.id, "leads_to": "den", "position": w.world3((3.6, 2.0)),
                  "source": "voice"},
                 {"room_index": 0, "door_id": pkg.rooms[0].doors[1].id, "leads_to": None, "outside": True,
                  "source": "user"}]
        plans, _ = build_plans(pkg, door_links=links)
        names = [p["name"] for p in plans]
        self.assertIn("Den", names)
        den = next(p for p in plans if p["name"] == "Den")
        self.assertEqual(den["named_by"], "door link")
        out = [o for o in den["openings"] if o.get("outside")]
        self.assertEqual(out[0]["leads_to"], "Outside")

    def _photo(self, w, at, t):
        x, y, z = w.world3(at, 1.4)
        return {"file": f"photos/{int(t)}.jpg", "roomIndex": 0, "timestamp": t, "imageWidth": 10, "imageHeight": 10,
                "transform": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, y, z, 1], "fx": 1, "fy": 1, "cx": 5, "cy": 5}

    def test_a_door_marker_in_the_doorway_names_the_side_the_walker_had_not_been(self):
        # Standing right in the doorway the marker is on neither side, so the photo trail decides:
        # the walker came from the west room, so the east room is the guest room.
        w = World(angle_deg=0)
        cap = capture_json(w, TWO, TWO_WALLS, doors=[(4, 0.5, 0.9, "door")])
        photos = [self._photo(w, (1.0, 2.0), 10.0), self._photo(w, (2.5, 1.5), 20.0), self._photo(w, (6.5, 2.0), 40.0)]
        folder = write_package(os.path.join(self.tmp, "m"), [("Walk", "", cap)], package_id="m", photos=photos,
                               extra={"scanMode": "walkthrough"},
                               files={"doorlinks.json": {"links": [
                                   {"roomIndex": 0, "doorId": None, "leadsTo": "guest room", "outside": False,
                                    "position": w.world3((4.0, 2.0), 1.4), "source": "marked", "timestamp": 30.0}]}})
        pkg = load_package(folder)
        self.assertEqual(pkg.door_links[0]["timestamp"], 30.0)
        pieces = separate_package(pkg, door_links=pkg.door_links)
        names = [p.room.name for p in pieces]
        self.assertEqual(len(pieces), 2, names)
        guest = next(p for p in pieces if p.room.name == "Guest room")
        self.assertEqual(guest.named_by, "door link")
        # it is the piece the late photo (east, after the marker) stands in, not where the trail came from
        late = (photos[2]["transform"][12], photos[2]["transform"][14])
        self.assertTrue(g.point_in_polygon(late, guest.room.outline), names)

    def test_a_door_picked_in_the_doors_list_names_the_room_beside_a_named_one(self):
        # No position and no time (picked after the scan): the west room has a marker name, so the
        # link names the east room.
        w = World(angle_deg=0)
        cap = capture_json(w, TWO, TWO_WALLS, doors=[(4, 0.5, 0.9, "door")])
        areas = [{"name": "Office", "position": w.world3((1.5, 2.0), 1.4), "roomIndex": 0, "exclude": False,
                  "timestamp": 1.0}]
        pkg = load_package(write_package(os.path.join(self.tmp, "d"), [("Walk", "", cap)], package_id="d",
                                         areas=areas, extra={"scanMode": "walkthrough"}))
        door = pkg.rooms[0].doors[0]
        links = [{"room_index": 0, "door_id": door.id, "leads_to": "Nursery", "source": "user"}]
        names = sorted(p.room.name for p in separate_package(pkg, door_links=links))
        self.assertEqual(names, ["Nursery", "Office"])


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_convert_end_to_end(self):
        w = World(angle_deg=12, noise=0.01)
        cap = three_room_walk(w)
        sofa_id = cap["objects"][0]["identifier"]
        bed_id = cap["objects"][1]["identifier"]
        files = {
            "objectphotos.json": {"photos": [
                {"id": sofa_id, "roomIndex": 0, "category": "sofa", "file": f"objects/{sofa_id}.jpg",
                 "sourcePhoto": "photos/0001.jpg", "box": [0, 0, 10, 10], "score": 0.9},
                {"id": bed_id, "roomIndex": 0, "category": "bed", "file": "objects/missing.jpg", "score": 0.5}]},
            f"objects/{sofa_id}.jpg": b"\xff\xd8sofa\xff\xd9",
            "doorlinks.json": {"links": [{"roomIndex": 0, "doorId": cap["doors"][2]["identifier"],
                                          "leadsTo": "Garage", "source": "user"}]},
            "voicenotes.json": {"notes": [{"id": "n1", "roomIndex": 0, "text": "this is the den",
                                           "position": w.world3((1.0, 3.0), 1.4)}]},
        }
        pkg_dir = write_package(os.path.join(self.tmp, "pkg"), [("Walkthrough", "", cap)], files=files,
                                extra={"schemaVersion": 3, "scanMode": "walkthrough",
                                       "objectPhotosFile": "objectphotos.json"})
        out = os.path.join(self.tmp, "out")
        summary = convert(pkg_dir, out)
        self.assertEqual(summary["svg"], "plan.svg")
        self.assertEqual([r["name"] for r in summary["rooms"]], ["Den", "Bedroom", "Bathroom"])
        for r in summary["rooms"]:
            self.assertEqual(set(r) >= {"name", "slug", "story", "area_m2", "stairs", "doors"}, True)
            self.assertTrue(os.path.isfile(os.path.join(out, r["slug"], "plan.json")))
            self.assertEqual(r["story"], 0)
        bedroom = next(r for r in summary["rooms"] if r["name"] == "Bedroom")
        self.assertEqual(sorted((d["leads_to"], d["source"]) for d in bedroom["doors"]),
                         [("Bathroom", "scan"), ("Den", "scan")])
        bath = next(r for r in summary["rooms"] if r["name"] == "Bathroom")
        self.assertIn({"id": cap["doors"][2]["identifier"], "room_index": 0, "kind": "door", "leads_to": "Garage",
                       "source": "user"}, bath["doors"])
        with open(os.path.join(out, "den", "plan.json")) as fh:
            den = json.load(fh)
        sofa = next(o for o in den["objects"] if o["category"] == "sofa")
        self.assertEqual(sofa["photo"], f"objects/{sofa_id}.jpg")
        self.assertNotIn("photo_source", sofa)
        with open(os.path.join(out, "den", sofa["photo"]), "rb") as fh:
            self.assertEqual(fh.read(), b"\xff\xd8sofa\xff\xd9")
        with open(os.path.join(out, "bedroom", "plan.json")) as fh:
            bed = next(o for o in json.load(fh)["objects"] if o["category"] == "bed")
        self.assertNotIn("photo", bed)      # listed, but the crop is not in the package
        with open(os.path.join(out, "house.json")) as fh:
            house = json.load(fh)
        self.assertEqual(house["format"], "tc-house-plan/1")
        self.assertEqual(len(house["rooms"]), 3)
        with open(os.path.join(out, "plan.svg")) as fh:
            svg = fh.read()
        self.assertTrue(svg.startswith("<svg"))
        self.assertIn("Den", svg)
        # the same package converts to the same files
        again = os.path.join(self.tmp, "again")
        self.assertEqual(convert(pkg_dir, again), summary)
        for name in ("house.json", "plan.svg", "den/plan.json"):
            with open(os.path.join(out, name)) as a, open(os.path.join(again, name)) as b:
                self.assertEqual(a.read(), b.read())

    def test_convert_takes_the_hubs_links_and_names_over_the_package(self):
        w = World(angle_deg=0)
        cap = capture_json(w, TWO, TWO_WALLS, doors=[(4, 0.5, 0.9, "door"), (3, 0.5, 0.9, "door")],
                           sections=[("bedroom", (2, 2)), ("kitchen", (6, 2))])
        pkg_dir = write_package(os.path.join(self.tmp, "p"), [("Pass", "", cap)], files={
            "voicenotes.json": {"notes": [{"text": "this is the office", "roomIndex": 0,
                                           "position": w.world3((2, 2), 1.4)}]}})
        front = cap["doors"][1]["identifier"]
        summary = convert(pkg_dir, os.path.join(self.tmp, "o"), names=[],
                          door_links=[{"room_index": 0, "door_id": front, "leads_to": "Porch", "source": "user"}])
        self.assertEqual([r["name"] for r in summary["rooms"]], ["Bedroom", "Kitchen"])
        bed = summary["rooms"][0]
        self.assertIn({"id": front, "room_index": 0, "kind": "door", "leads_to": "Porch", "source": "user"},
                      bed["doors"])


if __name__ == "__main__":
    unittest.main()


def test_a_photo_looking_at_a_wall_is_kept_for_that_wall(tmp_path):
    """Wall normals point out of the room, so a camera standing inside and looking at a wall looks along the
    normal. (Dec 23: the sign was flipped and real scans kept 0 of 25 photos.)"""

    w = World(angle_deg=0, noise=0.0)
    x, y, z = w.world3((2.0, 2.0), 1.4)
    # ARKit camera-to-world, column-major; the camera looks down its -Z, so with no turn it looks at world -Z.
    looks_at_minus_z = {"file": "photos/0001.jpg", "roomIndex": 0, "timestamp": 1.0, "imageWidth": 10,
                        "imageHeight": 10, "transform": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, y, z, 1],
                        "fx": 1, "fy": 1, "cx": 5, "cy": 5}
    # Turned half way round it looks at world +Z, the opposite wall.
    looks_at_plus_z = dict(looks_at_minus_z, file="photos/0002.jpg",
                           transform=[-1, 0, 0, 0, 0, 1, 0, 0, 0, 0, -1, 0, x, y, z, 1])
    folder = write_package(str(tmp_path / "p"), [("Office", "", room_json(w, [(0, 0), (4, 0), (4, 4), (0, 4)]))],
                           package_id="p", photos=[looks_at_minus_z, looks_at_plus_z])
    plans, _ = build_plans(load_package(folder))
    kept = {f: [i for i, wall in enumerate(plans[0]["walls"]) if f in wall.get("photos", [])]
            for f in ("photos/0001.jpg", "photos/0002.jpg")}
    assert all(len(v) == 1 for v in kept.values()), kept
    assert kept["photos/0001.jpg"] != kept["photos/0002.jpg"], kept
