"""Single-seat farm choices use real public commands and replay, never referee facts."""
from copy import deepcopy
from dataclasses import replace
import os
import unittest

from sim import Order, Rules
from sim.model import amended
from sim.session import Session
from tools.farm_auto import FarmAuto


def scene(*, count=1, wood=60, cost=60):
    data = Rules.load().export()
    data["supplies"]["farm"] = ["food", 4]
    data["types"]["farm"]["cost"] = [0, cost, 0, 0]
    rules = Rules.from_dict(data)
    units = [dict(label="other", kind="town_center", owner=2, pos=[36, 9])]
    for i in range(count):
        for kind, x in (("mill", 10), ("farm", 13), ("villager", 13)):
            units.append(dict(label=f"{kind}{i}", kind=kind, owner=1, pos=[x+i*12, 9]))
    cfg = dict(schema="sim.scenario.v1", map=dict(width=42, height=18), hz=4,
               slots=[dict(id=1, stock=[0, wood, 0, 0]), dict(id=2)], units=units)
    game = Session.scenario(cfg, rules=rules, manual=[1])
    view = game.observe(1)
    workers = [u.id for u in view.own if u.kind == "villager"]
    farms = [u for u in view.own if u.kind == "farm"]
    orders = [Order(w, "gather", f.resource_id) for w, f in zip(workers, farms)]
    game.step({1: orders}, ticks=1)
    policy = FarmAuto(1)
    for _ in range(120):
        view = game.observe(1)
        if choose(policy, view, rules):
            raise AssertionError('premature renewal before the last pickup')
        if all(n[3] == 0 for n in view.resources):
            return game, rules, policy, workers, farms
        game.step({1: ()}, ticks=1)
    raise AssertionError("workers never collected their final load")


def deliver(game, policy, rules):
    for _ in range(48):
        before = game.observe(1)
        game.step({1: ()}, ticks=1)
        after = game.observe(1)
        if after.stock[0] > before.stock[0]:
            return after
        if choose(policy, after, rules):
            raise AssertionError('premature renewal before delivery')
    raise AssertionError("workers never delivered")


def choose(policy, view, rules, **options):
    return policy.batch(view, rules, enabled=True, free_stock=view.stock, **options)


