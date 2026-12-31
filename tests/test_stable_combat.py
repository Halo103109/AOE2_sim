"""Public checks for contact, mobile combat and natural termination as separate evidence."""
from collections import Counter
from types import SimpleNamespace
from unittest import TestCase

from sim import Grid, Order, Slot, World
from sim.tests import test_fields, test_host_rally
from tools.stable_combat import (contact, evidence, passenger_conflicts, population_window, sample_passengers,
                                 sample_population)


def report(w):
    controllers = {k: SimpleNamespace(state=SimpleNamespace(counters=Counter())) for k in (1, 2)}
    return evidence(SimpleNamespace(world=w, s=SimpleNamespace(controllers=controllers)))


def duel(**options):
    return World(Grid.plain(28, 20), [Slot(1), Slot(2)], systems={"endgame": {"detail": True}},
                 victory="conquest", **options)


class CombatEvidence(TestCase):
    def test_tower_and_worker_damage_are_not_army_combat(self):
        w = duel()
        w.spawn(1, "tower", (4, 6))
        a = w.spawn(1, "villager", (8, 6))
        b = w.spawn(2, "knight", (9, 6))
        w.step({1: [Order(a, "attack", b)]})
        for _ in range(16):
            w.step()
        before = w.checksum()
        one, two = report(w)["seats"]
        self.assertEqual(w.checksum(), before)
        self.assertGreater(one["damage_by_source"]["worker"], 0)
        self.assertGreater(one["damage_by_source"]["building"], 0)
        self.assertEqual(one["damage_by_source"]["army"], 0)
        self.assertEqual(two["army_idle_outside"], 1)
        self.assertIsNone(two["last_army_damage_tick"])

    def test_automatic_guard_is_reported_separately_from_a_script_order(self):
        w = World(Grid.plain(28, 20), [Slot(1), Slot(2)], systems={"building_guard": {}})
        x = w.spawn(1, "tower", (6, 10))
        a = w.spawn(2, "militia", (10.5, 10.5), hp=1)
        w.spawn(2, "militia", (11.5, 9.5))
        w.step({1: [Order(x, "attack", w.contact_id(1, a))]})
        for _ in range(20):
            w.step()
        one, two = report(w)["seats"]
        self.assertEqual(one["guard_resumed"], 1)
        self.assertEqual(one["first_guard_tick"], next(e["tick"] for e in w.events if e["event"] == "death") + 1)
        self.assertEqual(one["recent_orders"], 1)
        self.assertGreater(one["building_fire"], 1)
        self.assertEqual(one["army_fire"], 0)
        self.assertEqual(one["recent_damage_by_source"], one["damage_by_source"])
        self.assertEqual(one["fired_after_guard"], 1)
        self.assertGreater(one["first_guard_fire_tick"], one["first_guard_tick"])
        self.assertEqual(two["guard_resumed"], 0)

    def test_population_uses_only_delivered_sight_and_fresh_decision_ticks(self):
        w = duel()
        w.spawn(1, "archer", (5.5, 9.5))
        w.spawn(2, "villager", (7.5, 9.5))
        w.spawn(2, "knight", (23.5, 9.5))
        cs = {k: SimpleNamespace(last_view=w.observe(k), support=SimpleNamespace(rules=w.rules)) for k in (1, 2)}
        b = SimpleNamespace(s=SimpleNamespace(controllers=cs))
        samples = {1: [], 2: []}
        sample_population(b, 0, samples)
        sample_population(b, 1, samples)
        self.assertEqual(samples[1], [(0, 1, 1)])
        self.assertEqual(samples[2], [(0, 2, 1)])
        self.assertEqual(population_window(samples[1], 0), dict(scans=1, own=[1, 1], visible_opponent=[1, 1]))
        self.assertEqual(population_window(samples[1], 1), dict(scans=0, own=None, visible_opponent=None))
        self.assertEqual(w.players[2].pop, 2)

    def test_farm_payments_are_distinct_from_later_completion_and_delivery(self):
        w, plot, site, a, b = test_fields.FieldTests().new()
        w.advance({1: [Order(a, "gather", site)]}, until=12.5)
        renewal = {1: [Order(b, "renew", plot)]}
        self.assertEqual(w.issue(renewal)[0][2], "field_busy")
        self.assertEqual(report(w)["seats"][0]["farm_renewal"],
                         dict(accepted=0, payments=0, wood=0, completed=0))
        w.advance(until=23)
        self.assertFalse(w.issue(renewal)[0][2])
        self.assertEqual(w.players[1].stock[:2], [4, 0])
        self.assertEqual(report(w)["seats"][0]["farm_renewal"],
                         dict(accepted=1, payments=1, wood=60, completed=0))
        w.advance(until=38)
        self.assertEqual(report(w)["seats"][0]["farm_renewal"]["completed"], 1)
        self.assertEqual(w.players[1].stock[0], 4)
        w.advance(until=60)
        self.assertEqual(w.players[1].stock[0], 8)
        one, two = report(w)["seats"]
        self.assertEqual(one["farm_renewal"], dict(accepted=1, payments=1, wood=60, completed=1))
        self.assertEqual(two["farm_renewal"], dict(accepted=0, payments=0, wood=0, completed=0))
        self.assertTrue(report(w)["farm_receipts_match"])
        payment = next(e for e in w.events if e["event"] == "reseeding")
        for key, other in (("builder", a), ("tick", payment["tick"] + 1), ("owner", 2), ("actor", b)):
            with self.subTest(field=key):
                original = payment[key]
                payment[key] = other
                self.assertFalse(report(w)["farm_receipts_match"])
                payment[key] = original
        self.assertTrue(report(w)["farm_receipts_match"])

    def test_two_explicit_orders_to_one_field_still_report_a_real_engine_rejection(self):
        w, plot, resource, u, v = test_fields.FieldTests().new()
        cmd = {1: [Order(worker, "gather", resource) for worker in (u, v)]}
        self.assertEqual([reason for _, _, reason in w.issue(cmd)], ["", "field_busy"])
        row = report(w)["seats"][0]
        self.assertEqual(row["first_rejected_tick"], 0)
        self.assertEqual(row["rejected_by_reason"], {"field_busy": 1})
        self.assertEqual(row["recent_orders"], 0)
        self.assertEqual(w.counts["rejected"], 1)
        # A tick-zero diagnostic must not bind derived endgame data in the live world.
        fresh = duel()
        fresh.spawn(1, "town_center", (4, 6))
        fresh.spawn(2, "knight", (18, 6))
        before = fresh.checksum()
        self.assertEqual(report(fresh)["seats"][0]["eligible_survivors"]["building"], 1)
        self.assertEqual(before, fresh.checksum())

    def test_passenger_reservations_are_not_engine_rejections_or_actual_exits(self):
        program = """
            (set-goal 11 23) (set-goal 12 11)
            (up-target-point 11 action-gather -1 -1)
            (up-full-reset-search) (fe-filter-garrisoned c: 2)
            (up-find-local c: villager c: 1)
            (up-target-point 0 action-ungarrison -1 -1)
            (up-target-point 0 action-ungarrison -1 -1)"""
        for split in (False, True):
            case = test_host_rally.RallyTests()
            self.addCleanup(case.doCleanups)
            w, tc, ai = case.scene(program, approx=True, parallel=split)
            workers = [w.spawn(1, "villager", (8.5, y)) for y in (6.5, 8.5)]
            w.step({1: [Order(i, "board", tc) for i in workers]})
            w.advance(until=14)
            self.assertEqual(w.units[tc].capacity_used, 2)
            orders = ai(w.observe(1))
            timeline = []
            sample_passengers(ai, w.tick, timeline)
            sample_passengers(ai, w.tick + 1, timeline)
            count = 1 if split else 2
            self.assertEqual(passenger_conflicts(timeline, w.tick),
                             dict(attempts=count, scans=1, first_tick=w.tick, recent_attempts=count, recent_scans=1))
            self.assertEqual(passenger_conflicts(timeline, w.tick + 1)["recent_attempts"], 0)
            self.assertTrue(all(not row[2] for row in w.issue({1: orders})))
            self.assertEqual(w.units[tc].capacity_used, 2 - int(split))
            row = report(w)["seats"][0]
            self.assertEqual((row["rally_orders"], row["unload_orders"], row["passenger_exits"]),
                             (1, int(split), int(split)))
            self.assertEqual(w.counts["rejected"], 0)

    def test_full_exit_rejects_both_the_release_and_its_task_until_a_real_cell_opens(self):
        case = test_host_rally.RallyTests()
        self.addCleanup(case.doCleanups)
        w, tc, ai = case.scene("""
            (set-goal 11 23) (set-goal 12 11)
            (up-target-point 11 action-gather -1 -1)
            (up-full-reset-search) (fe-filter-garrisoned c: 2)
            (up-find-local c: villager c: 1)
            (up-target-point 0 action-ungarrison -1 -1)""", approx=True, parallel=True)
        passenger = w.spawn(1, "villager", (8.5, 6.5))
        w.step({1: [Order(passenger, "board", tc)]})
        w.advance(until=14)
        host = w.units[tc]
        self.assertEqual(w.units[passenger].inside, tc)
        # Enumerate cell centers directly, without reusing Grid.around.
        radius = 1.75 + w.spec(host).footprint / 2
        cells = [(x + .5, y + .5) for x in range(w.grid.width) for y in range(w.grid.height)
                 if w.grid.open(x, y, "land") and (x + .5 - host.x)**2 + (y + .5 - host.y)**2 <= radius**2]
        self.assertTrue(cells)
        blockers = {pt: w.spawn(1, "villager", pt) for pt in cells}
        slot = max(cells, key=lambda pt: (pt[0], -abs(pt[1] - host.y)))
        first = w.tick
        orders = ai(w.observe(1))
        self.assertEqual([o.verb for o in orders], ["unload", "move", "rally"])
        self.assertEqual(orders[1].actor, passenger)
        self.assertFalse(ai.blocked)
        self.assertEqual([reason for _, _, reason in w.issue({1: orders})], ["no_landing", "unavailable", ""])
        self.assertEqual((host.capacity_used, w.units[passenger].inside), (1, tc))
        row = report(w)["seats"][0]
        self.assertEqual((row["passenger_exits"], row["unload_orders"], row["rally_orders"]), (0, 0, 1))
        self.assertEqual(row["first_rejected_tick"], first)
        self.assertEqual(row["rejected_by_reason"], {"no_landing": 1, "unavailable": 1})

        # A normal walk vacates precisely one cell. Retry the exact same orders.
        actor = blockers[slot]
        w.step({1: [Order(actor, "move", point=(slot[0] + 2, slot[1]))]})
        for _ in range(10):
            w.step()
        self.assertGreater(w.units[actor].x, slot[0] + 1)
        self.assertTrue(all(not reason for _, _, reason in w.issue({1: orders})))
        self.assertEqual((host.capacity_used, w.units[passenger].inside, w.units[passenger].pos), (0, 0, slot))
        self.assertEqual(w.units[passenger].order, orders[1])
        row = report(w)["seats"][0]
        self.assertEqual((row["passenger_exits"], row["unload_orders"], row["rally_orders"]), (1, 1, 2))
        self.assertEqual(row["rejected_by_reason"], {"no_landing": 1, "unavailable": 1})

    def test_contact_is_a_sighting_not_a_shot_or_an_enforced_stance(self):
        w = duel()
        actor = w.spawn(1, "archer", (5.5, 9.5))
        w.spawn(2, "villager", (7.5, 9.5))
        w.observe(1)
        ai = {k: SimpleNamespace(state=SimpleNamespace(memory={})) for k in (1, 2)}
        b = SimpleNamespace(s=SimpleNamespace(controllers=ai), world=w)
        before = w.checksum()
        self.assertEqual(contact(b)["stance_source"], "host_memory")
        self.assertEqual(contact(b)["seats"][0]["idle_in_range"], 1)
        ai[1].state.memory = {"handles": {(1, actor): 42}, "poses": {42: (0, 3, 0)}}
        self.assertEqual(contact(b)["seats"][0]["passive_in_range"], 1)
        self.assertEqual(w.counts["fire"], 0)
        self.assertEqual(w.checksum(), before)

    def test_final_arrow_still_belongs_to_its_dead_shooter(self):
        w = duel()
        x = w.spawn(1, "archer", (4.5, 7.5), hp=1)
        y = w.spawn(2, "archer", (8.25, 7.5), hp=1)
        w.step()
        w.step({1: [Order(x, "attack", y)]})
        w.step({2: [Order(y, "attack", x)]})
        for _ in range(8):
            if not w.outcome:
                w.step()
        self.assertEqual(w.outcome["status"], "draw")
        self.assertFalse(w.units)
        shots = [(e["actor"], e["target"], e["tick"], e["impact"]) for e in w.events if e["event"] == "fire"]
        self.assertEqual(shots, [(x, y, 4, 6), (y, x, 5, 7)])
        deaths = [(e["actor"], e["source"], e["tick"]) for e in w.events if e["event"] == "death"]
        self.assertEqual(deaths, [(y, x, 6), (x, y, 7)])
        for k, seat in enumerate(report(w)["seats"], 1):
            self.assertEqual(seat["army"], 0)
            self.assertEqual(seat["army_orders"], {"attack": 1})
            self.assertEqual(seat["army_fire"], 1)
            self.assertEqual(seat["damage_by_source"], {"army": 1})
            self.assertEqual(seat["first_army_damage_tick"], 5 + k)
            self.assertEqual(seat["last_army_damage_tick"], 5 + k)
            self.assertEqual(seat["army_damage_by_target"], {"army": 1})
            self.assertEqual(seat["army_damage_per_10min"], [1])
            self.assertEqual(seat["recent_army_damage"], 1)
            self.assertEqual(seat["defeat"]["cause"], "eliminated")

    def test_adjacent_impacts_across_the_ten_minute_boundary(self):
        w = duel(limit_s=660, hz=1)
        a = w.spawn(1, "knight", (5.5, 9.5))
        b = w.spawn(2, "knight", (7.5, 9.5))
        for _ in range(600):
            w.step()
        # Isolate timestamp attribution with two referee events on opposite sides of the boundary.
        w.event("damage", a, target=b, damage=1)
        w.step()
        w.event("damage", a, target=b, damage=1)
        row = report(w)["seats"][0]
        self.assertEqual(row["army_damage_per_10min"], [1, 1])
        self.assertEqual((row["first_army_damage_tick"], row["last_army_damage_tick"]), (600, 601))
        self.assertEqual(row["army_damage_by_target"], {"army": 2})

    def test_living_producer_timeout_and_resignation(self):
        for resign in (False, True):
            with self.subTest(resign=resign):
                w = duel(limit_s=.25)
                x = w.spawn(1, "town_center", (4, 6))
                w.spawn(1, "house", (9, 6))
                w.spawn(2, "knight", (21, 6))
                w.step({1: [Order(x, "resign")]} if resign else None)
                one, two = report(w)["seats"]
                self.assertEqual(one["resign_accepted"], int(resign))
                self.assertEqual(one["defeated"], resign)
                self.assertEqual(one["eligible_survivors"], {"building": int(not resign), "mobile": 0})
                self.assertEqual(two["eligible_survivors"], {"building": 0, "mobile": 1})
                self.assertEqual(w.outcome["status"], "win" if resign else "timeout")
                self.assertEqual(w.outcome["winners"], [2] if resign else [])

    def test_trailing_window_does_not_count_orders_from_prior_tick(self):
        w = duel(limit_s=650, hz=1)
        k = w.spawn(1, "knight", (4, 6))
        w.spawn(2, "town_center", (21, 6))
        w.step({1: [Order(k, "move", point=(6, 6))]})
        w.step({1: [Order(k, "move", point=(7, 6))]})
        for _ in range(599):
            w.step()
        stats = report(w)
        self.assertEqual(stats["recent_from_tick"], 1)
        self.assertEqual(stats["seats"][0]["army_orders"], {"move": 2})
        self.assertEqual(stats["seats"][0]["recent_army_orders"], {"move": 1})
        self.assertEqual(stats["seats"][0]["recent_orders"], 1)
