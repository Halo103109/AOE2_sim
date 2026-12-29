"""Real script, seed 10. Approximate host behavior only, never training evidence.

A: legacy, B: repair only, C: repair and local deposit. Never rebind a saved
controller to different options. The archived 3950 check remains executable in
sim.tests.history_immortal_building_tasks_65f8d33.
"""
from fractions import Fraction
from math import ceil
from os import environ
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

from sim import converted
from sim.combat import separation
from sim.construction import Construction
from sim.dropoff import DELIVERY_REACH, can_deliver_local
from sim.economy import audit
from sim.per.host_orders import Orders
from sim.per.host_restart import machine_digest
from sim.rules import RESOURCES, digest
from sim.session import ReplayError
from sim.studio.battle import Battle
from sim.studio.branch import freeze, restore
from sim.studio.packages import LocalAI, registry
from sim.studio.scenes import build
from sim.tests.history_immortal_building_tasks_65f8d33 import Legacy

WORKER, CENTER = (2 << 32) + 32, (2 << 32) + 1
REPAIR = "order:default-building-repair"
DEPOSIT = "order:default-local-deposit"
START, STOP = 3450, 4450
# Confirmed independently with ordinary Battle.advance, without instrumentation.
BEFORE = "e722303e0f3e751bde3f43ff6cfe168ad0ac55732717f168f4659e760ca6b5e2"
MOVED = "154577c4bea9424d29afcf2716682a78a707598ad6ae652137b6b4debfa09805"
REPAIRED = "8fa3b5db9c17652f7564d11111c7924755033dc84e335536ee415f530c12df4b"
COST = (0, 1, 0, 1)
ZERO = (0, 0, 0, 0)


def delta(after, before):
    return tuple(a - b for a, b in zip(after, before, strict=True))


@skipUnless(environ.get("AOE2_TEST_PROFILES") and environ.get("IMMORTAL_REGISTRY"),
            "requires the local DAT 188329 conversion and registered Immortal v0.10f")
