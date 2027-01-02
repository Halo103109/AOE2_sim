"""Distant PER foundations must stay in sight after owner-only edge arrival."""
from math import dist
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from sim import Grid, Slot, World, converted
from sim.economy import audit
from sim.match import Match, openings
from sim.per import Seat, host_snapshot
from sim.per.host_controller import HostController
from sim.per.host_match import Package, Schedule, ScriptMatch
from sim.per.sources import MappingSource
from sim.session import ReplayError, codec
from sim.tests.test_host_deferred_receipts import Table
from sim.tests.test_host_vm import script


FARM = """
(defrule (can-build farm) => (set-goal 43 14) (set-goal 44 38)
  (up-build-line 43 43 c: farm))
"""


def farm(*, edge=True, arrival=True, worker=(18.5, 34.5), extra=()):
    starts = {1: (16, 34), 2: (38, 10)}
    systems = {"arrival": {"building_edge": edge}}
    book = openings()
    book["systems"] = systems
    t = Table((48, 48), [Slot(1, age=2, stock=(0, 60, 0, 0)), Slot(2, age=2)],
              [(1, "town_center", starts[1]), (2, "town_center", starts[2]),
               (1, "mill", (5, 26)), (1, "villager", worker), *extra],
              {}, starts=starts, systems=systems if arrival else None)
    seat = Seat(1, t.w.grid.rows, starts, cap=40)
    t.ai[1] = HostController(script(FARM), seat, rules=t.w.rules, book=book, allow_approximate=True)
    return t


