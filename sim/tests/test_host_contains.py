"""Tile queries resolve a type only for objects that cover the requested tile."""
from unittest import TestCase
from unittest.mock import patch

from sim import Grid, Order, Slot, World
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.host_objects import NODE_CODES, Node
from sim.per.host_orders import Orders
from sim.per.language import ScriptError
from sim.per.targeting import tile
from sim.rules import Rules
from sim.tests.test_host_vm import script

UNKNOWN = 9999
MISSING = f"unavailable:object:{UNKNOWN}"
TC, HOUSE, ARCHER, VILLAGER, GATE = 109, 70, 4, 83, 487
WOOD, GOLD = 349, 66
WIDTH, HEIGHT = 40, 36


def legacy(self, f, pos, code):
    """The former type-first scan, kept as the oracle for resolvable codes."""
    resource_only = (not self.catalog.object_ids(code) and
                     (code in NODE_CODES or any(900+row["class_id"] == code
                                                for row in self.catalog.resources.values())))
    for handle, obj in self.objects.items():
        if isinstance(obj, Node):
            if tile(obj.pos) == pos and (code == -1 or code in self.object_type(obj)):
                return handle
            continue
        if resource_only or not self.matches(f, obj, code):
            continue
        spec = self.bank.public_types[obj.kind]
        if tile(obj.pos) == pos or (spec.footprint and
                                    pos in self.grid.footprint(obj.pos, spec.dimensions)):
            return handle
    return -1


def rules(width, height):
    gate = dict(footprint=width, footprint_height=height, hp=250, sight=5,
                cost=[0, 25, 0, 0], seconds=6)
    return Rules.from_dict({"schema": "sim.rules.v1", "label": "contains-gate",
                            "extends": "reference", "types": {"gate": gate}})


