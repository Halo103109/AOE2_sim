"""Growth and extraction have different clocks. Exercise both through actual orders."""
from copy import deepcopy
from fractions import Fraction
import json
from pathlib import Path
import unittest

from sim import Grid, Order, Rules, Slot, World, accounting
from sim.economy import audit
from sim.harvest import Harvest, default_config


def trial(*, hz=4, rate=.4, initial=0, capacity=15, amount=50, carry=80, worker=.53, civ="", field=True):
    doc = json.loads(Path(__file__).parents[1].joinpath("reference.json").read_text(encoding="utf8"))
    doc["civilizations"] = {"tester": {"label": "fixture"}}
    doc["supplies"]["farm"] = ["food", amount]
    doc["types"]["villager"]["capacity"] = carry
    doc["rates"]["food"] = worker
    cfg = default_config()
    cfg["farm_sources"] = {"farm": "farm"}
    cfg["sources"]["farm"]["growth"] = dict(rate=rate, capacity=capacity, initial=initial,
                                            civilizations={"tester": 1.5})
    w = World(Grid.plain(24, 16), [Slot(1, stock=(0, 120, 0, 0), civ=civ)], rules=Rules.from_dict(doc),
              hz=hz, trace=True, systems={"harvest": cfg}, limit_s=600)
    w.spawn(1, "town_center", (6, 8))
    v = w.spawn(1, "villager", (8.5, 8.5))
    if field:
        f = w.spawn(1, "farm", (10, 8))
        n = w.units[f].resource_id
    else:
        f = 0
        n = w.resource("food", (9.5, 8.5), amount, source="farm")
    return w, n, f, v


def gather(w, n, v):
    receipt, = w.issue({1: [Order(v, "gather", w.resource_handle(1, n))]})
    if receipt[-1]:
        raise AssertionError(receipt)


def step(w, ticks):
    for _ in range(ticks):
        w.step()
    audit(w)
    if not accounting.summarize(w)["reconciliation"]["ok"]:
        raise AssertionError("resource ledger does not reconcile")


def stock(w, n):
    tick, num, den = w.harvest.state()["nodes"][str(n)]["ripe"]
    if tick != w.tick:
        raise AssertionError("unsettled field clock")
    return Fraction(num, den)


