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

from sim import construction, converted
from sim.combat import separation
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
from sim.tests.worker_boundary import at_prefix, observe_plans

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

    def prefix(self, game, arm):
        at_prefix(game, arm, START, BEFORE)
        w, ai = game.world, game.s.controllers[2]
        self.assertEqual(w.checksum(), BEFORE)
        self.assertEqual(game.failed[2], 0)
        self.assertFalse({REPAIR, DEPOSIT} & ai.state.approximations)
        self.assertEqual(tuple(w.players[2].stock), (22, 287, 529, 240))
        worker, tc = w.units[WORKER], w.units[CENTER]
        self.assertEqual((worker.owner, worker.cargo, worker.inside, worker.builders_needed), (2, 0, 0, 0))
        self.assertEqual((worker.kind, tc.kind), ("villager", ai.support.book["base"]))
        self.assertEqual((tc.owner, tc.pos, tc.hp, tc.builders_needed), (2, (52, 34), 1650, 0))
        self.assertNotIn(str(CENTER), w.construction.state()["repair"])
        worker_spec, building = w.players[2].types[worker.kind], w.players[2].types[tc.kind]
        gap = separation(worker, tc, worker_spec, building)
        reach = w.construction.state()["config"]["repair_range"]
        print(f"arm={arm} tick={START} worker={WORKER} pre_gap={gap} repair_range={reach}", flush=True)
        # The first changed order concerns worker 32. Range is checked separately
        # for every worker at Construction.plan, before World commits any moves.
        self.assertAlmostEqual(gap, 1.6391588628292084, delta=1e-8)
        settings = w.systems.settings.get("construction") or {}
        self.assertEqual(reach, settings.get("repair_range", construction.DEFAULT_CONFIG["repair_range"]))
        audit(w)
        w.trace = True

    def boundary(self, game, enabled, *, start=None):
        w, ai = game.world, game.s.controllers[2]
        player = w.players[2]
        spent = tuple(player.totals.get("spent", ZERO))
        prior = dict(w.commanded)
        offset = len(w.events)
        self.advance(game, 1)
        events = w.events[offset:]
        orders = [(o.verb, o.target, o.point) for o in ai.orders if o.actor == WORKER]
        repairs = [o.actor for o in ai.orders if o.verb == "repair" and o.target == CENTER]
        accepted = [e["actor"] for e in events if e["event"] == "accepted" and e["tick"] == START
                    and e["verb"] == "repair" and e["target"] == CENTER and e["owner"] == 2]
        charges = [(e["tick"], e["owner"], e["worker"], tuple(e["cost"])) for e in events
                   if e["event"] == "repair_paid" and e["target"] == CENTER]
        entry = w.construction.state()["repair"].get(str(CENTER))
        print(f"tick={w.tick} first_order={orders} accepted_repairs={accepted} payments={charges} "
              f"ledger={entry} hp={w.units[CENTER].hp} stock={tuple(player.stock)} "
              f"spent_delta={delta(player.totals.get('spent', ZERO), spent)} world={w.checksum()}", flush=True)
        # Gather the full C observation before checking any inference about the payer.
        paid = freeze(game) if start is not None else None
        plans = self.replay_repair(start, paid) if paid is not None else []
        self.assertEqual(w.checksum(), REPAIRED if enabled else MOVED)
        self.assertEqual(ai.last_view.tick, START)
        self.assertNotIn(WORKER, ai.assisted)
        self.assertNotIn(DEPOSIT, ai.first_approximation)
        self.assertEqual(orders, [("repair", CENTER, None)] if enabled else [("move", 0, (52, 34))])
        self.assertEqual(w.commanded[WORKER], (59, START))
        self.assertEqual([(e["tick"], e["verb"]) for e in events
                          if e["event"] == "accepted" and e["actor"] == WORKER],
                         [(START, "repair" if enabled else "move")])
        self.assertCountEqual(accepted, repairs)
        for event in events:
            if event["event"] == "repair_paid" and event["target"] == CENTER:
                self.assertEqual(event["actor"], event["worker"])
        for uid in accepted:
            self.assertNotIn(uid, ai.assisted)
            self.assertEqual(w.commanded[uid], (prior.get(uid, (0, 0))[0] + 1, START))
        self.assertEqual(w.units[CENTER].hp, 1656.25 if enabled else 1650)
        self.assertEqual(tuple(player.stock), (22, 286, 529, 239) if enabled else (22, 287, 529, 240))
        if enabled:
            self.assertEqual(ai.first_approximation[REPAIR], 5213)
            self.assertEqual(len(charges), 1)
            payer = charges[0][2]
            self.assertIn(payer, accepted)
            self.assertEqual(charges, [(3451, 2, payer, COST)])
            self.assertIsNotNone(entry)
            self.assertEqual((entry["tick"], entry["workers"], tuple(entry["paid"])), (3451, [payer], COST))
            self.assertEqual(Fraction(*entry["hp_exact"]), Fraction(6625, 4))
            spec = player.types[w.units[CENTER].kind]
            # One 6.25 HP contribution at half cost. Use the effective building price and max HP.
            self.assertEqual([Fraction(*x) for x in entry["acc"]],
                             [Fraction(25, 8) * c / Fraction(spec.hp) for c in spec.cost])
        else:
            self.assertNotIn(REPAIR, ai.first_approximation)
            self.assertEqual((repairs, charges, entry), ([], [], None))
        audit(w)
        return delta(player.totals.get("spent", ZERO), spent), paid, plans

    def step(self, game):
        """World.checksum omits the event stream and accepted command serials."""
        w, ai = game.world, game.s.controllers[2]
        tick, offset = w.tick, len(w.events)
        self.advance(game, 1)
        fresh = ai.last_view.tick == tick
        return (w.checksum(), digest(w.events[offset:]), digest(w.commanded),
                machine_digest(ai) if fresh else None, ai.orders if fresh else ())

    def verify_plans(self, plans):
        """Derive every debit from that worker's HP delta, including zero-cost ticks."""
        accrued = [Fraction(0)] * 4
        payments = []
        workers = set()
        last_tick = None
        for row in plans:
            if row.tick != last_tick:
                workers.clear()
                last_tick = row.tick
            who = (row.tick, row.worker)
            self.assertEqual(row.owner, 2, who)
            self.assertEqual(row.planned_at, row.pos, who)
            gain = Fraction(str(round(row.after - row.hp, 6)))
            self.assertGreaterEqual(gain, 0, who)
            if row.gap > row.reach + 1e-8:
                self.assertEqual(gain, 0, who)
            if gain:
                self.assertLessEqual(row.gap, row.reach + 1e-8, who)
                self.assertIsNone(row.proposed, who)
                self.assertNotIn(row.worker, workers, who)
                self.assertEqual(gain, min(Fraction(str(round(row.maximum - row.hp, 6))),
                                           Fraction(25, 8) if workers else Fraction(25, 4)), who)
                workers.add(row.worker)
            before = tuple(map(ceil, accrued))
            for i, price in enumerate(row.price):
                accrued[i] += price * gain / (2 * Fraction(row.maximum))
            due = delta(map(ceil, accrued), before)
            self.assertEqual(delta(row.stock, row.balance), due, who)
            self.assertEqual(delta(row.total, row.spent), due, who)
            self.assertEqual(row.charges, [(row.tick, row.worker, CENTER, due)] if any(due) else [], who)
            payments.extend(row.charges)
            if row.after == row.maximum:
                accrued[:] = [Fraction(0)] * 4
        return payments

    def replay_repair(self, start, paid):
        """Observe all selected workers on the restored tick, not only the first changed order."""
        target_order = Orders.target
        requests, plans = [], []

        def request(service, f, u, target, point, action):
            reserved = u.id in service.bank.sent
            ok = target_order(service, f, u, target, point, action)
            order = service.bank.sent.get(u.id)
            if ok and not reserved and order and order.verb == "repair" and order.target == CENTER:
                requests.append((u.id, service.view.tick, f._rule, f.op, action, target.id, u.cargo))
            return ok

        replay = restore(start, self.scene(LocalAI))
        with observe_plans(CENTER, plans), patch.object(Orders, "target", request), \
                patch.object(construction, "travel", wraps=construction.travel) as travel:
            self.advance(replay, 1)
        w, ai = replay.world, replay.s.controllers[2]
        walked = [call.args[1].id for call in travel.call_args_list]
        print(f"requests={requests} travel_calls={walked}", flush=True)
        for row in plans:
            print(f"plan={row.tick} worker={row.worker} gap={row.gap} range={row.reach} "
                  f"at_plan={row.pos} proposed={row.proposed} after_move={w.units[row.worker].pos} "
                  f"hp={row.hp}->{row.after} max_hp={row.maximum} price={row.price} "
                  f"debit={delta(row.stock, row.balance)} spent={delta(row.total, row.spent)} "
                  f"repair_paid={row.charges}", flush=True)
        self.assertEqual(freeze(replay).state, paid.state)
        self.assertIn((WORKER, START, 5213, "up-target-objects", 0, CENTER, 0), requests)
        ordered = [o.actor for o in ai.orders if o.verb == "repair" and o.target == CENTER]
        self.assertCountEqual([request[0] for request in requests], ordered)
        self.assertCountEqual([row.worker for row in plans], ordered)
        for uid, tick, rule, op, action, site, cargo in requests:
            self.assertEqual((tick, op, action, site, cargo), (START, "up-target-objects", 0, CENTER, 0), uid)
            self.assertIsInstance(rule, int)
        for row in plans:
            self.assertEqual(walked.count(row.worker), int(row.gap > row.reach + 1e-8), row.worker)
            if row.proposed is None:
                self.assertEqual(w.units[row.worker].pos, row.pos)
        payments = self.verify_plans(plans)
        paid_by = [row.worker for row in plans if row.after > row.hp]
        self.assertEqual(len(paid_by), 1)
        self.assertEqual(payments, [(3451, paid_by[0], CENTER, COST)])
        self.assertEqual(w.construction.state()["repair"][str(CENTER)]["workers"], paid_by)
        self.assertEqual(w.checksum(), REPAIRED)
        audit(w)
        print(f"before={BEFORE} repaired={w.checksum()} first_worker={WORKER} rule=5213 "
              f"serial={w.commanded[WORKER]} payment={payments[0]} hp={w.units[CENTER].hp} "
              f"stock={tuple(w.players[2].stock)}", flush=True)
        return plans

    def combined_boundary(self):
        combined = self.scene(LocalAI)
        self.prefix(combined, "C")
        start = freeze(combined)
        spent, paid, plans = self.boundary(combined, True, start=start)
        return combined, paid, plans, spent

    def check_combined_boundary(self):
        """Explicit one-arm diagnostic. Full discovery runs the complete comparison below."""
        self.combined_boundary()

    def verify_delivery(self, point, control, combined, last, plans):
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
        with patch.object(Orders, "target", selection), observe_plans(CENTER, plans):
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
        payments = self.verify_plans(plans)
        print(f"center_payments={len(payments)} payments_sha256={digest(payments)} "
              f"restored_from={START},3451,{tick} final={w.checksum()}", flush=True)

    def test_workers_repair_or_deliver_at_a_damaged_center(self):
        combined, paid, plans, spent = self.combined_boundary()
        legacy = self.scene(Legacy)
        control = self.scene(LocalAI, deposit=False)
        self.reject(freeze(control), legacy)  # repair setting alone differs
        self.reject(paid, control)  # deposit setting alone differs
        self.prefix(legacy, "A")
        baseline, _, _ = self.boundary(legacy, False)
        self.assertEqual(delta(spent, baseline), COST)
        del legacy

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
        with observe_plans(CENTER, plans):
            for expected in history:
                self.assertEqual(self.step(replay), expected, f"restore diverged at {replay.world.tick}")
        point = freeze(replay)
        del replay
        self.verify_plans(plans)
        self.prefix(control, "B")
        control_spent, _, _ = self.boundary(control, True)
        self.assertEqual(delta(control_spent, baseline), COST)
        for expected in history:
            self.assertEqual(self.step(control), expected, f"deposit-only comparison diverged at {control.world.tick}")
        self.verify_delivery(point, control, combined, last, plans)
