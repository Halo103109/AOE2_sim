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
