"""Team mechanics must follow script player numbers, independent of simulation ids."""
from copy import deepcopy
from unittest import TestCase

from sim import Grid, Slot, Tribute, World
from sim.economy import audit
from sim.per import Seat
from sim.per.host_controller import HostController
from sim.per.language import ScriptError
from sim.tests.test_host_vm import script


class DiplomacyTests(TestCase):
    starts = {8: (8, 8), 3: (42, 8), 5: (8, 31), 2: (42, 31)}
    numbers = {1: 8, 2: 3, 3: 5, 4: 2}
    teams = {8: 13, 3: 15, 5: 13, 2: 15}

    def setUp(self):
        self.grid = Grid.plain(51, 40)
        slots = [Slot(k, team, stock=(130, 100, 200, 65)) for k, team in self.teams.items()]
        self.w = World(self.grid, slots, limit_s=45, systems={
            "exchange": {}, "relations": {"locked_teams": False}, "aid": {}})
        for k, pos in self.starts.items():
            self.w.spawn(k, "town_center", pos)
        self.market = self.w.spawn(8, "market", (14, 8))
        self.addCleanup(audit, self.w)

    def policy(self, k, src, approximate=False):
        seat = Seat(k, self.grid.rows, self.starts, teams=self.teams, numbers=self.numbers)
        return HostController(script(src), seat, rules=self.w.rules, allow_approximate=approximate)

    def test_transfers_cap_gross_cost_and_clear_only_one_resource(self):
        sender = self.policy(8, """
(defrule (true) =>
  (set-goal 14 30)
  (up-tribute-to-player player-3 stone g: 14)
  (tribute-to-player player-3 stone 80)
  (tribute-to-player player-3 gold 100)
  (tribute-to-player player-3 stone 1)
  (disable-self))
""")
        recipient = self.policy(5, """
(defrule (players-tribute-memory any-ally stone == 50) =>
  (set-goal 8 1) (clear-tribute-memory this-any-ally stone) (disable-self))
(defrule (players-tribute player-1 stone == 50)
         (players-tribute-memory player-1 gold == 100)
         (players-tribute-memory player-1 stone == 0) =>
  (up-get-player-fact player-1 52 stone 9)
  (up-get-player-fact player-1 53 stone 10)
  (set-goal 12 1))
(defrule (players-tribute-memory player-1 stone == 1) => (set-goal 13 1))
""")
        w = self.w
        before = w.observe(5)
        batch = sender(w.observe(8))
        self.assertEqual([o.amount for o in batch], [30, 20, 100])
        self.assertTrue(all(isinstance(o, Tribute) and o.target == 5 for o in batch))
        self.assertEqual(sender.blocked[-1][-1], "insufficient_resources")
        self.assertFalse(recipient(before))
        w.step({8: batch})
        recipient(w.observe(5))
        self.assertEqual(recipient.state.goals, {8: 1, 9: 50, 10: 0, 12: 1})
        self.assertEqual(w.observe(8).stock, (130, 100, 70, 0))
        self.assertEqual(w.observe(5).stock, (130, 100, 300, 115))
        self.assertFalse(w.observe(2).relations.received)
        self.assertFalse(w.observe(3).relations.received)
        other = deepcopy(recipient)
        w.step()
        other(w.observe(5))
        self.assertEqual(other.state.goals[10], 0)
        self.assertEqual(w.observe(5).relations.received[0][1][3], 50)
        second = w.spawn(5, "market", (14, 32))
        w.step({5: [Tribute(second, "tribute", 8, item="stone", amount=2)]})
        w.step({8: [Tribute(self.market, "tribute", 5, item="stone", amount=1)]})
        other(w.observe(5))
        self.assertEqual(other.state.goals[13], 1)
        self.assertNotIn(13, recipient.state.goals)

    def test_unavailable_market_and_no_minting(self):
        src = """(defrule (true) =>
 (tribute-to-player player-1 food 100)
 (up-cc-add-resource c: wood c: 1000)
 (set-goal 49 1))"""
        before = self.w.observe(5)
        strict = self.policy(5, src)
        with self.assertRaisesRegex(ScriptError, "cheat-denied"):
            strict(before)
        self.assertFalse(strict.state.goals)
        diagnostic = self.policy(5, src, True)
        self.assertFalse(diagnostic(before))
        self.assertEqual([why for _, _, why in diagnostic.blocked], ["no_market", "cheat_denied"])
        self.assertEqual(diagnostic.state.goals[49], 1)
        self.assertEqual(self.w.observe(5).stock, before.stock)

    def test_offers_do_not_immediately_transfer_or_reveal_information(self):
        a = self.policy(8, """(defrule (true) =>
 (set-stance player-2 ally) (tribute-to-player player-2 wood 10) (disable-self))
(defrule (stance-toward player-2 ally) => (set-goal 7 1))""", True)
        b = self.policy(3, "(defrule (true) => (set-stance player-1 ally))", True)
        w = self.w
        w.step({8: a(w.observe(8))})
        self.assertEqual(a.blocked[-1][-1], "not_partner")
        self.assertNotIn(3, w.observe(8).partners)
        self.assertFalse(w.observe(2).relations.incoming)
        w.step({3: b(w.observe(3))})
        self.assertIn(3, w.observe(8).partners)
        self.assertNotIn(2, w.observe(8).partners)
        a(w.observe(8))
        self.assertEqual(a.state.goals[7], 1)
        self.assertEqual(w.observe(3).stock[1], 100)
        enemy = self.policy(8, "(defrule (true) => (set-stance player-2 enemy))", True)
        w.step({8: enemy(w.observe(8))})
        self.assertNotIn(3, w.observe(8).partners)
        self.assertIn(5, w.observe(8).partners)

    def test_truces_are_neutral_not_full_alliances(self):
        w = self.w
        a = self.policy(8, """(defrule (true) => (set-stance player-2 neutral))
(defrule (stance-toward any-computer-neutral neutral) =>
 (up-get-player-color this-any-computer-neutral 43) (set-goal 44 1))""", True)
        b = self.policy(3, "(defrule (true) => (set-stance player-1 neutral))", True)
        w.step({8: a(w.observe(8))})
        w.step({3: b(w.observe(3))})
        a(w.observe(8))
        self.assertNotIn(3, w.observe(8).partners)
        self.assertEqual(a.state.goals, {43: 2, 44: 1})

    def test_no_debugger_ui(self):
        a = self.policy(8, """(defrule (true) =>
 (fe-break-point 2 > 1 -1) (fe-break-point 2 < 1 -1)
 (fe-break-point 2 > 1 86) (set-goal 86 1) (fe-break-point 2 > 1 86))""")
        self.assertEqual(a(self.w.observe(8)), ())
        hits = [e for e in a.state.trace.recent if e.get("kind") == "fe-break-point"]
        self.assertEqual(len(hits), 2)
