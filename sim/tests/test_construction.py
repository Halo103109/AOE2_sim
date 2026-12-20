from copy import deepcopy
from fractions import Fraction
import json
from math import ceil
import unittest

from sim import Grid, Order, Rules, Slot, World, combat, economy
from sim.construction import Construction
from sim.economy import _credit, _pay, audit
from sim.rules import digest


def step_world_with_construction(w: World, mod: Construction) -> None:
    """Host-loop harness exercising Construction hooks against a real World."""
    if w.outcome is not None:
        raise ValueError("cannot step a finished match")
    w._refresh()
    w.tick += 1
    for p in w.players.values():
        p.work_seen.clear()
    moves = {}
    committed = []
    before_units = set(w.units)

    for u in list(w.units.values()):
        if u.inside or u.builders_needed or w.players[u.owner].defeated:
            continue
        verb = u.order.verb
        if verb == "repair":
            mod.plan(w, u, moves)
        elif verb == "finish":
            _plan_finish_with_construction(w, mod, u, moves)
        elif verb in ("gather", "board"):
            economy.plan(w, u, moves)
        elif verb != "idle":
            combat.plan(w, u, moves, committed)

    combat.move(w, moves)
    combat.release(w, committed)

    pre_resolve_units = dict(w.units)
    combat.resolve(w)
    for uid, dead in pre_resolve_units.items():
        if uid not in w.units:
            mod.on_death(w, dead)

    pre_produce = set(w.units)
    pre_queues = {uid: list(u.queue) for uid, u in w.units.items() if u.queue}
    economy.produce(w)
    spawned = [w.units[uid] for uid in w.units if uid not in pre_produce and uid not in before_units]
    if spawned:
        # Match newly produced unit to the producer whose front job popped.
        for unit in spawned:
            for pid, old_q in pre_queues.items():
                prod = w.units.get(pid)
                if prod and prod.owner == unit.owner and len(prod.queue) < len(old_q):
                    mod.trained(w, prod, unit)
                    pre_queues[pid] = list(prod.queue)
                    break

    w._dirty = True
    w._finish()


def _plan_finish_with_construction(w: World, mod: Construction, u, moves: dict) -> None:
    host = w.units.get(u.order.target)
    if not host or not host.builders_needed:
        u.assign(Order(u.id, "idle"))
        return
    target = w.spec(host)
    if combat.separation(u, host, w.spec(u), target) > 0.9:
        stop = 0.8 + w.spec(u).radius + (target.footprint / 2 or target.radius)
        combat.travel(w, u, host.pos, stop, moves)
        return
    for observer in w.players.values():
        if u.id in observer.visible and host.id in observer.visible:
            observer.work_seen[u.id] = host.id
    work = mod.contribute(w, u, host)
    if not work:
        return
    host.builders_needed -= work
    if host.renewing:
        if host.builders_needed == 0:
            node = w.nodes[host.resource_id]
            node.amount = w.players[host.owner].supplies[host.kind][1]
            host.renewing = False
            w.renewed[u.owner, host.kind] += 1
            w.event("renewed", host.id, owner=u.owner, kind_name=host.kind, amount=node.amount)
            mod.completed(w, host)
            u.assign(Order(u.id, "gather", node.id))
        return
    host.hp = min(target.hp, host.hp + (target.hp - 1) / max(w.ticks(target.seconds), 1))
    if not host.builders_needed:
        w.players[host.owner].housing += target.housing
        host.hp = round(host.hp, 6)
        w.event("constructed", host.id, owner=u.owner, kind_name=target.name, pos=host.pos)
        w.constructed[u.owner, host.kind] += 1
        mod.completed(w, host)
        if target.name in w.rules.supplies:
            kind, amount = w.players[host.owner].supplies[target.name]
            nid = w.resource(kind, host.pos, amount, medium=target.medium, farm=host.id)
            if kind in w.spec(u).gathers and w.spec(u).medium == target.medium:
                u.assign(Order(u.id, "gather", nid))
            else:
                u.assign(Order(u.id, "idle"))
        else:
            u.assign(Order(u.id, "idle"))


class ConstructionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()

    def make_world(self, *, stock=(2000, 2000, 1000, 1000), age=3, water_y=16, rules=None):
        w = World(
            Grid.plain(32, 24, water_y=water_y),
            [Slot(1, stock=stock, age=age), Slot(2, stock=(500, 500, 500, 500), age=age)],
            rules=rules or self.rules,
            hz=4,
            limit_s=500,
        )
        return w

    def issue_ok(self, w, owner, *orders):
        replies = w.issue({owner: orders})
        self.assertFalse(any(r[2] for r in replies), replies)

    def place_foundation(self, w, mod, worker_id, item, point):
        before = set(w.units)
        self.issue_ok(w, w.units[worker_id].owner, Order(worker_id, "build", point=point, item=item))
        created = [uid for uid in w.units if uid not in before]
        self.assertEqual(len(created), 1)
        site_id = created[0]
        mod.register(w, w.units[site_id], w.spec(w.units[site_id]).cost)
        return site_id

    # --- Multi-builder construction & simultaneous completion ---

    def test_single_builder_speed_unchanged_and_multi_builder_staggered_join(self):
        # Single builder baseline: house takes 25s * 4 Hz = 100 ticks.
        w1 = self.make_world()
        mod1 = Construction({})
        v1 = w1.spawn(1, "villager", (9.5, 8.5))
        s1 = self.place_foundation(w1, mod1, v1, "house", (11, 9))
        self.assertEqual(w1.units[s1].builders_needed, 100)
        ticks_1 = 0
        while w1.units[s1].builders_needed > 0:
            step_world_with_construction(w1, mod1)
            ticks_1 += 1
        self.assertEqual(ticks_1, 100)
        self.assertEqual(w1.players[1].housing, 5)
        self.assertEqual(w1.units[s1].hp, 550)
        self.assertNotIn(str(s1), mod1.state()["sites"])
        self.assertNotIn(str(s1), mod1.state()["progress"])
        audit(w1)

        # Multi-builder: worker A starts at tick 1, worker B joins at tick 11, worker C joins at tick 41.
        # Default extra_builder_rate = 1/3 -> 1 worker: 1/tick, 2 workers: 4/3/tick, 3 workers: 5/3/tick.
        w2 = self.make_world()
        mod2 = Construction({})
        va = w2.spawn(1, "villager", (9.5, 8.5))
        vb = w2.spawn(1, "villager", (9.5, 9.5))
        vc = w2.spawn(1, "villager", (12.5, 9.5))
        s2 = self.place_foundation(w2, mod2, va, "house", (11, 9))
        for _ in range(10):
            step_world_with_construction(w2, mod2)
        self.assertEqual(w2.units[s2].builders_needed, 90)

        # B joins after 10 ticks (next 30 ticks with 2 workers -> exact 30 * 4/3 = 40 work)
        self.issue_ok(w2, 1, Order(vb, "finish", s2))
        for _ in range(30):
            step_world_with_construction(w2, mod2)
        self.assertEqual(w2.units[s2].builders_needed, 50)

        # C joins after 40 ticks (remaining 50 work at 5/3/tick -> exact 30 ticks!)
        self.issue_ok(w2, 1, Order(vc, "finish", s2))
        ticks_after_c = 0
        while w2.units[s2].builders_needed > 0:
            step_world_with_construction(w2, mod2)
            ticks_after_c += 1
        self.assertEqual(ticks_after_c, 30)
        self.assertEqual(w2.tick, 70)
        self.assertEqual(w2.players[1].housing, 5)
        self.assertEqual(w2.constructed[1, "house"], 1)
        self.assertEqual(w2.units[s2].hp, 550)
        # All workers are idled on or right after completion.
        step_world_with_construction(w2, mod2)
        for vid in (va, vb, vc):
            self.assertEqual(w2.units[vid].order.verb, "idle")
        audit(w2)

    def test_simultaneous_completion_same_tick_no_double_complete_or_negative_ticks(self):
        # Configure extra_builder_rate = 0.5 so 2nd worker triggers completion on the same tick.
        w = self.make_world()
        mod = Construction({"extra_builder_rate": 0.5})
        va = w.spawn(1, "villager", (9.5, 8.5))
        vb = w.spawn(1, "villager", (12.5, 8.5))
        vc = w.spawn(1, "villager", (11.0, 7.5))
        site_id = self.place_foundation(w, mod, va, "house", (11, 9))
        site = w.units[site_id]
        # Set builders_needed=2 and prime remainder to 0.5 so on next tick:
        # va contributes 1 (needed -> 1), vb contributes 1 (needed -> 0, completes!), vc gets 0.
        self.issue_ok(w, 1, Order(vb, "finish", site_id), Order(vc, "finish", site_id))
        w.tick = 1
        self.assertEqual(mod.contribute(w, va, site), 1)
        self.assertEqual(mod.contribute(w, vb, site), 0)  # remainder -> 0.5
        self.assertEqual(mod.state()["progress"][str(site_id)]["remainder"], [1, 2])

        # Now place site at builders_needed=2 and run a full step with all three workers.
        site.builders_needed = 2
        step_world_with_construction(w, mod)
        self.assertEqual(site.builders_needed, 0)
        self.assertEqual(w.constructed[1, "house"], 1)
        self.assertEqual(w.players[1].housing, 5)
        # Extra call after completion must return 0.
        self.assertEqual(mod.contribute(w, vc, site), 0)
        # Duplicate call by same worker in same tick also returns 0.
        site2_id = self.place_foundation(w, mod, va, "wall", (13.5, 8.5))
        site2 = w.units[site2_id]
        self.assertEqual(mod.contribute(w, va, site2), 1)
        self.assertEqual(mod.contribute(w, va, site2), 0)
        audit(w)

    def test_custom_extra_builder_rates_schedule_and_fork_reproducibility(self):
        w = self.make_world()
        mod = Construction({"extra_builder_rates": [0.5, 0.25]})
        workers = [w.spawn(1, "villager", (9.5, 8.5 + i * 0.4)) for i in range(4)]
        site_id = self.place_foundation(w, mod, workers[0], "barracks", (12.5, 9.5))
        site = w.units[site_id]
        # Per tick total expected: 1 + 0.5 + 0.25 + 0.25 = 2.0 exact every tick!
        w.tick = 1
        got = [mod.contribute(w, workers[i], site) for i in range(4)]
        self.assertEqual(got, [1, 0, 0, 1])
        self.assertEqual(mod.state()["progress"][str(site_id)]["remainder"], [0, 1])

        # Fork midway with non-zero remainder and confirm exact deterministic equality.
        w.tick = 2
        mod.contribute(w, workers[0], site)
        mod.contribute(w, workers[1], site)  # remainder = 1/2
        w_copy, mod_copy = deepcopy((w, mod))
        for t in range(3, 12):
            w.tick = w_copy.tick = t
            r1 = [mod.contribute(w, workers[i], site) for i in range(3)]
            r2 = [mod_copy.contribute(w_copy, workers[i], w_copy.units[site_id]) for i in range(3)]
            self.assertEqual(r1, r2)
        self.assertEqual(mod.state(), mod_copy.state())
        audit(w)

    # --- Reseeding (farm renew) ---

    def test_reseeding_multi_worker_completion_and_cancel_refund(self):
        data = self.rules.export()
        data["supplies"]["farm"] = ["food", 2]
        w = self.make_world(stock=(0, 300, 0, 0), rules=Rules.from_dict(data))
        mod = Construction({})
        w.spawn(1, "town_center", (5, 8))
        w.spawn(1, "mill", (10, 9))
        field_id = w.spawn(1, "farm", (13, 9), hp=250)
        va = w.spawn(1, "villager", (13, 9))
        vb = w.spawn(1, "villager", (14, 10))
        res = w.resource_handle(1, w.units[field_id].resource_id)

        # Exhaust farm and deliver cargo.
        self.issue_ok(w, 1, Order(va, "gather", res))
        for _ in range(120):
            step_world_with_construction(w, mod)
            if w.units[va].order.verb == "idle":
                break
        self.assertEqual(w.nodes[w.units[field_id].resource_id].amount, 0)

        # Renew farm (costs 60 wood, 15s * 4 Hz = 60 ticks) and register paid cost.
        self.issue_ok(w, 1, Order(va, "renew", field_id))
        field = w.units[field_id]
        self.assertTrue(field.renewing)
        self.assertEqual(field.builders_needed, 60)
        mod.register(w, field, w.spec(field).cost)
        self.assertEqual(w.players[1].stock[1], 240)

        # Cancel mid-reseeding after 15 ticks (45/60 remaining -> 45 wood refunded).
        for _ in range(15):
            step_world_with_construction(w, mod)
        self.assertEqual(field.builders_needed, 45)
        self.assertEqual(mod.command(w, field, Order(field_id, "cancel_build")), "")
        self.assertEqual(w.players[1].stock[1], 285)
        self.assertIn(field_id, w.units)  # farm structure stays as spent field
        self.assertFalse(field.renewing)
        self.assertEqual(field.builders_needed, 0)
        self.assertEqual(w.units[va].order.verb, "idle")
        self.assertEqual(w.losses[1, "farm"], 0)
        self.assertEqual(w.counts["death"], 0)

        # Renew again with 2 workers collaborating (60 work at 4/3/tick -> exact 45 ticks).
        self.issue_ok(w, 1, Order(va, "renew", field_id))
        mod.register(w, field, w.spec(field).cost)
        self.issue_ok(w, 1, Order(vb, "finish", field_id))
        ticks = 0
        while field.builders_needed > 0:
            step_world_with_construction(w, mod)
            ticks += 1
        self.assertEqual(ticks, 45)
        self.assertFalse(field.renewing)
        self.assertEqual(w.nodes[field.resource_id].amount, 2)
        self.assertEqual(field.hp, 250)  # reseeding does not heal structural damage
        self.assertEqual(w.renewed[1, "farm"], 1)
        self.assertNotIn(str(field_id), mod.state()["sites"])
        audit(w)

    # --- Repair: post-combat, travel, rounding up, insufficient funds, anti-exploit ---

    def test_repair_after_combat_damage_travel_and_exact_ceil_cost(self):
        w = self.make_world(stock=(500, 500, 500, 500))
        mod = Construction({})
        # Place barracks (1200 HP, 175 wood) and enemy knight to deal real combat damage.
        b_id = w.spawn(1, "barracks", (12.5, 8.5))
        attacker = w.spawn(2, "knight", (14.5, 8.5))
        worker = w.spawn(1, "villager", (5.5, 8.5))  # starts out of repair range

        # Reject repairing full-HP building.
        self.assertEqual(mod.command(w, w.units[worker], Order(worker, "repair", b_id)), "full_hp")

        # Let enemy knight hit the barracks several times, then kill attacker.
        self.issue_ok(w, 2, Order(attacker, "attack", w.contact_id(2, b_id)))
        for _ in range(25):
            step_world_with_construction(w, mod)
        w.kill(w.units[attacker], 0)
        mod.on_death(w, attacker)

        barracks = w.units[b_id]
        damaged_hp = barracks.hp
        self.assertLess(damaged_hp, 1200)
        missing = 1200 - damaged_hp

        # Issue repair while worker is far away; no resources spent while walking!
        self.assertEqual(mod.command(w, w.units[worker], Order(worker, "repair", b_id)), "")
        wood_before = w.players[1].stock[1]
        step_world_with_construction(w, mod)
        self.assertEqual(w.players[1].stock[1], wood_before)
        self.assertEqual(barracks.hp, damaged_hp)

        # Run until fully repaired.
        for _ in range(400):
            step_world_with_construction(w, mod)
            if w.units[worker].order.verb == "idle":
                break
        self.assertEqual(barracks.hp, 1200.0)
        expected_wood = ceil(Fraction(175) * Fraction(1, 2) * Fraction(missing).limit_denominator(1000) / Fraction(1200))
        spent_wood = wood_before - w.players[1].stock[1]
        self.assertEqual(spent_wood, expected_wood)
        self.assertGreaterEqual(spent_wood, 175 * 0.5 * missing / 1200)
        self.assertNotIn(str(b_id), mod.state()["repair"])
        audit(w)

    def test_repair_ceil_minimum_one_and_anti_exploit_repeated_interruptions(self):
        w = self.make_world(stock=(0, 100, 0, 0))
        mod = Construction({})
        # House: 550 HP, 25 wood, full repair = 12.5 wood.
        # Missing 100 HP -> exact cost = 12.5 * 100 / 550 = 25/11 ≈ 2.2727 -> ceil = 3 wood.
        h_id = w.spawn(1, "house", (11, 9), hp=450)
        va = w.spawn(1, "villager", (9.5, 9.0))
        vb = w.spawn(1, "villager", (12.5, 9.0))

        # Repeatedly start repair for 1 tick, interrupt to idle, alternate workers!
        step_count = 0
        while w.units[h_id].hp < 550 and step_count < 200:
            cur = va if step_count % 2 == 0 else vb
            self.assertEqual(mod.command(w, w.units[cur], Order(cur, "repair", h_id)), "")
            step_world_with_construction(w, mod)
            # After very first tick, at least 1 wood MUST already have been charged (no free tick!).
            if step_count == 0:
                self.assertEqual(w.players[1].stock[1], 99)
                self.assertGreater(w.units[h_id].hp, 450)
            w.units[cur].assign(Order(cur, "idle"))
            step_count += 1

        self.assertEqual(w.units[h_id].hp, 550.0)
        self.assertEqual(100 - w.players[1].stock[1], 3)  # exact ceil(25/11)

        # Tiny 1 HP damage episode after full HP still charges ceil -> 1 wood (never 0).
        w.units[h_id].hp = 549.0
        wood_before = w.players[1].stock[1]
        self.assertEqual(mod.command(w, w.units[va], Order(va, "repair", h_id)), "")
        step_world_with_construction(w, mod)
        self.assertEqual(w.units[h_id].hp, 550.0)
        self.assertEqual(wood_before - w.players[1].stock[1], 1)
        audit(w)

    def test_repair_insufficient_resources_and_multi_resource_atomicity(self):
        # Tower costs (0, 50, 0, 125). Give plenty of wood but 0 stone.
        w = self.make_world(stock=(0, 100, 0, 0))
        mod = Construction({})
        t_id = w.spawn(1, "tower", (11, 9), hp=750)
        v = w.spawn(1, "villager", (9.5, 9.0))

        self.assertEqual(mod.command(w, w.units[v], Order(v, "repair", t_id)), "")
        step_world_with_construction(w, mod)
        # Must NOT deduct wood when stone is lacking, must NOT heal, and must halt to idle.
        self.assertEqual(w.players[1].stock, [0, 100, 0, 0])
        self.assertEqual(w.units[t_id].hp, 750)
        self.assertEqual(w.units[v].order.verb, "idle")
        self.assertEqual(w.counts["repair_halted"], 1)

        # Credit 1 stone: allows healing up to 1 stone's worth of HP, then halts cleanly before 2nd stone.
        _credit(w.players[1], (0, 0, 0, 1), "delivered")
        # Keep economy.audit consistent with collected == delivered for test credit:
        w.players[1].log_cost("collected", (0, 0, 0, 1))
        self.assertEqual(mod.command(w, w.units[v], Order(v, "repair", t_id)), "")
        while w.units[v].order.verb == "repair":
            step_world_with_construction(w, mod)
        # Paid 1 stone and 1 wood, healed strictly <= 1 stone's worth of HP (850 / 62.5 = 13.6 HP).
        healed = w.units[t_id].hp - 750
        self.assertGreater(healed, 0)
        self.assertLessEqual(healed, 850 / 62.5 + 1e-6)
        self.assertEqual(w.players[1].stock[3], 0)
        self.assertEqual(w.players[1].stock[1], 99)
        audit(w)

    def test_repair_ship_fishing_ship_siege_and_reject_infantry(self):
        w = self.make_world(stock=(500, 500, 500, 500), water_y=16)
        mod = Construction({})
        v = w.spawn(1, "villager", (12.5, 13.5))
        ram_id = w.spawn(1, "ram", (12.5, 12.0), hp=100)  # siege, 175 HP, (0,160,75,0)
        galley_id = w.spawn(1, "galley", (12.5, 16.5), hp=55)  # ship on shore, 110 HP, (0,90,30,0)
        fish_id = w.spawn(1, "fishing_ship", (14.5, 16.5), hp=30)  # water worker, 60 HP, (0,75,0,0)
        deep_ship = w.spawn(1, "galley", (12.5, 22.5), hp=55)  # out of shore reach
        knight_id = w.spawn(1, "knight", (11.5, 13.5), hp=50)
        enemy_b = w.spawn(2, "house", (15, 13), hp=200)

        # Reject non-repairable cavalry and enemy building.
        self.assertEqual(mod.command(w, w.units[v], Order(v, "repair", knight_id)), "not_repairable")
        self.assertEqual(mod.command(w, w.units[v], Order(v, "repair", enemy_b)), "unavailable")

        # Repair siege ram to full HP: missing 75/175 -> wood ceil(80*75/175)=35, gold ceil(37.5*75/175)=17.
        w0, g0 = w.players[1].stock[1], w.players[1].stock[2]
        self.assertEqual(mod.command(w, w.units[v], Order(v, "repair", ram_id)), "")
        for _ in range(250):
            step_world_with_construction(w, mod)
            if w.units[v].order.verb == "idle":
                break
        self.assertEqual(w.units[ram_id].hp, 175.0)
        self.assertEqual(w0 - w.players[1].stock[1], ceil(Fraction(80 * 75, 175)))
        self.assertEqual(g0 - w.players[1].stock[2], ceil(Fraction(75 * 75, 350)))

        # Repair shoreline galley: missing 55/110 = 50% -> wood ceil(22.5)=23, gold ceil(7.5)=8.
        w0, g0 = w.players[1].stock[1], w.players[1].stock[2]
        self.assertEqual(mod.command(w, w.units[v], Order(v, "repair", galley_id)), "")
        for _ in range(300):
            step_world_with_construction(w, mod)
            if w.units[v].order.verb == "idle":
                break
        self.assertEqual(w.units[galley_id].hp, 110.0)
        self.assertEqual(w0 - w.players[1].stock[1], 23)
        self.assertEqual(g0 - w.players[1].stock[2], 8)

        # Repair fishing_ship (group="worker", medium="water"): missing 30/60 = 50% -> wood ceil(18.75)=19.
        w0 = w.players[1].stock[1]
        self.assertEqual(mod.command(w, w.units[v], Order(v, "repair", fish_id)), "")
        for _ in range(300):
            step_world_with_construction(w, mod)
            if w.units[v].order.verb == "idle":
                break
        self.assertEqual(w.units[fish_id].hp, 60.0)
        self.assertEqual(w0 - w.players[1].stock[1], 19)

        # Deep-water ship cannot be reached by land villager: 0 HP healed, 0 cost spent.
        w0, g0 = w.players[1].stock[1], w.players[1].stock[2]
        self.assertEqual(mod.command(w, w.units[v], Order(v, "repair", deep_ship)), "")
        for _ in range(15):
            step_world_with_construction(w, mod)
        self.assertEqual(w.units[deep_ship].hp, 55.0)
        self.assertEqual((w.players[1].stock[1], w.players[1].stock[2]), (w0, g0))
        audit(w)

    def test_multi_worker_repair_faster_without_double_charging(self):
        w = self.make_world(stock=(0, 500, 0, 0))
        mod = Construction({})
        b_id = w.spawn(1, "barracks", (12.5, 8.5), hp=900)  # 300 HP missing -> ceil(87.5 * 0.25) = 22 wood
        va = w.spawn(1, "villager", (10.5, 8.5))
        vb = w.spawn(1, "villager", (14.5, 8.5))

        self.assertEqual(mod.command(w, w.units[va], Order(va, "repair", b_id)), "")
        self.assertEqual(mod.command(w, w.units[vb], Order(vb, "repair", b_id)), "")
        ticks = 0
        while w.units[b_id].hp < 1200:
            step_world_with_construction(w, mod)
            ticks += 1
        # 1st worker 3.125/tick + 2nd worker 1.5625/tick = 4.6875/tick -> 300 / 4.6875 = 64 ticks exact.
        self.assertEqual(ticks, 64)
        self.assertEqual(500 - w.players[1].stock[1], 22)
        # Second worker goes idle on next tick.
        step_world_with_construction(w, mod)
        self.assertEqual(w.units[va].order.verb, "idle")
        self.assertEqual(w.units[vb].order.verb, "idle")
        audit(w)

    # --- Build cancellation & scenario free-foundation protection ---

    def test_cancel_build_refunds_paid_by_remaining_work_without_fake_losses(self):
        w = self.make_world(stock=(0, 1000, 0, 500))
        mod = Construction({})
        v = w.spawn(1, "villager", (9.5, 8.5))
        # Town center: cost (0, 275, 0, 100), 150s * 4 Hz = 600 ticks.
        tc_id = self.place_foundation(w, mod, v, "town_center", (12, 9))
        self.assertEqual(w.players[1].stock, [0, 725, 0, 400])

        # Build for 150 ticks (450/600 = 75% remaining).
        for _ in range(150):
            step_world_with_construction(w, mod)
        self.assertEqual(w.units[tc_id].builders_needed, 450)

        self.assertEqual(mod.command(w, w.units[tc_id], Order(tc_id, "cancel_build")), "")
        # Refund: floor(275 * 450 / 600) = 206 wood, floor(100 * 450 / 600) = 75 stone.
        self.assertEqual(w.players[1].stock, [0, 931, 0, 475])
        self.assertNotIn(tc_id, w.units)
        self.assertEqual(w.units[v].order.verb, "idle")
        # Footprint tiles are freed on grid.
        self.assertTrue(all(w.grid.open(x, y, "land") for x, y in w.grid.footprint((12, 9), 4)))
        # Must NOT forge combat losses or death events!
        self.assertEqual(w.losses[1, "town_center"], 0)
        self.assertEqual(w.counts["death"], 0)
        self.assertEqual(w.counts["build_cancelled"], 1)
        self.assertEqual(w.players[1].housing, 0)
        audit(w)

    def test_cancel_build_uses_actual_registered_paid_and_rejects_unregistered_free_site(self):
        w = self.make_world(stock=(0, 500, 0, 0))
        mod = Construction({})
        v = w.spawn(1, "villager", (9.5, 8.5))

        # Scenario-preset free foundation (never paid, never registered).
        free_id = w.spawn(1, "castle", (13, 9), hp=1, foundation=True)
        self.assertEqual(mod.command(w, w.units[free_id], Order(free_id, "cancel_build")), "unregistered")
        self.assertIn(free_id, w.units)
        self.assertEqual(w.players[1].stock, [0, 500, 0, 0])
        self.assertEqual(w.players[1].totals.get("refund", [0, 0, 0, 0]), [0, 0, 0, 0])
        # Scenario-preset foundation is still buildable via contribute().
        self.assertEqual(mod.contribute(w, v, free_id), 1)

        # Custom discounted paid price (e.g. paid 100 wood instead of 175 wood for barracks).
        self.assertTrue(_pay(w.players[1], (0, 100, 0, 0)))
        disc_id = w.spawn(1, "barracks", (18.5, 8.5), hp=1, foundation=True)
        mod.register(w, disc_id, (0, 100, 0, 0))
        w.units[disc_id].builders_needed = 100  # 100 / 200 remaining -> 50 wood refund
        self.assertEqual(mod.command(w, w.units[disc_id], Order(disc_id, "cancel_build")), "")
        self.assertEqual(w.players[1].stock[1], 450)

        # Completed building cannot be cancel_build'd.
        done_id = w.spawn(1, "house", (6, 6))
        self.assertEqual(mod.command(w, w.units[done_id], Order(done_id, "cancel_build")), "already_finished")

        # Full refund at 0 progress, and 0 refund (floor) with 1 tick remaining on a small-cost house.
        full_id = self.place_foundation(w, mod, v, "house", (9, 5))
        wood_after_place = w.players[1].stock[1]
        self.assertEqual(mod.command(w, w.units[full_id], Order(full_id, "cancel_build")), "")
        self.assertEqual(w.players[1].stock[1], wood_after_place + 25)

        near_done = self.place_foundation(w, mod, v, "house", (9, 5))
        w.units[near_done].builders_needed = 1  # floor(25 * 1 / 100) = 0
        wood_before_cancel = w.players[1].stock[1]
        self.assertEqual(mod.command(w, w.units[near_done], Order(near_done, "cancel_build")), "")
        self.assertEqual(w.players[1].stock[1], wood_before_cancel)

        # Opt-in allow_unregistered_cancel removes free site with 0 refund and no combat loss.
        mod_allow = Construction({"allow_unregistered_cancel": True})
        self.assertEqual(mod_allow.command(w, w.units[free_id], Order(free_id, "cancel_build")), "")
        self.assertNotIn(free_id, w.units)
        self.assertEqual(w.players[1].stock[1], wood_before_cancel)
        self.assertEqual(w.losses[1, "castle"], 0)
        audit(w)

    def test_repair_under_active_fire_and_command_guard_rails(self):
        w = self.make_world(stock=(500, 500, 500, 500), water_y=16)
        mod = Construction({})
        b_id = w.spawn(1, "barracks", (12.5, 8.5), hp=1100)
        v = w.spawn(1, "villager", (10.5, 8.5))
        knight = w.spawn(1, "knight", (10.5, 10.5))
        fship = w.spawn(1, "fishing_ship", (12.5, 17.5))
        site_id = w.spawn(1, "house", (8, 8), hp=1, foundation=True)
        attacker = w.spawn(2, "militia", (14.5, 8.5))

        # Guard rails on command().
        self.assertEqual(mod.command(w, w.units[knight], Order(knight, "repair", b_id)), "not_builder")
        self.assertEqual(mod.command(w, w.units[fship], Order(fship, "repair", b_id)), "not_builder")
        self.assertEqual(mod.command(w, w.units[v], Order(v, "repair", site_id)), "unfinished")
        self.assertEqual(mod.command(w, w.units[site_id], Order(site_id, "cancel_job", 0)), "unfinished")
        self.assertEqual(mod.command(w, w.units[v], Order(v, "unknown_verb")), "unknown")
        self.assertEqual(mod.command(w, w.units[v], Order(knight, "repair", b_id)), "unavailable")

        # Repair while militia hits barracks, then kill attacker and finish repairing.
        wood0 = w.players[1].stock[1]
        self.assertEqual(mod.command(w, w.units[v], Order(v, "repair", b_id)), "")
        self.issue_ok(w, 2, Order(attacker, "attack", w.contact_id(2, b_id)))
        for _ in range(20):
            step_world_with_construction(w, mod)
        w.kill(w.units[attacker], 0)
        mod.on_death(w, attacker)

        damage_taken = sum(
            e["damage"] for e in w.events if e["event"] == "damage" and e["target"] == b_id
        )
        self.assertGreater(damage_taken, 0)

        for _ in range(100):
            step_world_with_construction(w, mod)
            if w.units[v].order.verb == "idle":
                break
        self.assertEqual(w.units[b_id].hp, 1200.0)
        total_repaired = 100 + damage_taken
        expected_wood = ceil(
            Fraction(175) * Fraction(1, 2) * Fraction(total_repaired).limit_denominator(1000) / Fraction(1200)
        )
        self.assertEqual(wood0 - w.players[1].stock[1], expected_wood)
        audit(w)

    def test_rally_assault_verb_option(self):
        w = self.make_world(stock=(500, 500, 500, 0))
        mod = Construction({"rally_verb": "assault"})
        w.spawn(1, "house", (4, 4))
        b_id = w.spawn(1, "barracks", (10.5, 8.5))
        self.assertEqual(mod.command(w, w.units[b_id], Order(b_id, "rally", point=(20.5, 8.5))), "")
        m_id = w.spawn(1, "militia", (12.5, 8.5))
        mod.trained(w, b_id, m_id)
        self.assertEqual(w.units[m_id].order, Order(m_id, "assault", point=(20.5, 8.5)))
        audit(w)

    # --- Queue cancellation at arbitrary 0-based index ---

    def test_cancel_job_zero_based_index_pop_and_spent_consistency(self):
        w = self.make_world(stock=(1000, 1000, 1000, 0), age=3)
        mod = Construction({})
        w.spawn(1, "house", (4, 4))  # +5 housing
        b_id = w.spawn(1, "barracks", (10.5, 8.5))
        barracks = w.units[b_id]

        # Queue 3 jobs: [0]=militia (60f,20g,1p), [1]=spearman (35f,25w,1p), [2]=pikes tech (160f,90g,0p)
        self.issue_ok(w, 1, Order(b_id, "train", item="militia"))
        self.issue_ok(w, 1, Order(b_id, "train", item="spearman"))
        self.issue_ok(w, 1, Order(b_id, "research", item="pikes"))
        self.assertEqual(w.players[1].reserved, 2)
        self.assertEqual(w.players[1].stock, [745, 975, 890, 0])

        # Advance 10 ticks so front militia job has made progress.
        for _ in range(10):
            step_world_with_construction(w, mod)
        front_ticks = barracks.queue[0].ticks
        self.assertLess(front_ticks, w.ticks(21))

        # Invalid indices rejected.
        self.assertEqual(mod.command(w, barracks, Order(b_id, "cancel_job", -1)), "invalid_index")
        self.assertEqual(mod.command(w, barracks, Order(b_id, "cancel_job", 3)), "invalid_index")
        self.assertEqual(mod.command(w, barracks, Order(b_id, "cancel_job", True)), "invalid_index")

        # Cancel middle job [1] (spearman): front job ticks untouched, reserved drops 2 -> 1, spent refunded.
        mid_spent = barracks.queue[1].spent
        self.assertEqual(mod.command(w, barracks, Order(b_id, "cancel_job", 1)), "")
        self.assertEqual([j.item for j in barracks.queue], ["militia", "pikes"])
        self.assertEqual(barracks.queue[0].ticks, front_ticks)
        self.assertEqual(w.players[1].reserved, 1)
        self.assertEqual(w.players[1].stock, [745 + mid_spent[0], 975 + mid_spent[1], 890 + mid_spent[2], 0])

        # Cancel tail job [1] (pikes tech): reserved stays 1, tech refunded and becomes researchable again.
        self.assertEqual(mod.command(w, barracks, Order(b_id, "cancel_job", 1)), "")
        self.assertEqual([j.item for j in barracks.queue], ["militia"])
        self.assertEqual(w.players[1].reserved, 1)
        self.assertEqual(w.players[1].stock, [940, 1000, 980, 0])

        # Cancel front job [0] (militia): queue empty, reserved == 0, full stock restored.
        self.assertEqual(mod.command(w, barracks, Order(b_id, "cancel_job", 0)), "")
        self.assertEqual(barracks.queue, [])
        self.assertEqual(w.players[1].reserved, 0)
        self.assertEqual(w.players[1].stock, [1000, 1000, 1000, 0])
        self.assertEqual(mod.command(w, barracks, Order(b_id, "cancel_job", 0)), "empty")
        audit(w)

    # --- Rally points (land & dock) and death cleanup ---

    def test_land_and_dock_rally_trained_clear_and_validation(self):
        w = self.make_world(stock=(2000, 2000, 2000, 0), water_y=16)
        mod = Construction({})
        w.spawn(1, "house", (4, 4))
        w.spawn(1, "house", (4, 7))
        barracks_id = w.spawn(1, "barracks", (10.5, 8.5))
        dock_id = w.spawn(1, "dock", (10.5, 17.5))
        house_id = w.spawn(1, "house", (7, 4))
        unfin_id = w.spawn(1, "stable", (15.5, 8.5), hp=1, foundation=True)

        # Validation: non-producer, unfinished, out-of-bounds, wrong terrain medium.
        self.assertEqual(mod.command(w, w.units[house_id], Order(house_id, "rally", point=(12, 12))), "not_producer")
        self.assertEqual(mod.command(w, w.units[unfin_id], Order(unfin_id, "rally", point=(12, 12))), "unfinished")
        self.assertEqual(mod.command(w, w.units[barracks_id], Order(barracks_id, "rally", point=(99, 99))), "invalid_destination")
        self.assertEqual(mod.command(w, w.units[barracks_id], Order(barracks_id, "rally", point=(15, 20))), "incompatible_terrain")
        self.assertEqual(mod.command(w, w.units[dock_id], Order(dock_id, "rally", point=(15, 10))), "incompatible_terrain")

        # Set valid land rally on barracks and water rally on dock.
        self.assertEqual(mod.command(w, w.units[barracks_id], Order(barracks_id, "rally", point=(20.5, 8.5))), "")
        self.assertEqual(mod.command(w, w.units[dock_id], Order(dock_id, "rally", point=(22.5, 19.5))), "")

        # Train land unit (militia) and water unit (galley); verify both move to their rally points.
        self.issue_ok(w, 1, Order(barracks_id, "train", item="militia"))
        self.issue_ok(w, 1, Order(dock_id, "train", item="galley"))
        for _ in range(260):
            step_world_with_construction(w, mod)

        militia = [u for u in w.units.values() if u.owner == 1 and u.kind == "militia"]
        galleys = [u for u in w.units.values() if u.owner == 1 and u.kind == "galley"]
        self.assertEqual(len(militia), 1)
        self.assertEqual(len(galleys), 1)
        self.assertAlmostEqual(militia[0].x, 20.5, places=1)
        self.assertAlmostEqual(militia[0].y, 8.5, places=1)
        self.assertAlmostEqual(galleys[0].x, 22.5, places=1)
        self.assertAlmostEqual(galleys[0].y, 19.5, places=1)

        # Clear rally point with point=None; next trained unit stays idle.
        self.assertEqual(mod.command(w, w.units[barracks_id], Order(barracks_id, "rally", point=None)), "")
        self.assertNotIn(str(barracks_id), mod.state()["rally"])
        self.issue_ok(w, 1, Order(barracks_id, "train", item="militia"))
        for _ in range(90):
            step_world_with_construction(w, mod)
        second = [u for u in w.units.values() if u.owner == 1 and u.kind == "militia" and u.id != militia[0].id][0]
        self.assertEqual(second.order.verb, "idle")
        self.assertLess(second.x, 15.0)
        audit(w)

    def test_on_death_cleans_sites_progress_repair_rally_and_idles_repairers(self):
        w = self.make_world(stock=(500, 500, 500, 500), water_y=16)
        mod = Construction({})
        v = w.spawn(1, "villager", (9.5, 8.5))
        site_id = self.place_foundation(w, mod, v, "house", (11, 9))
        step_world_with_construction(w, mod)
        b_id = w.spawn(1, "barracks", (16.5, 8.5), hp=900)
        v2 = w.spawn(1, "villager", (14.5, 8.5))
        self.assertEqual(mod.command(w, w.units[b_id], Order(b_id, "rally", point=(22.5, 8.5))), "")
        self.assertEqual(mod.command(w, w.units[v2], Order(v2, "repair", b_id)), "")
        step_world_with_construction(w, mod)

        st = mod.state()
        self.assertIn(str(site_id), st["sites"])
        self.assertIn(str(site_id), st["progress"])
        self.assertIn(str(b_id), st["repair"])
        self.assertIn(str(b_id), st["rally"])

        # Kill both structures and notify on_death (passing Unit after World.kill removes it).
        dead_site = w.units[site_id]
        w.kill(dead_site, 0)
        mod.on_death(w, dead_site)

        dead_b = w.units[b_id]
        w.kill(dead_b, 0)
        mod.on_death(w, dead_b)

        st_after = mod.state()
        self.assertEqual(st_after["sites"], {})
        self.assertEqual(st_after["progress"], {})
        self.assertEqual(st_after["repair"], {})
        self.assertEqual(st_after["rally"], {})
        self.assertEqual(w.units[v2].order.verb, "idle")
        audit(w)

    # --- Serialization & config validation ---

    def test_state_is_json_serializable_and_config_validated(self):
        mod = Construction({"extra_builder_rate": "1/3", "rally_verb": "assault"})
        st = mod.state()
        raw = json.dumps(st, sort_keys=True, allow_nan=False)
        self.assertEqual(json.loads(raw), st)
        self.assertEqual(len(digest(st)), 64)

        with self.assertRaises(ValueError):
            Construction("not-a-dict")
        with self.assertRaises(ValueError):
            Construction({"unknown_option": 1})
        with self.assertRaises(ValueError):
            Construction({"extra_builder_rate": 1.5})
        with self.assertRaises(ValueError):
            Construction({"rally_verb": "attack"})
        with self.assertRaises(ValueError):
            Construction({"repair_building_hp_per_s": 0})
        with self.assertRaises(ValueError):
            Construction({"allow_unregistered_cancel": 1})


if __name__ == "__main__":
    unittest.main()