class BuilderApproachTests(TestCase):
    def test_edge_arrival_reaches_sight_pays_once_and_delivers(self):
        t = farm()
        worker = t.ids[3]
        site = (14., 38.)
        sight = t.w.spec(t.w.units[worker]).sight
        # The old goal is in sight. Its actual TC perimeter endpoint is not.
        self.assertLessEqual(dist((17.5, 34.5), site), sight)
        self.assertGreater(dist(t.w.units[worker].pos, site), sight)
        t.step()
        goal = t.sent("move")[0][1].point
        self.assertEqual(goal, (18.5, 36.5))
        self.assertLessEqual(dist(goal, site), sight)
        self.assertEqual(t.spent()[1], 0)
        t.until(lambda: t.sent("build"), limit=12)
        self.assertLessEqual(dist(t.w.units[worker].pos, site), sight)
        self.assertNotIn("approaches", t.ai[1].state.memory)
        t.until(lambda: t.stock()[0], limit=140)
        self.assertEqual((t.stock()[0], t.spent()[1]), (10, 60))
        self.assertEqual(t.w.players[1].totals["delivered"][0], 10)
        self.assertEqual(len(t.sent("move")), 1)
        self.assertEqual([(o.actor, o.item, o.point, why) for _, o, why in t.sent("build")],
                         [(worker, "farm", site, "")])
        self.assertFalse(t.refused())

    def test_another_owned_building_also_blocks_the_alternate(self):
        t = farm(extra=[(1, "house", (19, 37))])
        t.step()
        self.assertEqual(t.sent("move")[0][1].point, (17.5, 36.5))
        t.until(lambda: t.sent("build"), limit=32)
        self.assertFalse(t.refused())

    def test_no_known_exit_makes_no_reservation(self):
        houses = [(1, "house", p) for p in ((20, 34), (19, 36), (19, 32))]
        t = farm(extra=houses)
        t.step()
        self.assertFalse(t.sent("move", "build"))
        self.assertIn(("build", "farm", "specified_site_unavailable"), t.ai[1].blocked)
        self.assertNotIn("approaches", t.ai[1].state.memory)
        self.assertEqual((t.spent()[1], t.stock()[1]), (0, 60))

    def test_hidden_enemy_building_cannot_change_approach(self):
        worker = (18.5, 12.5)
        clear = farm(worker=worker)
        hidden = farm(worker=worker, extra=[(2, "house", (17, 22))])
        self.assertEqual(clear.w.observe(1), hidden.w.observe(1))
        for t in (clear, hidden):
            t.step()
        goal = clear.sent("move")[0][1].point
        # The hidden house really blocks this segment on the referee's grid.
        self.assertTrue(clear.w.grid.straight(worker, goal, "land"))
        self.assertFalse(hidden.w.grid.straight(worker, goal, "land"))
        self.assertEqual(clear.log, hidden.log)
        self.assertEqual(clear.ai[1].state.memory["approaches"], hidden.ai[1].state.memory["approaches"])

    def test_walkable_field_remains_a_valid_approach(self):
        t = farm(extra=[(1, "farm", (19, 37))])
        t.step()
        self.assertEqual(t.sent("move")[0][1].point, (18.5, 36.5))

    def test_without_edge_arrival_keep_legacy_goal(self):
        for config in (dict(edge=False), dict(arrival=False)):
            with self.subTest(**config):
                t = farm(**config)
                t.step()
                self.assertEqual(t.sent("move")[0][1].point, (17.5, 34.5))

    def test_in_sight_still_builds_immediately(self):
        t = farm(worker=(18.5, 36.5))
        t.step()
        self.assertFalse(t.sent("move"))
        self.assertEqual(t.sent("build")[0][1].point, (14., 38.))
        self.assertEqual(t.spent()[1], 60)

    def test_pending_site_round_trip_rejects_the_previous_engine(self):
        book = openings()
        book["start"] = [["mill", -9, -8], ["villager", 2.5, .5]]
        book["systems"] = {"arrival": {"building_edge": True}}
        package = Package(MappingSource({"farm.per": FARM.encode()}), "farm.per")
        root = ScriptMatch(Match(ages=(2, 2), stock=(0, 60, 0, 0)), {1: package}, idle=(2,),
                           book=book, seed=771, schedule=Schedule(every=1, allow_approximate=True))
        run = root.fork()
        run.step(ticks=1)
        self.assertTrue(run._policy(1).ai.state.memory["approaches"])
        restored = host_snapshot.loads(root, host_snapshot.dumps(run))
        body = host_snapshot.payload(run)
        # d0f79ed. Re-sign the envelope so rejection checks the engine, not data corruption.
        body["engine"] = "5b9196867f4b85bb58d85fe87a410deccdf06d32ef4721383e5bd847f2f0765c"
        old = codec.encode({"payload": body, "sha256": codec.digest(body)})
        with self.assertRaisesRegex(ReplayError, "another simulator version"):
            host_snapshot.loads(root, old)
        for branch in (run, restored):
            for _ in range(8):
                branch.step(ticks=1)
            self.assertEqual(branch._game._world.players[1].totals["spent"][1], 60)
        self.assertEqual(host_snapshot.dumps(restored), host_snapshot.dumps(run))

    @skipUnless(os.environ.get("AOE2_TEST_PROFILES"), "requires a local live-v1 parent")
    def test_converted_farm_reaches_the_ledger(self):
        # Same geometry as the reported conflict, with a short public request.
        # The regular two-script game is a separate check.
        pair = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))
        catalog, _ = converted.script_catalog(pair)
        book = pair.options
        if not (book.get("systems", {}).get("arrival") or {}).get("building_edge"):
            self.skipTest("this opening does not use building-edge arrival")
        starts = {1: (16, 34), 2: (38, 10)}
        world = World(Grid.plain(48, 48), [Slot(1, age=2, stock=(0, 60, 0, 0), civ="franks"),
                                           Slot(2, age=2, civ="franks")],
                      rules=pair.rules, systems=book["systems"], hz=2, trace=True)
        for owner, home in starts.items():
            world.spawn(owner, book["base"], home)
        size = pair.rules.types["mill"].dimensions
        world.spawn(1, "mill", tuple(x + .5*(n % 2) for x, n in zip((5, 26), size)))
        worker = world.spawn(1, book["worker"], (18.5, 34.5))
        seat = Seat(1, world.grid.rows, starts, cap=40)
        per = script("""(defrule (can-build farm) => (set-goal 43 15) (set-goal 44 37)
                        (up-build-line 43 43 c: farm))""")
        ai = HostController(per, seat, rules=pair.rules, book=book, catalog=catalog, allow_approximate=True)
        for tick in range(160):
            if tick % world.hz == 0:
                rows = world.issue({1: ai(world.observe(1))})
                ai.acknowledge(tick, [r for r in rows if r[0] == 1])
                self.assertNotIn(("build", "farm", "approach_interrupted"), ai.blocked)
            world.step()
            audit(world)
            if world.players[1].stock[0]:
                break
        orders = [e for e in world.events if e["event"] == "accepted" and e["actor"] == worker]
        self.assertEqual([(e["verb"], e["point"]) for e in orders],
                         [("move", (18.5, 35.5)), ("build", (15.5, 37.5))])
        self.assertEqual(world.players[1].totals["spent"], [0, 60, 0, 0])
        self.assertEqual(world.players[1].totals["delivered"], [10, 0, 0, 0])
        self.assertEqual(world.players[1].stock, [10, 0, 0, 0])