class FarmAutoTests(unittest.TestCase):
    def test_last_delivery_order_payment_fork_and_replay(self):
        game, rules, policy, workers, fields = scene()
        actor, site = workers[0], fields[0]
        self.assertNotEqual(site.resource_id, site.id)
        self.assertEqual(next(u.cargo for u in game.observe(1).own if u.id == actor), 4)
        fork = game.fork()
        restored = Session.loads(game.dumps(), expected=game.checksum)
        for live in (game, fork, restored):
            watch = deepcopy(policy)
            view = deliver(live, watch, rules)
            self.assertEqual(view.stock[0], 4)
            batch = choose(watch, view, rules)
            self.assertEqual(batch, (Order(actor, "renew", site.id),))
            self.assertFalse(choose(watch, view, rules))
            live.step({1: batch}, ticks=1)
            self.assertTrue(live.receipts(1)[0].accepted)
            self.assertEqual(live.observe(1).stock[:2], (4, 0))
            self.assertFalse(choose(watch, live.observe(1), rules))
            live.step({1: ()}, ticks=200)
            self.assertEqual(live.observe(1).stock[:2], (8, 0))
            events = live.referee_events()
            paid, = [i for i, e in enumerate(events) if e["event"] == "reseeding"]
            self.assertEqual(events[paid]["builder"], actor)
            self.assertEqual(events[paid]["cost"][1], 60)
            self.assertEqual((events[paid+1]["event"], events[paid+1]["verb"]), ("accepted", "renew"))
        for replay in (fork, restored, Session.loads(game.dumps(), expected=game.checksum)):
            self.assertEqual(replay.dumps(), game.dumps())
            self.assertEqual(replay.referee_events(), game.referee_events())

    def test_disabled_unknown_or_insufficient_budget(self):
        game, rules, policy, _, _ = scene()
        view = deliver(game, policy, rules)
        self.assertFalse(deepcopy(policy).batch(view, rules, free_stock=view.stock))
        self.assertFalse(deepcopy(policy).batch(view, rules, enabled=True))
        self.assertFalse(deepcopy(policy).batch(view, rules, enabled=True, free_stock=(0, 59, 0, 0)))
        for budget in ((), (1, -1, 0, 0), (1, 61, 0, 0), (1, True, 0, 0)):
            with self.assertRaises(ValueError):
                deepcopy(policy).batch(view, rules, enabled=True, free_stock=budget)
        with self.assertRaises(ValueError):
            policy.batch(view, rules, enabled=1, free_stock=view.stock)
        with self.assertRaises(ValueError):
            FarmAuto(True)
        poor, rules, watch, _, _ = scene(wood=2)
        self.assertFalse(choose(watch, deliver(poor, watch, rules), rules))
        cheap, rules, watch, _, _ = scene(wood=39, cost=39)
        self.assertEqual(len(choose(watch, deliver(cheap, watch, rules), rules)), 1)

    def test_manual_orders_and_reservations_win(self):
        game, rules, policy, workers, fields = scene()
        view = deliver(game, policy, rules)
        for key in (workers[0], fields[0].id, fields[0].resource_id):
            self.assertFalse(choose(deepcopy(policy), view, rules, reserved=(key,)))
        for cmd in (Order(workers[0], "idle"), Order(workers[0], "renew", fields[0].id)):
            batch = choose(deepcopy(policy), view, rules, orders=[cmd])
            self.assertEqual(batch, (cmd,))
            fork = game.fork()
            fork.step({1: batch}, ticks=1)
            self.assertEqual(fork.observe(1).stock[1], 60 if cmd.verb == "idle" else 0)
        game.step({1: ()}, ticks=80)
        self.assertFalse(choose(policy, game.observe(1), rules))

    def test_visibility_ownership_and_missing_history(self):
        game, rules, policy, _, _ = scene()
        view = deliver(game, policy, rules)

        def change(kind, **kwargs):
            return amended(view, own=tuple(replace(u, **kwargs) if u.kind == kind else u
                                            for u in view.own))

        with self.assertRaises(ValueError):
            choose(policy, game.observe(2), rules)
        self.assertFalse(choose(FarmAuto(1), view, rules))
        for bad in (change("farm", finished=False), change("villager", inside=7),
                    change("mill", finished=False), amended(view, stock=(0, 60, 0, 0)),
                    amended(view, resources=()), amended(view, active_players=(2,)),
                    replace(view)):  # Plain dataclass replacement drops command serials.
            self.assertFalse(choose(deepcopy(policy), bad, rules))

    def test_explicit_drop_during_return_keeps_gather_but_vetoes_reseeding(self):
        game, rules, policy, workers, _ = scene()
        game.step({1: [Order(workers[0], "drop")]}, ticks=1)
        self.assertTrue(game.receipts(1)[0].accepted)
        view = game.observe(1)
        self.assertEqual(next(u.order.verb for u in view.own if u.id == workers[0]), "gather")
        self.assertFalse(choose(policy, view, rules))
        after = deliver(game, policy, rules)
        self.assertEqual(after.stock[:2], (4, 60))
        self.assertFalse(choose(policy, after, rules))

    def test_pausing_or_missing_any_haul_tick_abandons_the_claim(self):
        start, rules, policy, workers, _ = scene()
        for block in ("disable", "reserved", "gap", "cold"):
            game = start.fork()
            watch = deepcopy(policy)
            game.step({1: ()}, ticks=1)
            view = game.observe(1)
            self.assertEqual(view.stock[0], 0)
            if block == "disable":
                self.assertFalse(watch.batch(view, rules, enabled=False, free_stock=view.stock))
            elif block == "reserved":
                self.assertFalse(choose(watch, view, rules, reserved=workers))
            elif block == "cold":
                watch = FarmAuto(1)
            final = deliver(game, watch, rules)
            self.assertEqual(final.stock[0], 4)
            self.assertFalse(choose(watch, final, rules), block)

    def test_two_final_deliveries_share_one_budget(self):
        for wood, count in ((60, 1), (120, 2)):
            game, rules, policy, workers, fields = scene(count=2, wood=wood)
            view = deliver(game, policy, rules)
            self.assertEqual(view.stock[0], 8)
            batch = choose(policy, view, rules)
            self.assertEqual(batch, tuple(Order(w, "renew", f.id)
                                          for w, f in list(zip(workers, fields))[:count]))
            game.step({1: batch}, ticks=1)
            self.assertTrue(all(r.accepted for r in game.receipts(1)))
            self.assertEqual(game.observe(1).stock[1], 0)

    @unittest.skipUnless(os.environ.get("AOES_TEST_LIBRARY"), "trusted native library not configured")
    def test_native_economy_and_commands(self):
        from sim.native.command import use_commands
        from sim.native.economy import use_economy

        def play():
            game, rules, policy, _, _ = scene()
            game.step({1: choose(policy, deliver(game, policy, rules), rules)}, ticks=200)
            self.assertEqual(game.observe(1).stock[:2], (8, 0))
            return game.dumps(), game.referee_events()

        baseline = play()
        lib = os.environ["AOES_TEST_LIBRARY"]
        with use_commands(lib) as cmd, use_economy(lib) as econ:
            self.assertEqual(play(), baseline)
            self.assertEqual(cmd.report()["native"]["renew"]["accepted"], 1)
            self.assertGreater(econ.completed["post"], 0)
