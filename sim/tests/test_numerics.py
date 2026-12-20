"""Continuous coordinates from the near-collision at t=618.5, isolated from its map and policy."""
import unittest
from math import dist

from sim import Grid, Slot, World
from sim.combat import move


def contact(flipped):
    w = World(Grid.plain(102, 48), [Slot(1, facing=-1 if flipped else 1), Slot(2)])
    starts = [
        (18.18231827393174, 21.23105525970459),
        (18.593239050358534, 21.79278276860714),
        (18.41772300377488, 21.48185596987605),
    ]
    ids = [w.spawn(1, "villager", (102 - x if flipped else x, y)) for x, y in starts]
    # Keep the unrounded A* proposals. The second one misses the stationary
    # villager's center by only 2.56e-8 tiles, about seven coordinate steps.
    proposals = (
        [(83.6648289193027, 21.487167122680873), (83.81768175002811, 21.231055268605125)]
        if flipped
        else [(18.335171080697297, 21.487167122680876), (18.18231824997188, 21.231055268605125)]
    )
    move(w, dict(zip(ids[1:], proposals, strict=True)))
    return starts, [(102 - u.x if flipped else u.x, u.y) for u in w.units.values()]


class ContactTest(unittest.TestCase):
    def test_almost_coincident_proposals_do_not_amplify_noise(self):
        starts, result = contact(False)
        self.assertEqual(result, contact(True)[1])
        self.assertEqual(starts[0], result[0])
        self.assertGreater(dist(result[0], result[2]), 0.02)
        self.assertTrue(all(dist(a, b) <= 0.401 for a, b in zip(starts, result)))