class GrowthTests(unittest.TestCase):
    def test_empty_field_is_limited_by_growth_at_different_frequencies(self):
        for hz in (1, 2, 4, 8):
            with self.subTest(hz=hz):
                w, n, _, v = trial(hz=hz)
                gather(w, n, v)
                step(w, 25*hz - 1)
                self.assertEqual(w.units[v].cargo, 9)
                step(w, 1)
                self.assertEqual((w.units[v].cargo, w.units[v].work, stock(w, n)), (10, 0, 0))
                self.assertEqual(w.nodes[n].amount, 40)
                self.assertEqual(w.players[1].stock[0], 0)

    def test_absence_stores_limited_stock_and_cannot_create_food(self):
        w, n, _, v = trial(initial=2, capacity=3, worker=1)
        step(w, 400)
        self.assertEqual(stock(w, n), 3)
        self.assertEqual(w.nodes[n].amount, 50)
        gather(w, n, v)
        step(w, 16)
        # The first tick started full. Subsequent ticks replenish at 0.4 per second.
        self.assertEqual(w.units[v].cargo, 4)
        self.assertLessEqual(stock(w, n), 1)
        step(w, 64)
        self.assertLessEqual(w.units[v].cargo, 11)
        self.assertEqual(w.nodes[n].amount + w.units[v].cargo, 50)

    def test_slow_worker_and_nonintegral_last_unit(self):
        w, n, _, v = trial(initial=1, amount=2, rate=.125, worker=.25)
        gather(w, n, v)
        step(w, 16)
        self.assertEqual((w.units[v].cargo, stock(w, n)), (1, Fraction(1, 2)))
        step(w, 16)
        self.assertEqual((w.units[v].cargo, stock(w, n), w.nodes[n].amount), (2, 0, 0))
        step(w, 8)
        self.assertEqual(w.players[1].stock[0], 2)
        self.assertEqual(stock(w, n), 0)

    def test_increased_rate_depends_on_field_owner_not_harvester(self):
        for placed, expected in ((False, 4), (True, 6)):
            w, n, _, v = trial(civ="tester", field=placed, worker=1)
            gather(w, n, v)
            step(w, 40)
            self.assertEqual(w.units[v].cargo, expected)

    def test_one_open_source_shared_by_two_workers(self):
        w, n, _, v = trial(field=False, worker=3)
        other = w.spawn(1, "villager", (9.5, 7.5))
        gather(w, n, v)
        gather(w, n, other)
        step(w, 40)
        self.assertEqual(w.units[other].cargo + w.units[v].cargo, 4)
        self.assertEqual((w.nodes[n].amount, stock(w, n)), (46, 0))

    def test_no_extra_work_banked_at_the_carry_limit(self):
        w, n, _, v = trial(hz=1, initial=5, rate=1, worker=12, carry=2)
        gather(w, n, v)
        step(w, 1)
        self.assertEqual((w.units[v].cargo, w.units[v].work, stock(w, n)), (2, 0, 4))
        step(w, 1)
        self.assertEqual((w.players[1].stock[0], stock(w, n)), (2, 5))

    def test_replant_starts_a_new_clock_and_loss_never_becomes_delivery(self):
        w, n, f, v = trial(amount=3, initial=2)
        w.spawn(1, "mill", (14, 9))
        gather(w, n, v)
        step(w, 45)
        self.assertEqual((w.players[1].stock[0], stock(w, n)), (3, 0))
        self.assertEqual(w.issue({1: [Order(v, "renew", f)]})[0][-1], "")
        duration = w.ticks(w.rules.types["farm"].seconds)
        step(w, duration-1)
        self.assertEqual(stock(w, n), 0)
        step(w, 1)
        self.assertEqual((w.players[1].stock[1], w.nodes[n].amount, stock(w, n)), (60, 3, 2))
        w.kill(w.units[f], 0)
        step(w, 10)
        self.assertEqual((w.nodes[n].amount, stock(w, n), w.players[1].stock[0]), (0, 0, 3))

    def test_state_roundtrip_and_fork_mid_harvest(self):
        w, n, _, v = trial(initial=1)
        gather(w, n, v)
        step(w, 13)
        h = w.harvest
        old = h.state()
        copy = Harvest.from_state(h.export(), json.loads(json.dumps(old)))
        self.assertEqual(copy.checksum(), h.checksum())
        self.assertEqual(h.export(), copy.export())
        clone = w.fork()
        step(w, 12)
        self.assertEqual(clone.harvest.state(), old)
        step(clone, 12)
        self.assertEqual(w.checksum(), clone.checksum())
        for corrupt in ([25, 51, 1], [1, 0, 1], [25, 1, 0], [25, False, 2], None):
            bad = deepcopy(h.state())
            bad["nodes"][str(n)]["ripe"] = corrupt
            with self.assertRaises(ValueError):
                h.load_state(bad)
        self.assertEqual(w.checksum(), clone.checksum())

    def test_session_continues_the_same_fractional_stock_after_reload(self):
        from sim.session import Session

        cfg = default_config()
        cfg["farm_sources"] = {"farm": "farm"}
        cfg["sources"]["farm"]["growth"] = {"rate": .125, "capacity": 5}
        scene = dict(schema="sim.scenario.v1", map={"width": 24, "height": 16},
                     slots=[dict(id=1)], systems={"harvest": cfg}, hz=4,
                     units=[dict(label="base", owner=1, kind="town_center", pos=[6, 8]),
                            dict(label="v", owner=1, kind="villager", pos=[8.5, 8.5]),
                            dict(label="f", owner=1, kind="farm", pos=[10, 8])])
        game = Session.scenario(scene, manual=(1,))
        view = game.observe(1)
        worker = next(u.id for u in view.own if u.kind == "villager")
        handle, _, _, initial, _, _ = view.resources[0]
        game.step({1: [Order(worker, "gather", handle)]})
        for _ in range(11):
            game.step({1: []})
        # 12 seconds at an eighth of a unit per second leaves half a unit ripe.
        saved = Session.loads(game.dumps())
        for _ in range(20):
            game.step({1: []})
            saved.step({1: []})
        self.assertEqual(game.dumps(), saved.dumps())
        self.assertEqual(saved.observe(1).resources[0][3], initial - 4)

    def test_optional_config_and_strict_validation(self):
        cfg = default_config()
        self.assertNotIn("growth", Harvest(cfg).export()["sources"]["farm"])
        for rule in (None, {}, {"rate": 0, "capacity": 2}, {"rate": 1, "capacity": True},
                     {"rate": 1, "capacity": 2, "initial": 3}, {"rate": 1, "capacity": 2, "unknown": 3},
                     {"rate": 1, "capacity": 2, "civilizations": {"t": -2}},
                     {"rate": float("nan"), "capacity": 2}):
            cfg["sources"]["farm"]["growth"] = rule
            with self.subTest(rule=rule), self.assertRaises(ValueError):
                Harvest(cfg)
