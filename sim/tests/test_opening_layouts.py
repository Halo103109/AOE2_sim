"""Integration checks for generated opening layouts across seats, rotations and mirroring."""
from copy import deepcopy
from math import floor
from pathlib import Path
import unittest

from sim import Rules
from sim.economy import audit
from sim.match import Match, openings, setup

ROOT = Path(__file__).resolve().parents[1]
STANDARD = Rules.load(ROOT / "standard.json")
COMBINED = openings(ROOT / "combined.json")


def _opening_node_ids(w, book, terrain):
    per_seat = sum(
        1 for row in book["sites"]
        if not ((row[4] if len(row) > 4 else "land") == "water" and terrain == "open")
    )
    ids = list(w.nodes)
    return {k: set(ids[(k - 1) * per_seat : k * per_seat]) for k in w.players}


class OpeningLayoutIntegrationTests(unittest.TestCase):
    def _assert_first_round(self, w, bots, cfg):
        actions = {}
        for k in sorted(bots):
            orders = tuple(bots[k](w.observe(k)))
            self.assertTrue(orders, f"seat {k} issued no initial orders")
            actions[k] = orders
        receipts = w.advance(actions, until=cfg.interval)
        self.assertEqual([r for r in receipts if r[2]], [])
        self.assertEqual(w.counts.get("rejected", 0), 0)
        audit(w)

    def test_mixed_seat_counts_spawn_without_overlap_and_audit_first_round(self):
        cases = (
            ("open", (None, None), 1, 25, 7),
            ("coast", (1, 1, None), 2, 36, 11),
            ("islands", (1, 1, 2, None, None), 3, 36, 13),
            ("open", (1, 1, 2, 2, 3, None, None, 3), 5, 36, 19),
            ("coast", (1, 1, 1, 2, 2, None, 3, 3, None, 4, None, 2), 7, 36, 23),
        )
        expected_units = 1 + len(COMBINED["start"])
        for terrain, teams, rotation, spacing, seed in cases:
            with self.subTest(terrain=terrain, seats=len(teams), rotation=rotation):
                cfg = Match(teams=teams, terrain=terrain, rotation=rotation, spacing=spacing)
                w, bots = setup(cfg, seed=seed, rules=STANDARD, book=COMBINED)
                self.assertEqual((len(w.players), len(bots)), (len(teams), len(teams)))
                footprints, unit_cells, node_cells = set(), set(), set()
                for k in range(1, len(teams) + 1):
                    seat_units = [u for u in w.units.values() if u.owner == k]
                    self.assertEqual(len(seat_units), expected_units)
                    self.assertEqual([u.pos for u in seat_units if u.kind == COMBINED["base"]], [bots[k].home])
                for u in w.units.values():
                    spec = w.spec(u)
                    self.assertTrue(w.grid.contains(u.pos))
                    if spec.footprint:
                        tiles = set(w.grid.footprint(u.pos, spec.footprint))
                        self.assertTrue(footprints.isdisjoint(tiles))
                        self.assertTrue(all(w.grid.rows[ty][tx] == "." and (tx, ty) not in w.grid.forest for tx, ty in tiles))
                        footprints |= tiles
                    else:
                        self.assertTrue(w.grid.allows(u.pos, spec.medium))
                        cx, cy = floor(u.x), floor(u.y)
                        self.assertNotIn((cx, cy), footprints)
                        self.assertTrue(any(w.grid.open(cx + dx, cy + dy, spec.medium) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))))
                        unit_cells.add((cx, cy))
                for nid, node in w.nodes.items():
                    self.assertTrue(w.grid.contains(node.pos))
                    cell = (floor(node.pos[0]), floor(node.pos[1]))
                    self.assertNotIn(cell, footprints | unit_cells | node_cells)
                    node_cells.add(cell)
                    self.assertEqual(w.grid.rows[cell[1]][cell[0]], "." if node.medium == "land" else "~")
                    if nid in w.passage.trees:
                        self.assertIn(cell, w.grid.forest)
                self._assert_first_round(w, bots, cfg)

    def test_public_terrain_and_per_seat_resources_do_not_leak(self):
        no_share = deepcopy(COMBINED)
        no_share["systems"]["relations"]["shared_vision"] = False
        teams = (1, 1, 2, None, None)
        for shared, book in ((True, COMBINED), (False, no_share)):
            for terrain in ("open", "coast", "islands"):
                with self.subTest(shared=shared, terrain=terrain):
                    w, bots = setup(Match(teams=teams, terrain=terrain, rotation=2), seed=19, rules=STANDARD, book=book)
                    seat_nodes = _opening_node_ids(w, book, terrain)
                    for k, bot in bots.items():
                        self.assertFalse(hasattr(bot, "world"))
                        self.assertEqual(bot.grid.rows, w.grid.rows)
                        self.assertFalse(bot.grid.solid or bot.grid.forest)
                        view = w.observe(k)
                        allies = tuple(i for i, t in enumerate(teams, 1) if i == k or (t is not None and t == teams[k - 1]))
                        self.assertEqual(view.allies, allies)
                        self.assertTrue(all((u.id >> 32) == k for u in view.own))
                        self.assertEqual(view.memory, ())
                        self.assertEqual(tuple(r[0] for r in view.resources), tuple(range(-1, -len(view.resources) - 1, -1)))
                        known = set(w.players[k].resources)
                        self.assertTrue(known & seat_nodes[k])
                        for other in w.players:
                            if other != k:
                                self.assertEqual(bool(known & seat_nodes[other]), w.allied(k, other) and shared)
                        self.assertEqual(w.routes[k].forest, {w.passage.trees[n] for n in known if n in w.passage.trees})
                        visible_solid = {
                            tile for u in w.units.values()
                            if w.spec(u).footprint and (u.owner == k or u.id in w.players[k].visible)
                            for tile in w.grid.footprint(u.pos, w.spec(u).footprint)
                        }
                        self.assertEqual(set(w.routes[k].solid), visible_solid)
                    fork = w.fork()
                    rx, ry = bots[5].home
                    fork.spawn(5, "scout", (rx + fork.players[5].slot.facing * 1.5, ry + 2.5))
                    self.assertEqual(w.observe(1), fork.observe(1))
                    self.assertEqual(bots[1](w.observe(1)), bots[1](fork.observe(1)))

    def test_reverse_mirrors_terrain_resources_and_first_round_orders(self):
        cases = (
            ("open", (1, 1, 2, None, None), 2, 17),
            ("coast", (1, 1, None), 1, 29),
            ("islands", (1, 1, 2, None), 3, 37),
        )
        for terrain, teams, rotation, seed in cases:
            with self.subTest(terrain=terrain, rotation=rotation):
                cfg = Match(teams=teams, terrain=terrain, rotation=rotation)
                wf, bf = setup(cfg, seed=seed, rules=STANDARD, book=COMBINED, reverse=False)
                wr, br = setup(cfg, seed=seed, rules=STANDARD, book=COMBINED, reverse=True)
                width = wf.grid.width
                self.assertEqual(wr.grid.rows, tuple(r[::-1] for r in wf.grid.rows))
                self.assertEqual(wr.grid.heights, tuple(tuple(reversed(r)) for r in wf.grid.heights))
                self.assertEqual(wr.grid.forest, {(width - 1 - x, y) for x, y in wf.grid.forest})
                self.assertEqual((len(wf.units), len(wf.nodes)), (len(wr.units), len(wr.nodes)))
                for a, b in zip(wf.units.values(), wr.units.values()):
                    self.assertEqual((a.owner, a.kind, a.hp, a.y), (b.owner, b.kind, b.hp, b.y))
                    self.assertAlmostEqual(a.x + b.x, width)
                for a, b in zip(wf.nodes.values(), wr.nodes.values()):
                    self.assertEqual((a.kind, a.amount, a.medium, a.pos[1]), (b.kind, b.amount, b.medium, b.pos[1]))
                    self.assertAlmostEqual(a.pos[0] + b.pos[0], width)
                    self.assertEqual(a.id in wf.passage.trees, b.id in wr.passage.trees)
                for k in sorted(bf):
                    self.assertEqual(wf.players[k].slot.facing, -wr.players[k].slot.facing)
                    self.assertEqual(bf[k].shore, br[k].shore)
                    of, or_ = tuple(bf[k](wf.observe(k))), tuple(br[k](wr.observe(k)))
                    self.assertEqual(len(of), len(or_))
                    for a, b in zip(of, or_):
                        self.assertEqual((a.actor, a.verb, a.target, a.item), (b.actor, b.verb, b.target, b.item))
                        if a.point is not None or b.point is not None:
                            self.assertAlmostEqual(a.point[0] + b.point[0], width)
                            self.assertAlmostEqual(a.point[1], b.point[1])
                self._assert_first_round(wf, bf, cfg)
                self._assert_first_round(wr, br, cfg)

    def test_rotation_shifts_homes_and_wraps_without_altering_terrain(self):
        cases = (("open", (1, 1, 2, None, None), 2), ("coast", (1, 1, None), 1), ("islands", (1, 1, None), 2))
        for terrain, teams, rot in cases:
            with self.subTest(terrain=terrain, seats=len(teams), rotation=rot):
                w0, b0 = setup(Match(teams=teams, terrain=terrain, rotation=0), seed=42, rules=STANDARD, book=COMBINED)
                cfg = Match(teams=teams, terrain=terrain, rotation=rot)
                wr, br = setup(cfg, seed=42, rules=STANDARD, book=COMBINED)
                ww, _ = setup(Match(teams=teams, terrain=terrain, rotation=len(teams)), seed=42, rules=STANDARD, book=COMBINED)
                self.assertEqual(w0.checksum(), ww.checksum())
                self.assertEqual((w0.grid.rows, w0.grid.heights, w0.grid.forest), (wr.grid.rows, wr.grid.heights, wr.grid.forest))
                for k in range(1, len(teams) + 1):
                    self.assertEqual(br[k].home, b0[((k - 1 + rot) % len(teams)) + 1].home)
                self._assert_first_round(wr, br, cfg)


if __name__ == "__main__":
    unittest.main()
