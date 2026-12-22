"""PER walls, gate commands and replayable scenario inputs never require a UI."""
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.economy import audit
from sim.match import Match
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.host_match import ScriptMatch, Schedule
from sim.per.host_walls import perimeter
from sim.per.language import ScriptError
from sim.tests.test_host_match import local
from sim.tests.test_host_vm import script
from sim.tests.test_structure_extent import rules


def setup(*, stone=500):
    g = Grid.plain(66, 66)
    starts = {1: (32, 32), 2: (58, 58), 3: (8, 8)}
    teams = {1: 9, 2: 1, 3: 9}
    seat = Seat(1, g.rows, starts, teams=teams, humans=(2, 3))
    w = World(g, [Slot(i, team=teams[i], age=2, stock=(400, 400, 400, stone)) for i in starts],
              rules=rules(), hz=1, limit_s=350,
              systems={"relations": {}, "construction": {}, "fortifications": {"segments": ["wall"]}})
    for k, p in starts.items():
        w.spawn(k, "town_center", p)
    return w, seat


ENABLE = "(defrule (true) => (enable-wall-placement 1) (disable-self))"


class WallTests(TestCase):
    def test_requested_by_ally_and_stop_on_acknowledgement(self):
        w, seat = setup()
        w.spawn(1, "villager", (31.5, 22.5))
        p = script(ENABLE + """
           (defrule (taunt-detected any-human-ally 55) (can-build-gate 1)
            => (build-gate 1) (acknowledge-taunt this-any-human-ally 55))
           (defrule (taunt-detected any-human-ally 55) (can-build-wall 1 stone-wall-line)
            => (build-wall 1 stone-wall-line))""")
        ai = HostController(p, seat, rules=w.rules, allow_approximate=True,
                            taunts=[(3, 3, 55), (1, 2, 55)])
        sent = []
        for tick in range(60):
            orders = ai(w.observe(1))
            self.assertFalse(ai.blocked)
            sent.extend((tick, o.item) for o in orders)
            w.step({1: orders})
        self.assertEqual(sent[0][0], 3)
        self.assertEqual([k for _, k in sent], ["wall"]*4 + ["gate"])
        self.assertEqual(ai.state.memory["taunts"], {(2, 55)})
        self.assertEqual(w.counts["constructed"], 5)
        self.assertEqual(w.counts["replaced_wall"], 4)
        self.assertEqual(ai.state.approximations, {"walls:octagon"})
        audit(w)

    def test_layer_specific_progress_excludes_unfinished_unrelated_and_fog(self):
        w, seat = setup()
        p = script(ENABLE + """
             (defrule (wall-completed-percentage 1 > 0) => (set-goal 3 1))
             (defrule (wall-completed-percentage 2 > 0) => (set-goal 4 1))""")
        ai = HostController(p, seat, rules=w.rules, allow_approximate=True)
        w.spawn(1, "wall", (10.5, 32.5))
        w.spawn(1, "wall", (25.5, 21.5), foundation=True)
        w.spawn(2, "wall", (31.5, 20.5))
        w.resource("wood", (36.5, 20.5), 20)
        ai(w.observe(1))
        w.step()
        ai(w.observe(1))
        self.assertNotIn(3, ai.goals)
        self.assertNotIn(4, ai.goals)
        w.spawn(1, "villager", (36.5, 21.5))
        w.step()
        ai(w.observe(1))
        self.assertEqual(ai.goals[3], 1)
        self.assertNotIn(4, ai.goals)
        self.assertFalse(perimeter(32, 32, 1, 66, 66) & perimeter(32, 32, 2, 66, 66))

    def test_escrow_and_clearance_do_not_reserve_a_real_order_in_a_fact(self):
        w, seat = setup(stone=5)
        w.spawn(1, "villager", (31.5, 22.5))
        ai = HostController(script(ENABLE + """
           (defrule (can-build-wall 1 stone-wall) => (set-goal 8 1))
           (defrule (can-build-wall 2 stone-wall) => (set-goal 9 1))
           (defrule (true) => (set-goal 50 32) (set-goal 51 21))
           (defrule (up-can-build-line 0 50 c: house) => (set-goal 10 1))
           (defrule (true) => (build-wall 1 stone-wall))"""),
                            seat, rules=w.rules, allow_approximate=True)
        ai.state.memory["escrow"] = [0, 0, 0, 5]
        self.assertFalse(ai(w.observe(1)))
        self.assertNotIn(8, ai.goals)
        ai.state.memory["escrow"] = [0]*4
        w.step()
        orders = ai(w.observe(1))
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0].item, "wall")
        self.assertEqual(ai.goals[8], 1)
        self.assertNotIn(9, ai.goals)
        self.assertNotIn(10, ai.goals)
        self.assertEqual(w.players[1].stock[3], 5)
        w.step({1: orders})
        self.assertEqual(w.players[1].stock[3], 0)

    def test_remote_worker_approaches_and_does_not_pay_twice(self):
        w, seat = setup()
        w.spawn(1, "villager", (32.5, 35.5))
        p = script(ENABLE + """
               (defrule (can-build-wall 1 stone-wall-line)
                   => (build-wall 1 stone-wall-line) (disable-self))""")
        ai = HostController(p, seat, rules=w.rules, allow_approximate=True)
        for tick in range(55):
            orders = ai(w.observe(1))
            if tick == 0:
                self.assertEqual(orders[0].verb, "move")
            w.step({1: orders})
        self.assertEqual(w.players[1].stock[3], 495)
        self.assertEqual(w.counts["constructed"], 1)
        self.assertFalse(ai.state.memory.get("approaches"))
        audit(w)

    def test_cannot_enable_invalid_layer_or_silently_model_exact_placement(self):
        w, seat = setup()
        for flag, text in ((False, "walls:octagon"), (True, "perimeter")):
            program = script(ENABLE.replace("placement 1", "placement 4") if flag else ENABLE)
            with self.assertRaisesRegex(ScriptError, text):
                HostController(program, seat, rules=w.rules, allow_approximate=flag)(w.observe(1))

    def test_fork_inbound_identity_validation_and_swapped_numbers(self):
        cfg = Match(teams=(4, 4, 7), hz=2, limit_s=40)
        pkg = local("""(defrule (taunt-detected any-human-ally 55)
                        => (train villager) (acknowledge-taunt this-any-human-ally 55))""")

        def start(taunts):
            return ScriptMatch(cfg, {1: pkg}, humans=(2, 3), numbers={1: 1, 2: 3, 3: 2},
                               schedule=Schedule(every=2), taunts=taunts)

        game = start({1: [(1, 2, 55)]})
        quiet = start({})
        self.assertNotEqual(game.report()["input_digest"], quiet.report()["input_digest"])
        for data in ({2: []}, {1: [(1, 1, 1)]}, {1: [(0, 4, 1)]}, {1: [(True, 3, 1)]},
                     {1: [(0, 3, 256)]}, {1: [(0, 3, 0)]}):
            with self.assertRaises((TypeError, ValueError)):
                start(data)
        game.step({2: [], 3: []}, ticks=1)
        branch = game.fork()
        for _ in range(5):
            for test in (game, branch, quiet):
                test.step({2: [], 3: []}, ticks=1)
        self.assertEqual(game.report(), branch.report())
        self.assertEqual(game.report()["scripts"]["1"]["accepted"], {"train/villager": 1})
        self.assertFalse(quiet.report()["scripts"]["1"]["accepted"])