class ContainsTests(TestCase):
    def scene(self, width=4, height=1):
        starts = {1: (7, 9), 2: (31, 29)}
        g = Grid.plain(WIDTH, HEIGHT)
        self.seat = Seat(1, g.rows, starts, numbers={1: 1, 2: 2})
        w = World(g, [Slot(1, age=2, stock=(700, 600, 500, 400)), Slot(2)],
                  rules=rules(width, height), hz=2, limit_s=150, systems={"construction": {}})
        for owner, pos in starts.items():
            w.spawn(owner, "town_center", pos)
        return w

    def ai(self, w, text, loose=False):
        return HostController(script(text), self.seat, rules=w.rules, allow_approximate=loose)

    def probe(self, w, queries, *, loose=False):
        """Run every (tile, code) query as a fact and as an action."""
        text = []
        for i, ((x, y), code) in enumerate(queries):
            point, hit, handle = 1000+4*i, 1002+4*i, 1003+4*i
            text.append(f"""
                (defrule (true) => (set-goal {point} {x}) (set-goal {point+1} {y})
                                   (set-goal {hit} 0))
                (defrule (up-point-contains {point} c: {code}) => (set-goal {hit} 1))
                (defrule (true) => (up-get-point-contains {point} {handle} c: {code}))""")
        ai = self.ai(w, "".join(text), loose)
        ai(w.observe(1))
        rows = [(ai.goals[1002+4*i], ai.goals[1003+4*i]) for i in range(len(queries))]
        for hit, handle in rows:
            self.assertEqual(bool(hit), handle >= 0)
        return [handle for _, handle in rows], ai

    def handles(self, w, *ids):
        """Script handles are numbered in observation order: own, visible, resources."""
        v = w.observe(1)
        order = [("own", u.id) for u in v.own] + [("seen", u.id) for u in v.visible]
        order += [("node", n[0]) for n in v.resources if n[3] > 0 and n[5] == v.tick]
        return [order.index(key)+1 for key in ids]

    def assertUnresolved(self, w, pos):
        x, y = pos
        start = f"(defrule (true) => (set-goal 60 {x}) (set-goal 61 {y}))"
        for rule in (f"(defrule (up-point-contains 60 c: {UNKNOWN}) => (set-goal 65 1))",
                     f"(defrule (true) => (up-get-point-contains 60 65 c: {UNKNOWN}))"):
            with self.subTest(pos=pos, rule=rule):
                with self.assertRaisesRegex(ScriptError, MISSING):
                    self.ai(w, start+rule)(w.observe(1))
        found, ai = self.probe(w, [(pos, UNKNOWN)], loose=True)
        self.assertEqual(found, [-1])
        self.assertIn(MISSING, ai.state.approximations)

    def test_unknown_type_on_an_empty_tile_is_simply_absent(self):
        w = self.scene()
        w.spawn(1, "archer", (12.5, 9.5))
        w.resource("wood", (11.5, 11.5), 200)
        w.step()
        # Beside the town center, archer and tree, at the corners and off the map.
        tiles = [(9, 9), (4, 9), (7, 11), (7, 6), (13, 9), (11, 12), (0, 0),
                 (WIDTH-1, HEIGHT-1), (-1, -1), (WIDTH, HEIGHT)]
        for loose in (False, True):
            found, ai = self.probe(w, [(p, UNKNOWN) for p in tiles], loose=loose)
            self.assertEqual(found, [-1]*len(tiles))
            self.assertFalse(ai.state.approximations)

    def test_unknown_type_on_an_occupied_tile_stays_strict(self):
        w = self.scene()
        w.spawn(1, "archer", (12.5, 9.5))
        w.spawn(2, "archer", (13.5, 11.5))
        w.resource("wood", (11.5, 11.5), 200)
        w.step()
        # Structure corners, own unit, visible enemy, and a tile with only a resource.
        for pos in ((5, 7), (8, 10), (12, 9), (13, 11), (11, 11)):
            self.assertUnresolved(w, pos)

    def test_hidden_enemy_does_not_reveal_itself_through_an_error(self):
        w = self.scene()
        w.step()
        self.assertFalse(w.observe(1).visible)
        found, ai = self.probe(w, [((31, 29), UNKNOWN), ((31, 29), TC), ((31, 29), -1)])
        self.assertEqual(found, [-1, -1, -1])
        self.assertFalse(ai.state.approximations)

    def test_rectangular_footprint_edges_in_both_orientations(self):
        for width, height, pos in ((4, 1, (15, 15.5)), (1, 4, (15.5, 15))):
            with self.subTest(width=width, height=height):
                w = self.scene(width, height)
                gate = w.spawn(1, "gate", pos)
                w.step()
                cells = set(w.grid.footprint(pos, (width, height)))
                self.assertEqual(len(cells), 4)
                tiles = [(x, y) for y in range(11, 20) for x in range(11, 20)]
                handle, = self.handles(w, ("own", gate))
                found, ai = self.probe(w, [(p, GATE) for p in tiles])
                self.assertEqual(found, [handle if p in cells else -1 for p in tiles])
                self.assertFalse(ai.state.approximations)

    def test_foundation_covers_its_tiles_before_completion(self):
        w = self.scene()
        worker = w.spawn(1, "villager", (15.5, 12.5))
        w.step({1: [Order(worker, "build", point=(15, 15.5), item="gate")]})
        site, = [u for u in w.observe(1).own if u.kind == "gate"]
        self.assertFalse(site.finished)
        handle, = self.handles(w, ("own", site.id))
        found, _ = self.probe(w, [((13, 15), GATE), ((16, 15), GATE), ((17, 15), GATE), ((16, 15), -1)])
        self.assertEqual(found, [handle, handle, -1, handle])
        self.assertUnresolved(w, (16, 15))

    def test_shared_tile_keeps_the_first_matching_handle(self):
        w = self.scene()
        first = w.spawn(1, "archer", (12.2, 9.2))
        second = w.spawn(1, "archer", (12.7, 9.7))
        worker = w.spawn(1, "villager", (12.5, 9.5))
        tree = w.resource("wood", (12.5, 9.5), 200)
        w.step()
        view = w.observe(1)
        self.assertEqual({tile(u.pos) for u in view.own if u.kind != "town_center"}, {(12, 9)})
        node, = view.resources
        self.assertEqual(node[0], w.resource_handle(1, tree))
        a, b, v, n = self.handles(w, ("own", first), ("own", second), ("own", worker), ("node", node[0]))
        self.assertLess(a, b)
        p = (12, 9)
        found, ai = self.probe(w, [(p, ARCHER), (p, VILLAGER), (p, WOOD), (p, 915), (p, GOLD),
                                   (p, -1), (p, HOUSE), ((13, 9), WOOD)])
        self.assertEqual(found, [a, v, n, n, -1, a, -1, -1])
        self.assertFalse(ai.state.approximations)

    def test_every_tile_matches_the_former_scan_for_known_codes(self):
        w = self.scene()
        w.spawn(1, "gate", (15, 15.5))
        w.spawn(1, "house", (12, 14), foundation=True)
        w.spawn(1, "archer", (12.5, 9.5))
        w.spawn(2, "archer", (13.5, 9.5))
        w.spawn(1, "villager", (18.99, 0))
        w.resource("wood", (11.5, 11.5), 200)
        w.resource("gold", (12.5, 9.5), 200)
        w.step()
        seen = set()
        current = Orders.contains

        def both(service, f, pos, code):
            for code in (-1, TC, HOUSE, ARCHER, VILLAGER, GATE, 621, 984, 904, WOOD, 915, GOLD, 932):
                for x in range(-1, WIDTH+1):
                    for y in range(-1, HEIGHT+1):
                        value = current(service, f, (x, y), code)
                        self.assertEqual(value, legacy(service, f, (x, y), code), (x, y, code))
                        if value >= 0:
                            seen.add(value)
            return -1

        with patch.object(Orders, "contains", both):
            self.probe(w, [((0, 0), -1)])
        view = w.observe(1)
        self.assertEqual(len(seen), len(view.own)+len(view.visible)+len(view.resources))

    def test_types_and_cells_are_not_expanded_for_distant_objects(self):
        w = self.scene()
        for i in range(6):
            w.spawn(1, "house", (14+3*i, 20))
            w.spawn(1, "archer", (14.5+i, 5.5))
        w.step()
        calls, scan = [], Orders.contains

        def spy(service, f, pos, code):
            real, checked = service.matches, []

            def matches(f, obj, code):
                checked.append(obj.kind)
                return real(f, obj, code)

            with patch.object(service, "matches", matches), \
                    patch.object(Grid, "footprint", side_effect=AssertionError("cells listed")):
                value = scan(service, f, pos, code)
            calls.append((pos, checked))
            return value

        with patch.object(Orders, "contains", spy):
            self.probe(w, [((1, 1), HOUSE), ((14, 20), ARCHER), ((14, 5), ARCHER)])
        # Each query runs once as a fact and once as an action.
        self.assertEqual(calls, [((1, 1), [])]*2 + [((14, 20), ["house"])]*2 + [((14, 5), ["archer"])]*2)
