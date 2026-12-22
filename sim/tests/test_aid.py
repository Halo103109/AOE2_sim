"""Money cannot appear on the recipient's ledger without a matching debit."""
from dataclasses import asdict
from unittest import TestCase

from sim import Grid, Order, Slot, Tribute, World
from sim.aid import quote
from sim.economy import audit
from sim.session import Session
from sim.session.orders import parse_order
from sim.systems import Systems
from sim.tests.test_session import duel


SYSTEMS = {"exchange": {}, "relations": {}, "aid": {}}


class AidTests(TestCase):
    def world(self, *, systems=SYSTEMS, techs=()):
        w = World(Grid.plain(54, 24), [Slot(1, 17, stock=(100, 130, 500, 65), age=2, techs=techs),
                                      Slot(2, 17), Slot(3, 18)], systems=systems, limit_s=15)
        markets = [w.spawn(k, "market", (6+12*k, 8)) for k in w.players]
        self.addCleanup(audit, w)
        return w, markets[0]

    def test_invalid_input(self):
        for settings in ({"aid": {}}, {"exchange": {}, "aid": {}},
                         dict(SYSTEMS, aid={"rates": {"alpha": True}}),
                         dict(SYSTEMS, aid={"rates": {"alpha": 100}}),
                         dict(SYSTEMS, aid={"typo": 1})):
            with self.assertRaises(ValueError):
                Systems(settings)
        wire = dict(actor=1, verb="tribute", item="food", target=2, amount=5, point=None)
        self.assertEqual(wire, asdict(parse_order(wire)))
        for patch in ({"verb": "attack"}, {"point": [1, 1]}, {"amount": False},
                      {"amount": 1.5}, {"amount": -1}, {"amount": 0}):
            with self.assertRaises(ValueError):
                parse_order(wire | patch)

    def test_spendable_limits_and_rounding(self):
        for rate in (0, 15, 30, 99):
            for have in range(200):
                net, fee = quote(99999, have, rate)
                self.assertLessEqual(net + fee, have)
                self.assertGreater((net+1)*(100+rate), have*100)
                self.assertEqual(quote(net, have+10, rate), (net, fee))
        self.assertEqual(quote(25, 200, 0), (25, 0))

    def test_concurrent_amounts_conservation_and_private_memory(self):
        w, market = self.world()
        batch = [Tribute(market, "tribute", 2, item=k, amount=n)
                 for k, n in (("wood", 60), ("stone", 999), ("wood", 40), ("wood", 999))]
        results = w.issue({1: batch})
        self.assertEqual([r for _, _, r in results], ["", "", "", "resources"])
        self.assertEqual(w.observe(1).stock, (100, 0, 500, 0))
        self.assertEqual(w.observe(2).stock, (0, 100, 0, 50))
        records = w.observe(2).relations.received
        self.assertEqual(records, ((1, (0, 100, 0, 50)),))
        for k in (1, 3):
            self.assertEqual(w.observe(k).relations.received, ())
        self.assertEqual(w.systems.exchange.metrics[1]["tribute_tax"], [0, 30, 0, 15])
        # Original lot includes tax. A prior frozen observation is unaffected.
        self.assertFalse(w.issue({1: [Order(market, "tribute", 2, item="food")]})[0][-1])
        self.assertEqual(w.observe(2).relations.received, ((1, (70, 100, 0, 50)),))
        self.assertEqual(records[0][1][0], 0)
        w.systems.aid.received[2, 1][3] += 1
        with self.assertRaisesRegex(AssertionError, "aid"):
            audit(w)
        w.systems.aid.received[2, 1][3] -= 1

    def test_permissions_and_optional_module(self):
        w, market = self.world()
        for peer, why in ((1, "self_tribute"), (3, "not_partner")):
            transfer = Tribute(market, "tribute", peer, item="food", amount=10)
            self.assertEqual(w.issue({1: [transfer]})[0][-1], why)
        noaid, market = self.world(systems={"exchange": {}})
        transfer = Tribute(market, "tribute", 2, item="food", amount=10)
        self.assertEqual(noaid.issue({1: [transfer]})[0][-1], "aid_disabled")
        self.assertEqual(noaid.observe(1).stock, w.observe(1).stock)
        self.assertEqual(w.systems.aid.state(), {"received": []})

    def test_configured_research_changes_rate(self):
        settings = dict(SYSTEMS, aid={"rates": {"fletching": 15}})
        w, market = self.world(systems=settings, techs=("fletching",))
        self.assertEqual((w.observe(1).relations.tax, w.observe(2).relations.tax), (15, 30))
        w.issue({1: [Tribute(market, "tribute", 2, item="wood", amount=100)]})
        self.assertEqual(w.observe(1).stock[1], 15)
        self.assertEqual(w.observe(2).stock[1], 100)

    def test_explicit_amount_survives_replay(self):
        cfg = duel()
        cfg["slots"] = [dict(id=2, team=3, stock=[130, 0, 0, 0]), dict(id=7, team=3)]
        cfg["units"].append(dict(label="stall", kind="market", owner=2, pos=[22, 6]))
        cfg["systems"] = SYSTEMS
        game = Session.scenario(cfg)
        market = next(u for u in game.observe(2).own if u.kind == "market")
        order = Tribute(market.id, "tribute", 7, item="food", amount=50)
        game.step({2: [asdict(order), order], 7: []})
        self.assertEqual(tuple(r.accepted for r in game.receipts(2)), (True, True))
        other = Session.loads(game.dumps())
        self.assertEqual(other.dumps(), game.dumps())
        self.assertEqual(other.observe(7).relations.received, ((2, (100, 0, 0, 0)),))
