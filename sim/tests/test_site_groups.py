"""Opening supplies keep one budget per site when split into several objects."""
from collections import Counter
from unittest import TestCase

from sim import Order
from sim.economy import audit
from sim.match import Match, openings, setup


OFFSETS = [[0, 0], [-1, 0], [0, -1], [-1, -1], [0, 1], [-1, 1], [-2, 0]]


def example():
    book = openings()
    book["systems"] = {"harvest": {}, "livestock": {"capture_radius": 7, "speed": 0.7}}
    book["site_sources"] = ["herd"] + [None]*(len(book["sites"])-1)
    book["site_groups"] = [OFFSETS] + [None]*(len(book["sites"])-1)
    return book


class SiteGroupsTests(TestCase):
    def test_budget_jitter_visibility_and_positions(self):
        for cfg in [Match(), Match(teams=(1, 1, 2)), Match(terrain="coast")]:
            book = example()
            original = dict(book)
            del original["site_groups"]
            normal, _ = setup(cfg, book=original, seed=11)
            grouped, _ = setup(cfg, book=book, seed=11)
            flipped, _ = setup(cfg, book=book, seed=11, reverse=True)
            for w in (normal, grouped, flipped):
                audit(w)
            def fixed(w):
                return Counter((v.kind, v.medium, v.pos, v.amount) for i, v in w.nodes.items()
                               if i not in w.livestock.animals)
            self.assertEqual(fixed(normal), fixed(grouped))
            self.assertEqual(grouped.grid.width, flipped.grid.width)
            for seat in grouped.players:
                before = normal.observe(seat)
                after = grouped.observe(seat)
                self.assertEqual(len(before.livestock), 1)
                self.assertEqual(len(after.livestock), 7)
                def sites(view):
                    tags = {i for i, owner, live, _ in view.livestock if live and owner == seat}
                    return {p: n for i, _, p, n, *_ in view.resources if i in tags}
                pieces = sites(after)
                self.assertEqual(len(pieces), 7)
                self.assertEqual(sum(sites(before).values()), sum(pieces.values()))
                self.assertEqual({(grouped.grid.width-x, y): v for (x, y), v in pieces.items()},
                                 sites(flipped.observe(seat)))

    def test_one_scouting_animal_does_not_move_the_remaining_supply(self):
        w, _ = setup(Match(), book=example(), seed=11)
        view = w.observe(1)
        points = {i: p for i, _, p, *_ in view.resources}
        animal = view.livestock[0][0]
        x, y = points[animal]
        self.assertEqual(w.issue({1: [Order(animal, "move", point=(x, y+5))]}),
                         ((1, animal, ""),))
        w.advance(until=w.hz)
        for i, _, p, *_ in w.observe(1).resources:
            if i == animal:
                self.assertNotEqual(points[i], p)
            elif i in points:
                self.assertEqual(points[i], p)
        audit(w)

    def test_reserved_cells_hold_other_terrain_and_budgets_fixed(self):
        book = example()
        book["landscape"] = {"safe_radius": 5, "forests": {"groves_per_seat": 3},
                             "hills": {"count_per_seat": 2, "cliffs": 2},
                             "minerals": {"gold_per_seat": 1, "stone_per_seat": 1}}
        points = [[i, j] for i in range(3) for j in range(-2, 2)]
        wood = next(i for i, row in enumerate(book["sites"]) if row[0] == "wood" and row[3] == 3400)
        book["site_reservations"] = [None] * len(book["sites"])
        book["site_reservations"][wood] = points
        split = dict(book, site_groups=list(book["site_groups"]))
        split["site_groups"][wood] = points

        def fixed(world):
            return (world.grid.rows, world.grid.heights, world.grid.forest, sorted(
                (n.kind, n.pos, n.amount) for k, n in world.nodes.items()
                if n.kind != "wood" or k in world.passage.trees))

        for cfg in (Match(), Match(teams=(1, 1, 2))):
            for seed in (2, 7, 19):
                with self.subTest(cfg=cfg, seed=seed):
                    a, _ = setup(cfg, book=book, seed=seed)
                    b, _ = setup(cfg, book=split, seed=seed)
                    self.assertEqual(fixed(a), fixed(b))
                    self.assertEqual(sum(n.amount for n in a.nodes.values()),
                                     sum(n.amount for n in b.nodes.values()))
                    self.assertEqual(len(b.nodes)-len(a.nodes), len(cfg.teams)*(len(points)-1))
                    audit(a)
                    audit(b)

    def test_opening_wood_can_use_real_obstacles_and_release(self):
        from sim.session import Session

        book = example()
        book["site_blocking"] = [k[0] == "wood" for k in book["sites"]]
        book["site_groups"][3] = [[0, 0], [1, 0], [0, 1]]
        live = Session.match(Match(), book=book, manual=(1, 2))
        world = live._world
        trees = world.passage.remaining
        self.assertEqual(len(trees), 10)
        self.assertTrue(all(not world.grid.open(*cell, "land") for cell in trees.values()))
        self.assertLess(len(world.routes[1].forest), len(trees))
        live.step({1: [], 2: []})
        self.assertEqual(live.dumps(), Session.loads(live.dumps()).dumps())
        uid, cell = next(iter(trees.items()))
        world.nodes[uid].amount = 0
        world.passage.harvested(world)
        self.assertTrue(world.grid.open(*cell, "land"))
        self.assertFalse(live._world.grid.open(*cell, "land"))

    def test_invalid_blocking_and_reservations_do_not_silently_fall_back(self):
        book = example()
        size = len(book["sites"])
        for cfg in (dict(site_blocking=[]), dict(site_blocking=[0]*size),
                    dict(site_blocking=[True]*size), dict(site_reservations=[None]*size),
                    dict(landscape={"safe_radius": 5}, site_reservations=[[]]*size),
                    dict(landscape={"enabled": False}, site_reservations=[None]*size),
                    dict(landscape={"safe_radius": 5}, site_reservations=[None])):
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                setup(Match(), book=dict(book, **cfg))

    def test_null_and_single_offsets_leave_world_unchanged(self):
        book = example()
        book["site_groups"][0] = [[0, 0]]
        original = dict(book)
        del original["site_groups"]
        self.assertEqual(setup(Match(), book=book)[0].checksum(),
                         setup(Match(), book=original)[0].checksum())

    def test_invalid_or_zero_allocations_abort_setup(self):
        for group in (False, [], [[0, 0], [0, 0]], [[1]], [[True, 1]], [[0, .2]], OFFSETS):
            book = example()
            book["site_groups"][0] = group
            book["sites"][0][3] = 1
            book["site_variation"] = 0
            with self.subTest(group=group), self.assertRaises(ValueError):
                setup(Match(), book=book)
        with self.assertRaises(ValueError):
            setup(Match(), book=dict(example(), site_groups=[]))

    def test_landscape_reserves_sites_outside_safe_zone(self):
        book = example()
        book["site_groups"][0] = [[0, 0], [0, -9], [-5, 8]]
        book["landscape"] = {"safe_radius": 6,
                             "forests": {"groves_per_seat": 4, "min_size": 8, "max_size": 12}}
        for seed in range(4):
            w, _ = setup(Match(), book=book, seed=seed)
            self.assertEqual(len(w.livestock.animals), 6)
            occupied = {n.pos for k, n in w.nodes.items() if k not in w.livestock.animals}
            self.assertTrue(all(w.nodes[i].pos not in occupied for i in w.livestock.animals))
            audit(w)
