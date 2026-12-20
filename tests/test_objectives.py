"""End-to-end and unit tests for sim.objectives on real World ticks."""
from copy import deepcopy
from dataclasses import FrozenInstanceError
import json
import unittest

from sim import Grid, Order, Rules, Slot, World, combat, economy
from sim.objectives import OBJECTIVE_VERBS, Objectives, SCHEMA
from sim.rules import RESOURCES, digest


class ObjectiveWorld(World):
    """Test harness wiring Objectives into a real World without editing sim/world.py."""

    def __init__(self, grid, slots, objectives: Objectives, **kw):
        super().__init__(grid, slots, **kw)
        self.objectives = objectives
        self.last_winners: set[int] = set()

    def _install(self, owner, order):
        if order.verb in OBJECTIVE_VERBS:
            p = self.players[owner]
            u = self.units.get(order.actor)
            if not u or u.owner != owner or u.inside or p.defeated:
                return "unavailable"
            return self.objectives.command(self, u, order)
        return super()._install(owner, order)

    def kill(self, unit, source, reason="combat"):
        super().kill(unit, source, reason)
        self.objectives.on_death(self, unit, source)

    def step(self, intents=None):
        if self.outcome is not None:
            raise ValueError("cannot step a finished match")
        self._refresh()
        if intents:
            self.issue(intents)
        self.tick += 1
        for p in self.players.values():
            p.work_seen.clear()
        moves = {}
        committed = []
        for u in list(self.units.values()):
            if u.inside or u.builders_needed or self.players[u.owner].defeated:
                continue
            if u.order.verb in ("gather", "finish", "board"):
                economy.plan(self, u, moves)
            elif u.order.verb in OBJECTIVE_VERBS:
                self.objectives.plan(self, u, moves)
            elif u.order.verb != "idle":
                combat.plan(self, u, moves, committed)
        combat.move(self, moves)
        combat.release(self, committed)
        combat.resolve(self)
        economy.produce(self)
        self._dirty = True
        self.last_winners = self.objectives.finish(self)
        self._finish()


def audit_with_objectives(w: World):
    """Same conservation audit as economy.audit, adding objective_in."""
    for k, p in w.players.items():
        own = [v for v in w.units.values() if v.owner == k]
        reserved = sum(job.pop for u in own for job in u.queue)
        if p.reserved != reserved or p.pop != sum(w.spec(u).pop for u in own):
            raise AssertionError("population mismatch")
        if p.housing != sum(w.spec(u).housing for u in own if not u.builders_needed):
            raise AssertionError("housing mismatch")
        for i, kind in enumerate(RESOURCES):
            def metric(name):
                return p.totals.get(name, (0, 0, 0, 0))[i]
            held = sum(v.cargo for v in own if v.cargo_kind == kind)
            if metric("collected") != metric("delivered") + held + metric("lost"):
                raise AssertionError(f"unaccounted cargo for {k} {kind}")
            expected = (p.slot.stock[i] + metric("delivered") + metric("refund")
                        + metric("objective_in") - metric("spent"))
            if p.stock[i] < 0 or p.stock[i] != expected:
                raise AssertionError(f"unbalanced {kind} for {k}: {p.stock[i]} != {expected}")


class ObjectivesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = Rules.load()

    def test_2v1_ally_site_cocapture_and_relay_including_team_zero(self):
        cfg = {
            "schema": SCHEMA,
            "sites": [{"id": 1, "pos": [16.0, 12.0], "radius": 3.0, "capture_s": 1.0}],
            "site_rules": {"required": 1, "hold_s": 1.5, "contest_mode": "pause"},
        }
        # team=0 verifies falsy side=0 is never treated as neutral/None
        w = ObjectiveWorld(
            Grid.plain(32, 24),
            [Slot(1, team=0), Slot(2, team=0), Slot(3, team=2)],
            Objectives(cfg),
            rules=self.rules,
            hz=4,
        )
        u1 = w.spawn(1, "knight", (15.5, 12.0))
        u2 = w.spawn(2, "scout", (16.5, 12.0))
        w.spawn(3, "knight", (29.0, 12.0))

        # Both allies inside together: uncontested capture for 2 ticks (progress=2/4)
        for _ in range(2):
            w.step()
        st = w.objectives.state()["sites"][0]
        self.assertFalse(st["contested"])
        self.assertEqual(st["capturing_side"], 0)
        self.assertEqual(st["progress_ticks"], 2)
        self.assertIsNone(st["owner_side"])

        # Ally 1 leaves; Ally 2 stays and completes capture seamlessly in 2 more ticks
        w.issue({1: [Order(u1, "move", point=(4.0, 12.0))]})
        w.step()
        w.step()
        st = w.objectives.state()["sites"][0]
        self.assertEqual(st["owner_side"], 0)
        self.assertEqual(st["status"], "controlled")
        self.assertEqual(w.last_winners, set())

        # Hold for exact hold_s=1.5s = 6 ticks
        for i in range(5):
            w.step()
            self.assertEqual(w.last_winners, set(), f"won too early at hold tick {i + 1}")
        w.step()
        self.assertEqual(w.last_winners, {0})
        self.assertIsNone(w.outcome)
        economy.audit(w)

    def test_2v1_ally_combined_relic_storage_and_own_depository_rule(self):
        cfg = {
            "schema": SCHEMA,
            "relics": [
                {"id": 1, "pos": [8.0, 10.0]},
                {"id": 2, "pos": [22.0, 10.0]},
            ],
            "relic_rules": {
                "carriers": ["villager"],
                "depositories": ["town_center"],
                "required": 2,
                "hold_s": 1.0,
            },
        }
        w = ObjectiveWorld(
            Grid.plain(32, 20),
            [Slot(1, team=1), Slot(2, team=1), Slot(3, team=2)],
            Objectives(cfg),
            rules=self.rules,
            hz=4,
        )
        tc1 = w.spawn(1, "town_center", (4.0, 10.0))
        tc2 = w.spawn(2, "town_center", (26.0, 10.0))
        unfinished_tc1 = w.spawn(1, "town_center", (4.0, 16.0), hp=10, foundation=True)
        v1 = w.spawn(1, "villager", (7.5, 10.0))
        v2 = w.spawn(2, "villager", (22.5, 10.0))
        w.spawn(3, "knight", (15.0, 18.0))

        # Both allies pick up their nearby relics
        replies = w.issue({
            1: [Order(v1, "take_relic", 1)],
            2: [Order(v2, "take_relic", 2)],
        })
        self.assertEqual([r[2] for r in replies], ["", ""])
        w.step()
        self.assertEqual(w.objectives.observe(w, 1).own_carried, ((v1, 1),))
        self.assertEqual(w.objectives.observe(w, 2).own_carried, ((v2, 2),))

        # Cannot store in ally's depository or own unfinished foundation
        self.assertEqual(w.issue({1: [Order(v1, "store_relic", tc2)]})[0][2], "invalid_depository")
        self.assertEqual(w.issue({1: [Order(v1, "store_relic", unfinished_tc1)]})[0][2], "invalid_depository")
        # Carrying alone never advances relic timer
        for _ in range(6):
            w.step()
            self.assertEqual(w.last_winners, set())

        # Deliver to own completed depositories via real combat.travel
        self.assertEqual(w.issue({
            1: [Order(v1, "store_relic", tc1)],
            2: [Order(v2, "store_relic", tc2)],
        }), ((1, v1, ""), (2, v2, "")))
        stored_tick = None
        for _ in range(40):
            w.step()
            st = w.objectives.state()
            if all(r["state"] == "stored" for r in st["relics"]) and stored_tick is None:
                stored_tick = w.tick
            if w.last_winners:
                break
        self.assertIsNotNone(stored_tick)
        # Exact hold_s=1.0s (4 ticks) after storing the 2nd relic
        self.assertEqual(w.tick - stored_tick, 4)
        self.assertEqual(w.last_winners, {1})
        self.assertIsNone(w.outcome)

    def test_simultaneous_contested_pickup_order_independent_and_tie_modes(self):
        cfg = {
            "relics": [{"id": 1, "pos": [16.0, 10.0]}],
            "relic_rules": {"carriers": ["scout", "villager"], "depositories": ["town_center"]},
        }
        # Exact mirror distance: 0.5 tiles on each side of relic
        w1 = ObjectiveWorld(Grid.plain(32, 20), [Slot(1), Slot(2)], Objectives(cfg), rules=self.rules, seed=42)
        a1 = w1.spawn(1, "scout", (15.5, 10.0))
        b1 = w1.spawn(2, "scout", (16.5, 10.0))
        c1 = w1.spawn(2, "villager", (16.0, 10.5))
        w2 = w1.fork()

        intents = {
            1: [Order(a1, "take_relic", 1)],
            2: [Order(b1, "take_relic", 1), Order(c1, "take_relic", 1)],
        }
        w1.step(intents)
        w2.step(dict(reversed(list(intents.items()))))

        self.assertEqual(w1.checksum(), w2.checksum())
        self.assertEqual(w1.objectives.state(), w2.objectives.state())
        relic = w1.objectives.state()["relics"][0]
        self.assertEqual(relic["state"], "carried")
        # Exactly one carrier owns the relic; all others are idle and empty-handed
        winner_id = relic["carrier"]
        self.assertIn(winner_id, (a1, b1, c1))
        for uid in (a1, b1, c1):
            self.assertEqual(w1.units[uid].order.verb, "idle")
        total_carried = sum(len(w1.objectives.observe(w1, p).own_carried) for p in (1, 2))
        self.assertEqual(total_carried, 1)

        # Closer contender always wins regardless of unit id
        w_close = ObjectiveWorld(Grid.plain(32, 20), [Slot(1), Slot(2)], Objectives(cfg), rules=self.rules)
        far_u = w_close.spawn(1, "scout", (15.2, 10.0))
        near_u = w_close.spawn(2, "scout", (16.2, 10.0))
        w_close.step({1: [Order(far_u, "take_relic", 1)], 2: [Order(near_u, "take_relic", 1)]})
        self.assertEqual(w_close.objectives.state()["relics"][0]["carrier"], near_u)

        # Contest tie mode blocks equidistant enemy pickup until enemy moves away
        cfg_contest = deepcopy(cfg)
        cfg_contest["relic_rules"]["pickup_tie"] = "contest"
        wc = ObjectiveWorld(Grid.plain(32, 20), [Slot(1), Slot(2)], Objectives(cfg_contest), rules=self.rules)
        u1 = wc.spawn(1, "scout", (15.5, 10.0))
        u2 = wc.spawn(2, "scout", (16.5, 10.0))
        wc.step({1: [Order(u1, "take_relic", 1)], 2: [Order(u2, "take_relic", 1)]})
        self.assertEqual(wc.objectives.state()["relics"][0]["state"], "ground")
        wc.step({2: [Order(u2, "move", point=(25.0, 10.0))]})
        self.assertEqual(wc.objectives.state()["relics"][0]["carrier"], u1)

        # RNG tie mode is deterministic for a fixed seed
        cfg_rng = deepcopy(cfg)
        cfg_rng["relic_rules"]["pickup_tie"] = "rng"
        wr1 = ObjectiveWorld(Grid.plain(32, 20), [Slot(1), Slot(2)], Objectives(cfg_rng), rules=self.rules, seed=99)
        ru1 = wr1.spawn(1, "scout", (15.5, 10.0))
        ru2 = wr1.spawn(2, "scout", (16.5, 10.0))
        wr2 = wr1.fork()
        wr1.step({1: [Order(ru1, "take_relic", 1)], 2: [Order(ru2, "take_relic", 1)]})
        wr2.step({2: [Order(ru2, "take_relic", 1)], 1: [Order(ru1, "take_relic", 1)]})
        self.assertEqual(wr1.objectives.state(), wr2.objectives.state())

    def test_contested_site_pause_vs_reset_and_neutralize_flip(self):
        # 1) Pause mode: hold timer freezes during contest and resumes after clearing enemy
        cfg_pause = {
            "sites": [{"id": 1, "pos": [16.0, 10.0], "radius": 3.0, "capture_s": 0.5, "decap_s": 0.5}],
            "site_rules": {"required": 1, "hold_s": 1.5, "contest_mode": "pause", "loss_mode": "reset"},
        }
        wp = ObjectiveWorld(Grid.plain(32, 20), [Slot(1), Slot(2)], Objectives(cfg_pause), rules=self.rules, hz=4)
        k1 = wp.spawn(1, "knight", (15.5, 10.0))
        # Capture (2 ticks) + 3 hold ticks
        for _ in range(5):
            wp.step()
        self.assertEqual(wp.objectives.state()["timers"]["site_hold_ticks"]["-1"], 3)

        # Enemy enters with 1 hp -> contested, then killed in combat
        e2 = wp.spawn(2, "villager", (16.5, 10.0), hp=1)
        wp.step()
        st = wp.objectives.state()
        self.assertTrue(st["sites"][0]["contested"])
        self.assertEqual(st["sites"][0]["owner_side"], -1)
        self.assertEqual(st["timers"]["site_hold_ticks"]["-1"], 3)  # paused!
        # Defender kills intruder
        wp.issue({1: [Order(k1, "attack", wp.contact_id(1, e2))]})
        while e2 in wp.units:
            wp.step()
        # Resume from paused progress and hit 6 ticks
        while not wp.last_winners and wp.tick < 30:
            wp.step()
        self.assertEqual(wp.last_winners, {-1})
        self.assertIsNone(wp.outcome)

        # 2) Reset mode: contest resets both partial capture and hold timer
        cfg_reset = deepcopy(cfg_pause)
        cfg_reset["site_rules"]["contest_mode"] = "reset"
        wr = ObjectiveWorld(Grid.plain(32, 20), [Slot(1), Slot(2)], Objectives(cfg_reset), rules=self.rules, hz=4)
        rk1 = wr.spawn(1, "knight", (15.5, 10.0))
        wr.step()  # partial capture 1/2
        self.assertEqual(wr.objectives.state()["sites"][0]["progress_ticks"], 1)
        re2 = wr.spawn(2, "villager", (16.5, 10.0))
        wr.step()  # contested -> partial capture resets to 0
        self.assertEqual(wr.objectives.state()["sites"][0]["progress_ticks"], 0)
        wr.kill(wr.units[re2], 0)
        # Now capture (2 ticks) + hold 3 ticks
        for _ in range(5):
            wr.step()
        self.assertEqual(wr.objectives.state()["timers"]["site_hold_ticks"]["-1"], 3)
        # Contest again -> hold timer resets to 0
        re3 = wr.spawn(2, "villager", (16.5, 10.0))
        wr.step()
        self.assertEqual(wr.objectives.state()["timers"]["site_hold_ticks"]["-1"], 0)
        wr.kill(wr.units[re3], 0)

        # 3) Defender leaves -> enemy neutralizes over decap_s (2 ticks) then captures (2 ticks)
        wr.kill(wr.units[rk1], 0)
        e_cap = wr.spawn(2, "knight", (16.0, 10.0))
        wr.step()  # decap 2 -> 1 (still owned by -1, disrupted)
        self.assertEqual(wr.objectives.state()["sites"][0]["owner_side"], -1)
        self.assertEqual(wr.objectives.state()["sites"][0]["progress_ticks"], 1)
        wr.step()  # decap 1 -> 0 -> neutralized!
        self.assertIsNone(wr.objectives.state()["sites"][0]["owner_side"])
        wr.step()  # capture 0 -> 1 for -2
        self.assertEqual(wr.objectives.state()["sites"][0]["capturing_side"], -2)
        wr.step()  # capture 1 -> 2 -> owned by -2!
        self.assertEqual(wr.objectives.state()["sites"][0]["owner_side"], -2)
        self.assertIn(e_cap, wr.units)

    def test_depository_destruction_drops_all_relics_and_resets_timer(self):
        cfg = {
            "relics": [{"id": 1, "pos": [8.0, 10.0]}, {"id": 2, "pos": [8.5, 11.0]}],
            "relic_rules": {
                "carriers": ["villager"],
                "depositories": ["house"],
                "required": 2,
                "hold_s": 2.0,
                "loss_mode": "reset",
            },
        }
        w = ObjectiveWorld(Grid.plain(32, 20), [Slot(1), Slot(2)], Objectives(cfg), rules=self.rules, hz=4)
        vault1 = w.spawn(1, "house", (6.0, 10.0), hp=15)
        vault2 = w.spawn(2, "house", (24.0, 10.0))
        v1a = w.spawn(1, "villager", (8.0, 10.0))
        v1b = w.spawn(1, "villager", (8.5, 11.0))
        w.step({1: [Order(v1a, "take_relic", 1), Order(v1b, "take_relic", 2)]})
        w.issue({1: [Order(v1a, "store_relic", vault1), Order(v1b, "store_relic", vault1)]})
        for _ in range(25):
            w.step()
            if all(r["state"] == "stored" for r in w.objectives.state()["relics"]):
                break
        self.assertTrue(all(r["state"] == "stored" for r in w.objectives.state()["relics"]))
        # Hold for 3 ticks (out of 8)
        for _ in range(3):
            w.step()
        self.assertEqual(w.objectives.state()["timers"]["relic_hold_ticks"]["-1"], 3)

        # Enemy knight destroys the depository in real combat
        raider = w.spawn(2, "knight", (8.0, 10.0))
        w.issue({2: [Order(raider, "attack", w.contact_id(2, vault1))]})
        while vault1 in w.units:
            w.step()

        # Both relics dropped on open land and timer reset to 0
        st = w.objectives.state()
        for r in st["relics"]:
            self.assertEqual(r["state"], "ground")
            self.assertEqual(r["depository"], 0)
            self.assertEqual(r["owner"], 0)
            self.assertTrue(w.grid.allows(tuple(r["pos"]), "land"))
        self.assertEqual(st["timers"]["relic_hold_ticks"]["-1"], 0)

        # Enemy villager can now pick up dropped relic 1 and deliver to vault2
        v2 = w.spawn(2, "villager", (11.0, 10.0))
        self.assertEqual(w.issue({2: [Order(v2, "take_relic", 1)]})[0][2], "")
        for _ in range(40):
            w.step()
            if w.objectives.state()["relics"][0]["carrier"] == v2:
                break
        self.assertEqual(w.objectives.state()["relics"][0]["carrier"], v2)
        self.assertEqual(w.issue({2: [Order(v2, "store_relic", vault2)]})[0][2], "")
        for _ in range(100):
            w.step()
            if w.objectives.state()["relics"][0]["state"] == "stored":
                break
        self.assertEqual(w.objectives.state()["relics"][0]["depository"], vault2)

    def test_carrier_death_drop_relic_and_sinking_transport(self):
        cfg = {
            "relics": [{"id": 1, "pos": [10.0, 10.0]}],
            "relic_rules": {"carriers": ["villager"], "depositories": ["town_center"]},
        }
        w = ObjectiveWorld(Grid.plain(32, 20), [Slot(1), Slot(2)], Objectives(cfg), rules=self.rules, hz=4)
        v1 = w.spawn(1, "villager", (10.0, 10.0), hp=8)
        w.step({1: [Order(v1, "take_relic", 1)]})
        self.assertEqual(w.objectives.state()["relics"][0]["carrier"], v1)

        # Drop at a chosen point via real movement, then pick up again
        self.assertEqual(w.issue({1: [Order(v1, "drop_relic", point=(12.0, 10.0))]})[0][2], "")
        for _ in range(20):
            w.step()
            if w.objectives.state()["relics"][0]["state"] == "ground":
                break
        self.assertEqual(w.objectives.state()["relics"][0]["state"], "ground")
        self.assertAlmostEqual(w.objectives.state()["relics"][0]["pos"][0], 12.0, places=5)

        # Pick up again and get killed by enemy knight in real combat
        w.step({1: [Order(v1, "take_relic", 1)]})
        self.assertEqual(w.objectives.state()["relics"][0]["carrier"], v1)
        killer = w.spawn(2, "knight", (13.0, 10.0))
        w.issue({2: [Order(killer, "attack", w.contact_id(2, v1))]})
        while v1 in w.units:
            w.step()
        r = w.objectives.state()["relics"][0]
        self.assertEqual(r["state"], "ground")
        self.assertEqual(r["carrier"], 0)
        self.assertTrue(w.grid.allows(tuple(r["pos"]), "land"))

        # Carrier aboard a sinking transport over water drops relic onto nearest open land
        w_sea = ObjectiveWorld(
            Grid.plain(24, 16, water_y=8),
            [Slot(1), Slot(2)],
            Objectives({"relics": [{"id": 1, "pos": [10.5, 7.5]}],
                        "relic_rules": {"carriers": ["villager"], "depositories": ["town_center"]}}),
            rules=self.rules,
        )
        v = w_sea.spawn(1, "villager", (10.5, 7.5))
        ship = w_sea.spawn(1, "transport", (10.5, 8.5), hp=1)
        w_sea.step({1: [Order(v, "take_relic", 1)]})
        w_sea.step({1: [Order(v, "board", ship)]})
        self.assertEqual(w_sea.units[v].inside, ship)
        w_sea.step({1: [Order(ship, "move", point=(10.5, 13.5))]})
        w_sea.kill(w_sea.units[ship], 0)
        self.assertNotIn(v, w_sea.units)
        r_sea = w_sea.objectives.state()["relics"][0]
        self.assertEqual(r_sea["state"], "ground")
        self.assertTrue(w_sea.grid.allows(tuple(r_sea["pos"]), "land"))

    def test_real_movement_and_wall_blocking_before_scoring(self):
        # Vertical impassable wall at x=12 with a gap only at y=14
        rows = []
        for y in range(20):
            row = list("." * 28)
            if y != 14:
                row[12] = "#"
            rows.append("".join(row))
        cfg = {
            "relics": [{"id": 1, "pos": [15.5, 6.5]}],
            "relic_rules": {
                "carriers": ["scout"],
                "depositories": ["town_center"],
                "required": 1,
                "hold_s": 0.0,
            },
        }
        # First test completely sealed wall: cannot reach relic
        sealed = [row[:12] + "#" + row[13:] for row in rows]
        w_sealed = ObjectiveWorld(Grid(sealed), [Slot(1), Slot(2)], Objectives(cfg), rules=self.rules)
        s0 = w_sealed.spawn(1, "scout", (9.5, 6.5))
        w_sealed.spawn(1, "town_center", (4.0, 6.0))
        # Scout can see relic at distance 6 <= sight 9
        self.assertEqual(w_sealed.issue({1: [Order(s0, "take_relic", 1)]})[0][2], "")
        for _ in range(30):
            w_sealed.step()
        self.assertEqual(w_sealed.objectives.state()["relics"][0]["state"], "ground")
        self.assertEqual(w_sealed.last_winners, set())

        # Now with gap at y=14: scout must route around via combat.travel, pick up, return, and store
        w = ObjectiveWorld(Grid(rows), [Slot(1), Slot(2)], Objectives(cfg), rules=self.rules)
        tc = w.spawn(1, "town_center", (4.0, 6.0))
        scout = w.spawn(1, "scout", (9.5, 6.5))
        self.assertEqual(w.issue({1: [Order(scout, "take_relic", 1)]})[0][2], "")
        for _ in range(120):
            w.step()
            if w.objectives.state()["relics"][0]["carrier"] == scout:
                break
        self.assertEqual(w.objectives.state()["relics"][0]["carrier"], scout)
        self.assertGreater(w.tick, 20)  # real travel time around wall
        self.assertEqual(w.last_winners, set())

        self.assertEqual(w.issue({1: [Order(scout, "store_relic", tc)]})[0][2], "")
        for _ in range(160):
            w.step()
            if w.last_winners:
                break
        self.assertEqual(w.objectives.state()["relics"][0]["state"], "stored")
        self.assertEqual(w.last_winners, {-1})

    def test_fog_of_war_no_leaks_and_stale_relic_memory(self):
        cfg = {
            "sites": [{"id": 1, "pos": [38.0, 12.0], "radius": 3.0, "capture_s": 0.5}],
            "site_rules": {"required": 1, "hold_s": 2.0},
            "relics": [
                {"id": 1, "pos": [14.0, 12.0]},
                {"id": 2, "pos": [36.0, 12.0]},
            ],
            "relic_rules": {"carriers": ["villager", "scout"], "depositories": ["town_center"]},
        }
        a = ObjectiveWorld(Grid.plain(48, 24), [Slot(1), Slot(2)], Objectives(cfg), rules=self.rules)
        s1 = a.spawn(1, "villager", (5.0, 12.0))   # sight 5 -> sees x<=10 only
        a.spawn(2, "town_center", (42.0, 12.0))
        b = a.fork()

        # In world B, enemy captures unseen site, picks up unseen relic 2, and stores it!
        tc2 = next(u.id for u in b.units.values() if u.owner == 2)
        e_cap = b.spawn(2, "scout", (38.0, 10.5))
        e_carry = b.spawn(2, "villager", (36.0, 12.0))
        b.step({2: [Order(e_carry, "take_relic", 2)]})
        a.step()
        self.assertEqual(b.objectives.state()["relics"][1]["carrier"], e_carry)
        b.issue({2: [Order(e_carry, "store_relic", tc2)]})
        for _ in range(30):
            a.step()
            b.step()
            obs_a = a.objectives.observe(a, 1)
            obs_b = b.objectives.observe(b, 1)
            self.assertEqual(obs_a, obs_b)
            self.assertEqual(obs_a.relics, ())
            self.assertFalse(obs_a.sites[0].visible)
            self.assertEqual(obs_a.sites[0].status, "unknown")
        self.assertEqual(b.objectives.state()["sites"][0]["owner_side"], -2)
        self.assertEqual(b.objectives.state()["relics"][1]["state"], "stored")
        self.assertIn(e_cap, b.units)

        # Read-only immutability on ObjectiveView and nested views
        view = a.objectives.observe(a, 1)
        with self.assertRaises(FrozenInstanceError):
            view.tick = 999
        with self.assertRaises(FrozenInstanceError):
            view.sites[0].contested = True

        # Unseen relic cannot be probed via command() (same reason as non-existent relic)
        self.assertEqual(a.issue({1: [Order(s1, "take_relic", 2)]})[0][2], "unknown_relic")
        self.assertEqual(a.issue({1: [Order(s1, "take_relic", 999)]})[0][2], "unknown_relic")

        # Stale ground relic memory: see relic 1, walk away, enemy steals it in fog ->
        # Player 1 walks identically toward stale spot until re-scouting it empty!
        c = ObjectiveWorld(Grid.plain(48, 24), [Slot(1), Slot(2)], Objectives(cfg), rules=self.rules)
        v1 = c.spawn(1, "villager", (11.0, 12.0))  # sight 5 -> sees relic 1 at (14, 12)
        c.step()
        self.assertEqual([r.id for r in c.objectives.observe(c, 1).relics], [1])
        # Walk away out of sight of (14, 12)
        c.issue({1: [Order(v1, "move", point=(4.0, 12.0))]})
        while c.units[v1].x > 5.0:
            c.step()
        self.assertEqual([r.id for r in c.objectives.observe(c, 1).relic_memory], [1])

        d = c.fork()
        # In world D, unseen enemy steals relic 1 and runs far away
        thief = d.spawn(2, "scout", (14.0, 12.0))
        d.step({2: [Order(thief, "take_relic", 1)]})
        c.step()
        d.issue({2: [Order(thief, "move", point=(45.0, 12.0))]})

        # Both issue take_relic(1) using stale memory; steps must match while (14, 12) is unseen
        self.assertEqual(c.issue({1: [Order(v1, "take_relic", 1)]})[0][2], "")
        self.assertEqual(d.issue({1: [Order(v1, "take_relic", 1)]})[0][2], "")
        for _ in range(10):
            c.step()
            d.step()
            self.assertEqual(c.units[v1].pos, d.units[v1].pos)
            self.assertEqual(c.objectives.observe(c, 1), d.objectives.observe(d, 1))
        # Continue until v1 sees (14, 12): in C picks it up; in D clears memory and goes idle
        for _ in range(60):
            c.step()
            d.step()
        self.assertEqual(c.objectives.state()["relics"][0]["carrier"], v1)
        self.assertEqual(d.units[v1].order.verb, "idle")
        self.assertEqual(d.objectives.observe(d, 1).relic_memory, ())

        # Visible foreign carrier and depository expose seat-local handles, never raw IDs
        e = ObjectiveWorld(Grid.plain(48, 24), [Slot(1), Slot(2)], Objectives(cfg), rules=self.rules)
        e.spawn(1, "scout", (10.0, 12.0))
        e.spawn(2, "villager", (45.0, 20.0))  # hidden prefix unit so raw IDs differ from handles
        foreign = e.spawn(2, "villager", (14.0, 12.0))
        dep = e.spawn(2, "town_center", (15.0, 15.0))
        e.step({2: [Order(foreign, "take_relic", 1)]})
        obs1 = e.objectives.observe(e, 1)
        self.assertEqual(len(obs1.relics), 1)
        self.assertEqual(obs1.relics[0].state, "carried")
        self.assertNotEqual(obs1.relics[0].carrier, foreign)
        self.assertEqual(obs1.relics[0].carrier, e.contact_id(1, foreign))
        # Store into visible enemy depository -> depository handle is also seat-local
        e.issue({2: [Order(foreign, "store_relic", dep)]})
        for _ in range(30):
            e.step()
            if e.objectives.state()["relics"][0]["state"] == "stored":
                break
        obs1 = e.objectives.observe(e, 1)
        self.assertEqual(obs1.relics[0].state, "stored")
        self.assertNotEqual(obs1.relics[0].depository, dep)
        self.assertEqual(obs1.relics[0].depository, e.contact_id(1, dep))

        # Boarded carrier hides relic from enemy sight while remaining visible to own seat
        w_ship = ObjectiveWorld(
            Grid.plain(24, 16, water_y=8),
            [Slot(1), Slot(2)],
            Objectives({"relics": [{"id": 1, "pos": [10.5, 7.5]}],
                        "relic_rules": {"carriers": ["villager"], "depositories": ["town_center"]}}),
            rules=self.rules,
        )
        v_own = w_ship.spawn(1, "villager", (10.5, 7.5))
        ship = w_ship.spawn(1, "transport", (10.5, 8.5))
        w_ship.spawn(2, "scout", (10.5, 5.5))  # can see both shore and transport
        w_ship.step({1: [Order(v_own, "take_relic", 1)]})
        self.assertEqual(len(w_ship.objectives.observe(w_ship, 2).relics), 1)
        w_ship.step({1: [Order(v_own, "board", ship)]})
        self.assertEqual(w_ship.units[v_own].inside, ship)
        self.assertEqual(w_ship.objectives.observe(w_ship, 1).own_carried, ((v_own, 1),))
        self.assertEqual(w_ship.objectives.observe(w_ship, 2).relics, ())
        self.assertEqual(w_ship.objectives.observe(w_ship, 2).relic_memory, ())

        # Own carrier dying records ground drop memory for owner, not for unseen third seat
        w_drop = ObjectiveWorld(
            Grid.plain(48, 24),
            [Slot(1), Slot(2), Slot(3)],
            Objectives({"relics": [{"id": 1, "pos": [20.0, 10.0]}],
                        "relic_rules": {"carriers": ["villager"], "depositories": ["house"]}}),
            rules=self.rules,
        )
        v_far = w_drop.spawn(1, "villager", (20.0, 10.0), hp=5)
        w_drop.spawn(1, "villager", (2.0, 10.0))  # far away, cannot see (20, 10)
        w_drop.spawn(3, "villager", (45.0, 10.0))  # third seat far away
        k_enemy = w_drop.spawn(2, "knight", (21.0, 10.0))
        w_drop.step({1: [Order(v_far, "take_relic", 1)]})
        w_drop.issue({2: [Order(k_enemy, "attack", w_drop.contact_id(2, v_far))]})
        while v_far in w_drop.units:
            w_drop.step()
        obs_owner = w_drop.objectives.observe(w_drop, 1)
        self.assertEqual(obs_owner.own_carried, ())
        self.assertEqual(len(obs_owner.relic_memory), 1)
        self.assertEqual(obs_owner.relic_memory[0].state, "ground")
        obs_third = w_drop.objectives.observe(w_drop, 3)
        self.assertEqual(obs_third.relics, ())
        self.assertEqual(obs_third.relic_memory, ())

    def test_same_tick_simultaneous_victory_sites_and_mixed_objectives(self):
        # Case A: Two sides reach site victory on exact same tick
        cfg_sites = {
            "sites": [
                {"id": 1, "pos": [6.0, 10.0], "radius": 2.0, "capture_s": 0.5},
                {"id": 2, "pos": [26.0, 10.0], "radius": 2.0, "capture_s": 0.5},
            ],
            "site_rules": {"required": 1, "hold_s": 1.0},
        }
        w = ObjectiveWorld(Grid.plain(32, 20), [Slot(1), Slot(2)], Objectives(cfg_sites), rules=self.rules, hz=4)
        w.spawn(1, "knight", (6.0, 10.0))
        w.spawn(2, "knight", (26.0, 10.0))
        for _ in range(5):
            w.step()
            self.assertEqual(w.last_winners, set())
        w.step()
        self.assertEqual(w.last_winners, {-1, -2})
        self.assertIsNone(w.outcome)

        # Case B: Side 1 wins via site hold on the exact same tick Side 2 wins via relic hold
        cfg_mixed = {
            "sites": [{"id": 1, "pos": [6.0, 10.0], "radius": 2.0, "capture_s": 0.5}],
            "site_rules": {"required": 1, "hold_s": 1.0},
            "relics": [{"id": 1, "pos": [23.5, 10.0]}],
            "relic_rules": {
                "carriers": ["villager"],
                "depositories": ["house"],
                "required": 1,
                "hold_s": 1.0,
            },
        }
        wm = ObjectiveWorld(Grid.plain(32, 20), [Slot(1), Slot(2)], Objectives(cfg_mixed), rules=self.rules, hz=4)
        wm.spawn(1, "knight", (6.0, 10.0))
        h2 = wm.spawn(2, "house", (25.0, 10.0))
        v2 = wm.spawn(2, "villager", (23.5, 10.0))
        # Tick 1: side -1 captures 1/2; side -2 picks up relic
        wm.step({2: [Order(v2, "take_relic", 1)]})
        # Tick 2: side -1 completes capture (2/2); side -2 stores relic (adjacent to house)
        wm.step({2: [Order(v2, "store_relic", h2)]})
        self.assertEqual(wm.objectives.state()["sites"][0]["owner_side"], -1)
        self.assertEqual(wm.objectives.state()["relics"][0]["state"], "stored")
        # Ticks 3..5: hold ticks 1, 2, 3 -> neither won yet
        for _ in range(3):
            wm.step()
            self.assertEqual(wm.last_winners, set())
        # Tick 6: both reach hold tick 4 simultaneously!
        wm.step()
        self.assertEqual(wm.last_winners, {-1, -2})
        self.assertIsNone(wm.outcome)

    def test_multi_world_snapshots_fork_and_json_roundtrip(self):
        cfg = {
            "sites": [{"id": 1, "pos": [16.0, 10.0], "radius": 3.0, "capture_s": 1.0,
                       "income": {"gold": 1.0}}],
            "site_rules": {"required": 1, "hold_s": 2.0},
            "relics": [{"id": 1, "pos": [10.0, 10.0]}],
            "relic_rules": {
                "carriers": ["villager"],
                "depositories": ["house"],
                "required": 1,
                "hold_s": 2.0,
                "income": [0, 0, 0.5, 0],
            },
        }
        cfg_orig = deepcopy(cfg)
        obj_a = Objectives(cfg)
        obj_b = Objectives(cfg)
        # Mutating caller config after construction must not affect instances
        cfg["sites"][0]["pos"][0] = 999.0
        cfg["relic_rules"]["carriers"].append("knight")
        self.assertEqual(obj_a.state()["config"]["sites"][0]["pos"], [16.0, 10.0])
        self.assertEqual(obj_b.state()["config"]["relic_rules"]["carriers"], ["villager"])

        # Two independent worlds + mid-match snapshot/fork
        wa = ObjectiveWorld(Grid.plain(32, 20), [Slot(1), Slot(2)], obj_a, rules=self.rules, seed=7)
        wb = ObjectiveWorld(Grid.plain(32, 20), [Slot(1), Slot(2)], obj_b, rules=self.rules, seed=7)
        h1 = wa.spawn(1, "house", (6.0, 10.0))
        v1 = wa.spawn(1, "villager", (10.0, 10.0))
        wa.spawn(1, "knight", (16.0, 10.0))
        wb.spawn(2, "knight", (16.0, 10.0))

        wa.step({1: [Order(v1, "take_relic", 1)]})
        wa.step({1: [Order(v1, "store_relic", h1)]})
        for _ in range(6):
            wa.step()
            wb.step()
        # Independent worlds never interfere
        self.assertEqual(wa.objectives.state()["sites"][0]["owner_side"], -1)
        self.assertEqual(wb.objectives.state()["sites"][0]["owner_side"], -2)

        # Snapshot mid-match, mutate returned state dict to verify defensive copy
        snap = wa.snapshot()
        snap_state = snap.objectives.state()
        snap_digest = digest(snap_state)
        raw_json = json.dumps(snap_state, sort_keys=True, allow_nan=False)
        snap_state["sites"][0]["owner_side"] = 999
        self.assertEqual(digest(snap.objectives.state()), snap_digest)

        # Branch 1: identical replay matches original
        branch1 = wa.fork(snap)
        # Branch 2: restored from pure JSON roundtrip
        branch2 = wa.fork(snap)
        branch2.objectives = Objectives.from_state(json.loads(raw_json))
        # Branch 3: divergent action (destroy carrier)
        branch3 = wa.fork(snap)
        branch3.kill(branch3.units[v1], 0)

        for _ in range(25):
            wa.step()
            branch1.step()
            branch2.step()
            branch3.step()

        self.assertEqual(wa.checksum(), branch1.checksum())
        self.assertEqual(wa.objectives.state(), branch1.objectives.state())
        self.assertEqual(wa.checksum(), branch2.checksum())
        self.assertEqual(wa.objectives.state(), branch2.objectives.state())
        self.assertNotEqual(wa.objectives.state(), branch3.objectives.state())
        # Snapshot itself stayed untouched
        self.assertEqual(digest(snap.objectives.state()), snap_digest)
        self.assertEqual(cfg_orig["sites"][0]["pos"], [16.0, 10.0])

    def test_passive_income_logs_objective_in_and_default_is_zero(self):
        # Default: no passive income, economy.audit passes unmodified
        cfg_default = {
            "sites": [{"id": 1, "pos": [10.0, 10.0], "radius": 2.0, "capture_s": 0.0}],
            "relics": [{"id": 1, "pos": [14.0, 10.0]}],
            "relic_rules": {"carriers": ["villager"], "depositories": ["house"]},
        }
        w0 = ObjectiveWorld(Grid.plain(24, 20), [Slot(1), Slot(2)], Objectives(cfg_default), rules=self.rules)
        h0 = w0.spawn(1, "house", (16.0, 10.0))
        v0 = w0.spawn(1, "villager", (14.0, 10.0))
        w0.spawn(1, "knight", (10.0, 10.0))
        w0.step({1: [Order(v0, "take_relic", 1)]})
        w0.step({1: [Order(v0, "store_relic", h0)]})
        for _ in range(12):
            w0.step()
        self.assertNotIn("objective_in", w0.players[1].totals)
        self.assertEqual(w0.players[1].stock, [0, 0, 0, 0])
        economy.audit(w0)

        # Configured passive income: 1.0 gold/s from site + 0.5 gold/s from stored relic
        cfg_inc = {
            "sites": [{"id": 1, "pos": [10.0, 10.0], "radius": 2.0, "capture_s": 0.0,
                       "income": {"gold": 1.0}}],
            "relics": [{"id": 1, "pos": [14.0, 10.0]}],
            "relic_rules": {
                "carriers": ["villager"],
                "depositories": ["house"],
                "income": [0, 0, 0.5, 0],
            },
        }
        w1 = ObjectiveWorld(Grid.plain(24, 20), [Slot(1), Slot(2)], Objectives(cfg_inc), rules=self.rules, hz=4)
        h1 = w1.spawn(1, "house", (16.0, 10.0))
        v1 = w1.spawn(1, "villager", (14.0, 10.0))
        w1.spawn(1, "knight", (10.0, 10.0))
        # Tick 1: site captured instantly (1 tick of 1.0/s -> 0.25g), v1 takes relic
        w1.step({1: [Order(v1, "take_relic", 1)]})
        # Tick 2: site 2nd tick (0.50g), v1 stores relic
        w1.step({1: [Order(v1, "store_relic", h1)]})
        # Ticks 3..10 (8 ticks = 2.0s): site earns 2.0g + 0.5g earlier = 2.5g; relic earns 1.0g -> total 3g
        for _ in range(8):
            w1.step()
        self.assertEqual(w1.players[1].stock, [0, 0, 3, 0])
        self.assertEqual(w1.players[1].totals["objective_in"], [0, 0, 3, 0])
        audit_with_objectives(w1)

    def test_direct_standalone_api_on_plain_world(self):
        cfg = {
            "relics": [{"id": 5, "pos": [8.0, 8.0]}],
            "relic_rules": {
                "carriers": ["villager"],
                "depositories": ["town_center"],
                "capacity": 1,
                "required": 1,
                "hold_s": 0.0,
            },
        }
        obj = Objectives(cfg)
        w = World(Grid.plain(20, 16), [Slot(1), Slot(2)], rules=self.rules)
        tc = w.spawn(1, "town_center", (4.0, 8.0))
        v = w.spawn(1, "villager", (8.0, 8.0))
        # Direct command / plan / combat.move / finish on unmodified World
        self.assertEqual(obj.command(w, w.units[v], Order(v, "take_relic", 5)), "")
        moves = {}
        obj.plan(w, w.units[v], moves)
        combat.move(w, moves)
        w.tick += 1
        self.assertEqual(obj.finish(w), set())
        self.assertEqual(obj.observe(w, 1).own_carried, ((v, 5),))

        # Already carrying rejects second take_relic; non-carrier rejected
        self.assertEqual(obj.command(w, w.units[v], Order(v, "take_relic", 5)), "already_carrying")
        k = w.spawn(1, "knight", (8.0, 9.0))
        self.assertEqual(obj.command(w, w.units[k], Order(k, "take_relic", 5)), "not_a_carrier")
        self.assertEqual(obj.command(w, w.units[k], Order(k, "drop_relic")), "no_relic")
        self.assertEqual(obj.command(w, w.units[k], Order(k, "store_relic", tc)), "no_relic")
        self.assertEqual(obj.command(w, w.units[v], Order(v, "bogus")), "unknown")

        # Store via direct plan + combat.move + finish
        self.assertEqual(obj.command(w, w.units[v], Order(v, "store_relic", tc)), "")
        winners = set()
        for _ in range(30):
            moves = {}
            obj.plan(w, w.units[v], moves)
            combat.move(w, moves)
            w.tick += 1
            winners = obj.finish(w)
            if winners:
                break
        self.assertEqual(winners, {-1})
        self.assertIsNone(w.outcome)

        # Direct on_death drops stored relic (and is idempotent if called again)
        dep = w.units[tc]
        w.kill(dep, 0)
        obj.on_death(w, dep)
        obj.on_death(w, dep)
        self.assertEqual(obj.state()["relics"][0]["state"], "ground")

    def test_depository_capacity_drop_in_place_and_koth_options(self):
        # Depository capacity = 1: simultaneous store admits one and leaves second carrying
        cfg_cap = {
            "relics": [{"id": 1, "pos": [7.5, 10.0]}, {"id": 2, "pos": [7.5, 11.0]}],
            "relic_rules": {
                "carriers": ["villager"],
                "depositories": ["house"],
                "capacity": 1,
                "required": 1,
                "hold_s": 1.0,
                "loss_mode": "pause",
            },
        }
        w = ObjectiveWorld(Grid.plain(24, 20), [Slot(1), Slot(2)], Objectives(cfg_cap), rules=self.rules, hz=4)
        h = w.spawn(1, "house", (9.0, 10.0))
        v1 = w.spawn(1, "villager", (7.5, 10.0))
        v2 = w.spawn(1, "villager", (7.5, 11.0))
        w.step({1: [Order(v1, "take_relic", 1), Order(v2, "take_relic", 2)]})
        self.assertEqual(
            w.issue({1: [Order(v1, "store_relic", h), Order(v2, "store_relic", h)]}),
            ((1, v1, ""), (1, v2, "")),
        )
        w.step()
        states = {r["id"]: r["state"] for r in w.objectives.state()["relics"]}
        self.assertEqual(sorted(states.values()), ["carried", "stored"])
        # Now depository is full -> subsequent store_relic rejected immediately
        still_carrying = v2 if states[2] == "carried" else v1
        self.assertEqual(w.issue({1: [Order(still_carrying, "store_relic", h)]})[0][2], "depository_full")
        # In-place drop_relic (point=None) drops immediately on next tick
        self.assertEqual(w.issue({1: [Order(still_carrying, "drop_relic")]})[0][2], "")
        w.step()
        self.assertEqual(w.objectives.observe(w, 1).own_carried, ())

        # KOTH require_presence + unit_kinds filter + loss_mode="pause"
        cfg_koth = {
            "sites": [{"id": 1, "pos": [10.0, 10.0], "radius": 2.5, "capture_s": 0.0}],
            "site_rules": {
                "required": 1,
                "hold_s": 1.0,
                "require_presence": True,
                "loss_mode": "pause",
                "unit_kinds": ["knight"],
            },
        }
        wk = ObjectiveWorld(Grid.plain(24, 20), [Slot(1), Slot(2)], Objectives(cfg_koth), rules=self.rules, hz=4)
        # Villager cannot capture when unit_kinds=["knight"]
        wk.spawn(1, "villager", (10.0, 10.0))
        wk.step()
        self.assertIsNone(wk.objectives.state()["sites"][0]["owner_side"])
        k = wk.spawn(1, "knight", (10.0, 10.0))
        wk.step()
        wk.step()
        self.assertEqual(wk.objectives.state()["timers"]["site_hold_ticks"]["-1"], 2)
        # Knight leaves: require_presence pauses timer at 2 (loss_mode="pause")
        wk.kill(wk.units[k], 0)
        wk.step()
        self.assertEqual(wk.objectives.state()["timers"]["site_hold_ticks"]["-1"], 2)
        # New knight returns and finishes remaining 2 ticks to reach 4
        wk.spawn(1, "knight", (10.0, 10.0))
        wk.step()
        self.assertEqual(wk.last_winners, set())
        wk.step()
        self.assertEqual(wk.last_winners, {-1})

    def test_invalid_configs_and_world_validation(self):
        bad_configs = [
            "not a dict",
            {"schema": "sim.objectives.v999"},
            {"typo": 1},
            {"site_rules": {"unknown": True}},
            {"relic_rules": {"unknown": True}},
            {"sites": "not a list"},
            {"sites": [{"id": 0, "pos": [5, 5]}]},
            {"sites": [{"id": -1, "pos": [5, 5]}]},
            {"sites": [{"id": True, "pos": [5, 5]}]},
            {"sites": [{"id": 1, "pos": [5, 5]}, {"id": 1, "pos": [6, 6]}]},
            {"sites": [{"id": 1, "pos": [-1, 5]}]},
            {"sites": [{"id": 1, "pos": [float("nan"), 5]}]},
            {"sites": [{"id": 1, "pos": [5, 5], "radius": 0}]},
            {"sites": [{"id": 1, "pos": [5, 5], "capture_s": -1}]},
            {"sites": [{"id": 1, "pos": [5, 5]}], "site_rules": {"required": 2}},
            {"sites": [{"id": 1, "pos": [5, 5]}], "site_rules": {"contest_mode": "invalid"}},
            {"sites": [{"id": 1, "pos": [5, 5]}], "site_rules": {"loss_mode": "invalid"}},
            {"sites": [{"id": 1, "pos": [5, 5]}], "site_rules": {"require_presence": 1}},
            {"sites": [{"id": 1, "pos": [5, 5]}], "site_rules": {"income": [0, -1, 0, 0]}},
            {"sites": [{"id": 1, "pos": [5, 5]}], "site_rules": {"income": {"mana": 1}}},
            {"relics": [{"id": 0, "pos": [5, 5]}],
             "relic_rules": {"carriers": ["villager"], "depositories": ["house"]}},
            {"relics": [{"id": -3, "pos": [5, 5]}],
             "relic_rules": {"carriers": ["villager"], "depositories": ["house"]}},
            {"relics": [{"id": 1, "pos": [5, 5]}, {"id": 1, "pos": [7, 5]}],
             "relic_rules": {"carriers": ["villager"], "depositories": ["house"]}},
            {"relics": [{"id": 1, "pos": [5, 5]}]},  # missing carriers and depositories
            {"relics": [{"id": 1, "pos": [5, 5]}],
             "relic_rules": {"carriers": ["villager"], "depositories": []}},
            {"relics": [{"id": 1, "pos": [5, 5]}],
             "relic_rules": {"carriers": ["villager"], "depositories": ["house"], "required": 2}},
            {"relics": [{"id": 1, "pos": [5, 5]}],
             "relic_rules": {"carriers": ["villager"], "depositories": ["house"], "capacity": 0}},
            {"relics": [{"id": 1, "pos": [5, 5]}],
             "relic_rules": {"carriers": ["villager"], "depositories": ["house"], "pickup_reach": 0}},
            {"relics": [{"id": 1, "pos": [5, 5]}],
             "relic_rules": {"carriers": ["villager"], "depositories": ["house"], "pickup_tie": "bad"}},
            {"relics": [{"id": 1, "pos": [5, 5]}],
             "relic_rules": {"carriers": ["villager", "villager"], "depositories": ["house"]}},
        ]
        for cfg in bad_configs:
            with self.subTest(cfg=cfg):
                with self.assertRaises(ValueError):
                    Objectives(cfg)

        # World-level validation errors (bad unit kinds, building as carrier, water relic, out-of-bounds)
        w = World(Grid.plain(16, 16, water_y=10), [Slot(1), Slot(2)], rules=self.rules)
        world_bad = [
            {"sites": [{"id": 1, "pos": [20.0, 5.0]}]},
            {"sites": [{"id": 1, "pos": [5.0, 5.0]}], "site_rules": {"unit_kinds": ["ghost"]}},
            {"relics": [{"id": 1, "pos": [5.0, 12.0]}],  # on water
             "relic_rules": {"carriers": ["villager"], "depositories": ["house"]}},
            {"relics": [{"id": 1, "pos": [5.0, 5.0]}],
             "relic_rules": {"carriers": ["house"], "depositories": ["house"]}},  # carrier has footprint
            {"relics": [{"id": 1, "pos": [5.0, 5.0]}],
             "relic_rules": {"carriers": ["villager"], "depositories": ["villager"]}},  # depository mobile
            {"relics": [{"id": 1, "pos": [5.0, 5.0]}],
             "relic_rules": {"carriers": ["monk"], "depositories": ["house"]}},  # unknown in reference.json
        ]
        for cfg in world_bad:
            with self.subTest(world_bad=cfg):
                obj = Objectives(cfg)
                with self.assertRaises(ValueError):
                    obj.finish(w)


if __name__ == "__main__":
    unittest.main()
