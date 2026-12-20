"""View-only formation layout, symmetry, coast, obstacle, and stateful march tests."""
from copy import deepcopy
from math import floor, hypot
import unittest

from sim import Grid, Order, Rules, Slot, World
from sim.formations import Formation, SHAPES, VERBS, orders


def _mean_pairwise(points):
    if len(points) < 2:
        return 0.0
    total = 0.0
    count = 0
    for i in range(len(points)):
        for j in range(i + 1, len(points)):
            total += hypot(points[i][0] - points[j][0], points[i][1] - points[j][1])
            count += 1
    return total / count


class FormationOrdersTests(unittest.TestCase):
    def setUp(self):
        self.rules = Rules.load()

    def test_shapes_verbs_and_world_order_acceptance(self):
        for shape in SHAPES:
            for verb in VERBS:
                with self.subTest(shape=shape, verb=verb):
                    grid = Grid.plain(40, 24)
                    w = World(grid, [Slot(1, facing=1)], rules=self.rules, seed=7)
                    actors = [
                        w.spawn(1, "knight", (4.5, 9.5 + i)) for i in range(4)
                    ] + [
                        w.spawn(1, "archer", (2.5, 9.5 + i)) for i in range(4)
                    ]
                    view = w.observe(1)
                    cmds = orders(view, self.rules, grid.rows, actors, (26.5, 11.5), shape=shape, verb=verb)
                    self.assertIsInstance(cmds, tuple)
                    self.assertEqual(len(cmds), len(actors))
                    self.assertEqual({c.actor for c in cmds}, set(actors))
                    for c in cmds:
                        self.assertIsInstance(c, Order)
                        self.assertEqual(c.verb, verb)
                        self.assertTrue(grid.allows(c.point, "land"))
                    receipts = w.issue({1: cmds})
                    self.assertEqual(len(receipts), len(actors))
                    self.assertFalse(any(reason for _, _, reason in receipts))
                    w.advance(until=35)
                    self.assertEqual(w.counts["blocked"], 0)
                    expected_end_verb = "guard" if verb == "assault" else "idle"
                    for uid in actors:
                        self.assertEqual(w.units[uid].order.verb, expected_end_verb)

    def test_front_back_ranks_range_box_and_shape_geometry(self):
        grid = Grid.plain(44, 26)
        w = World(grid, [Slot(1, facing=1)], rules=self.rules)
        knights = [w.spawn(1, "knight", (5.5, 10.5 + i)) for i in range(4)]
        archers = [w.spawn(1, "archer", (3.5, 10.5 + i)) for i in range(4)]
        villagers = [w.spawn(1, "villager", (2.0, 11.0 + i)) for i in range(2)]
        actors = knights + archers + villagers
        view = w.observe(1)

        # Line: knights in front (larger x toward destination), archers behind, villagers in rear.
        line_cmds = {c.actor: c.point for c in orders(view, self.rules, grid.rows, actors, (28.5, 12.5), shape="line")}
        self.assertGreater(
            min(line_cmds[u][0] for u in knights),
            max(line_cmds[u][0] for u in archers),
        )
        self.assertGreater(
            min(line_cmds[u][0] for u in archers),
            max(line_cmds[u][0] for u in villagers),
        )

        # Column: narrower in y and deeper in x than line.
        col_cmds = {c.actor: c.point for c in orders(view, self.rules, grid.rows, actors, (28.5, 12.5), shape="column")}
        line_ys = [p[1] for p in line_cmds.values()]
        col_ys = [p[1] for p in col_cmds.values()]
        line_xs = [p[0] for p in line_cmds.values()]
        col_xs = [p[0] for p in col_cmds.values()]
        self.assertLess(max(col_ys) - min(col_ys), max(line_ys) - min(line_ys))
        self.assertGreater(max(col_xs) - min(col_xs), max(line_xs) - min(line_xs))

        # Spread has larger mean pairwise separation than line and staggered.
        spread_cmds = orders(view, self.rules, grid.rows, actors, (28.5, 12.5), shape="spread")
        stag_cmds = orders(view, self.rules, grid.rows, actors, (28.5, 12.5), shape="staggered")
        self.assertGreater(
            _mean_pairwise([c.point for c in spread_cmds]),
            _mean_pairwise(list(line_cmds.values())),
        )
        self.assertGreater(
            _mean_pairwise([c.point for c in stag_cmds]),
            _mean_pairwise(list(line_cmds.values())),
        )

        # Box: 8 knights protect 1 archer right in the interior.
        w_box = World(grid, [Slot(1, facing=1)], rules=self.rules)
        k8 = [w_box.spawn(1, "knight", (5.5 + (i % 2), 9.5 + i)) for i in range(8)]
        a1 = w_box.spawn(1, "archer", (3.5, 12.5))
        box_map = {
            c.actor: c.point
            for c in orders(w_box.observe(1), self.rules, grid.rows, k8 + [a1], (26.5, 12.5), shape="box", spacing=1.2)
        }
        ax, ay = box_map[a1]
        self.assertLess(min(box_map[u][0] for u in k8), ax)
        self.assertGreater(max(box_map[u][0] for u in k8), ax)
        self.assertLess(min(box_map[u][1] for u in k8), ay)
        self.assertGreater(max(box_map[u][1] for u in k8), ay)

        # Flank: splits into two lateral wings with a clear gap around destination y.
        flank_pts = [c.point for c in orders(view, self.rules, grid.rows, knights, (28.5, 12.5), shape="flank")]
        north = [p for p in flank_pts if p[1] < 12.5]
        south = [p for p in flank_pts if p[1] > 12.5]
        self.assertTrue(north and south)
        self.assertGreater(min(p[1] for p in south) - max(p[1] for p in north), 2.0)

    def test_radius_spacing_friendly_blocker_and_walkable_farm(self):
        grid = Grid.plain(36, 20)
        w = World(grid, [Slot(1, facing=1)], rules=self.rules)
        rams = [w.spawn(1, "ram", (4.5, 7.5 + i * 1.5)) for i in range(4)]
        # Friendly non-member unit standing directly on destination.
        bystander = w.spawn(1, "villager", (20.5, 10.5))
        # Walkable farm right near destination should NOT block placement.
        w.spawn(1, "farm", (18.0, 10.0))
        view = w.observe(1)

        cmds = orders(view, self.rules, grid.rows, rams, (20.5, 10.5), shape="line", spacing=0.35)
        self.assertEqual(len(cmds), 4)
        self.assertFalse(any(r for _, _, r in w.issue({1: cmds})))
        ram_r = self.rules.types["ram"].radius
        vil_r = self.rules.types["villager"].radius
        pts = [c.point for c in cmds]
        # Radius-aware separation prevents rams from overlapping each other or the bystander.
        for i in range(len(pts)):
            self.assertGreaterEqual(hypot(pts[i][0] - 20.5, pts[i][1] - 10.5), ram_r + vil_r)
            for j in range(i + 1, len(pts)):
                self.assertGreaterEqual(hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1]), 2 * ram_r)
        # Bystander was not ordered.
        self.assertNotIn(bystander, {c.actor for c in cmds})

        # Destination directly on a walkable own farm is allowed.
        farm_cmds = orders(view, self.rules, grid.rows, [rams[0]], (18.5, 10.5))
        self.assertEqual(len(farm_cmds), 1)
        self.assertAlmostEqual(farm_cmds[0].point[0], 18.5, places=5)
        self.assertAlmostEqual(farm_cmds[0].point[1], 10.5, places=5)

    def test_custom_rules_and_tech_reach_ordering(self):
        raw = self.rules.export()
        raw["types"]["sling"] = dict(raw["types"]["archer"], reach=3, speed=1.0)
        raw["types"]["longbow"] = dict(raw["types"]["archer"], reach=7, speed=0.9)
        custom = Rules.from_dict(raw)
        grid = Grid.plain(36, 18)
        w = World(grid, [Slot(1, techs=("fletching",), facing=1)], rules=custom)
        s1 = w.spawn(1, "sling", (5.5, 8.5))
        l1 = w.spawn(1, "longbow", (5.5, 9.5))
        cmds = {c.actor: c.point for c in orders(w.observe(1), custom, grid.rows, [s1, l1], (24.5, 9.0))}
        self.assertGreater(cmds[s1][0], cmds[l1][0])

    def test_hidden_enemies_and_buildings_do_not_affect_layout(self):
        grid = Grid.plain(48, 24)
        a = World(grid, [Slot(1, facing=1), Slot(2, facing=-1)], rules=self.rules, seed=11)
        squad = [a.spawn(1, "knight", (4.5, 10.5 + i)) for i in range(3)] + [
            a.spawn(1, "archer", (2.5, 10.5 + i)) for i in range(3)
        ]
        b = a.fork()
        # Spawn hidden enemy army AND hidden enemy buildings directly on the destination.
        b.spawn(2, "house", (36.0, 12.0))
        b.spawn(2, "barracks", (32.5, 11.5))
        for y in range(9, 15):
            b.spawn(2, "pikeman", (38.5, y + 0.5))

        for shape in SHAPES:
            for verb in VERBS:
                oa = orders(a.observe(1), self.rules, grid.rows, squad, (36.5, 12.5), shape=shape, verb=verb)
                ob = orders(b.observe(1), self.rules, grid.rows, squad, (36.5, 12.5), shape=shape, verb=verb)
                self.assertEqual(oa, ob)

        # Stateful Formation also remains bit-for-bit identical until the hidden buildings enter sight.
        fa = Formation(self.rules, grid.rows, squad, (36.5, 12.5), shape="line", verb="move", facing=1)
        fb = Formation(self.rules, grid.rows, squad, (36.5, 12.5), shape="line", verb="move", facing=1)
        saw_enemy = False
        for _ in range(90):
            va, vb = a.observe(1), b.observe(1)
            ca, cb = fa.update(va), fb.update(vb)
            if not vb.visible:
                self.assertEqual(va, vb)
                self.assertEqual(ca, cb)
            else:
                saw_enemy = True
            self.assertFalse(any(r for _, _, r in a.issue({1: ca})))
            self.assertFalse(any(r for _, _, r in b.issue({1: cb})))
            a.step()
            b.step()
            if saw_enemy and b.tick > 65:
                break
        self.assertTrue(saw_enemy)
        # After discovering the enemy house/castle, no slot in fb lands inside their footprints.
        known_blocked = set()
        for c in (*b.observe(1).visible, *b.observe(1).memory):
            fp = self.rules.types[c.kind].footprint
            if fp and c.kind not in self.rules.supplies:
                known_blocked.update(grid.footprint(c.pos, fp))
        self.assertTrue(known_blocked)
        for pt in fb.slots.values():
            self.assertNotIn((floor(pt[0]), floor(pt[1])), known_blocked)

    def test_remembered_enemy_building_in_fog_is_avoided(self):
        grid = Grid.plain(44, 20)
        w = World(grid, [Slot(1, facing=1), Slot(2, facing=-1)], rules=self.rules)
        scout = w.spawn(1, "scout", (24.5, 10.5))
        w.spawn(2, "house", (28.0, 10.0))
        # Scout sees the house, then retreats so the house moves into view.memory.
        w.advance({1: [Order(scout, "move", point=(4.5, 10.5))]}, until=20)
        view = w.observe(1)
        self.assertFalse(view.visible)
        self.assertTrue(view.memory)
        cmds = orders(view, self.rules, grid.rows, [scout], (28.5, 10.5))
        self.assertEqual(len(cmds), 1)
        self.assertNotIn((floor(cmds[0].point[0]), floor(cmds[0].point[1])), grid.footprint((28.0, 10.0), 2))
        self.assertFalse(any(r for _, _, r in w.issue({1: cmds})))

    def test_non_own_ally_enemy_building_and_garrisoned_cannot_be_controlled(self):
        grid = Grid.plain(36, 20, water_y=12)
        w = World(
            grid,
            [Slot(1, team=1, facing=1), Slot(2, team=1, facing=1), Slot(3, team=2, facing=-1)],
            rules=self.rules,
        )
        own1 = w.spawn(1, "knight", (6.5, 6.5))
        own2 = w.spawn(1, "archer", (5.5, 7.5))
        own_tc = w.spawn(1, "town_center", (4.0, 4.0))
        rider = w.spawn(1, "knight", (10.5, 11.5))
        ferry = w.spawn(1, "transport", (10.5, 12.5))
        ally_u = w.spawn(2, "knight", (7.5, 6.5))
        enemy_u = w.spawn(3, "knight", (9.5, 6.5))

        # Board rider inside own transport so rider.inside != 0.
        w.advance({1: [Order(rider, "board", ferry)]}, until=1)
        self.assertEqual(w.units[rider].inside, ferry)

        view = w.observe(1)
        enemy_contact = next(c.id for c in view.visible if c.owner == 3)
        ally_contact = next(c.id for c in view.visible if c.owner == 2)

        # Only non-own / immobile / garrisoned -> empty orders.
        self.assertEqual(
            orders(view, self.rules, grid.rows, [enemy_u, enemy_contact, ally_u, ally_contact, own_tc, rider, 999999], (20.5, 6.5)),
            (),
        )

        # Mixed with valid own units -> exact same orders as passing valid own units alone.
        mixed = orders(
            view,
            self.rules,
            grid.rows,
            [own1, enemy_u, enemy_contact, ally_u, own_tc, rider, own2, own1],
            (20.5, 6.5),
            shape="line",
        )
        clean = orders(view, self.rules, grid.rows, [own1, own2], (20.5, 6.5), shape="line")
        self.assertEqual(mixed, clean)
        self.assertEqual({c.actor for c in mixed}, {own1, own2})
        self.assertFalse(any(r for _, _, r in w.issue({1: mixed})))

        # Advance and confirm ally and enemy did not move.
        ally_pos, enemy_pos = w.units[ally_u].pos, w.units[enemy_u].pos
        w.advance(until=5)
        self.assertEqual(w.units[ally_u].pos, ally_pos)
        self.assertEqual(w.units[enemy_u].pos, enemy_pos)

        # Stateful Formation also ignores non-own/building/garrisoned, and picks up rider once unloaded.
        form = Formation(self.rules, grid.rows, [own1, rider, enemy_u, enemy_contact, ally_u, own_tc], (24.5, 6.5))
        cmds1 = form.update(w.observe(1))
        self.assertEqual({c.actor for c in cmds1}, {own1})
        self.assertFalse(any(r for _, _, r in w.issue({1: cmds1})))
        self.assertFalse(any(r for _, _, r in w.issue({1: [Order(ferry, "unload", point=(10.5, 11.5))]})))
        w.step()
        self.assertEqual(w.units[rider].inside, 0)
        cmds2 = form.update(w.observe(1))
        self.assertIn(rider, {c.actor for c in cmds2})
        self.assertFalse(any(r for _, _, r in w.issue({1: cmds2})))

    def test_obstacles_chokes_wall_sides_and_sealed_fallback(self):
        # 1. Narrow 1-tile choke map.
        rows = []
        for y in range(15):
            line = ["."] * 32
            if y != 7:
                line[15] = "#"
                line[16] = "#"
            rows.append("".join(line))
        grid = Grid(rows)
        w = World(grid, [Slot(1, facing=1)], rules=self.rules)
        squad = [w.spawn(1, "knight", (5.5 + (i % 2), 5.5 + i)) for i in range(6)]
        view = w.observe(1)

        # Destination inside the 1-tile choke: no slot on '#', all accepted.
        in_choke = orders(view, self.rules, rows, squad, (15.5, 7.5), shape="line")
        self.assertEqual(len(in_choke), 6)
        for c in in_choke:
            self.assertTrue(grid.allows(c.point, "land"))
        self.assertFalse(any(r for _, _, r in w.issue({1: in_choke})))

        # Destination on the far side of the choke: units route through and deploy.
        far_cmds = orders(view, self.rules, rows, squad, (24.5, 7.5), shape="line")
        self.assertFalse(any(r for _, _, r in w.issue({1: far_cmds})))
        for c in far_cmds:
            self.assertGreater(c.point[0], 17.0)
            self.assertTrue(grid.allows(c.point, "land"))
        w.advance(until=40)
        for uid in squad:
            self.assertGreater(w.units[uid].x, 17.0)

        # 2. Destination directly next to a long vertical wall (gap far away at y=0):
        # slots stay on the near side of the wall instead of jumping to x > 16.
        wall_rows = []
        for y in range(16):
            line = ["."] * 32
            if y > 0:
                line[15] = "#"
            wall_rows.append("".join(line))
        w2 = World(Grid(wall_rows), [Slot(1, facing=1)], rules=self.rules)
        g2 = [w2.spawn(1, "spearman", (10.5, 6.5 + i)) for i in range(6)]
        near_wall = orders(w2.observe(1), self.rules, wall_rows, g2, (14.5, 11.5), shape="line")
        for c in near_wall:
            self.assertLess(c.point[0], 15.0)
            self.assertTrue(w2.grid.allows(c.point, "land"))
        self.assertFalse(any(r for _, _, r in w2.issue({1: near_wall})))

        # 3. Destination directly on '#' obstacle: safe fallback to nearest reachable open tile.
        on_wall = orders(w2.observe(1), self.rules, wall_rows, g2, (15.5, 11.5))
        self.assertEqual(len(on_wall), 6)
        for c in on_wall:
            self.assertTrue(w2.grid.allows(c.point, "land"))
        self.assertFalse(any(r for _, _, r in w2.issue({1: on_wall})))

        # 4. Sealed tiny pocket (2 open tiles for 5 units, and 1 open tile for 4 units): safe fallback.
        sealed_rows = [
            "########",
            "#..#...#",
            "####...#",
            "########",
        ]
        w3 = World(Grid(sealed_rows), [Slot(1, facing=1)], rules=self.rules)
        trapped = [w3.spawn(1, "militia", (1.2 + 0.15 * i, 1.5)) for i in range(5)]
        fb_cmds = orders(w3.observe(1), self.rules, sealed_rows, trapped, (5.5, 2.5), shape="spread")
        self.assertEqual(len(fb_cmds), 5)
        for c in fb_cmds:
            self.assertIn((floor(c.point[0]), floor(c.point[1])), {(1, 1), (2, 1)})
        self.assertFalse(any(r for _, _, r in w3.issue({1: fb_cmds})))

        one_tile_rows = ["###", "#.#", "###"]
        w4 = World(Grid(one_tile_rows), [Slot(1, facing=1)], rules=self.rules)
        packed = [w4.spawn(1, "militia", (1.2 + 0.15 * i, 1.5)) for i in range(4)]
        one_cmds = orders(w4.observe(1), self.rules, one_tile_rows, packed, (2.5, 2.5), shape="box")
        self.assertEqual(len(one_cmds), 4)
        for c in one_cmds:
            self.assertEqual((floor(c.point[0]), floor(c.point[1])), (1, 1))
        self.assertFalse(any(r for _, _, r in w4.issue({1: one_cmds})))

    def test_mirror_symmetry_static_and_stateful(self):
        width, height = 36, 20
        base_rows = []
        for y in range(height):
            line = ["."] * width
            if 6 <= y <= 12:
                line[17] = "#"
            base_rows.append("".join(line))
        rev_rows = [row[::-1] for row in base_rows]

        # Test all shapes on diagonal + integer destinations under x-reflection.
        for shape in SHAPES:
            with self.subTest(shape=shape):
                results = []
                for sign, rows in ((1, base_rows), (-1, rev_rows)):
                    x = (lambda v: v) if sign == 1 else (lambda v: width - v)
                    w = World(Grid(rows), [Slot(1, facing=sign)], rules=self.rules)
                    units = [
                        w.spawn(1, "knight", (x(6.5), 7.5)),
                        w.spawn(1, "knight", (x(6.5), 9.5)),
                        w.spawn(1, "knight", (x(6.5), 11.5)),
                        w.spawn(1, "archer", (x(4.5), 8.5)),
                        w.spawn(1, "archer", (x(4.5), 10.5)),
                    ]
                    w.spawn(1, "house", (x(12.0), 14.0))
                    cmds = orders(
                        w.observe(1),
                        self.rules,
                        rows,
                        units,
                        (x(26.0), 11.0),
                        shape=shape,
                        verb="assault",
                        spacing=1.2,
                        facing=sign,
                    )
                    results.append([(c.actor, c.verb, round(x(c.point[0]), 9), round(c.point[1], 9)) for c in cmds])
                self.assertEqual(results[0], results[1])

        # Stateful Formation march with slow ram + choke reflects identically over 120 ticks.
        trajectories = []
        order_counts = []
        for sign, rows in ((1, base_rows), (-1, rev_rows)):
            x = (lambda v: v) if sign == 1 else (lambda v: width - v)
            w = World(Grid(rows), [Slot(1, facing=sign)], rules=self.rules, seed=5)
            units = [
                w.spawn(1, "knight", (x(6.5), 8.5)),
                w.spawn(1, "knight", (x(6.5), 10.5)),
                w.spawn(1, "archer", (x(4.5), 9.5)),
                w.spawn(1, "ram", (x(5.0), 9.5)),
            ]
            form = Formation(
                self.rules,
                rows,
                units,
                (x(27.5), 9.5),
                shape="line",
                verb="assault",
                cohesion=3.0,
                facing=sign,
            )
            hist = []
            emitted_total = 0
            for _ in range(120):
                cmds = form.update(w.observe(1))
                emitted_total += len(cmds)
                self.assertFalse(any(r for _, _, r in w.issue({1: cmds})))
                w.step()
                hist.append(tuple((u, round(x(w.units[u].x), 6), round(w.units[u].y, 6)) for u in units))
            trajectories.append(hist)
            order_counts.append(emitted_total)
        self.assertEqual(trajectories[0], trajectories[1])
        self.assertEqual(order_counts[0], order_counts[1])

    def test_coast_mixed_land_and_water_formations(self):
        # Top half land (y < 12), bottom half water (y >= 12).
        grid = Grid.plain(40, 24, water_y=12)
        for dest in ((28.5, 9.5), (28.5, 14.5), (28.5, 12.0)):
            with self.subTest(dest=dest):
                w = World(grid, [Slot(1, facing=1)], rules=self.rules)
                land_u = [
                    w.spawn(1, "knight", (6.5, 7.5)),
                    w.spawn(1, "knight", (6.5, 9.5)),
                    w.spawn(1, "archer", (4.5, 8.5)),
                ]
                water_u = [
                    w.spawn(1, "fire_ship", (6.5, 14.5)),
                    w.spawn(1, "galley", (4.5, 13.5)),
                    w.spawn(1, "cannon_galleon", (3.5, 15.5)),
                ]
                all_u = land_u + water_u
                cmds = orders(w.observe(1), self.rules, grid.rows, all_u, dest, shape="line", verb="assault")
                self.assertEqual(len(cmds), len(all_u))
                by_id = {c.actor: c.point for c in cmds}
                for uid in land_u:
                    self.assertTrue(grid.allows(by_id[uid], "land"))
                    self.assertLess(by_id[uid][1], 12.0)
                for uid in water_u:
                    self.assertTrue(grid.allows(by_id[uid], "water"))
                    self.assertGreaterEqual(by_id[uid][1], 12.0)
                # Naval range order: fire_ship (2.5) ahead of galley (5) ahead of cannon_galleon (13).
                self.assertGreater(by_id[water_u[0]][0], by_id[water_u[1]][0])
                self.assertGreater(by_id[water_u[1]][0], by_id[water_u[2]][0])
                self.assertFalse(any(r for _, _, r in w.issue({1: cmds})))
                w.advance(until=35)
                self.assertEqual(w.counts["blocked"], 0)
                for uid in land_u:
                    self.assertTrue(grid.allows(w.units[uid].pos, "land"))
                for uid in water_u:
                    self.assertTrue(grid.allows(w.units[uid].pos, "water"))

    def test_stateful_slow_siege_pacing_and_no_per_tick_wipe(self):
        grid = Grid.plain(48, 20)

        def run_march(wait_for_slow):
            w = World(grid, [Slot(1, facing=1)], rules=self.rules, hz=4)
            knights = [w.spawn(1, "knight", (5.5, 8.5 + i)) for i in range(3)]
            ram = w.spawn(1, "ram", (4.5, 9.5))
            actors = knights + [ram]
            form = Formation(
                self.rules,
                grid.rows,
                actors,
                (34.5, 9.5),
                shape="line",
                verb="assault",
                cohesion=3.0,
                wait_for_slow=wait_for_slow,
            )
            max_spread = 0.0
            emitted_by_unit = {u: 0 for u in actors}
            saw_waiting = False
            empty_ticks = 0
            for _ in range(280):
                cmds = form.update(w.observe(1))
                if not cmds:
                    empty_ticks += 1
                for c in cmds:
                    emitted_by_unit[c.actor] += 1
                self.assertFalse(any(r for _, _, r in w.issue({1: cmds})))
                if form.waiting:
                    saw_waiting = True
                w.step()
                xs = [w.units[u].x for u in actors]
                max_spread = max(max_spread, max(xs) - min(xs))
                if form.arrived(w.observe(1)):
                    break
            return w, form, max_spread, emitted_by_unit, saw_waiting, empty_ticks

        w_sync, f_sync, spread_sync, orders_sync, saw_wait, empty_sync = run_march(True)
        _, _, spread_free, orders_free, saw_wait_free, empty_free = run_march(False)

        self.assertTrue(saw_wait)
        self.assertFalse(saw_wait_free)
        self.assertTrue(f_sync.arrived(w_sync.observe(1)))
        # Pacing keeps knights closely synchronized with the slow ram.
        self.assertLess(spread_sync, 7.0)
        self.assertGreater(spread_free, 14.0)
        # Ram receives only 1 order across the entire march (navigation never wiped!).
        self.assertEqual(orders_sync[list(orders_sync)[-1]], 1)
        # Knights receive very few orders relative to total ticks, and most ticks emit nothing.
        self.assertGreater(empty_sync, 200)
        for uid, count in orders_sync.items():
            self.assertLess(count, 25)
        self.assertEqual(sum(orders_free.values()), 4)
        self.assertGreater(empty_free, 200)

    def test_stateful_waiting_guard_engages_enemy_in_assault(self):
        grid = Grid.plain(44, 20)
        w = World(grid, [Slot(1, facing=1), Slot(2, facing=-1)], rules=self.rules, hz=4)
        archer = w.spawn(1, "archer", (6.5, 10.5))
        ram = w.spawn(1, "ram", (4.5, 10.5))
        # Enemy militia positioned where archer waits while holding for the ram.
        enemy = w.spawn(2, "militia", (16.5, 12.5))
        form = Formation(
            self.rules,
            grid.rows,
            [archer, ram],
            (34.5, 10.5),
            verb="assault",
            cohesion=2.5,
            wait_for_slow=True,
        )
        for _ in range(120):
            cmds = form.update(w.observe(1))
            self.assertFalse(any(r for _, _, r in w.issue({1: cmds})))
            w.step()
            if enemy not in w.units:
                break
        # Archer (and/or assault progression) damaged or eliminated enemy without breaking formation.
        self.assertTrue(enemy not in w.units or w.units[enemy].hp < self.rules.types["militia"].hp)

    def test_stateful_deaths_reinforcements_straggler_and_deepcopy(self):
        grid = Grid.plain(44, 20)
        w = World(grid, [Slot(1, facing=1)], rules=self.rules, hz=4)
        k1 = w.spawn(1, "knight", (6.5, 8.5))
        k2 = w.spawn(1, "knight", (6.5, 10.5))
        k3 = w.spawn(1, "knight", (6.5, 12.5))
        ram = w.spawn(1, "ram", (4.5, 10.5))
        form = Formation(
            self.rules,
            grid.rows,
            [k1, k2, k3, ram],
            (32.5, 10.5),
            shape="line",
            verb="move",
            cohesion=2.5,
            wait_for_slow=True,
        )

        # Advance until knights pause waiting for the ram.
        for _ in range(40):
            cmds = form.update(w.observe(1))
            self.assertFalse(any(r for _, _, r in w.issue({1: cmds})))
            w.step()
            if form.waiting:
                break
        self.assertTrue(form.waiting)

        # Fork snapshot (world + stateful formation) mid-march.
        w_fork, f_fork = deepcopy((w, form))
        # On fork, redirect destination and verify clean divergence.
        f_fork.set_destination((20.5, 16.5), shape="box", verb="assault")
        self.assertFalse(f_fork.waiting)
        fork_cmds = f_fork.update(w_fork.observe(1))
        self.assertEqual(len(fork_cmds), 4)
        self.assertTrue(all(c.verb == "assault" for c in fork_cmds))
        self.assertFalse(any(r for _, _, r in w_fork.issue({1: fork_cmds})))

        # Kill the slow ram and one knight -> waiting knights immediately resume & compact!
        w.kill(w.units[ram], 0)
        w.kill(w.units[k2], 0)
        cmds_after_loss = form.update(w.observe(1))
        self.assertEqual(set(form.members), {k1, k3})
        self.assertFalse(form.waiting)
        self.assertFalse(any(r for _, _, r in w.issue({1: cmds_after_loss})))

        # Spawn 2 reinforcements behind the squad and add them.
        r1 = w.spawn(1, "archer", (3.5, 9.5))
        r2 = w.spawn(1, "archer", (3.5, 11.5))
        form.add([r1, r2])
        cmds_reinf = form.update(w.observe(1))
        self.assertEqual(set(form.members), {k1, k3, r1, r2})
        self.assertTrue({r1, r2}.issubset({c.actor for c in cmds_reinf}))
        self.assertFalse(any(r for _, _, r in w.issue({1: cmds_reinf})))

        # Divert k1 far away to simulate an interrupted straggler.
        w.advance(until=w.time + 3.0)
        self.assertFalse(any(r for _, _, r in w.issue({1: [Order(k1, "idle")]})))
        w.step()
        cmds_recover = form.update(w.observe(1))
        self.assertIn(k1, {c.actor for c in cmds_recover})
        self.assertFalse(any(r for _, _, r in w.issue({1: cmds_recover})))

        # Run to completion: all surviving + reinforced units arrive in formation.
        for _ in range(180):
            cmds = form.update(w.observe(1))
            self.assertFalse(any(r for _, _, r in w.issue({1: cmds})))
            w.step()
            if form.arrived(w.observe(1)):
                break
        self.assertTrue(form.arrived(w.observe(1)))
        # Knights still occupy front rank ahead of reinforcing archers!
        self.assertGreater(min(w.units[k1].x, w.units[k3].x), max(w.units[r1].x, w.units[r2].x))

    def test_stateful_navigation_path_preserved_around_obstacle(self):
        rows = ["." * 32 for _ in range(16)]
        for y in range(4, 12):
            rows[y] = rows[y][:15] + "#" + rows[y][16:]
        w = World(Grid(rows), [Slot(1, facing=1)], rules=self.rules, hz=4)
        knights = [w.spawn(1, "knight", (5.5, 7.5 + i)) for i in range(3)]
        form = Formation(self.rules, rows, knights, (25.5, 8.5), shape="column", verb="move", wait_for_slow=False)

        emitted = 0
        non_empty_path_ticks = 0
        for _ in range(120):
            cmds = form.update(w.observe(1))
            emitted += len(cmds)
            self.assertFalse(any(r for _, _, r in w.issue({1: cmds})))
            w.step()
            if any(len(w.units[u].path) > 1 for u in knights):
                non_empty_path_ticks += 1
            if form.arrived(w.observe(1)):
                break
        self.assertTrue(form.arrived(w.observe(1)))
        # Only initial 3 orders emitted for the entire detour around the wall!
        self.assertEqual(emitted, 3)
        self.assertGreater(non_empty_path_ticks, 15)

    def test_coast_mirror_symmetry_and_split_components(self):
        # 1. Coast map mirror symmetry with mixed land + water units.
        width = 40
        grid = Grid.plain(width, 24, water_y=12)
        rev_rows = [row[::-1] for row in grid.rows]
        trajectories = []
        for sign, rows in ((1, grid.rows), (-1, rev_rows)):
            x = (lambda v: v) if sign == 1 else (lambda v: width - v)
            w = World(Grid(rows), [Slot(1, facing=sign)], rules=self.rules, seed=13)
            units = [
                w.spawn(1, "knight", (x(6.5), 8.5)),
                w.spawn(1, "archer", (x(4.5), 9.5)),
                w.spawn(1, "ram", (x(5.0), 10.5)),
                w.spawn(1, "fire_ship", (x(6.5), 14.5)),
                w.spawn(1, "galley", (x(4.5), 15.5)),
            ]
            form = Formation(
                self.rules, rows, units, (x(28.5), 11.5), shape="line", verb="assault", cohesion=3.0, facing=sign
            )
            hist = []
            for _ in range(90):
                cmds = form.update(w.observe(1))
                self.assertFalse(any(r for _, _, r in w.issue({1: cmds})))
                w.step()
                hist.append(tuple((u, round(x(w.units[u].x), 6), round(w.units[u].y, 6)) for u in units))
            trajectories.append(hist)
        self.assertEqual(trajectories[0], trajectories[1])

        # 2. Split land components separated by an unbroken vertical wall '#'.
        split_rows = ["." * 12 + "#" + "." * 12 for _ in range(12)]
        w2 = World(Grid(split_rows), [Slot(1, facing=1)], rules=self.rules)
        west = [w2.spawn(1, "knight", (3.5, 4.5)), w2.spawn(1, "knight", (3.5, 6.5))]
        east = [w2.spawn(1, "knight", (18.5, 4.5)), w2.spawn(1, "knight", (18.5, 6.5))]
        cmds = orders(w2.observe(1), self.rules, split_rows, west + east, (21.5, 5.5))
        by_id = {c.actor: c.point for c in cmds}
        for uid in west:
            self.assertLess(by_id[uid][0], 12.0)
        for uid in east:
            self.assertGreater(by_id[uid][0], 13.0)
        self.assertFalse(any(r for _, _, r in w2.issue({1: cmds})))

    def test_stateful_remove_actors_arg_stall_escape_and_large_band(self):
        # 1. Empty actors and single unit direct destination.
        grid = Grid.plain(44, 20)
        w = World(grid, [Slot(1, facing=1)], rules=self.rules, hz=4)
        self.assertEqual(orders(w.observe(1), self.rules, grid.rows, [], (10.5, 10.5)), ())
        k1 = w.spawn(1, "knight", (5.5, 8.5))
        k2 = w.spawn(1, "knight", (5.5, 10.5))
        k3 = w.spawn(1, "ram", (4.5, 9.5))
        single = orders(w.observe(1), self.rules, grid.rows, [k1], (20.5, 10.5))
        self.assertEqual(len(single), 1)
        self.assertAlmostEqual(single[0].point[0], 20.5, places=6)
        self.assertAlmostEqual(single[0].point[1], 10.5, places=6)

        # 2. Formation.remove() and update(..., actors=...) + callable protocol + stall timeout escape.
        form = Formation(
            self.rules, grid.rows, [k1, k2, k3], (32.5, 9.5), verb="move", cohesion=2.5, stall_s=2.0
        )
        # Repeatedly pin k3 back to idle so k3 makes zero progress; k1/k2 must escape stall and arrive.
        for _ in range(120):
            cmds = form(w.observe(1))
            self.assertFalse(any(r for _, _, r in w.issue({1: cmds})))
            self.assertFalse(any(r for _, _, r in w.issue({1: [Order(k3, "idle")]})))
            w.step()
        # Because stall_s=2.0 released k1 and k2 while k3 was pinned, k1/k2 reached the destination.
        self.assertGreater(w.units[k1].x, 28.0)
        self.assertGreater(w.units[k2].x, 28.0)

        form.remove([k2])
        self.assertEqual(set(form.members), {k1, k3})
        cmds_sub = form.update(w.observe(1), actors=[k1])
        self.assertEqual(form.members, (k1,))
        self.assertFalse(any(r for _, _, r in w.issue({1: cmds_sub})))

        # 3. Large single-tier band (> 48 units) exercises greedy + 2-opt assignment cleanly.
        big_grid = Grid.plain(40, 40)
        w_big = World(big_grid, [Slot(1, facing=1)], rules=self.rules)
        army = [w_big.spawn(1, "militia", (3.5 + (i % 7), 10.5 + (i // 7))) for i in range(52)]
        big_cmds = orders(w_big.observe(1), self.rules, big_grid.rows, army, (25.5, 20.5), shape="line")
        self.assertEqual(len(big_cmds), 52)
        self.assertFalse(any(r for _, _, r in w_big.issue({1: big_cmds})))
        self.assertEqual(len({c.point for c in big_cmds}), 52)

    def test_invalid_inputs_rejected(self):
        grid = Grid.plain(20, 12)
        w = World(grid, [Slot(1, facing=1)], rules=self.rules)
        u = w.spawn(1, "knight", (4.5, 6.5))
        view = w.observe(1)

        # Bad view / rules
        for bad_view in (None, {}, "view", 1):
            with self.assertRaises(ValueError):
                orders(bad_view, self.rules, grid.rows, [u], (10.5, 6.5))
        for bad_rules in (None, {}, "rules", 1):
            with self.assertRaises(ValueError):
                orders(view, bad_rules, grid.rows, [u], (10.5, 6.5))

        # Bad rows
        for bad_rows in ([], "...", ["..x"], ["...", ".."], None, 42):
            with self.assertRaises(ValueError):
                orders(view, self.rules, bad_rows, [u], (10.5, 6.5))

        # Bad actors
        for bad_actors in (None, 123, "123", {u: 1}, [0], [-5], [True], [1.5], ["1"]):
            with self.assertRaises(ValueError):
                orders(view, self.rules, grid.rows, bad_actors, (10.5, 6.5))

        # Bad destination
        for bad_dest in (None, (1,), (1, 2, 3), (-0.1, 5), (20.0, 5), (5, 12.0), (float("nan"), 5), (float("inf"), 5), (True, 5)):
            with self.assertRaises(ValueError):
                orders(view, self.rules, grid.rows, [u], bad_dest)

        # Bad shape / verb / spacing / facing
        for bad_shape in ("triangle", "", None, 1):
            with self.assertRaises(ValueError):
                orders(view, self.rules, grid.rows, [u], (10.5, 6.5), shape=bad_shape)
        for bad_verb in ("attack", "guard", "idle", "", None):
            with self.assertRaises(ValueError):
                orders(view, self.rules, grid.rows, [u], (10.5, 6.5), verb=bad_verb)
        for bad_spacing in (0, -1, -0.1, float("nan"), float("inf"), True, "1.0", None):
            with self.assertRaises(ValueError):
                orders(view, self.rules, grid.rows, [u], (10.5, 6.5), spacing=bad_spacing)
        for bad_facing in (0, 2, -2, True, False, 0.5, "1", None):
            with self.assertRaises(ValueError):
                orders(view, self.rules, grid.rows, [u], (10.5, 6.5), facing=bad_facing)

        # Bad Formation parameters and update inputs
        for kw in (
            {"cohesion": 0},
            {"cohesion": -1},
            {"cohesion": float("nan")},
            {"wait_for_slow": 1},
            {"retarget_threshold": -0.1},
            {"reissue_interval": -1},
            {"rally_tolerance": 0},
            {"stall_s": 0},
        ):
            with self.assertRaises(ValueError):
                Formation(self.rules, grid.rows, [u], (10.5, 6.5), **kw)

        form = Formation(self.rules, grid.rows, [u], (10.5, 6.5))
        with self.assertRaises(ValueError):
            form.update(None)
        with self.assertRaises(ValueError):
            form.add(["bad"])
        with self.assertRaises(ValueError):
            form.remove([0])
        with self.assertRaises(ValueError):
            form.set_destination((99, 99))
        with self.assertRaises(ValueError):
            form.arrived("bad")


if __name__ == "__main__":
    unittest.main()