class LiveBuildingOrders(TestCase):
    def setUp(self):
        self.profile = converted.load("match", Path(environ["AOE2_TEST_PROFILES"]))
        self.packages = registry(Path(environ["IMMORTAL_REGISTRY"]), *converted.script_catalog(self.profile))
        bot = self.packages.get("immortal")
        self.assertIsNotNone(bot, "Immortal must be registered")
        self.assertIs(bot.approximate, True)
        self.assertIs(bot.gather, True)

    def scene(self, adapter, *, deposit=True):
        scripts = dict(self.packages)
        scripts["immortal"] = adapter(**dict(vars(scripts["immortal"]), script_building_repair=True,
                                              script_local_deposit=deposit))
        config = dict(mode="match", seed=10, terrain="open", spacing=36, limit_s=5400, wildlife=False,
                      seats=[dict(ai="builtin", civ="franks", difficulty="moderate"),
                             dict(ai="immortal", civ="britons", difficulty="extreme")])
        game = Battle(build(config, self.profile, scripts=scripts))
        ai = game.s.controllers[2]
        self.assertEqual(ai.script.digest, "8df5565d74a71ad3fb4b929d71618f8fcdedba0552a08fca9570f7ef174c36f3")
        self.assertEqual(game.world.rules.fingerprint, converted.LIVE)
        self.assertIsNone(game.world.systems.wildlife)
        self.assertIs(ai.allow_approximate, True)
        self.assertIs(ai.auto_gather, True)
        self.assertIs(ai.shares_only, False)
        self.assertIs(ai.support.book["script_board_after_arrival"], True)
        self.assertIs(ai.support.book["script_building_repair"], adapter is LocalAI)
        self.assertIs(ai.support.book.get("script_local_deposit", False), adapter is LocalAI and deposit)
        self.assertEqual((game.world.hz, game.s.periods[2]), (2, 2))
        return game

    def reject(self, point, other):
        before, world = freeze(other).state, other.world
        with self.assertRaisesRegex(ReplayError, "PER"):
            restore(point, other)
        self.assertIs(other.world, world)
        self.assertEqual(freeze(other).state, before)

    def advance(self, game, count):
        tick = game.world.tick
        game.advance(count)
        self.assertFalse(game.error, f"execution failed at {game.world.tick}")
        self.assertEqual(game.world.tick, tick + count)
        self.assertIsNone(game.world.outcome, f"coverage missing: ended on tick {game.world.tick}")
        self.assertEqual(game.failed[2], 0, f"rejected order through tick {game.world.tick}")

    def prefix(self, game):
        self.advance(game, START)
        w, ai = game.world, game.s.controllers[2]
        self.assertEqual(w.checksum(), BEFORE)
        self.assertFalse({REPAIR, DEPOSIT} & ai.state.approximations)
        self.assertEqual(tuple(w.players[2].stock), (22, 287, 529, 240))
        worker, tc = w.units[WORKER], w.units[CENTER]
        self.assertEqual((worker.owner, worker.cargo, worker.inside, worker.builders_needed), (2, 0, 0, 0))
        self.assertEqual((worker.kind, tc.kind), ("villager", ai.support.book["base"]))
        self.assertEqual((tc.owner, tc.pos, tc.hp, tc.builders_needed), (2, (52, 34), 1650, 0))
        self.assertNotIn(str(CENTER), w.construction.state()["repair"])
        worker_spec, building = w.players[2].types[worker.kind], w.players[2].types[tc.kind]
        self.assertLessEqual(separation(worker, tc, worker_spec, building), 0.9 + 1e-8)
        audit(w)
        w.trace = True

    def boundary(self, game, enabled):
        w, ai = game.world, game.s.controllers[2]
        player = w.players[2]
        spent = tuple(player.totals.get("spent", ZERO))
        offset = len(w.events)
        self.advance(game, 1)
        self.assertEqual(w.checksum(), REPAIRED if enabled else MOVED)
        self.assertEqual(ai.last_view.tick, START)
        self.assertNotIn(WORKER, ai.assisted)
        self.assertNotIn(DEPOSIT, ai.first_approximation)
        orders = [(o.verb, o.target, o.point) for o in ai.orders if o.actor == WORKER]
        self.assertEqual(orders, [("repair", CENTER, None)] if enabled else [("move", 0, (52, 34))])
        self.assertEqual(w.commanded[WORKER], (59, START))
        events = w.events[offset:]
        self.assertEqual([(e["tick"], e["verb"]) for e in events
                          if e["event"] == "accepted" and e["actor"] == WORKER],
                         [(START, "repair" if enabled else "move")])
        charges = [(e["tick"], e["owner"], e["worker"], tuple(e["cost"])) for e in events
                   if e["event"] == "repair_paid" and e["target"] == CENTER]
        self.assertEqual(charges, [(3451, 2, WORKER, COST)] if enabled else [])
        self.assertEqual(w.units[CENTER].hp, 1656.25 if enabled else 1650)
        self.assertEqual(tuple(player.stock), (22, 286, 529, 239) if enabled else (22, 287, 529, 240))
        if enabled:
            self.assertEqual(ai.first_approximation[REPAIR], 5213)
            entry = w.construction.state()["repair"][str(CENTER)]
            self.assertEqual((entry["tick"], entry["workers"], tuple(entry["paid"])), (3451, [WORKER], COST))
            self.assertEqual(Fraction(*entry["hp_exact"]), Fraction(6625, 4))
            spec = player.types[w.units[CENTER].kind]
            self.assertEqual(spec.hp, 2400)
            # One worker, 12.5 HP/s at 2 Hz, half cost at 2400 HP: price / 768.
            self.assertEqual([Fraction(*x) for x in entry["acc"]], [Fraction(c, 768) for c in spec.cost])
        else:
            self.assertNotIn(REPAIR, ai.first_approximation)
            self.assertNotIn(str(CENTER), w.construction.state()["repair"])
        audit(w)
        return delta(player.totals.get("spent", ZERO), spent)

    def step(self, game):
        """World.checksum omits the event stream and accepted command serials."""
        w, ai = game.world, game.s.controllers[2]
        tick, offset = w.tick, len(w.events)
        self.advance(game, 1)
        fresh = ai.last_view.tick == tick
        return (w.checksum(), digest(w.events[offset:]), digest(w.commanded),
                machine_digest(ai) if fresh else None, ai.orders if fresh else ())

    def replay_repair(self, start, paid):
        """Replay a short suffix only. Observe each plan between other workers' transactions."""
        original = Construction.plan
        target_order = Orders.target
        requests = []

        def request(service, f, u, target, point, action):
            reserved = u.id in service.bank.sent
            ok = target_order(service, f, u, target, point, action)
            order = service.bank.sent.get(u.id)
            if u.id == WORKER and ok and not reserved and order and order.verb == "repair":
                requests.append((service.view.tick, f._rule, f.op, action, target.id, u.cargo))
            return ok

        accrued = [Fraction(0)] * 4
        payments = []
        workers = set()
        last_tick = None

        def observe(module, w, u, moves):
            nonlocal last_tick
            if u.order.verb != "repair" or u.order.target != CENTER or CENTER not in w.units:
                return original(module, w, u, moves)
            if last_tick != w.tick:
                workers.clear()
                last_tick = w.tick
            p, tc = w.players[2], w.units[CENTER]
            spec = p.types[tc.kind]
            hp, stock = tc.hp, tuple(p.stock)
            spent, offset = tuple(p.totals.get("spent", ZERO)), len(w.events)
            original(module, w, u, moves)
            # Independently derive each charge from HP actually restored, including
            # zero-cost ticks and the cumulative ceiling across interruptions.
            gain = Fraction(str(round(tc.hp - hp, 6)))
            self.assertGreaterEqual(gain, 0)
            if gain:
                self.assertNotIn(u.id, workers)
                self.assertEqual(gain, min(Fraction(str(round(spec.hp - hp, 6))),
                                           Fraction(25, 8) if workers else Fraction(25, 4)))
                workers.add(u.id)
            before = tuple(map(ceil, accrued))
            for i, price in enumerate(spec.cost):
                accrued[i] += price * gain / (2 * Fraction(spec.hp))
            due = delta(map(ceil, accrued), before)
            self.assertEqual(delta(stock, p.stock), due)
            self.assertEqual(delta(p.totals.get("spent", ZERO), spent), due)
            rows = [(e["tick"], e["worker"], e["target"], tuple(e["cost"]))
                    for e in w.events[offset:] if e["event"] == "repair_paid"]
            self.assertEqual(rows, [(w.tick, u.id, CENTER, due)] if any(due) else [])
            payments.extend(rows)
            if tc.hp == spec.hp:
                accrued[:] = [Fraction(0)] * 4

        replay = restore(start, self.scene(LocalAI))
        with patch.object(Construction, "plan", observe), patch.object(Orders, "target", request):
            self.boundary(replay, True)
            self.assertEqual(freeze(replay).state, paid.state)
        self.assertEqual(requests, [(START, 5213, "up-target-objects", 0, CENTER, 0)])
        self.assertTrue(payments)
        self.assertEqual(payments[0], (3451, WORKER, CENTER, COST))
        return observe, payments

    def verify_delivery(self, point, control, combined, last, observe, payments):
        """The drop order has no target. Capture the script's selection on replay only."""
        replay = restore(point, self.scene(LocalAI))
        w, tick = replay.world, point.tick
        self.assertEqual(control.world.checksum(), w.checksum())
        p = w.players[2]
        cargo = {u.id: (u.cargo_kind, u.cargo) for u in w.units.values() if u.owner == 2}
        prior = dict(w.commanded)
        delivered = tuple(p.totals.get("delivered", ZERO))
        index = len(w.events)
        chosen = []
        original = Orders.target

        def selection(service, f, u, target, point, action):
            reserved = u.id in service.bank.sent
            ok = original(service, f, u, target, point, action)
            order = service.bank.sent.get(u.id)
            if not reserved and ok and order and order.verb == "drop" and action == 0:
                self.assertEqual((service.view.owner, f.op), (2, "up-target-objects"))
                self.assertIn(target.id, service.own)
                actor = w.units[u.id]
                self.assertEqual((actor.owner, actor.kind, actor.inside), (2, "villager", 0))
                spec = p.types[actor.kind]
                nearby = [v for v in w.units.values() if v.owner == 2 and not v.builders_needed
                          and p.types[v.kind].medium == spec.medium and actor.cargo_kind in p.types[v.kind].accepts
                          and separation(actor, v, spec, p.types[v.kind]) <= DELIVERY_REACH]
                self.assertEqual([v.id for v in nearby], [target.id])
                self.assertTrue(can_deliver_local(w.travel_grid(2), actor.pos, nearby[0],
                                                  p.types[nearby[0].kind], spec.medium))
                chosen.append((u.id, target.id, f._rule))
            return ok

        # B starts this scan at the same world with only local deposit disabled.
        offset = len(control.world.events)
        self.step(control)
        control_rows = control.world.events[offset:]
        with patch.object(Orders, "target", selection), patch.object(Construction, "plan", observe):
            self.assertEqual(self.step(replay), last)
        self.assertEqual(freeze(replay).state, freeze(combined).state)
        self.assertNotIn(DEPOSIT, control.s.controllers[2].state.approximations)
        ai = replay.s.controllers[2]
        self.assertEqual(ai.last_view.tick, tick)
        self.assertEqual(len(chosen), ai.approximation_counts[DEPOSIT])
        self.assertTrue(any(site == CENTER and rule == 5213 for _, site, rule in chosen),
                        "coverage missing: no actual default deposit on the selected original center")
        rows = w.events[index:]
        deposits = [e for e in rows if e["event"] == "delivery" and e["actor"] in cargo]
        credits = tuple(sum(e["amount"] for e in deposits if e["resource"] == kind) for kind in RESOURCES)
        self.assertEqual(delta(p.totals["delivered"], delivered), credits)
        for uid, site, rule in chosen:
            kind, amount = cargo[uid]
            self.assertGreater(amount, 0)
            self.assertNotIn(uid, ai.assisted)
            self.assertEqual([o.verb for o in ai.orders if o.actor == uid], ["drop"])
            self.assertEqual([(e["tick"], e["verb"]) for e in rows
                              if e["event"] == "accepted" and e["actor"] == uid], [(tick, "drop")])
            self.assertEqual(w.commanded[uid], (prior.get(uid, (0, 0))[0] + 1, tick))
            self.assertEqual([(e["tick"], e["target"], e["resource"], e["amount"]) for e in deposits
                              if e["actor"] == uid], [(tick + 1, site, kind, amount)])
            self.assertEqual(w.units[uid].cargo, 0)
            self.assertFalse(any(e["actor"] == uid and e["event"] == "delivery" for e in control_rows))
            old = control.world.units[uid]
            self.assertEqual((old.cargo_kind, old.cargo), (kind, amount))
            # Movement may have completed during this step. An already installed
            # identical move need not be issued twice.
            b = control.s.controllers[2]
            moves = [o for o in b.orders if o.actor == uid]
            if not moves:
                moves = [next(u.order for u in b.last_view.own if u.id == uid)]
            self.assertEqual([(o.verb, o.point) for o in moves], [("move", control.world.units[site].pos)])
            print(f"rule={rule} decision={tick} worker={uid} depot={site} {kind}={amount} credited={tick+1}")
        audit(w)
        audit(control.world)
        print(f"center_payments={len(payments)} payments_sha256={digest(payments)} "
              f"restored_from={START},3451,{tick} final={w.checksum()}", flush=True)

    def test_workers_repair_or_deliver_at_a_damaged_center(self):
        legacy = self.scene(Legacy)
        control = self.scene(LocalAI, deposit=False)
        self.reject(freeze(control), legacy)  # repair setting alone differs
        self.prefix(legacy)
        baseline = self.boundary(legacy, False)
        del legacy

        combined = self.scene(LocalAI)
        self.prefix(combined)
        start = freeze(combined)
        self.assertEqual(delta(self.boundary(combined, True), baseline), COST)
        paid = freeze(combined)
        self.reject(paid, control)  # deposit setting alone differs
        observe, payments = self.replay_repair(start, paid)
        w = combined.world
        print(f"before={BEFORE} moved={MOVED} repaired={w.checksum()} rule=5213 "
              f"serial={w.commanded[WORKER]} payment={payments[0]} hp={w.units[CENTER].hp} "
              f"stock={tuple(w.players[2].stock)}", flush=True)

        # Resolve the first real deposit on C before spending another prefix on B.
        history = []
        ai = combined.s.controllers[2]
        while combined.world.tick < STOP:
            last = self.step(combined)
            if ai.last_view.tick == combined.world.tick - 1 and DEPOSIT in ai.first_approximation:
                break
            history.append(last)
        else:
            self.fail(f"coverage missing: no default local deposit in world ticks 3452..{STOP}")

        print(f"first_default_deposit={ai.last_view.tick} rule={ai.first_approximation[DEPOSIT]}", flush=True)
        self.assertEqual(ai.first_approximation[DEPOSIT], 5213,
                         "coverage missing: first local deposit did not come from the registered rule")
        # Resume with a nonzero repair balance, then take a real pre-deposit point.
        replay = restore(paid, self.scene(LocalAI))
        with patch.object(Construction, "plan", observe):
            for expected in history:
                self.assertEqual(self.step(replay), expected, f"restore diverged at {replay.world.tick}")
        point = freeze(replay)
        del replay
        self.prefix(control)
        self.assertEqual(delta(self.boundary(control, True), baseline), COST)
        for expected in history:
            self.assertEqual(self.step(control), expected, f"deposit-only comparison diverged at {control.world.tick}")
        self.verify_delivery(point, control, combined, last, observe, payments)
